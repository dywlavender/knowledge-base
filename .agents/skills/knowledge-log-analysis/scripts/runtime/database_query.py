"""Dispatch only to registered live Oracle-compatible database engines."""

import json
import re
from datetime import datetime, timezone

from runtime import oceanbase_oracle_query, oracle_query
from runtime.log_search import PART

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
MAX_REQUEST = 16 * 1024


def now():
    return datetime.now(timezone.utc).isoformat()


def validate(connections):
    if not isinstance(connections, dict):
        raise ValueError("database_connections must be an object")
    for key, spec in connections.items():
        if not PART.fullmatch(key):
            raise ValueError("Invalid database connection reference")
        if not isinstance(spec, dict) or not {"engine", "system", "application", "environment"} <= set(spec):
            raise ValueError("Invalid database connection configuration")
        for field in ("system", "application", "environment"):
            if not isinstance(spec[field], str) or not PART.fullmatch(spec[field]):
                raise ValueError("Invalid database scope")
        if spec["engine"] == "oracle19c":
            oracle_query.validate(spec)
        elif spec["engine"] == "oceanbase_oracle":
            oceanbase_oracle_query.validate(spec)
        else:
            raise ValueError("Unsupported database engine; expected oracle19c or oceanbase_oracle")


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
    # The shared SQL guard validates the full token stream before connecting.
    if (
        not isinstance(sql, str)
        or len(sql) > 8192
        or not re.match(r"\s*(?:SELECT|WITH)\b", sql, re.I | re.ASCII)
    ):
        raise ValueError("Only a single SELECT or WITH query is permitted")
    if (
        not isinstance(params, dict)
        or len(params) > 32
        or any(
            not IDENT.fullmatch(k)
            or not (
                v is None or type(v) is int and -(2**63) <= v < 2**63 or isinstance(v, str) and len(v) <= 512
            )
            for k, v in params.items()
        )
    ):
        raise ValueError("Use named parameters with short text, integers or null")
    return sql, params


def describe(spec, schema=None, table=None):
    return oracle_query.describe(spec, schema, table)


def run(spec, sql, params, limit):
    return oracle_query.read(spec, sql, params, limit)
