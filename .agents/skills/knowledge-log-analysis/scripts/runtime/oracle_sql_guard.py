"""Shared, bounded SELECT grammar for Oracle-compatible databases."""

import re

IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_$#]{0,127}", re.ASCII)
ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
TOKEN = re.compile(
    r"[ \t\r\n]+|:[A-Za-z_][A-Za-z0-9_]*|[A-Za-z][A-Za-z0-9_$#]*|[0-9]+(?:\.[0-9]+)?|<>|!=|<=|>=|\|\||[().,+*/%=<>-]",
    re.ASCII,
)
BLOCKED = set(
    (
        "ALTER ANALYZE ASSERT ASSOCIATE BEGIN CALL COMMENT COMMIT CREATE DECLARE DELETE DISASSOCIATE DROP EXEC EXECUTE "
        "EXPLAIN FLASHBACK FUNCTION GRANT INSERT LOCK MERGE MODIFY NOAUDIT PROCEDURE PURGE REVOKE ROLLBACK SAVEPOINT SET "
        "TRUNCATE UPDATE UPSERT INTO NEXTVAL CURRVAL MODEL MATCH_RECOGNIZE CONNECT XMLTABLE JSON_TABLE PIVOT UNPIVOT SAMPLE "
        "VERSIONS PARTITION SUBPARTITION SCN APPLY FOR OF LATERAL PERIOD COLLATE"
    ).split()
)
FUNCTIONS = set(
    (
        "ABS DECODE AVG CEIL COALESCE CONCAT COUNT FLOOR GREATEST LENGTH LOWER LTRIM MAX MIN MOD NULLIF NVL NVL2 "
        "REPLACE ROUND RTRIM SUBSTR SUM TO_CHAR TO_DATE TO_NUMBER TO_TIMESTAMP TRIM TRUNC UPPER"
    ).split()
)
PAREN = {
    "ALL",
    "AND",
    "ANY",
    "AS",
    "BETWEEN",
    "BY",
    "ELSE",
    "EXISTS",
    "FROM",
    "HAVING",
    "IN",
    "JOIN",
    "NOT",
    "ON",
    "OR",
    "SELECT",
    "SOME",
    "THEN",
    "USING",
    "WHEN",
    "WHERE",
}
END_FROM = set("WHERE GROUP HAVING ORDER OFFSET FETCH UNION INTERSECT MINUS".split())


def ident(s):
    if not isinstance(s, str) or not IDENT.fullmatch(s):
        raise ValueError("Oracle queries require ordinary unquoted identifiers")
    return s.upper()


def guarded_sql(sql, params):
    """Recognize a bounded SELECT subset, not a general Oracle SQL parser."""
    if any(mark in sql for mark in ("--", "/*", "*/")):
        raise ValueError("Oracle SQL comments and hints are not accepted")
    tokens, i = [], 0
    while i < len(sql):
        m = TOKEN.match(sql, i)
        if not m:
            raise ValueError("Oracle query contains unsupported syntax; bind text and date values")
        t = m[0]
        i = m.end()
        if not t.isspace():
            tokens.append(t if t.startswith(":") else t.upper())
    if (
        not tokens
        or tokens[0] not in {"SELECT", "WITH"}
        or len(tokens) > 1400
        or any(t in BLOCKED or (t[:1].isalpha() and not IDENT.fullmatch(t)) for t in tokens)
    ):
        raise ValueError("Only the supported Oracle read-only SELECT subset is permitted")
    if {t[1:] for t in tokens if t.startswith(":")} != set(params):
        raise ValueError("Provide one named parameter for each SQL bind")
    parens, stack = {}, []
    for at, t in enumerate(tokens):
        if t == "(":
            if (
                at
                and at < len(tokens)
                and (
                    IDENT.fullmatch(tokens[at - 1])
                    and (tokens[at - 1] not in PAREN | FUNCTIONS or at >= 2 and tokens[at - 2] == ".")
                )
            ):
                raise ValueError("Oracle query uses an unapproved function or table expression")
            stack.append(at)
            if len(stack) > 24:
                raise ValueError("Oracle query nesting exceeds the limit")
        elif t == ")":
            if not stack:
                raise ValueError("Unbalanced Oracle query")
            parens[stack.pop()] = at
    if stack:
        raise ValueError("Unbalanced Oracle query")
    objects, ctes = set(), set()

    def scan(a, b):
        scanning_from = False
        while a < b:
            t = tokens[a]
            if t == "(":
                scan(a + 1, parens[a])
                a = parens[a] + 1
                continue
            if t in END_FROM:
                scanning_from = False
            if scanning_from and t == ",":
                raise ValueError("Use explicit JOIN instead of comma joins")
            if t in {"FROM", "JOIN"}:
                scanning_from = True
                a += 1
                if a >= b:
                    raise ValueError("Missing Oracle query source")
                if tokens[a] == "(" and a + 1 < b and tokens[a + 1] == "SELECT":
                    continue
                if (
                    a + 2 < b
                    and IDENT.fullmatch(tokens[a])
                    and tokens[a + 1] == "."
                    and IDENT.fullmatch(tokens[a + 2])
                ):
                    objects.add((tokens[a], tokens[a + 2]))
                    a += 3
                    if a < b and tokens[a] in {".", "("}:
                        raise ValueError("Unsupported Oracle table expression")
                    continue
                if tokens[a] not in ctes or a + 1 < b and tokens[a + 1] in {".", "("}:
                    raise ValueError("Use OWNER.TABLE for each Oracle source, or a declared CTE")
            a += 1

    start = 0
    if tokens[0] == "WITH":
        start = 1
        while True:
            if (
                start + 3 >= len(tokens)
                or not IDENT.fullmatch(tokens[start])
                or tokens[start] in ctes
                or tokens[start + 1 : start + 4] != ["AS", "(", "SELECT"]
            ):
                raise ValueError("Use nonrecursive Oracle CTEs in NAME AS (SELECT ...) form")
            finish = parens[start + 2]
            scan(start + 3, finish)
            ctes.add(tokens[start])
            start = finish + 1
            if start < len(tokens) and tokens[start] == ",":
                start += 1
            else:
                break
    if start >= len(tokens) or tokens[start] != "SELECT":
        raise ValueError("Expected an Oracle SELECT")
    scan(start, len(tokens))
    if not 1 <= len(objects) <= 16:
        raise ValueError("Query must read 1 to 16 granted Oracle objects")
    # Canonical token spacing means that input cannot be interpreted as
    # a comment or an alternative quoted literal by Oracle.
    return " ".join(tokens), sorted(objects)


def to_positional_qmark(tokens, params):
    """Use only with validated SQL or adapter-owned dictionary templates."""
    values = []
    parts = []
    for token in tokens:
        if token.startswith(":"):
            values.append(params[token[1:]])
            token = "?"
        parts.append(token)
    return " ".join(parts), values
