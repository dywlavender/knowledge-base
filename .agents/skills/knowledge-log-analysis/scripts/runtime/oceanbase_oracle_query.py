"""OceanBase Oracle tenant driver facade. No automatic driver fallback."""

import os
import re
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

from runtime import oracle_query as oracle
from runtime.oracle_sql_guard import ENV, IDENT, to_positional_qmark

OBJECTS = """
SELECT DISTINCT o.owner, o.object_name, o.object_type
FROM ALL_OBJECTS o WHERE o.object_type IN ('TABLE','VIEW','MATERIALIZED VIEW')
AND o.owner NOT IN ('SYS','SYSTEM','LBACSYS','ORAAUDITOR','PUBLIC','OCEANBASE','SYS$UMF','SYSBACKUP','SYSDG','SYSKM')
AND (:owner IS NULL OR o.owner=:owner) AND (:obj IS NULL OR o.object_name=:obj)
AND (o.owner=USER OR EXISTS (
  SELECT 1 FROM ALL_TAB_PRIVS p WHERE p.table_schema=o.owner AND p.table_name=o.object_name
  AND p.privilege IN ('READ','SELECT') AND (p.grantee=USER OR p.grantee IN (SELECT role FROM SESSION_ROLES))
))
ORDER BY o.owner, o.object_name, o.object_type
"""
ACCOUNT = re.compile(r"[A-Za-z][A-Za-z0-9_$#]{0,63}(?:@[A-Za-z0-9_$-]{1,64}(?:#[A-Za-z0-9_.-]{1,64})?)?")
BIND = re.compile(r":[A-Za-z_][A-Za-z_0-9]*")


def validate(spec):
    required = {"engine", "system", "application", "environment", "host", "username"}
    optional = {
        "port",
        "schema",
        "database",
        "password",
        "password_env",
        "driver",
        "jdbc_jar",
        "jdbc_jar_env",
        "lib_dir",
        "service_name",
    }
    if not required <= set(spec) <= required | optional:
        raise ValueError("Invalid OceanBase configuration fields")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", spec["host"]):
        raise ValueError("Invalid OceanBase host")
    if type(spec.get("port", 2883)) is not int or not 1 <= spec.get("port", 2883) <= 65535:
        raise ValueError("Invalid OceanBase port")
    if not ACCOUNT.fullmatch(spec["username"]) or spec["username"].split("@")[0].upper() in {
        "SYS",
        "SYSTEM",
        "ROOT",
        "PROXYRO",
        "PROXY",
    }:
        raise ValueError("OceanBase requires a non-admin tenant account")
    if ("password" in spec) == ("password_env" in spec):
        raise ValueError("Specify password or password_env")
    for field in ("password_env", "jdbc_jar_env"):
        if field in spec and not ENV.fullmatch(spec[field]):
            raise ValueError("Invalid environment variable name")
    for field in ("password", "jdbc_jar", "lib_dir"):
        if field in spec and (
            not isinstance(spec[field], str)
            or not spec[field].strip()
            or re.search(r"[\r\n\x00]", spec[field])
        ):
            raise ValueError("Invalid OceanBase credential or driver location")
    for key in ("schema", "database", "service_name"):
        if key in spec and not IDENT.fullmatch(spec[key]):
            raise ValueError("Invalid OceanBase schema or service")
    driver = spec.get("driver", "pymysql_ob")
    if driver not in ("jaydebeapi", "pymysql_ob", "oracledb_thick"):
        raise ValueError("Unknown OceanBase driver")
    if driver == "jaydebeapi" and ("jdbc_jar" in spec) == ("jdbc_jar_env" in spec):
        raise ValueError("Specify jdbc_jar or jdbc_jar_env")
    if driver == "oracledb_thick" and not {"lib_dir", "service_name"} <= set(spec):
        raise ValueError("OBCI needs lib_dir and service_name")


class DriverError(Exception):
    """Prevent driver exceptions from exposing credentials or endpoint data."""


class Connection:
    def __init__(self, raw, driver):
        self.raw, self.driver = raw, driver

    def cursor(self):
        try:
            return Cursor(self.raw.cursor(), self.driver)
        except Exception:
            raise DriverError() from None

    def close(self):
        try:
            try:
                self.raw.rollback()
            finally:
                self.raw.close()
        except Exception:
            raise DriverError() from None


def connect_python(host, port, user, password, schema):
    import pymysql

    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=schema or None,
        client_flag=1 << 27,
        autocommit=False,
        connect_timeout=5,
        read_timeout=12,
        write_timeout=12,
        cursorclass=pymysql.cursors.Cursor,
    )


def open_ob(spec):
    driver = spec.get("driver", "pymysql_ob")
    user = spec["username"]
    password = spec.get("password") or os.getenv(spec.get("password_env", ""))
    if not password:
        raise ValueError("OceanBase password unavailable")
    host, port = spec["host"], spec.get("port", 2883)
    schema = spec.get("schema") or spec.get("database", "")
    raw = None
    try:
        if driver == "jaydebeapi":
            import jaydebeapi

            jar = spec.get("jdbc_jar") or os.getenv(spec.get("jdbc_jar_env", ""))
            if not jar:
                raise ValueError()
            jar = str(Path(spec.get("_root", ".")) / jar)
            url = (
                f"jdbc:oceanbase://{host}:{port}/{schema}"
                "?useUnicode=true&characterEncoding=utf8&connectTimeout=5000&socketTimeout=12000"
            )
            raw = jaydebeapi.connect("com.oceanbase.jdbc.Driver", url, [user, password], jar)
            try:
                raw.jconn.setReadOnly(True)
            except Exception:
                pass  # SET TRANSACTION READ ONLY below remains mandatory.
            raw.jconn.setAutoCommit(False)
        elif driver == "pymysql_ob":
            raw = connect_python(host, port, user, password, schema)
        else:
            import oracledb

            if oracledb.is_thin_mode():
                oracledb.init_oracle_client(lib_dir=spec["lib_dir"])
            raw = oracledb.connect(
                host=host,
                port=port,
                user=user,
                password=password,
                service_name=spec["service_name"],
                tcp_connect_timeout=5,
                retry_count=0,
            )
            raw.call_timeout = 12000
        return Connection(raw, driver), DriverError
    except Exception:
        if raw is not None:
            try:
                raw.close()
            except Exception:
                pass
        hint = {
            "jaydebeapi": "JayDeBeApi, JPype1, JVM/JAVA_HOME and JDBC jar",
            "pymysql_ob": "pymysql and tenant compatibility",
            "oracledb_thick": "oracledb and OBCI",
        }[driver]
        raise ValueError("OceanBase connection failed; check " + hint) from None


def scalar(v):
    if isinstance(v, (bytes, bytearray, memoryview)) or re.search(r"lob|raw|binary", type(v).__name__, re.I):
        raise ValueError("LOB and binary columns are unsupported")
    if str(type(v)).startswith("<java "):
        return str(v)
    return v


class Cursor:
    def __init__(self, raw, driver):
        self.raw, self.driver = raw, driver

    def close(self):
        try:
            self.raw.close()
        except Exception:
            raise DriverError() from None

    def execute(self, sql):
        try:
            self.raw.execute(sql)
        except Exception:
            raise DriverError() from None

    def ob_execute(self, sql, params, deadline, cap, data):
        if not data:
            sql = OBJECTS if sql == oracle.OBJECTS else sql.replace("sys.all_", "ALL_")
        if self.driver == "jaydebeapi":
            if data:
                sql, params = to_positional_qmark(sql.split(), params)
            else:
                values = []

                def bind(m):
                    values.append(params[m[0][1:]])
                    return "?"

                sql, params = BIND.sub(bind, sql), values
        elif self.driver == "pymysql_ob":
            sql = BIND.sub(lambda m: "%(" + m[0][1:] + ")s", sql.replace("%", "%%"))
        try:
            self.raw.execute(sql, params)
            if data:
                desc = self.raw.description
                if not desc or len(desc) > 32:
                    raise DriverError()
                self.description = [SimpleNamespace(name=str(c[0])) for c in desc]
                if self.driver == "jaydebeapi":
                    meta = self.raw._rs.getMetaData()
                    for i in range(1, len(desc) + 1):
                        if re.search(r"LOB|BINARY|RAW|OBJECT", str(meta.getColumnTypeName(i)), re.I):
                            raise DriverError()
            rows = self.raw.fetchmany(cap + 1)
        except Exception:
            raise DriverError() from None
        if monotonic() >= deadline:
            raise ValueError("OceanBase operation timed out")
        return [tuple(scalar(v) for v in row) for row in rows[:cap]], len(rows) > cap
