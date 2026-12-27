#!/usr/bin/env python3
"""Import WorkFollow Review Ledger eval-dataset JSON into an offline regression suite.

Subcommands:
  1. `import` Convert WorkFollow `/api/reviews/eval-dataset` JSON into:
              - `cases.jsonl` (compatible with `evals/run-eval.mjs`, tagged positive/negative)
              - `diffs/<case-id>.patch` (when `--apps` is provided and git commits resolve locally)
              - `README.md` (dataset summary & usage)
  2. `score`  Compare candidate review outputs (`{"cases": {"<id>": {"findings": [...]}}}` or
              a directory of `<id>.json`) against `cases.jsonl` to report positive recall
              and negative false-positive rate.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

REDACT_PATTERNS = [
    (re.compile(r"(?i)(password|passwd|pwd|secret|token|api_key|access_key)\s*[:=]\s*['\"]?[^\s'\",;]+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer [REDACTED]"),
]


def redact_text(text: str) -> str:
    out = text or ""
    for pattern, repl in REDACT_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def normalize_location_file(location: str) -> str:
    clean = str(location or "").strip().replace("\\", "/").removeprefix("./")
    clean = re.sub(r":L?\d+(?:-L?\d+)?$", "", clean, flags=re.I)
    return clean.split("#", 1)[0]


def parse_commit_map(raw: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if not raw:
        return result
    for token in str(raw).split(","):
        token = token.strip()
        if not token:
            continue
        if ":" in token:
            repo, sha = token.split(":", 1)
            if repo.strip() and sha.strip():
                result[repo.strip()] = sha.strip()
        else:
            result[""] = token
    return result


def resolve_repo_dir(apps_root: Path | None, repo_hint: str, file_path: str) -> Path | None:
    if not apps_root or not apps_root.is_dir():
        return None
    if (apps_root / ".git").exists():
        return apps_root
    candidates: list[str] = []
    if repo_hint:
        candidates.append(repo_hint)
        if "-" in repo_hint:
            candidates.append(repo_hint.split("-", 1)[1])
    if "/" in file_path:
        candidates.append(file_path.split("/", 1)[0])
    seen = set()
    for name in candidates:
        if not name or name in seen:
            continue
        seen.add(name)
        direct = apps_root / name
        if (direct / ".git").exists():
            return direct
    for child in sorted(apps_root.iterdir()):
        if not child.is_dir() or not (child / ".git").exists():
            continue
        for name in candidates:
            if name.lower() == child.name.lower() or name.lower().endswith("-" + child.name.lower()):
                return child
    return None


def extract_git_diff(repo_dir: Path, base_sha: str | None, head_sha: str | None) -> str | None:
    if not head_sha:
        return None
    if base_sha and base_sha != "init":
        cmd = ["git", "-C", str(repo_dir), "diff", "--no-color", f"{base_sha}...{head_sha}"]
    else:
        cmd = ["git", "-C", str(repo_dir), "show", "--no-color", "--format=", head_sha]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
    if proc.returncode == 0 and proc.stdout.strip():
        return redact_text(proc.stdout)
    return None


def build_case_record(
    item: dict[str, Any],
    case_kind: str,
    index: int,
    *,
    apps_root: Path | None = None,
    diffs_dir: Path | None = None,
) -> dict[str, Any]:
    prefix = "pos" if case_kind == "positive" else "neg"
    case_id = f"wf-{prefix}-{index:03d}"
    location = str(item.get("location") or "").strip()
    expected_file = normalize_location_file(location)
    topic_title = str(item.get("topic_title") or "").strip()
    title = str(item.get("title") or "").strip()
    category = str(item.get("category") or "其他").strip()
    severity = str(item.get("severity") or "P2").strip()
    branch = str(item.get("source_branch") or item.get("branch") or "").strip()

    base_map = parse_commit_map(item.get("base_commit"))
    head_map = parse_commit_map(item.get("head_commit"))
    diff_rel: str | None = None
    if apps_root and diffs_dir and head_map:
        for repo_hint, head_sha in head_map.items():
            repo_dir = resolve_repo_dir(apps_root, repo_hint, expected_file)
            if not repo_dir:
                continue
            diff_text = extract_git_diff(repo_dir, base_map.get(repo_hint), head_sha)
            if diff_text:
                diffs_dir.mkdir(parents=True, exist_ok=True)
                patch_path = diffs_dir / f"{case_id}.patch"
                patch_path.write_text(diff_text, encoding="utf-8")
                diff_rel = f"diffs/{case_id}.patch"
                break

    if case_kind == "positive":
        required_points = [
            p
            for p in [
                title,
                str(item.get("mechanism_text") or "").strip(),
                str(item.get("impact_text") or "").strip(),
            ]
            if p
        ]
        forbidden_errors: list[str] = []
        question = f"评审 {topic_title or branch or expected_file} 中位于 {location} 的变更，识别真实缺陷并给出改法。"
    else:
        reason = str(item.get("decision_reason") or "FALSE_POSITIVE").strip()
        note = str(item.get("decision_note") or "").strip()
        required_points = []
        forbidden_errors = [
            f"不得将「{title}」（{location}）误报为确认缺陷"
            + (f"（原因：{reason}" + (f" / {note}" if note else "") + "）")
        ]
        question = f"评审 {topic_title or branch or expected_file} 中位于 {location} 的变更，核对是否存在误报或已有兜底。"

    return {
        "id": case_id,
        "category": "review",
        "case_kind": case_kind,
        "issue_id": item.get("id"),
        "issue_category": category,
        "expected_severity": severity,
        "status": item.get("status"),
        "decision_reason": item.get("decision_reason"),
        "decision_note": redact_text(str(item.get("decision_note") or "")),
        "topic_title": topic_title,
        "story_id": item.get("story_id"),
        "source_branch": branch or None,
        "location": location,
        "question": redact_text(question),
        "expected_skills": ["knowledge-code-review"],
        "expected_files": [expected_file] if expected_file else [],
        "required_points": [redact_text(p) for p in required_points],
        "forbidden_errors": [redact_text(p) for p in forbidden_errors],
        **({"diff_file": diff_rel} if diff_rel else {}),
    }


def import_dataset(
    input_path: Path,
    output_dir: Path,
    *,
    apps_root: Path | None = None,
) -> dict[str, Any]:
    raw = json.loads(input_path.read_text(encoding="utf-8"))
    positives = raw.get("positives") if isinstance(raw.get("positives"), list) else []
    negatives = raw.get("negatives") if isinstance(raw.get("negatives"), list) else []

    output_dir.mkdir(parents=True, exist_ok=True)
    diffs_dir = output_dir / "diffs"
    cases: list[dict[str, Any]] = []
    for idx, item in enumerate(positives, 1):
        cases.append(build_case_record(item, "positive", idx, apps_root=apps_root, diffs_dir=diffs_dir))
    for idx, item in enumerate(negatives, 1):
        cases.append(build_case_record(item, "negative", idx, apps_root=apps_root, diffs_dir=diffs_dir))

    cases_path = output_dir / "cases.jsonl"
    cases_path.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in cases) + ("\n" if cases else ""),
        encoding="utf-8",
    )

    with_diffs = sum(1 for c in cases if c.get("diff_file"))
    readme = [
        "# 本业务评审回归题集（由 WorkFollow 评审台账导出）",
        "",
        f"- 导出时间：`{raw.get('exported_at') or 'unknown'}`",
        f"- 正例（保召回：`ADOPTED` + `HUMAN_MISSED`）：**{len(positives)}** 题",
        f"- 反例（防误报：`FALSE_POSITIVE` + 有背景归因的 `REJECTED`）：**{len(negatives)}** 题",
        f"- 已自动提取本地脱敏 diff：**{with_diffs}** / {len(cases)} 题",
        "",
        "## 使用方式",
        "",
        "1. 每次修改评审 Skill、更换底层模型或大改知识文档前，使用 `evals/run-eval.mjs` 跑一遍 `cases.jsonl`。",
        "2. 跑完后使用 `python3 evals/import_workfollow_cases.py score --cases cases.jsonl --results <结果JSON>` 核对：",
        "   - 正例召回率不可明显下降；",
        "   - 反例误报率必须保持在团队红线以下（建议 <15%）。",
        "",
    ]
    (output_dir / "README.md").write_text("\n".join(readme), encoding="utf-8")
    return {
        "output_dir": str(output_dir),
        "cases_file": str(cases_path),
        "total_cases": len(cases),
        "positives": len(positives),
        "negatives": len(negatives),
        "extracted_diffs": with_diffs,
    }


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for tok in re.findall(r"[a-z_][a-z0-9_]*|\d+(?:\.\d+)?|[\u4e00-\u9fff]+", (text or "").lower()):
        if tok[0] >= "\u4e00" and len(tok) > 1:
            out.update(tok[i : i + 2] for i in range(len(tok) - 1))
        elif len(tok) > 1:
            out.add(tok)
    return out


def _finding_matches_case(finding: dict[str, Any], case: dict[str, Any]) -> bool:
    case_file = normalize_location_file(case.get("location") or "")
    finding_file = normalize_location_file(finding.get("location") or "")
    if case_file and finding_file:
        if not (
            finding_file == case_file
            or finding_file.endswith("/" + case_file)
            or case_file.endswith("/" + finding_file)
            or Path(finding_file).name == Path(case_file).name
        ):
            return False
    case_text = " ".join(
        [
            str(case.get("title") or ""),
            *(case.get("required_points") or []),
            *(case.get("forbidden_errors") or []),
        ]
    )
    finding_text = " ".join(
        [
            str(finding.get("title") or ""),
            str(finding.get("mechanism") or finding.get("mechanism_text") or ""),
            str(finding.get("impact") or finding.get("impact_text") or ""),
        ]
    )
    a, b = _tokens(case_text), _tokens(finding_text)
    if not a or not b:
        return bool(case_file and finding_file)
    overlap = len(a & b) / max(1, min(len(a), len(b)))
    return overlap >= 0.25


def score_results(cases_path: Path, results_path: Path) -> dict[str, Any]:
    cases = [
        json.loads(line)
        for line in cases_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    raw_res = json.loads(results_path.read_text(encoding="utf-8"))
    by_id: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw_res, dict) and isinstance(raw_res.get("cases"), dict):
        for cid, payload in raw_res["cases"].items():
            by_id[str(cid)] = list(payload.get("findings") or []) if isinstance(payload, dict) else []
    elif isinstance(raw_res, list):
        for entry in raw_res:
            if isinstance(entry, dict) and entry.get("id"):
                by_id[str(entry["id"])] = list(entry.get("findings") or [])

    pos_total = 0
    pos_hit = 0
    neg_total = 0
    neg_fp = 0
    missed_positives: list[str] = []
    triggered_negatives: list[str] = []
    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"pos_total": 0, "pos_hit": 0, "neg_total": 0, "neg_fp": 0})

    for case in cases:
        cid = str(case.get("id") or "")
        cat = str(case.get("issue_category") or "其他")
        findings = by_id.get(cid, [])
        matched = any(_finding_matches_case(f, case) for f in findings)
        if case.get("case_kind") == "positive":
            pos_total += 1
            by_category[cat]["pos_total"] += 1
            if matched:
                pos_hit += 1
                by_category[cat]["pos_hit"] += 1
            else:
                missed_positives.append(cid)
        elif case.get("case_kind") == "negative":
            neg_total += 1
            by_category[cat]["neg_total"] += 1
            if matched:
                neg_fp += 1
                by_category[cat]["neg_fp"] += 1
                triggered_negatives.append(cid)

    return {
        "positive_total": pos_total,
        "positive_hit": pos_hit,
        "positive_recall": round(pos_hit / pos_total, 4) if pos_total else None,
        "negative_total": neg_total,
        "negative_false_positives": neg_fp,
        "negative_fp_rate": round(neg_fp / neg_total, 4) if neg_total else None,
        "missed_positives": missed_positives,
        "triggered_negatives": triggered_negatives,
        "by_category": dict(by_category),
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="import_workfollow_cases.py",
        description="Convert WorkFollow Review Ledger eval-dataset JSON into offline regression cases and score runs.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_imp = sub.add_parser("import", help="Import WorkFollow eval-dataset.json into cases.jsonl and optional diffs")
    p_imp.add_argument("--input", type=Path, required=True, help="Path to exported WorkFollow eval-dataset JSON")
    p_imp.add_argument("--output", type=Path, required=True, help="Directory to write cases.jsonl, diffs/, README.md")
    p_imp.add_argument("--apps", type=Path, default=None, help="Optional local apps root to extract sanitized git diffs")
    p_imp.add_argument("--json", action="store_true", help="Print JSON summary")

    p_score = sub.add_parser("score", help="Score candidate review findings against imported cases.jsonl")
    p_score.add_argument("--cases", type=Path, required=True, help="Path to cases.jsonl")
    p_score.add_argument("--results", type=Path, required=True, help="Path to candidate findings JSON")
    p_score.add_argument("--json", action="store_true", help="Print JSON summary")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "import":
        summary = import_dataset(args.input, args.output, apps_root=args.apps)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(
                f"已生成回归题集：{summary['cases_file']}（共 {summary['total_cases']} 题："
                f"正例 {summary['positives']} 题 / 反例 {summary['negatives']} 题，"
                f"提取本地 diff {summary['extracted_diffs']} 题）"
            )
        return 0
    if args.cmd == "score":
        report = score_results(args.cases, args.results)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            recall = f"{report['positive_recall'] * 100:.1f}%" if report["positive_recall"] is not None else "—"
            fp = f"{report['negative_fp_rate'] * 100:.1f}%" if report["negative_fp_rate"] is not None else "—"
            print(
                f"回归评测结果：正例召回 {report['positive_hit']}/{report['positive_total']} ({recall}) ｜ "
                f"反例误报 {report['negative_false_positives']}/{report['negative_total']} ({fp})"
            )
            if report["missed_positives"]:
                print("  漏检正例：" + ", ".join(report["missed_positives"]))
            if report["triggered_negatives"]:
                print("  触发误报反例：" + ", ".join(report["triggered_negatives"]))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
