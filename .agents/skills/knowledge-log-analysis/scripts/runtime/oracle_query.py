"""Oracle 19c read adapter; the optional driver is loaded only for this engine."""
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
import re
import ssl
from time import monotonic

IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_$#]{0,127}", re.ASCII)
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
TOKEN = re.compile(r"[ \t\r\n]+|:[A-Za-z_][A-Za-z0-9_]*|[A-Za-z][A-Za-z0-9_$#]*|[0-9]+(?:\.[0-9]+)?|<>|!=|<=|>=|\|\||[().,+*/%=<>-]", re.ASCII)
BLOCKED = set(("ALTER ANALYZE ASSERT ASSOCIATE BEGIN CALL COMMENT COMMIT CREATE DECLARE DELETE DISASSOCIATE DROP EXEC EXECUTE "
               "EXPLAIN FLASHBACK FUNCTION GRANT INSERT LOCK MERGE MODIFY NOAUDIT PROCEDURE PURGE REVOKE ROLLBACK SAVEPOINT SET "
               "TRUNCATE UPDATE UPSERT INTO NEXTVAL CURRVAL MODEL MATCH_RECOGNIZE CONNECT XMLTABLE JSON_TABLE PIVOT UNPIVOT SAMPLE "
               "VERSIONS PARTITION SUBPARTITION SCN APPLY FOR OF LATERAL PERIOD COLLATE").split())
FUNCTIONS = set(("ABS AVG CEIL COALESCE CONCAT COUNT FLOOR GREATEST LENGTH LOWER LTRIM MAX MIN MOD NULLIF NVL NVL2 "
                 "REPLACE ROUND RTRIM SUBSTR SUM TO_CHAR TO_DATE TO_NUMBER TO_TIMESTAMP TRIM TRUNC UPPER").split())
PAREN = {"ALL", "AND", "ANY", "AS", "BETWEEN", "BY", "ELSE", "EXISTS", "FROM", "HAVING", "IN", "JOIN",
         "NOT", "ON", "OR", "SELECT", "SOME", "THEN", "USING", "WHEN", "WHERE"}
END_FROM = set("WHERE GROUP HAVING ORDER OFFSET FETCH UNION INTERSECT MINUS".split())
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
  AND EXISTS (
    SELECT 1 FROM sys.all_tab_privs p
    WHERE p.table_schema=o.owner AND p.table_name=o.object_name AND p.privilege IN ('READ','SELECT')
      AND (p.grantee=SYS_CONTEXT('USERENV','SESSION_USER') OR p.grantee IN (SELECT role FROM sys.session_roles))
  )
ORDER BY o.owner, o.object_name, o.object_type
"""
COLUMNS = """
SELECT c.column_name,c.data_type,c.data_precision,c.data_scale,c.char_length,c.char_used,c.nullable,
       SUBSTR(m.comments,1,800),c.data_length,c.data_type_owner
FROM sys.all_tab_columns c LEFT JOIN sys.all_col_comments m
ON m.owner=c.owner AND m.table_name=c.table_name AND m.column_name=c.column_name
WHERE c.owner=:owner AND c.table_name=:obj ORDER BY c.column_id NULLS LAST,c.column_name
"""
COMMENTS = """SELECT SUBSTR(comments,1,800) FROM sys.all_tab_comments WHERE owner=:owner AND table_name=:obj"""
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
    needed = {"engine","system","application","environment","host","service_name","username"}
    optional = {"port","password","password_env","ca_file","ca_file_env"}
    if not needed <= set(spec) <= needed | optional:
        raise ValueError("Oracle19c needs a host, service, read-only username and password or password_env")
    if ("password" in spec) == ("password_env" in spec):
        raise ValueError("Oracle19c needs exactly one of password or password_env")
    if "ca_file" in spec and "ca_file_env" in spec:
        raise ValueError("Specify at most one of ca_file or ca_file_env")
    for k, rx in (("host",r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}"),("service_name",r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")):
        if not isinstance(spec[k],str) or not re.fullmatch(rx,spec[k]):
            raise ValueError("Use an Oracle host and service name, not a DSN")
    if not isinstance(spec["username"],str) or not IDENT.fullmatch(spec["username"]) or spec["username"].upper() in {"SYS","SYSTEM"}:
        raise ValueError("Oracle requires a dedicated non-admin account")
    if type(spec.get("port",2484)) is not int or not 1 <= spec.get("port",2484) <= 65535:
        raise ValueError("Invalid Oracle TCPS port")
    if "password" in spec and (not isinstance(spec["password"],str) or not 1 <= len(spec["password"]) <= 1024 or any(c in spec["password"] for c in "\x00\r\n")):
        raise ValueError("Oracle password must be a non-empty single-line string")
    if "ca_file" in spec and (not isinstance(spec["ca_file"],str) or not 1 <= len(spec["ca_file"]) <= 500 or any(c in spec["ca_file"] for c in "\x00\r\n")):
        raise ValueError("Oracle ca_file must be a valid file path")
    for key in ("password_env","ca_file_env"):
        if key in spec and (not isinstance(spec[key],str) or not ENV.fullmatch(spec[key])):
            raise ValueError("Use an environment variable reference, not a secret value")


def ident(s):
    if not isinstance(s,str) or not IDENT.fullmatch(s):
        raise ValueError("Oracle queries require ordinary unquoted identifiers")
    return s.upper()


def guarded_sql(sql, params):
    """Recognize a bounded SELECT subset, not a general Oracle SQL parser."""
    if any(mark in sql for mark in ("--", "/*", "*/")):
        raise ValueError("Oracle SQL comments and hints are not accepted")
    tokens, i = [], 0
    while i < len(sql):
        m = TOKEN.match(sql,i)
        if not m:
            raise ValueError("Oracle query contains unsupported syntax; bind text and date values")
        t = m[0]
        i = m.end()
        if not t.isspace():
            tokens.append(t if t.startswith(":") else t.upper())
    if not tokens or tokens[0] not in {"SELECT","WITH"} or len(tokens)>1400 or any(
        t in BLOCKED or (t[:1].isalpha() and not IDENT.fullmatch(t)) for t in tokens
    ):
        raise ValueError("Only the supported Oracle read-only SELECT subset is permitted")
    if {t[1:] for t in tokens if t.startswith(":")} != set(params):
        raise ValueError("Provide one named parameter for each SQL bind")
    parens, stack = {}, []
    for at, t in enumerate(tokens):
        if t == "(":
            if at and at < len(tokens) and (IDENT.fullmatch(tokens[at-1]) and (
                tokens[at-1] not in PAREN|FUNCTIONS or at>=2 and tokens[at-2]=="."
            )):
                raise ValueError("Oracle query uses an unapproved function or table expression")
            stack.append(at)
            if len(stack)>24:
                raise ValueError("Oracle query nesting exceeds the limit")
        elif t == ")":
            if not stack:
                raise ValueError("Unbalanced Oracle query")
            parens[stack.pop()] = at
    if stack:
        raise ValueError("Unbalanced Oracle query")
    objects, ctes = set(), set()

    def scan(a,b):
        scanning_from = False
        while a < b:
            t = tokens[a]
            if t == "(":
                scan(a+1,parens[a])
                a = parens[a]+1
                continue
            if t in END_FROM:
                scanning_from=False
            if scanning_from and t == ",":
                raise ValueError("Use explicit JOIN instead of comma joins")
            if t in {"FROM","JOIN"}:
                scanning_from=True
                a += 1
                if a >= b:
                    raise ValueError("Missing Oracle query source")
                if tokens[a] == "(" and a+1<b and tokens[a+1]=="SELECT":
                    continue
                if a+2<b and IDENT.fullmatch(tokens[a]) and tokens[a+1]=="." and IDENT.fullmatch(tokens[a+2]):
                    objects.add((tokens[a],tokens[a+2]))
                    a += 3
                    if a<b and tokens[a] in {".","("}:
                        raise ValueError("Unsupported Oracle table expression")
                    continue
                if tokens[a] not in ctes or a+1<b and tokens[a+1] in {".","("}:
                    raise ValueError("Use OWNER.TABLE for each Oracle source, or a declared CTE")
            a += 1

    start=0
    if tokens[0]=="WITH":
        start=1
        while True:
            if start+3>=len(tokens) or not IDENT.fullmatch(tokens[start]) or tokens[start] in ctes or tokens[start+1:start+4]!=["AS","(","SELECT"]:
                raise ValueError("Use nonrecursive Oracle CTEs in NAME AS (SELECT ...) form")
            finish=parens[start+2]
            scan(start+3,finish)
            ctes.add(tokens[start])
            start=finish+1
            if start<len(tokens) and tokens[start]==",":
                start+=1
            else:
                break
    if start>=len(tokens) or tokens[start]!="SELECT":
        raise ValueError("Expected an Oracle SELECT")
    scan(start,len(tokens))
    if not 1<=len(objects)<=16:
        raise ValueError("Query must read 1 to 16 granted Oracle objects")
    # Canonical token spacing means that input cannot be interpreted as
    # a comment or an alternative quoted literal by Oracle.
    return " ".join(tokens), sorted(objects)


def driver_failure(message, error):
    detail = error.args[0] if error.args else None
    code = getattr(detail, "full_code", "")
    if isinstance(code, str) and re.fullmatch(r"(?:ORA|DPY)-[0-9]{4,5}", code):
        message = f"{message} ({code})"
    return ValueError(message)


def open_session(spec):
    try:
        import oracledb
    except ImportError:
        raise ValueError("Install the optional python-oracledb driver for Oracle 19c") from None
    if not oracledb.is_thin_mode():
        raise ValueError("This Oracle adapter requires python-oracledb Thin mode")
    secret = spec["password"] if "password" in spec else os.environ.get(spec["password_env"])
    if not secret:
        raise ValueError("Oracle password is not configured")
    if "ca_file" in spec:
        ca = spec["ca_file"]
    else:
        trust = spec.get("ca_file_env")
        ca = os.environ.get(trust) if trust else None
        if trust and not ca:
            raise ValueError("Oracle trusted CA file reference is not configured")
    try:
        ctx=ssl.create_default_context(cafile=ca)
    except (OSError,ValueError):
        raise ValueError("Cannot load the trusted Oracle CA; check the configured CA file on the runtime host") from None
    try:
        conn=oracledb.connect(user=spec["username"],password=secret,host=spec["host"],port=spec.get("port",2484),
                              service_name=spec["service_name"],protocol="tcps",ssl_context=ctx,
                              ssl_server_dn_match=True,tcp_connect_timeout=4,retry_count=0)
    except (oracledb.Error,OSError,ValueError) as error:
        raise driver_failure("Oracle connection failed; check the TCPS listener, service name, certificate and account", error) from None
    conn.call_timeout=3000
    if not conn.version.startswith("19."):
        conn.close()
        raise ValueError("Configured endpoint is not Oracle 19c")
    return conn, oracledb.Error


def execute(cursor,sql,params,deadline,cap,*,data=False):
    if monotonic()>=deadline:
        raise ValueError("Oracle operation timed out")
    cursor.connection.call_timeout=max(1,int((deadline-monotonic())*1000))
    cursor.arraysize=min(cap+1,32)
    cursor.prefetchrows=0 if data else min(cap+1,32)
    if data:
        cursor.execute(sql,params,fetch_decimals=True,fetch_lobs=True)
        if not cursor.description or len(cursor.description)>32 or any(
            column.type_code.name not in {"DB_TYPE_NUMBER","DB_TYPE_BINARY_FLOAT","DB_TYPE_BINARY_DOUBLE","DB_TYPE_CHAR",
                                           "DB_TYPE_NCHAR","DB_TYPE_VARCHAR","DB_TYPE_NVARCHAR","DB_TYPE_DATE",
                                           "DB_TYPE_TIMESTAMP","DB_TYPE_TIMESTAMP_TZ","DB_TYPE_TIMESTAMP_LTZ","DB_TYPE_INTERVAL_DS"}
            for column in cursor.description
        ):
            raise ValueError("Select up to 32 scalar Oracle columns; LOB, RAW and object results are not supported")
    else:
        cursor.execute(sql,params)
    if monotonic()>=deadline:
        raise ValueError("Oracle operation timed out")
    cursor.connection.call_timeout=max(1,int((deadline-monotonic())*1000))
    rows=cursor.fetchmany(cap+1)
    if monotonic()>=deadline:
        raise ValueError("Oracle operation timed out")
    return rows[:cap],len(rows)>cap


def catalog(cur, owner, obj, deadline, limit=MAX_OBJECTS):
    if owner is not None:
        owner=ident(owner)
    if obj is not None:
        obj=ident(obj)
    rows,more=execute(cur,OBJECTS,{"owner":owner,"obj":obj},deadline,limit)
    # DBA object grants determine the exposed scope; nonstandard quoted names are outside this adapter.
    out=[{"schema":s,"table":n,"kind":k} for s,n,k in rows
         if IDENT.fullmatch(s) and IDENT.fullmatch(n) and s==s.upper() and n==n.upper()]
    return out,more


def describe(spec, schema=None, table=None):
    if table and not schema:
        raise ValueError("Specify --schema with --table for Oracle")
    deadline=monotonic()+12
    conn,db_error=open_session(spec)
    try:
        with closing(conn), closing(conn.cursor()) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            objects,more=catalog(cur,schema,table,deadline)
            out={"status":"database_scope_listed","objects":objects,"truncated":more}
            if not table:
                return out
            if not objects:
                raise ValueError("Requested Oracle table is outside this account's read grants")
            bound={"owner":ident(schema),"obj":ident(table)}
            cols,m=execute(cur,COLUMNS,bound,deadline,200)
            comments,_=execute(cur,COMMENTS,bound,deadline,1)
            keys,k=execute(cur,KEYS,bound,deadline,200)
            keysets={}
            for n,kind,status,validated,_,column,target_owner,target_table,target_column in keys:
                if n not in keysets:
                    target_visible=bool(target_owner and target_table and target_column and
                                        catalog(cur,target_owner,target_table,deadline,1)[0])
                    keysets[n]={"name":n,"kind":{"P":"primary","R":"foreign","U":"unique"}[kind],
                                "status":status,"validated":validated,"columns":[],
                                "target":({"schema":target_owner,"table":target_table,"columns":[]} if target_visible else None)}
                key=keysets[n]
                key["columns"].append(column)
                if key["target"] and target_column is None:
                    key["target"]=None
                if key["target"]:
                    key["target"]["columns"].append(target_column)
            out.update(comment=comments[0][0] if comments else None, columns=[
                {"name":n,"type":t,"precision":p,"scale":s,"char_length":l if char_used else None,
                 "byte_length":b,"type_owner":o,"nullable":nullable=="Y","comment":comment}
                for n,t,p,s,l,char_used,nullable,comment,b,o in cols],
                keys=list(keysets.values()),truncated=more or m or k)
            return out
    except db_error as error:
        raise driver_failure("Oracle metadata read rejected or timed out", error) from None


def read(spec, sql, params, limit):
    from runtime.database_query import now
    if not 1<=limit<=100:
        raise ValueError("Database row limit must be between 1 and 100")
    checked,objects=guarded_sql(sql,params)
    deadline=monotonic()+12
    conn,db_error=open_session(spec)
    try:
        with closing(conn), closing(conn.cursor()) as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            for owner,obj in objects:
                if not catalog(cur,owner,obj,deadline,1)[0]:
                    raise ValueError("Query references an Oracle object outside this account's read grants")
            # The client limit does not imply a known total. Server-side DBA
            # resource restrictions are still required for shared environments.
            rows,more=execute(cur,checked,params,deadline,limit,data=True)
            labels=[item.name for item in cur.description]
            output=[]
            size=0
            for row in rows:
                clean=[]
                for v in row:
                    if isinstance(v,(Decimal,datetime,date,timedelta)):
                        v=str(v)
                    if isinstance(v,str) and len(v.encode("utf-8"))>TEXT_BYTES:
                        raise ValueError("Oracle result field is too large; request a narrower projection")
                    if v is not None and type(v) not in (str,int,float):
                        raise ValueError("Use scalar Oracle columns, not LOB, RAW or object results")
                    clean.append(v)
                size+=len(json.dumps(clean,ensure_ascii=True,allow_nan=False))
                if size>MAX_RESULT:
                    more=True
                    break
                output.append(clean)
    except db_error as error:
        raise driver_failure("Read-only Oracle query rejected, invalid or over execution budget", error) from None
    return {"status":"database_read","evidence_kind":"live_read_only","observation_utc":now(),
            "tables_read":[".".join(obj) for obj in objects],"columns":labels,"rows":output,
            "rows_returned":len(output),"truncated":more}
