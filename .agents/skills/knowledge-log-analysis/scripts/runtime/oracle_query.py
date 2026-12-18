"""Oracle 19c read adapter; the optional driver is loaded only for this engine."""

import json
import os
import re
import ssl
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic

from runtime.oracle_sql_guard import ENV, IDENT, guarded_sql, ident

MAX_OBJECTS = 100
TEXT_BYTES = 1024
MAX_RESULT = 65536

# Exact object grants to the session user or an enabled role, not mere dictionary visibility.
# Deliberately omit public grants, internal schemas, synonyms, and system-wide ANY grants.
OBJECTS = """
SELECT DISTINCT o.owner, o.object_name, o.object_type
FROM sys.all_objects o JOIN sys.all_users u ON u.username=o.owner
WHERE u.oracle_maintained='N' AND o.object_type IN ('TABLE','VIEW','MATERIALIZED VIEW')
  AND NOT EXISTS (SELECT 1 FROM sys.all_external_tables e WHERE e.owner=o.owner AND e.table_name=o.object_name)
  AND (:owner IS NULL OR o.owner=:owner) AND (:obj IS NULL OR o.object_name=:obj)
  AND (o.owner=SYS_CONTEXT('USERENV','SESSION_USER') OR EXISTS (
    SELECT 1 FROM sys.all_tab_privs p
    WHERE p.table_schema=o.owner AND p.table_name=o.object_name AND p.privilege IN ('READ','SELECT')
      AND (p.grantee=SYS_CONTEXT('USERENV','SESSION_USER') OR p.grantee IN (SELECT role FROM sys.session_roles))
  ))
ORDER BY o.owner, o.object_name, o.object_type
"""
COLUMNS = """
SELECT c.column_name,c.data_type,c.data_precision,c.data_scale,c.char_length,c.char_used,c.nullable,
       SUBSTR(m.comments,1,800),c.data_length,c.data_type_owner
FROM sys.all_tab_columns c LEFT JOIN sys.all_col_comments m
ON m.owner=c.owner AND m.table_name=c.table_name AND m.column_name=c.column_name
WHERE c.owner=:owner AND c.table_name=:obj ORDER BY c.column_id NULLS LAST,c.column_name
"""
COMMENTS = (
    """SELECT SUBSTR(comments,1,800) FROM sys.all_tab_comments WHERE owner=:owner AND table_name=:obj"""
)
KEYS = """
SELECT k.constraint_name,k.constraint_type,k.status,k.validated,c.position,c.column_name,
       p.owner,p.table_name,d.column_name
FROM sys.all_constraints k JOIN sys.all_cons_columns c
ON c.owner=k.owner AND c.constraint_name=k.constraint_name AND c.table_name=k.table_name
LEFT JOIN sys.all_constraints p ON p.owner=k.r_owner AND p.constraint_name=k.r_constraint_name
LEFT JOIN sys.all_cons_columns d ON d.owner=p.owner AND d.constraint_name=p.constraint_name
  AND d.table_name=p.table_name AND d.position=c.position
WHERE k.owner=:owner AND k.table_name=:obj AND k.constraint_type IN ('P','R','U')
ORDER BY k.constraint_name,c.position
"""


def validate(spec):
    needed = {"engine", "system", "application", "environment", "host", "username"}
    optional = {
        "protocol",
        "service_name",
        "sid",
        "port",
        "password",
        "password_env",
        "ca_file",
        "ca_file_env",
    }
    if not needed <= set(spec) <= needed | optional:
        raise ValueError("Oracle19c needs a host, service, read-only username and password or password_env")
    if ("password" in spec) == ("password_env" in spec):
        raise ValueError("Oracle19c needs exactly one of password or password_env")
    if "ca_file" in spec and "ca_file_env" in spec:
        raise ValueError("Specify at most one of ca_file or ca_file_env")
    if ("service_name" in spec) == ("sid" in spec):
        raise ValueError("Specify service_name or sid, not both")
    if spec.get("protocol", "tcp") not in ("tcp", "tcps"):
        raise ValueError("Oracle protocol must be tcp or tcps")
    if spec.get("protocol", "tcp") == "tcp" and ("ca_file" in spec or "ca_file_env" in spec):
        raise ValueError("Set protocol to tcps when supplying a CA file")
    for k, rx in (
        ("host", r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}"),
        ("service_name" if "service_name" in spec else "sid", r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"),
    ):
        if not isinstance(spec[k], str) or not re.fullmatch(rx, spec[k]):
            raise ValueError("Use an Oracle host and service name, not a DSN")
    if (
        not isinstance(spec["username"], str)
        or not IDENT.fullmatch(spec["username"])
        or spec["username"].upper() in {"SYS", "SYSTEM"}
    ):
        raise ValueError("Oracle requires a dedicated non-admin account")
    if type(spec.get("port", 1521)) is not int or not 1 <= spec.get("port", 1521) <= 65535:
        raise ValueError("Invalid Oracle port")
    if "password" in spec and (
        not isinstance(spec["password"], str)
        or not 1 <= len(spec["password"]) <= 1024
        or any(c in spec["password"] for c in "\x00\r\n")
    ):
        raise ValueError("Oracle password must be a non-empty single-line string")
    if "ca_file" in spec and (
        not isinstance(spec["ca_file"], str)
        or not 1 <= len(spec["ca_file"]) <= 500
        or any(c in spec["ca_file"] for c in "\x00\r\n")
    ):
        raise ValueError("Oracle ca_file must be a valid file path")
    for key in ("password_env", "ca_file_env"):
        if key in spec and (not isinstance(spec[key], str) or not ENV.fullmatch(spec[key])):
            raise ValueError("Use an environment variable reference, not a secret value")


def driver_failure(message, error):
    detail = error.args[0] if error.args else None
    code = getattr(detail, "full_code", "")
    if isinstance(code, str) and re.fullmatch(r"(?:ORA|DPY)-[0-9]{4,5}", code):
        message = f"{message} ({code})"
    return ValueError(message)


def open_session(spec):
    if spec.get("engine") == "oceanbase_oracle":
        from runtime.oceanbase_oracle_query import open_ob

        return open_ob(spec)
    if spec.get("engine") != "oracle19c":
        raise ValueError("Unsupported database engine")
    try:
        import oracledb
    except ImportError:
        raise ValueError("Install the optional python-oracledb driver for Oracle 19c") from None
    if not oracledb.is_thin_mode():
        raise ValueError("This Oracle adapter requires python-oracledb Thin mode")
    secret = spec["password"] if "password" in spec else os.environ.get(spec["password_env"])
    if not secret:
        raise ValueError("Oracle password is not configured")
    tls = spec.get("protocol", "tcp") == "tcps"
    service = "sid" if "sid" in spec else "service_name"
    options = {service: spec[service]}
    if tls:
        ca = spec.get("ca_file") or os.getenv(spec.get("ca_file_env", ""))
        if "ca_file_env" in spec and not ca:
            raise ValueError("Oracle trusted CA file reference is not configured")
        try:
            options.update(
                protocol="tcps", ssl_context=ssl.create_default_context(cafile=ca), ssl_server_dn_match=True
            )
        except (OSError, ValueError):
            raise ValueError("Cannot load Oracle CA file") from None
    try:
        conn = oracledb.connect(
            user=spec["username"],
            password=secret,
            host=spec["host"],
            port=spec.get("port", 2484 if tls else 1521),
            tcp_connect_timeout=4,
            retry_count=0,
            **options,
        )
    except (oracledb.Error, OSError, ValueError) as error:
        raise driver_failure("Oracle connection failed; check listener, service and account", error) from None
    conn.call_timeout = 3000
    if not conn.version.startswith("19."):
        conn.close()
        raise ValueError("Configured endpoint is not Oracle 19c")
    return conn, oracledb.Error


def execute(cursor, sql, params, deadline, cap, *, data=False):
    if monotonic() >= deadline:
        raise ValueError("Oracle operation timed out")
    if hasattr(cursor, "ob_execute"):
        return cursor.ob_execute(sql, params, deadline, cap, data)
    cursor.connection.call_timeout = max(1, int((deadline - monotonic()) * 1000))
    cursor.arraysize = min(cap + 1, 32)
    cursor.prefetchrows = 0 if data else min(cap + 1, 32)
    if data:
        cursor.execute(sql, params, fetch_decimals=True, fetch_lobs=True)
        if (
            not cursor.description
            or len(cursor.description) > 32
            or any(
                column.type_code.name
                not in {
                    "DB_TYPE_NUMBER",
                    "DB_TYPE_BINARY_FLOAT",
                    "DB_TYPE_BINARY_DOUBLE",
                    "DB_TYPE_CHAR",
                    "DB_TYPE_NCHAR",
                    "DB_TYPE_VARCHAR",
                    "DB_TYPE_NVARCHAR",
                    "DB_TYPE_DATE",
                    "DB_TYPE_TIMESTAMP",
                    "DB_TYPE_TIMESTAMP_TZ",
                    "DB_TYPE_TIMESTAMP_LTZ",
                    "DB_TYPE_INTERVAL_DS",
                }
                for column in cursor.description
            )
        ):
            raise ValueError(
                "Select up to 32 scalar Oracle columns; LOB, RAW and object results are not supported"
            )
    else:
        cursor.execute(sql, params)
    if monotonic() >= deadline:
        raise ValueError("Oracle operation timed out")
    cursor.connection.call_timeout = max(1, int((deadline - monotonic()) * 1000))
    rows = cursor.fetchmany(cap + 1)
    if monotonic() >= deadline:
        raise ValueError("Oracle operation timed out")
    return rows[:cap], len(rows) > cap


def catalog(cur, owner, obj, deadline, limit=MAX_OBJECTS):
    if owner is not None:
        owner = ident(owner)
    if obj is not None:
        obj = ident(obj)
    rows, more = execute(cur, OBJECTS, {"owner": owner, "obj": obj}, deadline, limit)
    # DBA object grants determine the exposed scope; nonstandard quoted names are outside this adapter.
    out = [
        {"schema": s, "table": n, "kind": k}
        for s, n, k in rows
        if IDENT.fullmatch(s) and IDENT.fullmatch(n) and s == s.upper() and n == n.upper()
    ]
    return out, more


def describe(spec, schema=None, table=None):
    if table and not schema:
        raise ValueError("Specify --schema with --table for Oracle")
    deadline = monotonic() + 12
    conn, db_error = open_session(spec)
    try:
        with closing(conn), closing(conn.cursor()) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            objects, more = catalog(cur, schema, table, deadline)
            out = {"status": "database_scope_listed", "objects": objects, "truncated": more}
            if not table:
                return out
            if not objects:
                raise ValueError("Requested Oracle table is outside this account's read grants")
            bound = {"owner": ident(schema), "obj": ident(table)}
            cols, m = execute(cur, COLUMNS, bound, deadline, 200)
            comments, _ = execute(cur, COMMENTS, bound, deadline, 1)
            keys, k = execute(cur, KEYS, bound, deadline, 200)
            keysets = {}
            for n, kind, status, validated, _, column, target_owner, target_table, target_column in keys:
                if n not in keysets:
                    target_visible = bool(
                        target_owner
                        and target_table
                        and target_column
                        and catalog(cur, target_owner, target_table, deadline, 1)[0]
                    )
                    keysets[n] = {
                        "name": n,
                        "kind": {"P": "primary", "R": "foreign", "U": "unique"}[kind],
                        "status": status,
                        "validated": validated,
                        "columns": [],
                        "target": (
                            {"schema": target_owner, "table": target_table, "columns": []}
                            if target_visible
                            else None
                        ),
                    }
                key = keysets[n]
                key["columns"].append(column)
                if key["target"] and target_column is None:
                    key["target"] = None
                if key["target"]:
                    key["target"]["columns"].append(target_column)
            out.update(
                comment=comments[0][0] if comments else None,
                columns=[
                    {
                        "name": n,
                        "type": t,
                        "precision": p,
                        "scale": s,
                        "char_length": l if char_used else None,
                        "byte_length": b,
                        "type_owner": o,
                        "nullable": nullable == "Y",
                        "comment": comment,
                    }
                    for n, t, p, s, l, char_used, nullable, comment, b, o in cols
                ],
                keys=list(keysets.values()),
                truncated=more or m or k,
            )
            return out
    except db_error as error:
        raise driver_failure("Oracle metadata read rejected or timed out", error) from None


def read(spec, sql, params, limit):
    from runtime.database_query import now

    if not 1 <= limit <= 100:
        raise ValueError("Database row limit must be between 1 and 100")
    checked, objects = guarded_sql(sql, params)
    deadline = monotonic() + 12
    conn, db_error = open_session(spec)
    try:
        with closing(conn), closing(conn.cursor()) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            for owner, obj in objects:
                if not catalog(cur, owner, obj, deadline, 1)[0]:
                    raise ValueError("Query references an Oracle object outside this account's read grants")
            # The client limit does not imply a known total. Server-side DBA
            # resource restrictions are still required for shared environments.
            rows, more = execute(cur, checked, params, deadline, limit, data=True)
            labels = [item.name for item in cur.description]
            output = []
            size = 0
            for row in rows:
                clean = []
                for v in row:
                    if isinstance(v, (Decimal, datetime, date, timedelta)):
                        v = str(v)
                    if isinstance(v, str) and len(v.encode("utf-8")) > TEXT_BYTES:
                        raise ValueError("Oracle result field is too large; request a narrower projection")
                    if v is not None and type(v) not in (str, int, float):
                        raise ValueError("Use scalar Oracle columns, not LOB, RAW or object results")
                    clean.append(v)
                size += len(json.dumps(clean, ensure_ascii=True, allow_nan=False))
                if size > MAX_RESULT:
                    more = True
                    break
                output.append(clean)
    except db_error as error:
        raise driver_failure(
            "Read-only Oracle query rejected, invalid or over execution budget", error
        ) from None
    return {
        "status": "database_read",
        "evidence_kind": "live_read_only",
        "observation_utc": now(),
        "tables_read": [".".join(obj) for obj in objects],
        "columns": labels,
        "rows": output,
        "rows_returned": len(output),
        "truncated": more,
    }
