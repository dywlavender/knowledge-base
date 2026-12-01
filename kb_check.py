#!/usr/bin/env python3
"""Minimal, zero-dependency, Git-free validator and impact lookup for business knowledge Skills.

Reads local repository paths from `kb-env.json` (via `--env` or auto-detected in cwd) or
explicit `--skill` / `--apps` flags:
  1. `check`    Verify all Markdown relative links and local application code anchors
                (paths & optional `#symbol` / `(`symbol`)`, including dotted YAML keys)
                exist on disk, and report `[未核验]` count as an informational reminder.
  2. `affected` Given one or more changed local files (e.g. from code review `git diff --name-only`),
                list every knowledge doc referencing those files with line numbers and "常见坑" notes.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from typing import Any

SKIP_DIRS = {"_research", "__pycache__"}
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
# Match backticked `app/rel/path` or `app/rel/path#symbol` or `app/rel/path`（`symbol`）
CODE_ANCHOR_RE = re.compile(
    r"`([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+?)(?:#([A-Za-z0-9_.-]+))?`"
    r"(?:\s*[（(]\s*`([A-Za-z0-9_.-]+)`\s*[）)])?"
)
PITFALL_HEADING_RE = re.compile(r"^#{2,3}\s+.*(?:常见坑|踩坑|口径|待确认|注意事项|风险)", re.M)
APPS_ROOT_RE = re.compile(r"本地应用父目录\*{0,2}\s*[：:]\s*`([^`]+)`")
REGISTERED_APP_RE = re.compile(r"^\s*[-*]\s+`([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*)/`", re.M)
UNVERIFIED_RE = re.compile(r"\[未核验\]")


def _resolve_path(base: Path, raw: str) -> Path:
    p = Path(raw).expanduser()
    return p.resolve() if p.is_absolute() else (base / p).resolve()


def load_env_config(env_path: Path) -> dict[str, Any]:
    env_path = env_path.resolve()
    if not env_path.is_file():
        raise ValueError(f"Environment config not found: {env_path}")
    data = json.loads(env_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Environment config must be a JSON object")
    env_dir = env_path.parent
    apps_root = _resolve_path(env_dir, str(data.get("apps_root") or "."))
    skill_dir = (
        _resolve_path(env_dir, str(data["knowledge_skill"]))
        if data.get("knowledge_skill")
        else None
    )
    apps_raw = data.get("apps")
    app_paths: dict[str, Path] = {}
    if isinstance(apps_raw, dict):
        for app_id, spec in apps_raw.items():
            if not isinstance(app_id, str) or not app_id.strip():
                raise ValueError("Invalid app ID in environment config")
            if isinstance(spec, str):
                rel_or_abs = spec
            elif isinstance(spec, dict) and isinstance(spec.get("path"), str) and spec["path"].strip():
                rel_or_abs = spec["path"].strip()
            else:
                raise ValueError(f"App '{app_id}' requires a string 'path' in environment config")
            app_paths[app_id.strip().strip("/")] = _resolve_path(apps_root, rel_or_abs)
    return {
        "env_path": env_path,
        "system": data.get("system"),
        "skill_dir": skill_dir,
        "apps_root": apps_root,
        "app_paths": app_paths,
    }


def parse_skill_apps_root(skill_dir: Path) -> Path | None:
    """Fallback: read an explicit absolute apps root declared in SKILL.md."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    match = APPS_ROOT_RE.search(skill_md.read_text(encoding="utf-8"))
    if not match:
        return None
    raw = match.group(1).strip()
    if not raw or raw == ".":
        return None
    candidate = Path(raw).expanduser()
    return candidate.resolve() if candidate.is_absolute() else None


def parse_registered_apps(skill_dir: Path, apps_root: Path) -> dict[str, Path]:
    """Read app directory paths declared in SKILL.md (supports nested paths like parent/app)."""
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return {}
    registered: dict[str, Path] = {}
    apps_root = apps_root.resolve()
    for match in REGISTERED_APP_RE.finditer(skill_md.read_text(encoding="utf-8")):
        rel = match.group(1).strip().strip("/")
        if not rel or ".." in Path(rel).parts:
            continue
        candidate = (apps_root / rel).resolve()
        if candidate.is_dir() and candidate.is_relative_to(apps_root):
            registered[rel] = candidate
    return registered


def resolve_app_paths(
    apps_root: Path,
    skill_dir: Path | None = None,
    env_app_paths: dict[str, Path] | None = None,
) -> dict[str, Path]:
    """Return {app_id: local_dir_path} with precedence: kb-env.json > SKILL.md list > auto-discover."""
    if env_app_paths:
        return dict(env_app_paths)
    apps_root = apps_root.resolve()
    if skill_dir is not None:
        registered = parse_registered_apps(skill_dir, apps_root)
        if registered:
            return registered
    skip = {"knowledge", "__pycache__", "node_modules"}
    if (apps_root / "kb_check.py").is_file() and (apps_root / "kb-env.example.json").is_file():
        skip.update({"docs", "examples", "releases", "runtime", "skill-evals", "tests", "tools"})
    discovered: dict[str, Path] = {}
    if apps_root.is_dir():
        for child in apps_root.iterdir():
            if not child.is_dir():
                continue
            if (
                child.name.startswith(".")
                or child.name in skip
                or child.name.startswith("knowledge-base-runtime-")
            ):
                continue
            discovered[child.name] = child.resolve()
    return discovered


def _symbol_in_text(symbol: str, text: str, *, suffix: str = "") -> bool:
    if suffix.lower() in {".yml", ".yaml"} and "." in symbol:
        parts = [p for p in symbol.split(".") if p]
        if parts and all(re.search(rf"(?m)^\s*{re.escape(part)}\s*:", text) for part in parts):
            return True
    if re.fullmatch(r"[A-Za-z0-9_]+", symbol):
        return bool(
            re.search(rf"(?<![A-Za-z0-9_]){re.escape(symbol)}(?![A-Za-z0-9_])", text)
        )
    return symbol in text


def iter_doc_files(skill_dir: Path) -> list[Path]:
    """Collect SKILL.md and all Markdown files inside the knowledge Skill directory."""
    files: list[Path] = []
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_file():
        files.append(skill_md)
    for path in sorted(skill_dir.rglob("*.md")):
        if path == skill_md:
            continue
        rel_parts = path.relative_to(skill_dir).parts
        if any(part in SKIP_DIRS or part.startswith(".") or part.startswith("_") for part in rel_parts):
            continue
        files.append(path)
    return files


def _split_app_and_rel(clean_path: str, known_apps: set[str]) -> tuple[str, str] | None:
    """Match the longest registered app prefix (supports nested paths like parent/app)."""
    if clean_path.rstrip("/") in known_apps:
        return None
    for app in sorted(known_apps, key=len, reverse=True):
        prefix = app + "/"
        if clean_path.startswith(prefix):
            rel = clean_path[len(prefix) :].rstrip("/")
            if rel and ".." not in Path(rel).parts:
                return app, rel
    return None


def extract_anchors(text: str, known_apps: set[str]) -> list[dict[str, Any]]:
    """Extract code anchors referencing known local application directories."""
    anchors: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str | None]] = set()
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in CODE_ANCHOR_RE.finditer(line):
            raw_path = match.group(1).strip()
            symbol = match.group(2) or match.group(3)
            clean_path = re.sub(r":\d+(?:[-–]\d+)?$", "", raw_path)
            matched = _split_app_and_rel(clean_path, known_apps)
            if not matched:
                continue
            app, rel = matched
            key = (app, rel, symbol)
            if key in seen:
                continue
            seen.add(key)
            anchors.append(
                {
                    "app": app,
                    "path": rel,
                    "symbol": symbol,
                    "doc_line": lineno,
                }
            )
    return anchors


def extract_links(text: str) -> list[tuple[int, str]]:
    links: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for match in MD_LINK_RE.finditer(line):
            raw = match.group(1).strip()
            if not raw or "://" in raw or raw.startswith("#") or raw.startswith("mailto:"):
                continue
            links.append((lineno, raw))
    return links


def extract_pitfall_section(text: str) -> str:
    """Extract the '常见坑 / 口径差异 / 待确认' section text if present."""
    match = PITFALL_HEADING_RE.search(text)
    if not match:
        return ""
    start = match.start()
    heading_line = text[start:].splitlines()[0]
    level = len(heading_line) - len(heading_line.lstrip("#"))
    rest = text[match.end() :]
    next_heading = re.search(rf"^#{{1,{level}}}\s+", rest, re.M)
    section = text[start : match.end() + next_heading.start()] if next_heading else text[start:]
    return section.strip()


def resolve_context(
    env_path: Path | None,
    explicit_skill: Path | None,
    explicit_apps: Path | None,
) -> tuple[Path, Path, dict[str, Path], Path | None]:
    env_cfg: dict[str, Any] | None = None
    if env_path is not None:
        env_cfg = load_env_config(env_path)
    elif explicit_skill is None and (Path.cwd() / "kb-env.json").is_file():
        env_cfg = load_env_config(Path.cwd() / "kb-env.json")

    skill_dir = (
        explicit_skill.resolve()
        if explicit_skill is not None
        else (env_cfg["skill_dir"] if env_cfg and env_cfg["skill_dir"] else None)
    )
    if skill_dir is None:
        raise ValueError("Specify --skill or configure 'knowledge_skill' in kb-env.json")

    if explicit_apps is not None:
        apps_root = explicit_apps.resolve()
        env_app_paths = None
    elif env_cfg is not None:
        apps_root = env_cfg["apps_root"]
        env_app_paths = env_cfg["app_paths"] or None
    else:
        apps_root = parse_skill_apps_root(skill_dir) or Path.cwd().resolve()
        env_app_paths = None

    app_paths = resolve_app_paths(apps_root, skill_dir, env_app_paths)
    return skill_dir, apps_root, app_paths, (env_cfg["env_path"] if env_cfg else None)


def validate_skill(
    skill_dir: Path,
    apps_root: Path | None = None,
    *,
    env_path: Path | None = None,
) -> dict[str, Any]:
    skill_dir, resolved_apps, app_paths, used_env = resolve_context(
        env_path, skill_dir, apps_root
    )
    if not skill_dir.is_dir():
        raise ValueError(f"Skill directory not found: {skill_dir}")
    if not (skill_dir / "SKILL.md").is_file():
        raise ValueError(f"Missing SKILL.md in {skill_dir}")
    if not resolved_apps.is_dir():
        raise ValueError(f"Applications root directory not found: {resolved_apps}")

    known_apps = set(app_paths)
    doc_files = iter_doc_files(skill_dir)
    issues: list[dict[str, Any]] = []
    unverified_by_doc: dict[str, int] = {}
    total_links = 0
    total_anchors = 0

    for app_id, app_dir in sorted(app_paths.items()):
        if not app_dir.is_dir():
            issues.append(
                {
                    "kind": "missing_app_dir",
                    "doc": used_env.name if used_env else "SKILL.md",
                    "line": 1,
                    "target": app_id,
                    "detail": f"Configured app directory not found: {app_id} -> {app_dir}",
                }
            )

    for doc in doc_files:
        rel_doc = doc.relative_to(skill_dir).as_posix()
        text = doc.read_text(encoding="utf-8")

        if doc.name != "SKILL.md":
            unverified_hits = len(UNVERIFIED_RE.findall(text))
            if unverified_hits:
                unverified_by_doc[rel_doc] = unverified_hits

        for lineno, raw_target in extract_links(text):
            total_links += 1
            path_part = raw_target.split("#", 1)[0]
            if not path_part:
                continue
            resolved = (doc.parent / path_part).resolve()
            if not resolved.exists():
                issues.append(
                    {
                        "kind": "broken_link",
                        "doc": rel_doc,
                        "line": lineno,
                        "target": raw_target,
                        "detail": f"Linked file not found: {raw_target}",
                    }
                )

        for anchor in extract_anchors(text, known_apps):
            total_anchors += 1
            app_dir = app_paths[anchor["app"]].resolve()
            target = (app_dir / anchor["path"]).resolve()
            if not target.is_relative_to(app_dir):
                issues.append(
                    {
                        "kind": "invalid_anchor",
                        "doc": rel_doc,
                        "line": anchor["doc_line"],
                        "target": f"{anchor['app']}/{anchor['path']}",
                        "detail": "Anchor escapes application directory",
                    }
                )
                continue
            if not target.exists():
                issues.append(
                    {
                        "kind": "missing_path",
                        "doc": rel_doc,
                        "line": anchor["doc_line"],
                        "target": f"{anchor['app']}/{anchor['path']}",
                        "detail": f"Code path not found: {anchor['app']}/{anchor['path']}",
                    }
                )
                continue
            symbol = anchor["symbol"]
            if symbol:
                if target.is_dir():
                    found = any(
                        _symbol_in_text(
                            symbol, f.read_text(encoding="utf-8", errors="replace"), suffix=f.suffix
                        )
                        for f in target.rglob("*")
                        if f.is_file()
                    )
                else:
                    found = _symbol_in_text(
                        symbol,
                        target.read_text(encoding="utf-8", errors="replace"),
                        suffix=target.suffix,
                    )
                if not found:
                    issues.append(
                        {
                            "kind": "missing_symbol",
                            "doc": rel_doc,
                            "line": anchor["doc_line"],
                            "target": f"{anchor['app']}/{anchor['path']}#{symbol}",
                            "detail": f"Symbol '{symbol}' not found in {anchor['app']}/{anchor['path']}",
                        }
                    )

    return {
        "status": "ok" if not issues else "failed",
        "env": str(used_env) if used_env else None,
        "skill": str(skill_dir),
        "apps_root": str(resolved_apps),
        "discovered_apps": sorted(known_apps),
        "checked_docs": len(doc_files),
        "checked_links": total_links,
        "checked_anchors": total_anchors,
        "unverified_count": sum(unverified_by_doc.values()),
        "unverified_by_doc": unverified_by_doc,
        "issues": issues,
    }


def _norm_changed_file(raw: str, known_apps: set[str]) -> tuple[str, str]:
    spec = raw.strip().lstrip("./")
    if ":" in spec:
        app, rel = spec.split(":", 1)
        app = app.strip().strip("/")
        rel = Path(rel.strip()).as_posix().lstrip("./")
        if not app or not rel or ".." in Path(rel).parts:
            raise ValueError(f"Invalid changed file spec: {raw!r}")
        return app, rel
    matched = _split_app_and_rel(spec, known_apps)
    if matched:
        return matched
    if "/" in spec:
        app, rel = spec.split("/", 1)
        rel = Path(rel.strip()).as_posix().lstrip("./")
        if app.strip() and rel and ".." not in Path(rel).parts:
            return app.strip(), rel
    raise ValueError(f"Expected '<app>/<path>' or '<app>:<path>', got {raw!r}")


def find_affected_docs(
    skill_dir: Path | None,
    apps_root: Path | None,
    changed_files: list[str],
    *,
    env_path: Path | None = None,
) -> dict[str, Any]:
    skill_dir, resolved_apps, app_paths, used_env = resolve_context(
        env_path, skill_dir, apps_root
    )
    if not skill_dir.is_dir():
        raise ValueError(f"Skill directory not found: {skill_dir}")

    known_apps = set(app_paths)
    parsed_changes = [_norm_changed_file(raw, known_apps) for raw in changed_files if raw.strip()]
    if not parsed_changes:
        raise ValueError("Provide at least one changed file via --file or --stdin")

    known_apps |= {app for app, _ in parsed_changes}
    doc_files = [p for p in iter_doc_files(skill_dir) if p.name != "SKILL.md"]

    affected: list[dict[str, Any]] = []
    for doc in doc_files:
        text = doc.read_text(encoding="utf-8")
        anchors = extract_anchors(text, known_apps)
        hits: list[dict[str, Any]] = []
        for ch_app, ch_rel in parsed_changes:
            for a in anchors:
                if a["app"] != ch_app:
                    continue
                ap = a["path"].rstrip("/")
                if ch_rel == ap or ch_rel.startswith(ap + "/"):
                    target = f"{a['app']}/{a['path']}" + (f"#{a['symbol']}" if a["symbol"] else "")
                    hits.append(
                        {"changed": f"{ch_app}/{ch_rel}", "anchor": target, "doc_line": a["doc_line"]}
                    )
        if hits:
            title_match = re.search(r"^#\s+(.+)$", text, re.M)
            title = title_match.group(1).strip() if title_match else doc.stem
            affected.append(
                {
                    "doc": doc.relative_to(skill_dir).as_posix(),
                    "title": title,
                    "hits": hits,
                    "pitfalls": extract_pitfall_section(text),
                }
            )

    return {
        "env": str(used_env) if used_env else None,
        "skill": str(skill_dir),
        "apps_root": str(resolved_apps),
        "changed_files": [f"{a}/{p}" for a, p in parsed_changes],
        "affected_count": len(affected),
        "affected_docs": affected,
    }


def render_report_md(result: dict[str, Any]) -> str:
    lines = [
        "# 知识文档校验报告",
        "",
        f"- 知识 Skill：`{result['skill']}`",
        f"- 本地应用父目录：`{result['apps_root']}`",
        f"- 本地应用目录：{', '.join(f'`{a}/`' for a in result['discovered_apps']) or '（未发现）'}",
        f"- 检查文档：{result['checked_docs']} 篇｜链接：{result['checked_links']} 处｜代码锚点：{result['checked_anchors']} 处｜待核验标记：{result['unverified_count']} 处",
        f"- 结果：**{'通过' if result['status'] == 'ok' else f'发现 {len(result['issues'])} 处问题'}**",
        "",
    ]
    if result["issues"]:
        lines.extend(["## 问题明细", ""])
        for item in result["issues"]:
            lines.append(
                f"- `{item['doc']}:{item['line']}` [{item['kind']}] {item['detail']}"
            )
        lines.append("")
    if result["unverified_by_doc"]:
        lines.extend(["## 尚未核验提醒（不阻塞通过）", ""])
        for doc, count in sorted(result["unverified_by_doc"].items()):
            lines.append(f"- `{doc}`：{count} 处 `[未核验]`")
        lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kb_check.py",
        description="Minimal, Git-free validator and impact lookup for a business knowledge Skill.",
    )
    parser.add_argument(
        "--env",
        type=Path,
        default=None,
        help="Path to local environment config (kb-env.json); auto-detected in cwd if --skill is omitted",
    )
    parser.add_argument(
        "--skill",
        type=Path,
        default=None,
        help="Path to the business knowledge Skill directory (overrides knowledge_skill in kb-env.json)",
    )
    parser.add_argument(
        "--apps",
        type=Path,
        default=None,
        help="Local parent directory containing application folders (overrides apps_root in kb-env.json)",
    )
    parser.add_argument("--json", action="store_true", help="Output structured JSON")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Check Markdown links and local code path/symbol anchors")
    p_check.add_argument(
        "--report",
        type=Path,
        help="Optional path to write a Markdown validation report",
    )

    p_aff = sub.add_parser(
        "affected",
        help="Find docs referencing changed files and extract their pitfall/notes sections",
    )
    p_aff.add_argument(
        "--file",
        action="append",
        default=[],
        help="Changed file as '<app>/<path>' or '<app>:<path>' (repeatable)",
    )
    p_aff.add_argument(
        "--app",
        help="When reading relative paths from --stdin (e.g. `git -C <app> diff --name-only`), prepend this app name",
    )
    p_aff.add_argument(
        "--stdin",
        action="store_true",
        help="Read changed file paths from stdin (one per line)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.cmd == "check":
            res = validate_skill(args.skill, args.apps, env_path=args.env)
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(render_report_md(res), encoding="utf-8")
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                if res.get("env"):
                    print(f"环境配置：{res['env']}")
                print(f"应用父目录：{res['apps_root']}")
                print(
                    f"校验完成：文档 {res['checked_docs']} 篇｜链接 {res['checked_links']} 处｜"
                    f"代码锚点 {res['checked_anchors']} 处｜问题 {len(res['issues'])} 处"
                    + (f"｜[未核验] {res['unverified_count']} 处" if res["unverified_count"] else "")
                )
                for item in res["issues"]:
                    print(f"  - {item['doc']}:{item['line']} [{item['kind']}] {item['detail']}")
            return 0 if res["status"] == "ok" else 1

        if args.cmd == "affected":
            files = list(args.file)
            if args.stdin:
                for raw in sys.stdin.read().splitlines():
                    raw = raw.strip()
                    if not raw:
                        continue
                    files.append(f"{args.app}/{raw}" if args.app else raw)
            res = find_affected_docs(args.skill, args.apps, files, env_path=args.env)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(
                    f"变动文件 {len(res['changed_files'])} 个 -> 命中 {res['affected_count']} 篇知识文档："
                )
                for doc in res["affected_docs"]:
                    anchors = "、".join(
                        dict.fromkeys(f"{h['anchor']}(L{h['doc_line']})" for h in doc["hits"])
                    )
                    print(f"- {doc['doc']}（{doc['title']}）｜命中：{anchors}")
                    if doc["pitfalls"]:
                        for ln in doc["pitfalls"].splitlines():
                            print(f"    {ln}")
            return 0
        return 2
    except (ValueError, OSError) as exc:
        print(f"kb_check error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
