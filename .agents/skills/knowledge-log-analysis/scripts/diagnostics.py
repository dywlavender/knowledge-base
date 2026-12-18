"""Read-only diagnostics CLI for optional application log search and database inspection.

Reads the unified local environment config (`kb-env.json`).
"""

import argparse
import getpass
import json
import os
import re
import stat
import sys
from pathlib import Path, PurePosixPath
from uuid import uuid4

from runtime import database_query, log_search

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def enc(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode(
        "utf-8"
    )


def plain(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a regular file")
    return path


def pairs(items):
    obj = {}
    for k, v in items:
        if k in obj:
            raise ValueError("Duplicate JSON key")
        obj[k] = v
    return obj


def load_json(path):
    def non_json(_):
        raise ValueError("Non-JSON number")

    return json.loads(
        plain(path).read_bytes().decode("utf-8"), object_pairs_hook=pairs, parse_constant=non_json
    )


def relative(raw):
    if not isinstance(raw, str) or not raw or "\\" in raw or raw.startswith("/"):
        raise ValueError("Expected a relative path")
    p = PurePosixPath(raw)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError("Invalid relative path")
    return Path(*p.parts)


def path_in(root, raw):
    rel = relative(raw)
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("Path cannot traverse a symlink")
    target = cur.resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError("Path escapes configuration root")
    return target


def check_fields(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= set(obj) <= set(required) | set(optional):
        raise ValueError("Missing or unknown environment configuration fields")


def name(s):
    if not isinstance(s, str) or not ID.fullmatch(s):
        raise ValueError("Invalid identifier")
    return s


def private_dir(p):
    if p.is_symlink():
        raise ValueError("Private runtime directory cannot be a symlink")
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = p.stat()
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError("Runtime directories must be owner-only")
    if os.name != "nt" and (st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) & 0o077):
        raise ValueError("Runtime directories must be owner-only")


def write_once(path, value):
    data = enc(value)
    try:
        with path.open("xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if os.name != "nt":
            path.chmod(0o600)
    except FileExistsError:
        if plain(path).read_bytes() != data:
            raise ValueError("Existing control file differs")


class Project:
    """Loads `kb-env.json` for read-only log search and database diagnostics."""

    def __init__(self, path):
        path = Path(path).absolute()
        self.root = path.parent.resolve()
        s = plain(path).stat()
        if os.name != "nt":
            uid = os.geteuid()
            if s.st_uid != uid or stat.S_IMODE(s.st_mode) & 0o077:
                raise ValueError("Configuration must belong to this OS user and be private (chmod 600)")
            subject = f"uid-{uid}"
        else:
            user = re.sub(r"[^A-Za-z0-9_.-]+", "_", getpass.getuser()).strip("_") or "win"
            subject = f"user-{user}"
        config = load_json(path)
        check_fields(
            config,
            {"system", "apps"},
            {"knowledge_skill", "apps_root", "logs", "databases"},
        )
        self.system = name(config["system"])
        self.subject = subject

        apps = config["apps"]
        if not isinstance(apps, dict) or not apps or len({k.casefold() for k in apps}) != len(apps):
            raise ValueError("Specify at least one distinct application in 'apps'")
        self.apps = {}
        for app_id, spec in apps.items():
            name(app_id)
            if isinstance(spec, str):
                if not spec.strip():
                    raise ValueError("Application path must be non-empty")
                self.apps[app_id] = {"path": spec.strip()}
            else:
                check_fields(spec, {"path"}, {"description"})
                if not isinstance(spec["path"], str) or not spec["path"].strip():
                    raise ValueError("Application path must be non-empty")
                self.apps[app_id] = spec

        logs_cfg = config.get("logs", {})
        if not isinstance(logs_cfg, dict):
            raise ValueError("'logs' must be an object")
        if logs_cfg:
            check_fields(logs_cfg, set(), {"storage_dir", "audit_dir", "sources"})
        storage_rel = logs_cfg.get("audit_dir", logs_cfg.get("storage_dir", ".kb-local/diagnostics"))
        logs_dir = path_in(self.root, storage_rel)
        private_dir(logs_dir)
        self.storage = {"logs": logs_dir}

        raw_sources = logs_cfg.get("sources", {})
        if not isinstance(raw_sources, dict) or len({k.casefold() for k in raw_sources}) != len(raw_sources):
            raise ValueError("logs.sources must be an object keyed by registered application")

        raw_dbs = config.get("databases", {})
        if not isinstance(raw_dbs, dict) or len({k.casefold() for k in raw_dbs}) != len(raw_dbs):
            raise ValueError("'databases' must be an object")

        # Normalize database specs to runtime.database_query contract while preserving strict validation.
        self.databases = {}
        app_db_refs = {}
        for conn_name, spec in raw_dbs.items():
            if not isinstance(spec, dict):
                raise ValueError("Database connection configuration must be an object")
            app_id = spec.get("app")
            if not isinstance(app_id, str) or app_id not in self.apps:
                raise ValueError("Database connection 'app' must reference a registered application")
            if "system" in spec and spec["system"] != self.system:
                raise ValueError("Database connection 'system' must match the configured system")
            norm = {k: v for k, v in spec.items() if k != "app"}
            norm["system"] = self.system
            norm["application"] = app_id
            self.databases[conn_name] = norm
            env_key = (app_id, norm.get("environment"))
            if env_key in app_db_refs:
                raise ValueError("Duplicate database connection for the same application and environment")
            app_db_refs[env_key] = conn_name
        database_query.validate(self.databases)

        for spec in self.databases.values():
            if spec["engine"] == "oceanbase_oracle":
                spec["_root"] = self.root
        log_search.validate(raw_sources, self.apps, self.root)
        self.log_apps = raw_sources
        self.app_db_refs = app_db_refs

    def _check_system(self, system):
        if system is not None and system != self.system:
            raise ValueError("System is outside configured access")
        return self.system

    def database_scope(self, system, application, environment):
        sys_id = self._check_system(system)
        if application not in self.apps:
            raise ValueError("Unknown application in selected system")
        ref = self.app_db_refs.get((application, environment))
        spec = self.databases.get(ref) if ref else None
        if not spec:
            raise ValueError("No database registered for the selected system, application and environment")
        return spec, {
            "system": sys_id,
            "application": application,
            "environment": environment,
            "connection_ref": ref,
        }

    def describe_db(self, system, application, environment, schema=None, table=None):
        spec, scope = self.database_scope(system, application, environment)
        info = database_query.describe(spec, schema, table)
        return {**info, "scope": scope, "engine": spec["engine"]}

    def query_db(self, system, application, environment, limit):
        spec, scope = self.database_scope(system, application, environment)
        audit = self.storage["logs"] / "database-audit"
        private_dir(audit)
        attempt = uuid4().hex
        meta = {
            "query_id": attempt,
            "subject": self.subject,
            "scope": scope,
            "started_at_utc": database_query.now(),
        }
        write_once(audit / (attempt + ".started.json"), meta)
        try:
            sql, params = database_query.request(sys.stdin.buffer)
            result = database_query.run(spec, sql, params, limit)
        except (ValueError, OSError):
            write_once(
                audit / (attempt + ".finished.json"),
                {**meta, "status": "rejected", "finished_at_utc": database_query.now()},
            )
            raise
        write_once(
            audit / (attempt + ".finished.json"),
            {
                **meta,
                "status": result["status"],
                "finished_at_utc": database_query.now(),
                "tables_read": result["tables_read"],
                "rows_returned": result["rows_returned"],
            },
        )
        return {**result, "scope": scope, "query_id": attempt}

    def list_log_sources(self, system=None, application=None, environment=None):
        self._check_system(system)
        if application and application not in self.apps:
            raise ValueError("Unknown application")
        sources = []
        for app, nodes in self.log_apps.items():
            if application and app != application:
                continue
            for key, s in nodes.items():
                if environment and s.get("environment") != environment:
                    continue
                sources.append(
                    dict(
                        application=app,
                        source=key,
                        environment=s.get("environment"),
                        description=log_search.redact(s["description"], s),
                        file_globs=s["file_globs"],
                    )
                )
        return dict(status="log_sources_listed", sources=sources)

    def log(self, action, status):
        p = self.storage["logs"] / "events.jsonl"
        flags = os.O_CREAT | os.O_APPEND | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(p, flags, 0o600), "ab") as f:
            f.write((json.dumps({"action": action, "status": status}, sort_keys=True) + "\n").encode())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", "--env", dest="config", type=Path, default=Path("kb-env.json"))
    sub = p.add_subparsers(dest="cmd", required=True)
    for command in ("describe-db", "query-db"):
        a = sub.add_parser(
            command,
            help="List allowed database columns"
            if command == "describe-db"
            else "Run a read-only query supplied as JSON on stdin",
        )
        a.add_argument("--system", help="Optional system ID check (defaults to system in kb-env.json)")
        a.add_argument("--application", required=True)
        a.add_argument("--environment", required=True)
        if command == "query-db":
            a.add_argument("--limit", type=int, default=30)
        else:
            a.add_argument("--schema")
            a.add_argument("--table")
    for op in ("list-log-sources", "list-log-files", "search-logs", "read-log-lines"):
        a = sub.add_parser(op)
        a.add_argument("--system")
        a.add_argument("--application", required=op != "list-log-sources")
        if op == "list-log-sources":
            a.add_argument("--environment")
            continue
        a.add_argument("--source", required=True, action="append" if op == "search-logs" else "store")
        if op == "read-log-lines":
            a.add_argument("--file", required=True)
            for field in ("start-line", "line-count", "tail-lines"):
                a.add_argument("--" + field, type=int)
            continue
        a.add_argument("--file-pattern")
        a.add_argument("--limit", type=int, default=20 if op == "search-logs" else 50)
        if op == "search-logs":
            a.add_argument("--keyword", required=True)
            a.add_argument("--mode", choices=["fixed", "regex"], default="fixed")
            a.add_argument("--ignore-case", action="store_true")
            a.add_argument("--max-files", type=int, default=5)
            a.add_argument("--before-lines", type=int, default=2)
            a.add_argument("--after-lines", type=int, default=10)
    x = p.parse_args()
    try:
        proj = Project(x.config)
        proj._check_system(x.system)
        if x.cmd == "list-log-sources":
            result = proj.list_log_sources(x.system, x.application, x.environment)
        elif x.cmd == "query-db":
            result = proj.query_db(x.system, x.application, x.environment, x.limit)
        elif x.cmd == "describe-db":
            result = proj.describe_db(x.system, x.application, x.environment, x.schema, x.table)
        else:
            nodes = proj.log_apps.get(x.application, {})
            sources = x.source if isinstance(x.source, list) else [x.source]
            result = log_search.diagnostics(x.cmd, x.application, sources, nodes, vars(x))
        proj.log(x.cmd, result["status"])
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(enc(result).decode(), end="")
        if result["status"] in {"log_sources_partial", "log_sources_failed"}:
            p.exit(1)
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as exc:
        msg = str(exc) if type(exc) is ValueError else type(exc).__name__
        p.exit(2, "Knowledge base rejected: " + msg + "\n")


if __name__ == "__main__":
    main()
