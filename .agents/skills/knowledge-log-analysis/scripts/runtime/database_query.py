"""Bounded dynamic reads over administrator-registered local SQLite snapshots."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
from time import monotonic

from runtime import log_search, oracle_query

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
SAFE_FUNCTIONS = frozenset(
    "abs avg case coalesce count date datetime glob ifnull instr length like lower ltrim max min "
    "nullif replace round rtrim strftime substr substring sum total trim typeof upper".split()
)
MAX_REQUEST = 16 * 1024
MAX_ROWS = 100
ALLOWED_SELECT_ACTIONS = frozenset({sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE})


def now():
    return datetime.now(timezone.utc).isoformat()


def validate(connections):
    if not isinstance(connections, dict):
        raise ValueError("database_connections must be an object")
    for key, spec in connections.items():
        if not log_search.PART.fullmatch(key):
            raise ValueError("Invalid database connection reference")
        if not isinstance(spec, dict) or not {"engine","system","application","environment"} <= set(spec):
            raise ValueError("Invalid database connection configuration")
        for field in ("system", "application", "environment"):
            if not isinstance(spec[field], str) or not log_search.PART.fullmatch(spec[field]):
                raise ValueError("Invalid database scope")
        if spec["engine"] == "oracle19c":
            oracle_query.validate(spec)
            continue
        required = {"engine","system","application","environment","snapshot_file"}
        if spec["engine"] != "sqlite_snapshot" or not required <= set(spec) <= required|{"tables"}:
            raise ValueError("Expected a registered SQLite snapshot or Oracle19c connection")
        log_search.filepath(spec["snapshot_file"], absolute=False)
        if "tables" not in spec:
            continue
        tables = spec["tables"]
        if not isinstance(tables, dict) or not 1 <= len(tables) <= 32:
            raise ValueError("Register 1 to 32 database tables")
        for table, columns in tables.items():
            if not IDENT.fullmatch(table) or table != table.lower() or table.startswith("sqlite_"):
                raise ValueError("Use lower-case ordinary database table names")
            if not isinstance(columns, list) or not 1 <= len(columns) <= 64 or any(
                not isinstance(x, str) or not IDENT.fullmatch(x) or x != x.lower() or x in {"rowid", "_rowid_", "oid"}
                for x in columns
            ) or len(set(columns)) != len(columns):
                raise ValueError("Register distinct lower-case database column names")


def request(stream):
    raw = stream.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        raise ValueError("SQL request exceeds 16 KiB")
    def object_pairs(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("Duplicate SQL request key")
            out[key] = value
        return out
    try:
        obj = json.loads(raw, object_pairs_hook=object_pairs)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("Expected a JSON SQL request on stdin") from None
    if not isinstance(obj, dict) or not {"sql"} <= set(obj) <= {"sql", "params"}:
        raise ValueError("Specify sql and optional params")
    sql, params = obj["sql"], obj.get("params", {})
    # This only restricts top-level command forms. The engine authorizer is
    # the independent semantic check, including CTEs, subqueries and columns.
    if not isinstance(sql, str) or len(sql) > 8192 or not re.match(r"\s*(?:SELECT|WITH)\b", sql, re.I | re.ASCII):
        raise ValueError("Only a single SELECT or WITH query is permitted")
    if not isinstance(params, dict) or len(params) > 32 or any(
        not IDENT.fullmatch(k) or not (
            v is None or type(v) is int and -(2**63) <= v < 2**63 or isinstance(v, str) and len(v) <= 512
        ) for k, v in params.items()
    ):
        raise ValueError("Use named parameters with short text, integers or null")
    return sql, params


def snapshot_bytes(root,spec):
    if sqlite3.sqlite_version_info < (3, 37) or not hasattr(sqlite3.Connection, "setlimit"):
        raise ValueError("Database queries require Python 3.11+ and SQLite 3.37+")
    try:
        raw = log_search.read_file(root, log_search.filepath(spec["snapshot_file"], absolute=False))
    except ValueError:
        raise ValueError("Use a stable owner-only SQLite snapshot below 8 MiB in the registered database directory") from None
    if len(raw) < 100 or raw[:16] != b"SQLite format 3\x00" or raw[18:20] != b"\x01\x01":
        raise ValueError("Expected a standalone SQLite export in rollback journal format, not a live or WAL database")
    return raw


def discover(conn,objects):
    eligible=[t for t,k in objects.items() if k=="table" and IDENT.fullmatch(t) and not t.lower().startswith("sqlite_")]
    if len(eligible)>100:
        raise ValueError("SQLite discovery supports up to 100 ordinary tables per approved export")
    tables={}
    for table in sorted(eligible):
        rows=conn.execute(f'PRAGMA main.table_xinfo("{table}")').fetchall()
        cols=[r[1] for r in rows if r[6]==0 and IDENT.fullmatch(r[1]) and r[1].lower() not in {"rowid","_rowid_","oid"}]
        if cols:
            tables[table]=cols
    return tables


def describe(root,spec,schema=None,table=None):
    if spec["engine"]=="oracle19c":
        return oracle_query.describe(spec,schema,table)
    if schema not in (None,"main") or table is not None and not IDENT.fullmatch(table):
        raise ValueError("SQLite uses ordinary table names in the main schema")
    if table is None and "tables" in spec:
        return {"status":"database_scope_listed","tables":spec["tables"],"metadata_source":"registered_scope"}
    raw=snapshot_bytes(root,spec)
    try:
        with tempfile.TemporaryDirectory(prefix="kb-db-meta-") as tmp:
            db=Path(tmp)/"snapshot.sqlite"
            db.write_bytes(raw)
            if os.name != "nt":
                db.chmod(0o400)
            with closing(sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1",uri=True,timeout=0)) as conn:
                conn.execute("PRAGMA trusted_schema=OFF")
                end=monotonic()+2
                conn.set_progress_handler(lambda: int(monotonic()>=end),500)
                actual={r[1]:r[2] for r in conn.execute("PRAGMA main.table_list") if r[0]=="main"}
                tables=spec["tables"] if "tables" in spec else discover(conn,actual)
                out={"status":"database_scope_listed","tables":tables,"snapshot_sha256":sha256(raw).hexdigest()}
                if table is None:
                    return out
                table=next((k for k in tables if k.casefold()==table.casefold()),None)
                if table is None or actual.get(table)!="table":
                    raise ValueError("Unknown or unauthorized SQLite table")
                out["table"]=table
                columns=conn.execute(f'PRAGMA main.table_xinfo("{table}")').fetchall()
                out["columns"]=[{"name":n,"type":kind or None,"nullable":False if nn else None,
                                 "comment":None} for _,n,kind,nn,_,_,h in columns if h==0 and n in tables[table]]
                pk=[r[1] for r in sorted(columns,key=lambda r:r[5]) if r[5]>0]
                out["primary_key"]=pk if pk and set(pk)<=set(tables[table]) else None
                groups={}
                for row in conn.execute(f'PRAGMA main.foreign_key_list("{table}")'):
                    groups.setdefault(row[0],[]).append(row)
                out["foreign_keys"]=[]
                for group in groups.values():
                    rows=sorted(group,key=lambda r:r[1])
                    target=next((k for k in tables if k.casefold()==rows[0][2].casefold()),None)
                    src_cols=[r[3] for r in rows]
                    dst_cols=[r[4] for r in rows]
                    if target and all(c is None for c in dst_cols):
                        dst_cols=[r[1] for r in sorted(conn.execute(f'PRAGMA main.table_xinfo("{target}")'),key=lambda r:r[5]) if r[5]>0]
                    if target and len(src_cols)==len(dst_cols) and set(src_cols)<=set(tables[table]) and set(dst_cols)<=set(tables[target]):
                        out["foreign_keys"].append({"columns":src_cols,"target_table":target,"target_columns":dst_cols})
                out["comment"]=None
                out["relationship_scope"]="declared_visible_only"
                return out
    except sqlite3.Error:
        raise ValueError("SQLite snapshot metadata could not be read") from None


def sanitized_copy(raw, temp_root, tables):
    original = temp_root / "source.sqlite"
    original.write_bytes(raw)
    if os.name != "nt":
        original.chmod(0o400)
    destination = temp_root / "allowed.sqlite"
    deadline = monotonic() + 2
    with closing(sqlite3.connect(original.as_uri()+"?mode=ro&immutable=1", uri=True, timeout=0)) as source, \
            closing(sqlite3.connect(destination)) as visible:
        source.execute("PRAGMA trusted_schema=OFF")
        source.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
        actual = {r[1]: r[2] for r in source.execute("PRAGMA main.table_list") if r[0] == "main"}
        if tables is None:
            tables = discover(source,actual)
        for table, columns in tables.items():
            if actual.get(table) != "table":
                raise ValueError("Registered database objects must be ordinary main tables")
            ordinary = {r[1]: r[2] for r in source.execute(f'PRAGMA main.table_xinfo("{table}")') if r[6] == 0}
            if not set(columns) <= set(ordinary):
                raise ValueError("Registered columns must exist and cannot be generated or hidden")
            # The receiver physically contains only registered columns. This also
            # closes implicit references (for example NATURAL JOIN / USING).
            def affinity(decl):
                decl = decl.upper()
                if "INT" in decl:
                    return "INTEGER"
                if any(term in decl for term in ("CHAR", "CLOB", "TEXT")):
                    return "TEXT"
                if "BLOB" in decl or not decl:
                    return "BLOB"
                if any(term in decl for term in ("REAL", "FLOA", "DOUB")):
                    return "REAL"
                return "NUMERIC"
            decls = ",".join(f'"{c}" {affinity(ordinary[c])}' for c in columns)
            visible.execute(f'CREATE TABLE "{table}" ({decls})')
            selected = ",".join(f'"{c}"' for c in columns)
            placeholders = ",".join("?" for _ in columns)
            rows = source.execute(f'SELECT {selected} FROM main."{table}" NOT INDEXED')
            while batch := rows.fetchmany(128):
                if monotonic() >= deadline:
                    raise ValueError("Database snapshot preparation exceeded its time budget")
                visible.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', batch)
        visible.commit()
    return destination, tables


def run(root, spec, sql, params, limit):
    if spec["engine"]=="oracle19c":
        return oracle_query.read(spec,sql,params,limit)
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError("Database row limit must be between 1 and 100")
    raw = snapshot_bytes(root,spec)
    try:
        with tempfile.TemporaryDirectory(prefix="kb-db-") as tmp:
            db, tables = sanitized_copy(raw, Path(tmp), spec.get("tables"))
            if os.name != "nt":
                db.chmod(0o400)
            with closing(sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1", uri=True, timeout=0, cached_statements=0)) as conn:
                conn.execute("PRAGMA trusted_schema=OFF")
                conn.execute("PRAGMA query_only=ON")
                conn.execute("PRAGMA temp_store=MEMORY")
                deadline = monotonic() + 2
                conn.set_progress_handler(lambda: int(monotonic() >= deadline), 500)
                observed = set()
                def authorize(action, a, b, schema, via):
                    if action in ALLOWED_SELECT_ACTIONS:
                        return sqlite3.SQLITE_OK
                    if action == sqlite3.SQLITE_FUNCTION and b in SAFE_FUNCTIONS:
                        return sqlite3.SQLITE_OK
                    if action == sqlite3.SQLITE_READ and a in tables and (
                        schema == "main" and b in tables[a] or schema in {None, "main"} and b == ""
                    ):
                        observed.add(a)
                        return sqlite3.SQLITE_OK
                    return sqlite3.SQLITE_DENY
                conn.set_authorizer(authorize)
                for category, cap in [(sqlite3.SQLITE_LIMIT_LENGTH, 65536), (sqlite3.SQLITE_LIMIT_COLUMN, 32),
                                      (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 8), (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 80)]:
                    conn.setlimit(category, cap)
                result = conn.execute(sql, params)
                if not observed or result.description is None:
                    raise ValueError("Query must read a registered database table")
                columns = [d[0] for d in result.description]
                rows = []
                size = 0
                truncated = False
                for line in result:
                    if len(rows) >= limit:
                        truncated = True
                        break
                    # Never echo binary values or embed nonfinite values in JSON.
                    if any(isinstance(x, bytes) for x in line):
                        raise ValueError("Binary database results are not supported")
                    size += len(json.dumps(line, ensure_ascii=True, allow_nan=False))
                    if size > 65536:
                        truncated = True
                        break
                    rows.append(line)
                if monotonic() >= deadline:
                    raise ValueError("Read-only database query timed out")
    except (sqlite3.Error, UnicodeError, OverflowError):
        # Raw database errors may include paths, SQL or values.
        raise ValueError("Read-only database query rejected, invalid or over execution budget") from None
    return {"status": "database_read", "observation_utc": now(), "evidence_kind": "registered_snapshot",
            "snapshot_sha256": sha256(raw).hexdigest(), "snapshot_captured_at": None,
            "tables_read": sorted(observed), "columns": columns, "rows": rows,
            "rows_returned": len(rows), "truncated": truncated}
