"""Read-only diagnostics CLI for optional application log search and database inspection.

Reads the unified local environment config (`kb-env.json`).
"""
import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
from uuid import uuid4

if os.name == "nt":
    import msvcrt
    fcntl = None
else:
    import fcntl
    msvcrt = None

from runtime import database_query
from runtime import log_search

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def enc(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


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
    return json.loads(plain(path).read_bytes().decode("utf-8"), object_pairs_hook=pairs, parse_constant=non_json)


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


def digest(value):
    return hashlib.sha256(enc(value)).hexdigest()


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
            check_fields(logs_cfg, set(), {"storage_dir", "sources"})
        storage_rel = logs_cfg.get("storage_dir", ".kb-local/logs")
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

        # Normalize log sources to runtime.log_search contract and run full validation.
        normalized_log_apps = {}
        for app_id, sources in raw_sources.items():
            if app_id not in self.apps:
                raise ValueError("Log source application must be registered in 'apps'")
            entry = {"repositories": [app_id], "log_sources": sources}
            # Allow zero log sources if the app has at least one registered database.
            matching_ref = next((ref for (a, _), ref in app_db_refs.items() if a == app_id), None)
            if matching_ref:
                entry["database"] = {"connection_ref": matching_ref, "description": "registered database"}
            normalized_log_apps[app_id] = entry
        log_search.validate(normalized_log_apps, set(self.apps))
        self.log_apps = normalized_log_apps
        self.app_db_refs = app_db_refs

        # Stable hash of core system/app layout (independent of logs and databases).
        self.cfg_hash = digest(
            {
                "system": self.system,
                "knowledge_skill": config.get("knowledge_skill"),
                "apps_root": config.get("apps_root"),
                "apps": self.apps,
            }
        )

    def _check_system(self, system):
        if system is not None and system != self.system:
            raise ValueError("System is outside configured access")
        return self.system

    def log_app(self, system, application):
        self._check_system(system)
        app = self.log_apps.get(application)
        if app is None:
            if application in self.apps and any(a == application for a, _ in self.app_db_refs):
                return {"repositories": [application], "log_sources": {}}
            raise ValueError("Unknown log application in selected system")
        return app

    def database_scope(self, system, application, environment):
        sys_id = self._check_system(system)
        if application not in self.apps:
            raise ValueError("Unknown application in selected system")
        ref = self.app_db_refs.get((application, environment))
        spec = self.databases.get(ref) if ref else None
        if not spec:
            raise ValueError("No database registered for the selected system, application and environment")
        return spec, {"system": sys_id, "application": application, "environment": environment, "connection_ref": ref}

    def describe_db(self, system, application, environment, schema=None, table=None):
        spec, scope = self.database_scope(system, application, environment)
        info = database_query.describe(self.storage["logs"] / "database-snapshots", spec, schema, table)
        return {**info, "scope": scope, "engine": spec["engine"]}

    def query_db(self, system, application, environment, limit):
        spec, scope = self.database_scope(system, application, environment)
        audit = self.storage["logs"] / "database-audit"
        private_dir(audit)
        attempt = uuid4().hex
        meta = {"query_id": attempt, "subject": self.subject, "scope": scope, "started_at_utc": database_query.now()}
        write_once(audit / (attempt + ".started.json"), meta)
        try:
            sql, params = database_query.request(sys.stdin.buffer)
            result = database_query.run(self.storage["logs"] / "database-snapshots", spec, sql, params, limit)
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

    def list_log_sources(self, system=None, application=None):
        sys_id = self._check_system(system)
        if application is None:
            applications = [
                {"system": sys_id, "application": app_id, "repositories": app["repositories"]}
                for app_id, app in sorted(self.log_apps.items())
                if app["log_sources"]
            ]
            return {"status": "log_applications_listed", "applications": applications}
        app = self.log_app(sys_id, application)
        rows = []
        for source, spec in sorted(app["log_sources"].items()):
            methods = ["local"]
            if "remote_export" in spec:
                methods.append("https_export")
            if "sftp_export" in spec:
                methods.append("sftp_directory" if "file_discovery" in spec["sftp_export"] else "sftp_file")
            fields = spec["format"]["fields"]
            rows.append(
                {
                    "source": source,
                    "description": spec["description"],
                    "configured_methods": methods,
                    "format": spec["format"]["kind"],
                    "trace_id_supported": "trace_id" in fields,
                    "business_id_supported": "business_id" in fields,
                }
            )
        return {"status": "log_sources_listed", "scope": {"system": sys_id, "application": application}, "sources": rows}

    def search_logs(self, system, application, source, start, end, trace_id, levels, limit, receipt_id, remote, sftp, business_id=None):
        sys_id = self._check_system(system)
        return log_search.search_sources(
            self.storage["logs"],
            sys_id,
            application,
            source,
            self.log_app(sys_id, application),
            start,
            end,
            trace_id,
            levels,
            limit,
            receipt_id,
            remote,
            sftp,
            business_id,
        )

    def register_log_export(self, system, application, source, manifest):
        sys_id = self._check_system(system)
        app = self.log_app(sys_id, application)
        _, parts = log_search.source_parts(sys_id, application, source, app)
        root = self.storage["logs"]
        checksum = hashlib.sha256(log_search.read_file(root, parts)).hexdigest()
        manifest = manifest.absolute()
        draft = log_search.read_file(manifest.parent, (manifest.name,))
        row, _ = log_search.validate_receipt(draft, sys_id, application, source, app, checksum)
        raw = log_search.receipt_bytes(row)
        if len(raw) > log_search.MAX_RECEIPT:
            raise ValueError("Canonical log receipt exceeds 16 KiB")
        receipt = hashlib.sha256(raw).hexdigest()
        dest = root / ".receipts"
        private_dir(dest)
        fd, tmp = tempfile.mkstemp(prefix=".write-", dir=dest)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            try:
                os.link(tmp, dest / (receipt + ".json"))
            except FileExistsError:
                if log_search.read_file(dest, (receipt + ".json",)) != raw:
                    raise ValueError("Existing log receipt differs")
        finally:
            os.unlink(tmp)
        return {"status": "log_export_registered", "receipt_id": receipt, "snapshot_sha256": checksum}

    def locked(self, fn, *args, **kwargs):
        lock = self.storage["logs"] / ".diagnostics.lock"
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(lock, flags, 0o600), "r+b") as f:
            if os.name == "nt":
                f.seek(0, os.SEEK_END)
                if f.tell() == 0:
                    f.write(b"\0")
                    f.flush()
                f.seek(0)
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise ValueError("Another diagnostic command is running") from exc
                try:
                    out = fn(*args, **kwargs)
                    self.log(fn.__name__, out["status"])
                    return out
                finally:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise ValueError("Another diagnostic command is running") from exc
                try:
                    out = fn(*args, **kwargs)
                    self.log(fn.__name__, out["status"])
                    return out
                finally:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)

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
            help="List allowed database columns" if command == "describe-db" else "Run a read-only query supplied as JSON on stdin",
        )
        a.add_argument("--system", help="Optional system ID check (defaults to system in kb-env.json)")
        a.add_argument("--application", required=True)
        a.add_argument("--environment", required=True)
        if command == "query-db":
            a.add_argument("--limit", type=int, default=30)
        else:
            a.add_argument("--schema")
            a.add_argument("--table")
    a = sub.add_parser("list-log-sources", help="Discover configured log applications, or list sources for an application")
    a.add_argument("--system", help="Optional system ID check")
    a.add_argument("--application", help="List this application's sources and available transports")
    a = sub.add_parser("register-log-export", help="Register an operator-provided export receipt")
    a.add_argument("--system", help="Optional system ID check")
    a.add_argument("--application", required=True)
    a.add_argument("--source", required=True)
    a.add_argument("--manifest", type=Path, required=True)
    a = sub.add_parser("search-logs", help="Search one or more registered log sources of an application")
    a.add_argument("--system", help="Optional system ID check")
    for field in ("application", "start", "end"):
        a.add_argument("--" + field, required=True)
    a.add_argument("--source", action="append", required=True, help="Registered source ID; repeat for multiple instances")
    a.add_argument("--trace-id")
    a.add_argument("--business-id", help="Match this exact registered business ID, retaining leading zeros")
    data_source = a.add_mutually_exclusive_group()
    data_source.add_argument("--receipt-id", help="Require this registered export receipt and verify the snapshot hash")
    data_source.add_argument("--remote", action="store_true", help="Read the administrator-configured HTTPS export")
    data_source.add_argument("--sftp", action="store_true", help="Read only the configured file via OpenSSH SFTP")
    a.add_argument("--level", action="append")
    a.add_argument("--limit", type=int, default=30)

    x = p.parse_args()
    try:
        proj = Project(x.config)
        args = {
            "describe-db": lambda: (x.system, x.application, x.environment, x.schema, x.table),
            "query-db": lambda: (x.system, x.application, x.environment, x.limit),
            "list-log-sources": lambda: (x.system, x.application),
            "search-logs": lambda: (
                x.system, x.application, x.source, x.start, x.end, x.trace_id,
                x.level, x.limit, x.receipt_id, x.remote, x.sftp, x.business_id,
            ),
            "register-log-export": lambda: (x.system, x.application, x.source, x.manifest),
        }[x.cmd]()
        action = getattr(proj, x.cmd.replace("-", "_"))
        if x.cmd == "search-logs":
            result = action(*args)
            proj.log(action.__name__, result["status"])
        elif x.cmd in {"list-log-sources", "describe-db", "query-db"}:
            result = action(*args)
        else:
            result = proj.locked(action, *args)
        print(enc(result).decode(), end="")
        if x.cmd == "search-logs" and result["status"] in {"log_sources_partial", "log_sources_failed"}:
            p.exit(1)
    except (KeyError, TypeError, ValueError, OSError, AttributeError, subprocess.SubprocessError) as exc:
        msg = str(exc) if isinstance(exc, ValueError) and type(exc) is not json.JSONDecodeError else type(exc).__name__
        p.exit(2, "Knowledge base rejected: " + msg + "\n")


if __name__ == "__main__":
    main()
