"""Bounded read-only SSH diagnostics for registered Linux log sources."""

import codecs
import json
import os
import re
import shlex
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from fnmatch import fnmatchcase
from time import monotonic, sleep

PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
FILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,199}")
GLOB = re.compile(r"[A-Za-z0-9_.*?+-]{1,200}")
MAX_NODE = 128 * 1024
MAX_TOTAL = 3 * MAX_NODE


def integer(n, low, high):
    if type(n) is not int or not low <= n <= high:
        raise ValueError(f"Expected integer between {low} and {high}")
    return n


def filename(value, pattern=False):
    if not isinstance(value, str) or ".." in value or not (GLOB if pattern else FILE).fullmatch(value):
        raise ValueError("Invalid log file name or pattern")
    return value


def validate(sources, apps, root):
    for app, nodes in sources.items():
        if app not in apps or not isinstance(nodes, dict):
            raise ValueError("Unknown log application")
        for node, s in nodes.items():
            required = {"host", "username", "description", "log_dir"}
            optional = {
                "port",
                "password",
                "password_env",
                "environment",
                "file_globs",
                "encoding",
                "strict_host_key_checking",
                "known_hosts_file",
                "connect_timeout",
                "command_timeout",
            }
            if (
                not PART.fullmatch(node)
                or not isinstance(s, dict)
                or not required <= s.keys() <= required | optional
            ):
                raise ValueError("Invalid SSH source fields")
            if not all(isinstance(s[k], str) and s[k].strip() for k in required):
                raise ValueError("SSH source fields must be non-empty strings")
            if (
                not re.fullmatch(r"/[A-Za-z0-9_./-]+", s["log_dir"])
                or ".." in s["log_dir"]
                or not s["log_dir"].strip("/.")
            ):
                raise ValueError("Invalid SSH log directory")
            if ("password" in s) == ("password_env" in s) or not (s.get("password") or s.get("password_env")):
                raise ValueError("Specify password or password_env")
            if "password" in s and (
                not isinstance(s["password"], str) or re.search(r"[\x00\r\n]", s["password"])
            ):
                raise ValueError("Invalid SSH password")
            if "password_env" in s and not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", s["password_env"]):
                raise ValueError("Invalid password environment variable")
            if "environment" in s and not PART.fullmatch(s["environment"]):
                raise ValueError("Invalid log environment")
            if type(s.get("strict_host_key_checking", False)) is not bool:
                raise ValueError("Invalid host key policy")
            if s.get("strict_host_key_checking"):
                if not s.get("known_hosts_file"):
                    raise ValueError("Strict host checking requires known_hosts_file")
                s["known_hosts_file"] = str(root / s["known_hosts_file"])
            integer(s.setdefault("port", 22), 1, 65535)
            integer(s.setdefault("connect_timeout", 6), 1, 60)
            integer(s.setdefault("command_timeout", 15), 1, 120)
            try:
                codecs.lookup(s.setdefault("encoding", "utf-8"))
            except LookupError:
                raise ValueError("Unsupported log encoding") from None
            patterns = s.setdefault("file_globs", ["*.log", "*.log.*"])
            if not isinstance(patterns, list) or not patterns:
                raise ValueError("file_globs must be a non-empty array")
            for pattern in patterns:
                filename(pattern, True)


def redact(text, spec):
    text = re.sub(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
        "[REDACTED]",
        text,
    )
    text = re.sub(
        r"""(?i)(\bbearer\s+|(?:password|pwd|token|secret|api[_-]?key)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;]+)""",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+", "[REDACTED]", text)
    for value in (
        spec.get("password") or os.getenv(spec.get("password_env", "")),
        spec["host"],
        spec["username"],
    ):
        if value:
            text = text.replace(value, "[REDACTED]")
    return text


def connect(spec):
    try:
        import paramiko
    except ImportError:
        raise ValueError("SSH log search requires the 'paramiko' Python package") from None
    password = spec.get("password") or os.getenv(spec.get("password_env", ""))
    if not password:
        raise ValueError("SSH password unavailable")
    ssh = paramiko.SSHClient()
    try:
        if spec.get("strict_host_key_checking"):
            ssh.load_host_keys(spec["known_hosts_file"])
            ssh.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        timeout = spec["connect_timeout"]
        ssh.connect(
            hostname=spec["host"],
            port=spec["port"],
            username=spec["username"],
            password=password,
            look_for_keys=False,
            allow_agent=False,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
        )
        return ssh
    except Exception:
        ssh.close()
        raise


def command(ssh, spec, script, budget, grep=False):
    seconds = spec["command_timeout"]
    shell = "sh -c " + shlex.quote(script)
    cmd = f"export LC_ALL=C; if command -v timeout >/dev/null; then exec timeout {seconds} {shell}; else exec {shell}; fi"
    _, stdout, _err = ssh.exec_command(cmd, timeout=seconds)
    channel = stdout.channel
    end = monotonic() + seconds
    data = bytearray()
    try:
        while len(data) <= budget:
            left = end - monotonic()
            if left <= 0:
                raise TimeoutError()
            channel.settimeout(left)
            chunk = channel.recv(min(16384, budget + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        truncated = len(data) > budget
        if not truncated:
            while not channel.exit_status_ready():
                if monotonic() >= end:
                    raise TimeoutError()
                sleep(0.01)
            status = channel.recv_exit_status()
            if status == 124:
                raise TimeoutError()
            if status != 0 and not (grep and status == 1):
                raise OSError("Remote read failed")
        return bytes(data[:budget]), truncated
    finally:
        channel.close()


def allowed(s, name):
    return any(fnmatchcase(name, g) for g in s["file_globs"])


def files(ssh, s, pattern):
    log_dir = shlex.quote(s["log_dir"].rstrip("/"))
    # Prefer GNU find -printf; fall back cleanly to Linux stat -c or BSD stat -f.
    cmd = (
        f"find {log_dir} -maxdepth 1 -type f -printf '%T@ %s %f\\0' 2>/dev/null "
        f"|| find {log_dir} -maxdepth 1 -type f -exec stat -c '%Y %s %n' {{}} + 2>/dev/null "
        f"|| find {log_dir} -maxdepth 1 -type f -exec stat -f '%m %z %N' {{}} + 2>/dev/null"
    )
    raw, cut = command(ssh, s, cmd, MAX_NODE)
    if cut:
        raise OSError("Directory listing exceeds limit")
    out = []
    entries = raw.split(b"\0") if b"\0" in raw else raw.splitlines()
    prefix = s["log_dir"].rstrip("/") + "/"
    for entry in entries:
        if not entry:
            continue
        parts = entry.decode("utf-8", "replace").strip().split(" ", 2)
        if len(parts) != 3:
            continue
        stamp, size, name = parts
        if name.startswith(prefix):
            name = name[len(prefix) :]
        if (
            FILE.fullmatch(name)
            and ".." not in name
            and allowed(s, name)
            and (not pattern or fnmatchcase(name, pattern))
        ):
            out.append(dict(file=name, bytes=int(size), mtime=float(stamp), gzip=name.endswith(".gz")))
    return sorted(out, key=lambda f: (-f["mtime"], f["file"]))


def check_args(op, a):
    if a.get("file_pattern") is not None:
        filename(a["file_pattern"], True)
    if op == "list-log-files":
        integer(a["limit"], 1, 50)
    elif op == "search-logs":
        regex = a["mode"] == "regex"
        keyword = a["keyword"]
        if not 1 <= len(keyword) <= (120 if regex else 200) or any(
            unicodedata.category(c) == "Cc" for c in keyword
        ):
            raise ValueError("Invalid keyword")
        if regex and re.search(r"\\[1-9]|[)}*+?][+*?{]|\{[0-9]{4}", keyword):
            raise ValueError("Unsupported regular expression")
        integer(a["max_files"], 1, 10)
        integer(a["before_lines"], 0, 20)
        integer(a["after_lines"], 0, 50)
        integer(a["limit"], 1, 100)
    else:
        filename(a["file"])
        if a["tail_lines"] is not None and (a["start_line"] is not None or a["line_count"] is not None):
            raise ValueError("Use tail_lines or a line range")
        if a["line_count"] is not None and a["start_line"] is None:
            raise ValueError("line_count requires start_line")
        if a["start_line"] is not None:
            integer(a["start_line"], 1, 2147483647)
        for key in ("line_count", "tail_lines"):
            if a[key] is not None:
                integer(a[key], 1, 200)


def read_command(s, name, op, a, remaining):
    path = shlex.quote(s["log_dir"].rstrip("/") + "/" + filename(name))
    if not allowed(s, name):
        raise ValueError("Outside configured log patterns")
    check = f"test -f {path} && test ! -L {path} || exit 2; "
    gz = name.endswith(".gz")
    if op == "search-logs":
        args = [
            "zgrep" if gz else "grep",
            "-n",
            "-a",
            "-m",
            str(remaining),
            "-B",
            str(a["before_lines"]),
            "-A",
            str(a["after_lines"]),
            "-F" if a["mode"] == "fixed" else "-E",
        ]
        if a["ignore_case"]:
            args.append("-i")
        # Encode the literal for the log charset without exposing a shell expression.
        literal = "".join("\\0%03o" % b for b in a["keyword"].encode(s["encoding"]))
        return check + shlex.join(args) + ' -- "$(printf %b ' + shlex.quote(literal) + ')" ' + path
    start = a["start_line"]
    if start:
        end = start + (a["line_count"] or 80) - 1
        reader = f"sed -n '{start},{end}p;{end}q'"
    else:
        reader = "tail -n " + str(a["tail_lines"] or 80)
    return check + (f"gzip -dc -- {path} | {reader}" if gz else f"{reader} {path}")


def node_result(ssh, s, op, a, budget):
    entries = files(ssh, s, a.get("file_pattern"))
    if op == "list-log-files":
        return dict(files=entries[: a["limit"]], truncated=len(entries) > a["limit"])
    if op == "read-log-lines":
        name = a["file"]
        if not any(f["file"] == name for f in entries):
            raise OSError("Not a registered file")
        raw, cut = command(ssh, s, read_command(s, name, op, a, 0), budget)
        lines = redact(raw.decode(s["encoding"], "replace"), s).splitlines()
        return dict(file=name, lines=lines[:200], truncated=cut or len(lines) > 200)
    out = dict(
        scanned_files=[],
        matches=[],
        truncated=len(entries) > a["max_files"],
        skipped_files=max(0, len(entries) - a["max_files"]),
    )
    for f in entries[: a["max_files"]]:
        remaining = a["limit"] - len(out["matches"])
        if remaining <= 0 or budget <= 0:
            out["truncated"] = True
            break
        name = f["file"]
        out["scanned_files"].append(name)
        raw, cut = command(ssh, s, read_command(s, name, op, a, remaining), budget, True)
        budget -= len(raw)
        lines = []
        for line in redact(raw.decode(s["encoding"], "replace"), s).splitlines():
            match = re.match(r"^(\d+)([:-])(.*)", line)
            if match:
                lines.append((int(match[1]), match[2], match[3]))
        by_line = {n: text for n, _, text in lines}
        for n, sep, text in lines:
            if sep == ":" and len(out["matches"]) < a["limit"]:
                context = [
                    by_line[i] for i in range(n - a["before_lines"], n + a["after_lines"] + 1) if i in by_line
                ]
                out["matches"].append(dict(file=name, line=n, text=text, lines=context))
        out["truncated"] |= cut or len(out["matches"]) >= a["limit"]
    out["skipped_files"] = len(entries) - len(out["scanned_files"])
    return out


def diagnostics(op, app, sources, nodes, a):
    check_args(op, a)
    if (
        not 1 <= len(sources) <= 20
        or len(set(sources)) != len(sources)
        or any(n not in nodes for n in sources)
    ):
        raise ValueError("Specify 1 to 20 distinct registered sources")
    cap = min(MAX_NODE, (MAX_TOTAL - 1024) // len(sources))

    def inspect(name):
        s = nodes[name]
        if op == "read-log-lines" and not allowed(s, a["file"]):
            raise ValueError("Outside configured log patterns")
        try:
            with closing(connect(s)) as ssh:
                data = node_result(ssh, s, op, a, cap)
            row = dict(source=name, status="ok", command_timed_out=False, **data)
            key = {"search-logs": "matches", "list-log-files": "files", "read-log-lines": "lines"}[op]
            while len(json.dumps(row, ensure_ascii=False).encode()) > cap:
                row["truncated"] = True
                if key == "matches" and len(row[key]) == 1 and row[key][0]["lines"]:
                    row[key][0]["lines"] = []
                else:
                    if not row[key]:
                        break
                    del row[key][max(0, len(row[key]) * 3 // 4) :]
        except Exception as exc:
            if isinstance(exc, ValueError) and "requires the 'paramiko'" in str(exc):
                raise
            row = dict(
                source=name,
                status="unavailable",
                command_timed_out=isinstance(exc, TimeoutError),
                reason="SSH 命令超时" if isinstance(exc, TimeoutError) else "SSH 连接或文件读取失败",
            )
        return row

    # Bound simultaneous connections; keep the requested node order even on partial failure.
    with ThreadPoolExecutor(max_workers=min(4, len(sources))) as pool:
        results = list(pool.map(inspect, sources))
    count = sum(r["status"] == "ok" for r in results)
    return dict(
        application=app,
        sources=results,
        status="log_sources_ok"
        if count == len(results)
        else "log_sources_partial"
        if count
        else "log_sources_failed",
    )
