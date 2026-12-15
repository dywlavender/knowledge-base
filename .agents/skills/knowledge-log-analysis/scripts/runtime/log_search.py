"""Search approved local, HTTPS or SFTP logs without remote shell or database access."""
from bisect import insort
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import gzip
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from zlib import error as ZlibError

MAX_BYTES = 8 * 1024 * 1024
MAX_LINE = 64 * 1024
MAX_RECEIPT = 16 * 1024
HASH = re.compile(r'[0-9a-f]{64}')
COMMIT = re.compile(r'(?:[0-9a-f]{40}|[0-9a-f]{64})')
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}")
FIELDS = {"timestamp", "level", "trace_id", "business_id", "error_code", "logger", "exception_type"}
LEVELS = {"TRACE", "DEBUG", "INFO", "WARN", "WARNING", "ERROR", "FATAL"}


def fields(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= set(obj) <= set(required) | set(optional):
        raise ValueError("Missing or unknown log configuration fields")


def label(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 360 or not value.isprintable():
        raise ValueError("Expected a short, printable log description")


def filepath(value, *, absolute):
    if not isinstance(value, str) or (len(value) > 400) or value.startswith("/") != absolute:
        raise ValueError("Invalid registered log path")
    parts = (value[1:] if absolute else value).split("/")
    if any(not PART.fullmatch(p) for p in parts):
        raise ValueError("Invalid registered log path component")
    return tuple(parts)


def validate(apps, repositories):
    if not isinstance(apps, dict) or len({a.casefold() for a in apps}) != len(apps):
        raise ValueError("applications must be an object")
    for app, entry in apps.items():
        if not PART.fullmatch(app):
            raise ValueError("Invalid log application ID")
        fields(entry, {"repositories", "log_sources"}, {"database"})
        repos = entry["repositories"]
        if not isinstance(repos, list) or not repos or any(not isinstance(r, str) or r not in repositories for r in repos) or len(set(repos)) != len(repos):
            raise ValueError("Application repositories must belong to its system")
        if "database" in entry:
            db = entry["database"]
            fields(db, {"connection_ref", "description"})
            if not isinstance(db["connection_ref"], str) or not PART.fullmatch(db["connection_ref"]):
                raise ValueError("Use a database connection reference, not a DSN or password")
            label(db["description"])
        sources = entry["log_sources"]
        if not isinstance(sources, dict) or not (0 if "database" in entry else 1) <= len(sources) <= 32:
            raise ValueError("Register one to 32 log sources, or register a database for this application")
        paths = set()
        for source, spec in sources.items():
            if not PART.fullmatch(source):
                raise ValueError("Invalid log source ID")
            fields(spec, {"server_ip", "remote_path", "local_file", "description", "format"}, {"remote_export", "sftp_export"})
            if "remote_export" in spec:
                validate_remote(spec["remote_export"])
            if "sftp_export" in spec:
                validate_sftp(spec["sftp_export"])
            if not isinstance(spec["server_ip"], str):
                raise ValueError("Expected a log server IP")
            ip_address(spec["server_ip"])
            filepath(spec["remote_path"], absolute=True)
            path = filepath(spec["local_file"], absolute=False)
            key = tuple(p.casefold() for p in path)
            if key in paths:
                raise ValueError("Application log sources require distinct local files")
            paths.add(key)
            label(spec["description"])
            fmt = spec["format"]
            fields(fmt, {"kind", "fields", "description"}, {"delimiter"})
            label(fmt["description"])
            raw_fields = fmt["fields"]
            fields(raw_fields, {"timestamp", "level"}, FIELDS - {"timestamp", "level"})
            if fmt["kind"] == "jsonl" and "delimiter" not in fmt:
                for key in raw_fields.values():
                    if not isinstance(key, str) or not PART.fullmatch(key):
                        raise ValueError("Log JSON field names must be simple keys")
            elif fmt["kind"] == "delimited" and fmt.get("delimiter") in ("|", "\t"):
                if any(type(i) is not int or not 0 <= i < 32 for i in raw_fields.values()):
                    raise ValueError("Log column positions must be between 0 and 31")
            else:
                raise ValueError("Use jsonl or delimited logs (pipe or tab)")
            if len(set(raw_fields.values())) != len(raw_fields):
                raise ValueError("Log field mappings must be distinct")


def endpoint(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"https://[A-Za-z0-9.\[\]:-]+/[A-Za-z0-9_./-]+", raw):
        raise ValueError("Remote export requires a fixed HTTPS URL without credentials or query")
    url = urlsplit(raw)
    if not url.hostname or url.port == 0:
        raise ValueError("Invalid remote export origin")
    filepath(url.path, absolute=True)
    return (url.hostname, url.port or 443), url.path


def validate_remote(spec):
    fields(spec, {"snapshot_url","manifest_url"}, {"token","token_env"})
    origin, snap = endpoint(spec["snapshot_url"])
    other, receipt = endpoint(spec["manifest_url"])
    if origin != other or snap == receipt:
        raise ValueError("Snapshot and manifest must use two fixed files on the same HTTPS origin")
    if "token" in spec and "token_env" in spec:
        raise ValueError("Specify at most one of token or token_env")
    if "token" in spec and (not isinstance(spec["token"],str) or not re.fullmatch(
        r"[A-Za-z0-9._~+/-]{1,2048}={0,4}",spec["token"]
    )):
        raise ValueError("Remote export read-only token is unavailable or invalid")
    if "token_env" in spec and (not isinstance(spec["token_env"],str) or not re.fullmatch(
        r"[A-Z][A-Z0-9_]{0,79}",spec["token_env"]
    )):
        raise ValueError("Use an environment variable name for the remote read-only token")


def fetch_remote(url, limit, token):
    origin, path = endpoint(url)
    headers = {"Accept-Encoding":"identity"}
    if token is not None:
        headers["Authorization"] = "Bearer "+token
    conn = HTTPSConnection(*origin, timeout=8)
    try:
        conn.request("GET",path,headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Remote export returned HTTP "+str(response.status)+"; redirects are not followed")
        if response.getheader("Content-Encoding","identity").lower() != "identity":
            raise ValueError("Remote export must use identity encoding")
        # Fixed-length reads avoid treating an early connection close as a valid empty window.
        declared = response.getheader("Content-Length")
        if declared is not None:
            if not re.fullmatch(r"[0-9]{1,10}",declared):
                raise ValueError("Invalid remote export content length")
            if int(declared)>limit:
                raise ValueError("Remote export exceeds the byte limit")
        data = response.read(limit+1)
        if len(data)>limit:
            raise ValueError("Remote export exceeds the byte limit")
        if declared is not None and len(data)!=int(declared):
            raise ValueError("Remote export response was incomplete")
        return data
    except (OSError,HTTPException) as exc:
        raise ValueError("Remote export connection, certificate or response failed") from exc
    finally:
        conn.close()


def remote_export(spec):
    if "remote_export" not in spec:
        raise ValueError("No approved remote export is configured for this log source")
    remote = spec["remote_export"]
    if "token" in remote:
        token = remote["token"]
        if not isinstance(token,str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,2048}={0,4}",token):
            raise ValueError("Remote export read-only token is unavailable or invalid")
    else:
        ref = remote.get("token_env")
        token = os.environ.get(ref) if ref else None
        if ref and (not token or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,2048}={0,4}",token)):
            raise ValueError("Remote export read-only token is unavailable or invalid")
    raw = fetch_remote(remote["manifest_url"],MAX_RECEIPT,token)
    data = fetch_remote(remote["snapshot_url"],MAX_BYTES,token)
    return raw,data


def validate_sftp(cfg):
    fields(
        cfg,
        {"username"},
        {"port","identity_file","identity_env","known_hosts_file","known_hosts_env","snapshot_path","manifest_path","file_discovery"},
    )
    user = cfg["username"]
    if not isinstance(user,str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}",user):
        raise ValueError("SFTP requires a fixed read-only account name")
    port = cfg.get("port",22)
    if type(port) is not int or not 1<=port<=65535:
        raise ValueError("Invalid SFTP port")
    if ("identity_file" in cfg) == ("identity_env" in cfg):
        raise ValueError("SFTP requires exactly one of identity_file or identity_env")
    if ("known_hosts_file" in cfg) == ("known_hosts_env" in cfg):
        raise ValueError("SFTP requires exactly one of known_hosts_file or known_hosts_env")
    for key in ("identity_file","known_hosts_file"):
        if key in cfg and (not isinstance(cfg[key],str) or not 1<=len(cfg[key])<=500 or any(c in cfg[key] for c in "\x00\r\n")):
            raise ValueError("SFTP key or known_hosts path is missing or unsupported")
    for key in ("identity_env","known_hosts_env"):
        if key in cfg and (not isinstance(cfg[key],str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}",cfg[key])):
            raise ValueError("Use environment variable names for SFTP key and known_hosts paths")
    if "manifest_path" in cfg and ("snapshot_path" not in cfg or cfg["snapshot_path"]==cfg["manifest_path"]):
        raise ValueError("An SFTP manifest requires a distinct snapshot path")
    if "file_discovery" in cfg:
        if "snapshot_path" in cfg or "manifest_path" in cfg:
            raise ValueError("Choose SFTP file discovery or an exported snapshot and manifest")
        discovery_rule(cfg["file_discovery"])
    for key in ("snapshot_path","manifest_path"):
        if key in cfg:
            filepath(cfg[key],absolute=True)


def discovery_rule(cfg):
    fields(cfg, {"rolled_pattern","date_format","timezone"}, {"active_name"})
    pattern = cfg["rolled_pattern"]
    if (not isinstance(pattern,str) or len(pattern)>80 or pattern.count("{date}")!=1
            or pattern.count("{seq}")>1
            or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*",pattern.replace("{date}","D").replace("{seq}","N"))
            or not re.match(r"[A-Za-z0-9_][A-Za-z0-9_.-]*[._-]\{",pattern)):
        raise ValueError("Use a literal log prefix and a single {date}, with optional {seq}")
    allowed = {"yyyy-MM-dd":"%Y-%m-%d","yyyyMMdd":"%Y%m%d"}
    if cfg["date_format"] not in allowed:
        raise ValueError("Unsupported filename date format")
    zone = cfg["timezone"]
    if not isinstance(zone,str) or not re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*",zone):
        raise ValueError("Specify an IANA filename timezone")
    try:
        tz = ZoneInfo(zone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("Filename timezone is unavailable on this machine") from exc
    if "active_name" in cfg and (not isinstance(cfg["active_name"],str) or not PART.fullmatch(cfg["active_name"])):
        raise ValueError("Active log name must be a plain basename")
    return pattern,allowed[cfg["date_format"]],tz


def ssh_file(ref, private, *, direct=False):
    path = ref if direct else os.environ.get(ref, "")
    if os.name == "nt":
        if (
            not re.fullmatch(r"[A-Za-z]:[/\\][A-Za-z0-9_./\\-]{1,500}", path)
            or ".." in re.split(r"[/\\]", path)
        ):
            raise ValueError("SFTP key or known_hosts path is missing or unsupported")
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("SFTP requires protected key and known_hosts files")
        return path
    if not re.fullmatch(r"/[A-Za-z0-9_./-]{1,500}", path):
        raise ValueError("SFTP key or known_hosts path is missing or unsupported")
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.geteuid()) or st.st_mode & (0o077 if private else 0o022):
        raise ValueError("SFTP requires protected key and known_hosts files")
    return path


def _windows_openssh_binary(name):
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = os.path.join(system_root, "System32", "OpenSSH", f"{name}.exe")
    if os.path.isfile(candidate):
        return candidate
    found = shutil.which(name)
    if found:
        return found
    raise ValueError(f"SFTP client unavailable: {name}.exe not found")


# Set a hard write limit in the child before replacing it with OpenSSH.
# No dynamically supplied code, remote command or shell invocation.
_LIMIT_SFTP = (
    "import os,resource,sys; "
    "n=int(sys.argv[1]); os.umask(0o077); resource.setrlimit(resource.RLIMIT_FSIZE,(n,n)); "
    "os.execv(sys.argv[2],sys.argv[2:])"
)


def sftp_batch(host, cfg, path, limit, identity, known_hosts, *, listing=False):
    filepath(path, absolute=True)
    addr = ip_address(host)
    if getattr(addr, "scope_id", None):
        raise ValueError("Use an SFTP server IP without an interface suffix")
    dest = f"[{addr}]" if addr.version == 6 else str(addr)
    with tempfile.TemporaryDirectory(prefix="knowledge-sftp-") as tmp:
        if os.name == "nt":
            sftp_bin = _windows_openssh_binary("sftp")
            ssh_bin = _windows_openssh_binary("ssh")
            null_dev = "NUL"
            prefix = [sftp_bin]
        else:
            ssh_bin = "/usr/bin/ssh"
            null_dev = "/dev/null"
            prefix = [sys.executable, "-I", "-c", _LIMIT_SFTP, str(limit), "/usr/bin/sftp"]
        args = [
            *prefix, "-q", "-F", null_dev,
            "-S", ssh_bin, "-b", "-", "-P", str(cfg.get("port", 22)), "-i", identity,
            "-oBatchMode=yes", "-oConnectTimeout=7", "-oConnectionAttempts=1",
            "-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no",
            "-oUserKnownHostsFile=" + known_hosts, "-oGlobalKnownHostsFile=" + null_dev,
            "-oIdentitiesOnly=yes", "-oIdentityAgent=none", "-oPreferredAuthentications=publickey",
            "-oClearAllForwardings=yes", "-oProxyCommand=none", "-oProxyJump=none",
            "-oControlPath=none", "-oPermitLocalCommand=no", "-oForwardAgent=no",
            cfg["username"] + "@" + dest,
        ]
        command = ("ls -1 " + path + "\n") if listing else ("get " + path + " snapshot\n")
        try:
            if listing:
                with open(os.path.join(tmp, "snapshot"), "xb", opener=lambda p, f: os.open(p, f, 0o600)) as out:
                    status = subprocess.run(
                        args, cwd=tmp, input=command.encode(), stdout=out,
                        stderr=subprocess.DEVNULL, timeout=14,
                    ).returncode
            else:
                status = subprocess.run(
                    args, cwd=tmp, input=command.encode(), stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=14,
                ).returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("SFTP client unavailable or timed out") from exc
        if status:
            raise ValueError("SFTP read failed: check pinned host key, read access, path and file size limit")
        data = read_file(tmp, ("snapshot",))
        if len(data) > limit:
            raise ValueError("SFTP output exceeds the byte limit")
        return data


def sftp_read(host,cfg,path,limit,identity,known_hosts):
    return sftp_batch(host,cfg,path,limit,identity,known_hosts)


def discovered_logs(spec,start,end):
    cfg = spec["sftp_export"]
    rule = cfg["file_discovery"]
    pattern, fmt, tz = discovery_rule(rule)
    first = start.astimezone(tz).date()
    last = (end-timedelta(microseconds=1)).astimezone(tz).date()
    days = [(first+timedelta(days=i)).strftime(fmt) for i in range((last-first).days+1)]
    matcher = re.compile(re.escape(pattern).replace(re.escape("{date}"),"(?:"+"|".join(map(re.escape,days))+")")
                         .replace(re.escape("{seq}"),r"[0-9]{1,6}"))
    identity = ssh_file(cfg["identity_file"], True, direct=True) if "identity_file" in cfg else ssh_file(cfg["identity_env"], True)
    known_hosts = ssh_file(cfg["known_hosts_file"], False, direct=True) if "known_hosts_file" in cfg else ssh_file(cfg["known_hosts_env"], False)
    host, directory = spec["server_ip"],spec["remote_path"]
    listing = sftp_batch(host,cfg,directory,256*1024,identity,known_hosts,listing=True)
    names = set()
    for line in listing.decode("utf-8",errors="replace").splitlines():
        basename = line.removeprefix(directory+"/")
        if PART.fullmatch(basename) and (basename==rule.get("active_name") or matcher.fullmatch(basename)):
            names.add(basename)
    if len(names)>6:
        raise ValueError("More than six log files match; request a smaller time window or a bounded export")
    transfer_left = decode_left = MAX_BYTES
    sources = []
    for basename in sorted(names):
        if transfer_left<1 or decode_left<1:
            raise ValueError("SFTP log set exceeds the 8 MiB budget")
        data = sftp_read(host,cfg,directory+"/"+basename,transfer_left,identity,known_hosts)
        transfer_left -= len(data)
        checksum = sha256(data).hexdigest()
        if basename.endswith(".gz"):
            try:
                with gzip.GzipFile(fileobj=BytesIO(data)) as compressed:
                    data = compressed.read(decode_left+1)
            except (OSError,EOFError,ZlibError) as exc:
                raise ValueError("Invalid compressed SFTP log") from exc
        if len(data)>decode_left:
            raise ValueError("SFTP logs exceed the decoded 8 MiB budget")
        decode_left -= len(data)
        sources.append((basename,checksum,data))
    return sources


def sftp_export(spec):
    cfg = spec.get("sftp_export")
    if cfg is None:
        raise ValueError("No approved SFTP source is configured")
    identity = ssh_file(cfg["identity_file"], True, direct=True) if "identity_file" in cfg else ssh_file(cfg["identity_env"], True)
    known_hosts = ssh_file(cfg["known_hosts_file"], False, direct=True) if "known_hosts_file" in cfg else ssh_file(cfg["known_hosts_env"], False)
    def get(path, limit):
        return sftp_read(spec["server_ip"],cfg,path,limit,identity,known_hosts)
    raw = get(cfg["manifest_path"],MAX_RECEIPT) if "manifest_path" in cfg else None
    return raw,get(cfg.get("snapshot_path",spec["remote_path"]),MAX_BYTES)


def instant(raw):
    if not isinstance(raw, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", raw
    ):
        raise ValueError("Use ISO 8601 timestamps with an explicit timezone")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid log timestamp") from exc


def _read_file_windows(root, parts):
    base = Path(root)
    if base.is_symlink():
        raise ValueError("Registered log snapshot is missing or inaccessible (links not allowed)")
    base_resolved = base.resolve()
    cur = base
    for part in parts:
        if not part or part in (".", "..") or "/" in part or "\\" in part:
            raise ValueError("Registered log snapshot is missing or inaccessible (links not allowed)")
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("Registered log snapshot is missing or inaccessible (links not allowed)")
    try:
        target = cur.resolve()
        if not target.is_relative_to(base_resolved):
            raise ValueError("Registered log snapshot is missing or inaccessible (links not allowed)")
        raw_fd = os.open(str(target), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        with os.fdopen(raw_fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                raise ValueError("Log snapshot must be an owner-only regular file, not a link")
            if before.st_size > MAX_BYTES:
                raise ValueError("Log snapshot exceeds 8 MiB; first export a smaller time window")
            data = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(data) > MAX_BYTES or len(data) != before.st_size or (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("Use a stable, complete log snapshot, not a live file")
            return data
    except OSError as exc:
        raise ValueError("Registered log snapshot is missing or inaccessible (links not allowed)") from exc


def read_file(root, parts):
    if os.name == "nt":
        return _read_file_windows(root, parts)
    # Use directory-relative opens so symlinks, traversal and FIFOs cannot
    # redirect a request or hang a worker. Still run as the trusted operator.
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, directory_flags)
    try:
        for part in parts[:-1]:
            next_fd = os.open(part, directory_flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        raw_fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(raw_fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_uid != os.geteuid() or before.st_mode & 0o077:
                raise ValueError("Log snapshot must be an owner-only regular file, not a link")
            if before.st_size > MAX_BYTES:
                raise ValueError("Log snapshot exceeds 8 MiB; first export a smaller time window")
            data = stream.read(MAX_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(data) > MAX_BYTES or len(data) != before.st_size or (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("Use a stable, complete log snapshot, not a live file")
            return data
    except OSError as exc:
        raise ValueError("Registered log snapshot is missing or inaccessible (links not allowed)") from exc
    finally:
        os.close(fd)


def source_parts(system, app, source, app_spec):
    if source not in app_spec["log_sources"]:
        raise ValueError("Unknown log source in selected application")
    spec = app_spec["log_sources"][source]
    return spec, (system, app, *filepath(spec["local_file"], absolute=False))


def receipt_bytes(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def validate_receipt(raw, system, app, source, app_spec, checksum):
    if len(raw) > MAX_RECEIPT:
        raise ValueError("Log receipt exceeds 16 KiB")
    try:
        row = json.loads(raw, object_pairs_hook=distinct)
    except RecursionError as exc:
        raise ValueError("Log receipt nesting is too deep") from exc
    fields(row, {"system","application","source","server_ip","remote_path","sha256",
                 "environment","instance","collected_at","segments","deployed_commits"},
           {"source_config_sha256"})
    spec, _ = source_parts(system, app, source, app_spec)
    if any(row[key] != value for key, value in {
        "system":system,"application":app,"source":source,
        "server_ip":spec["server_ip"],"remote_path":spec["remote_path"],"sha256":checksum
    }.items()):
        raise ValueError("Receipt origin, scope or snapshot hash does not match the selected source")
    config_hash = sha256(receipt_bytes(spec)).hexdigest()
    if "source_config_sha256" in row and row["source_config_sha256"] != config_hash:
        raise ValueError("Log source configuration differs from the registered receipt")
    row["source_config_sha256"] = config_hash
    for key in ("environment","instance"):
        if not isinstance(row[key], str) or not PART.fullmatch(row[key]):
            raise ValueError("Require an environment and instance ID")
    captured = instant(row["collected_at"])
    segments = row["segments"]
    if not isinstance(segments, list) or not 1 <= len(segments) <= 64:
        raise ValueError("Require one to 64 verified segments from the exporter")
    intervals = []
    for part in segments:
        fields(part, {"start","end","kind"})
        if part["kind"] not in ("active","rotated"):
            raise ValueError("Log segment kind must be active or rotated")
        a,b = instant(part["start"]),instant(part["end"])
        if not a < b <= captured or (intervals and intervals[-1][1] > a):
            raise ValueError("Require ordered, non-overlapping log segments ending by collection time")
        intervals.append((a,b))
    pins = row["deployed_commits"]
    if not isinstance(pins, dict) or not set(pins) <= set(app_spec["repositories"]) or any(
        not isinstance(pin, str) or not COMMIT.fullmatch(pin) for pin in pins.values()
    ):
        raise ValueError("Deployment references must be complete commits in the configured application repositories")
    return row, intervals


def coverage_gaps(start, end, intervals):
    cursor, gaps = start, []
    for a,b in intervals:
        if b <= cursor:
            continue
        if a >= end:
            break
        if a > cursor:
            gaps.append({"start":cursor.isoformat(), "end":a.isoformat()})
        cursor = max(cursor,b)
        if cursor >= end:
            break
    if cursor < end:
        gaps.append({"start":cursor.isoformat(), "end":end.isoformat()})
    return gaps


def distinct(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def event(raw, spec):
    if len(raw) > MAX_LINE:
        raise ValueError("Line too long")
    row = raw.decode("utf-8")
    if spec["kind"] == "jsonl":
        parsed = json.loads(row, object_pairs_hook=distinct)
        if not isinstance(parsed, dict):
            raise ValueError("Not a JSON event")
        mapped = {k: parsed.get(v) for k, v in spec["fields"].items()}
    else:
        parsed = row.split(spec["delimiter"], 32)
        mapped = {k: parsed[v] if v < len(parsed) else None for k, v in spec["fields"].items()}
    ts = instant(mapped.pop("timestamp"))
    level = mapped.pop("level")
    if not isinstance(level, str) or level.upper() not in LEVELS:
        raise ValueError("Invalid log level")
    # JSON producers may encode an Oracle numeric application ID as a number.
    # Preserve text IDs verbatim, including any leading zeroes.
    business_id = mapped.get("business_id")
    if type(business_id) is int:
        mapped["business_id"] = str(business_id)
    if "business_id" in mapped and not (isinstance(mapped["business_id"], str) and TOKEN.fullmatch(mapped["business_id"])):
        mapped.pop("business_id")
    # Never return message bodies, full stack traces or arbitrary columns.
    if any(v not in ("", None) and (not isinstance(v, str) or not TOKEN.fullmatch(v)) for v in mapped.values()):
        raise ValueError("Invalid log locator field")
    return ts, level.upper().replace("WARNING", "WARN"), {k:v for k,v in mapped.items() if v}


def search_filters(start, end, trace_id, levels, limit, business_id=None):
    start, end = instant(start), instant(end)
    if not timedelta(0) < end - start <= timedelta(hours=24):
        raise ValueError("Specify a positive time window of up to 24 hours")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Result limit must be between 1 and 100")
    if trace_id is not None and not (isinstance(trace_id, str) and TOKEN.fullmatch(trace_id)):
        raise ValueError("Invalid trace ID filter")
    if business_id is not None and not (isinstance(business_id, str) and TOKEN.fullmatch(business_id)):
        raise ValueError("Invalid business ID filter")
    level_filter = set(levels or ("ERROR", "FATAL"))
    if not level_filter <= LEVELS - {"WARNING"}:
        raise ValueError("Invalid log level filter")
    return start, end, level_filter


def search(root, system, app, source, app_spec, start, end, trace_id=None, levels=None, limit=30, receipt_id=None, remote=False, sftp=False, business_id=None):
    start, end, level_filter = search_filters(start, end, trace_id, levels, limit, business_id)
    spec, parts = source_parts(system, app, source, app_spec)
    if trace_id is not None and "trace_id" not in spec["format"]["fields"]:
        raise ValueError("This log source has no registered trace ID field")
    if business_id is not None and "business_id" not in spec["format"]["fields"]:
        raise ValueError("This log source has no registered business ID field")
    if (remote and sftp) or ((remote or sftp) and receipt_id is not None):
        raise ValueError("Choose only one log transport or local receipt")
    raw = None
    discovered = None
    if sftp and "file_discovery" in spec.get("sftp_export",{}):
        discovered = discovered_logs(spec,start,end)
    if discovered is not None:
        data = b""
    elif remote:
        raw,data = remote_export(spec)
    elif sftp:
        raw,data = sftp_export(spec)
    else:
        data = read_file(root, parts)
        if receipt_id is not None:
            if not HASH.fullmatch(receipt_id):
                raise ValueError("Expected a full log receipt ID")
            raw = read_file(root, (".receipts", receipt_id + ".json"))
            if sha256(raw).hexdigest() != receipt_id:
                raise ValueError("Stored log receipt fingerprint mismatch")
    checksum = sha256(data).hexdigest()
    collection = None
    if raw is not None:
        row, intervals = validate_receipt(raw, system, app, source, app_spec, checksum)
        collection = {k: row[k] for k in ("environment","instance","collected_at","deployed_commits")}
        collection.update(receipt_id=receipt_id or sha256(receipt_bytes(row)).hexdigest(),
                          uncovered=coverage_gaps(start,end,intervals),
                          provenance=("https_export_declaration" if remote else
                                      "sftp_export_declaration" if sftp else "operator_export_declaration"))
    matches, total, malformed = [], 0, 0
    scanned = discovered if discovered is not None else [(None,checksum,data)]
    for filename,fingerprint,body in scanned:
        for line, record in enumerate(BytesIO(body), 1):
            if not record.strip():
                continue
            try:
                ts, level, ids = event(record.removesuffix(b"\n").removesuffix(b"\r"), spec["format"])
            except (ValueError, RecursionError, OverflowError):
                malformed += 1
                continue
            if not start <= ts < end or level not in level_filter:
                continue
            if trace_id is not None and ids.get("trace_id") != trace_id:
                continue
            if business_id is not None and ids.get("business_id") != business_id:
                continue
            total += 1
            if len(matches) == limit and ts >= matches[-1][0]:
                continue
            observed = {"line": line, "timestamp_utc": ts.isoformat(), "level": level, **ids}
            if filename is not None:
                observed.update(file=filename,sha256=fingerprint)
            # Scan order breaks timestamp ties, including across rotated files.
            insort(matches, (ts, total, observed))
            if len(matches) > limit:
                matches.pop()
    result = {"status":"log_snapshot_searched", "scope":{"system":system,"application":app,"source":source},
            "snapshot":{"file":PurePosixPath(*parts).as_posix(),"sha256":checksum},
            "window_utc":{"start_inclusive":start.isoformat(),"end_exclusive":end.isoformat()},
            "repositories":app_spec["repositories"],"source_description":spec["description"],
            "format_description":spec["format"]["description"], "filter":{"levels":sorted(level_filter),"trace_id":trace_id},
            "events":[event for _, _, event in matches],"matched_count":total,"malformed_lines":malformed,"hits_truncated":total>len(matches),
            "coverage":"registered_snapshot_only","root_cause":"unverified","database_checked":False}

    if business_id is not None:
        result["filter"]["business_id"] = business_id
    if sftp:
        result["coverage"] = "sftp_export_only" if collection is not None else "sftp_file_only"
        result["snapshot"]["file"] = f"{system}/{app}/{source} (SFTP file)"
    if discovered is not None:
        result.pop("snapshot")
        result["coverage"] = "sftp_directory_matches_only"
        result["files"] = [{"file":name,"sha256":sha} for name,sha,_ in discovered]
        result["window_coverage"] = "unknown"
    if remote:
        result["coverage"] = "remote_export_only"
        result["snapshot"]["file"] = f"{system}/{app}/{source} (remote export)"
    if collection is not None:
        collection["window_coverage"] = ("partial" if collection["uncovered"] or malformed else "declared_covered")
        result["collection"] = collection
    return result


def search_sources(root, system, app, sources, app_spec, start, end, trace_id, levels, limit, receipt_id, remote, sftp, business_id=None):
    # Existing Python callers and single-source CLI calls keep the original result.
    if isinstance(sources, str):
        sources = [sources]
    if not sources or len(sources) != len(set(sources)):
        raise ValueError("Select distinct registered log sources")
    if len(sources) == 1:
        return search(root, system, app, sources[0], app_spec, start, end, trace_id, levels, limit, receipt_id, remote, sftp, business_id)
    if receipt_id is not None or (remote and sftp):
        raise ValueError("Select one transport for all sources; a receipt applies to a single source")
    for source in sources:
        source_parts(system, app, source, app_spec)
    window_start, window_end, level_filter = search_filters(start, end, trace_id, levels, limit, business_id)
    filters = {"levels": sorted(level_filter), "trace_id": trace_id, "limit_per_source": limit}
    if business_id is not None:
        filters["business_id"] = business_id
    reports = {}
    events = []
    failed = 0
    for source in sources:
        try:
            result = search(root, system, app, source, app_spec, start, end, trace_id, levels, limit,
                            remote=remote, sftp=sftp, business_id=business_id)
        except (ValueError, OSError) as error:
            # OS errors may contain connection or credential file paths.
            reason = str(error) if type(error) is ValueError else "Log source could not be read"
            reports[source] = {"status": "unavailable", "reason": reason}
            failed += 1
            continue
        events.extend({**event, "source": source} for event in result["events"])
        common = {"events", "scope", "window_utc", "filter", "repositories", "root_cause", "database_checked"}
        reports[source] = {key: value for key, value in result.items() if key not in common}
    events.sort(key=lambda event: (event["timestamp_utc"], event["source"], event.get("file", ""), event["line"]))
    status = "log_sources_searched"
    if failed:
        status = "log_sources_failed" if failed == len(sources) else "log_sources_partial"
    return {"status": status, "scope": {"system": system, "application": app},
            "window_utc": {"start_inclusive": window_start.isoformat(), "end_exclusive": window_end.isoformat()},
            "filter": filters,
            "repositories": app_spec["repositories"], "sources": reports, "events": events,
            "root_cause": "unverified", "database_checked": False}
