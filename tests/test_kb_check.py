"""End-to-end tests for v1 business-knowledge-as-skill (`kb_check.py`, Git-free KB + Git code review)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PROJECT = Path(__file__).resolve().parents[1]
DEMO = PROJECT / "examples/live-kb-demo"
DEMO_SKILL = DEMO / ".agents/skills/loan-knowledge"


def run_check(
    skill_dir: Path,
    apps_root: Path,
    *args: str,
    stdin_text: str | None = None,
    expect_code: int = 0,
) -> tuple[int, str, str]:
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            str(PROJECT / "kb_check.py"),
            "--skill",
            str(skill_dir),
            "--apps",
            str(apps_root),
            *args,
        ],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if expect_code is not None and proc.returncode != expect_code:
        raise AssertionError(
            f"kb_check {' '.join(args)} exited {proc.returncode}, expected {expect_code}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc.returncode, proc.stdout, proc.stderr


def run_git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.autocrlf=false", "-C", str(repo), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    return proc.stdout.strip()


class BusinessKnowledgeSkillTests(unittest.TestCase):
    def test_partial_module_table_and_mixed_gradle_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill = root / "knowledge"
            (skill / "business").mkdir(parents=True)
            (skill / "SKILL.md").write_text("# Loan\n")
            (skill / "architecture.md").write_text("- `api/`\n迁移脚本见 `api/db/`\n")
            for name in ("api", "core", "unused"):
                (root / name).mkdir()
            (root / "api/Loan.java").write_text("class Loan {}")
            (root / "core/Amount.java").write_text("class Amount {}")
            (root / "api/db").mkdir()
            (skill / "business/payment.md").write_text(
                "`api/Loan.java#Loan`\n`core/Amount.java#oldScale`\n"
            )
            _, out, _ = run_check(skill, root, "--json", "check", expect_code=1)
            report = json.loads(out)
            self.assertEqual(report["discovered_apps"], ["api", "core"])
            self.assertEqual(report["checked_anchors"], 3)
            self.assertEqual([i["target"] for i in report["issues"]], ["core/Amount.java#oldScale"])

            _, out, _ = run_check(skill, root, "--json", "affected", "--stdin",
                                  stdin_text="build.gradle\ncore/Amount.java\napi/db/prices.sql\n"
                                             "./.github/workflows/build.yml\napi:.editorconfig\n")
            report = json.loads(out)
            self.assertEqual(report["unmapped_root_files"], ["build.gradle"])
            self.assertEqual(report["changed_files"], ["core/Amount.java", "api/db/prices.sql",
                                                        ".github/workflows/build.yml", "api/.editorconfig"])
            self.assertEqual({d["doc"]: d["hits"][0]["match"] for d in report["affected_docs"]},
                             {"architecture.md": "directory", "business/payment.md": "file"})

    def test_demo_skill_checks_cleanly_with_kb_env_json(self):
        self.assertEqual(list(DEMO.rglob(".git")), [])
        self.assertFalse((DEMO_SKILL / "docs").exists())
        self.assertTrue((DEMO / "kb-env.json").is_file())
        self.assertTrue((DEMO_SKILL / "SKILL.md").is_file())
        self.assertTrue((DEMO_SKILL / "architecture.md").is_file())
        self.assertTrue((DEMO_SKILL / "business/提款贴息同步.md").is_file())

        proc = subprocess.run(
            [
                sys.executable,
                "-B",
                str(PROJECT / "kb_check.py"),
                "--env",
                str(DEMO / "kb-env.json"),
                "--json",
                "check",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=20,
        )
        res = json.loads(proc.stdout)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["discovered_apps"], ["loan-api", "loan-batch"])
        self.assertEqual(res["checked_docs"], 3)
        self.assertGreaterEqual(res["checked_links"], 4)
        self.assertGreaterEqual(res["checked_anchors"], 7)
        self.assertEqual(res["unverified_count"], 3)
        self.assertEqual(res["issues"], [])

        # Also test kb-env.json mapping apps stored in separate local directories!
        with tempfile.TemporaryDirectory(prefix="kb-env-mapped-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO_SKILL, root / "shared-skill")
            shutil.copytree(DEMO / "loan-api", root / "repos-a/my-loan-api")
            shutil.copytree(DEMO / "loan-batch", root / "repos-b/my-loan-batch")
            env_file = root / "kb-env.json"
            env_file.write_text(
                json.dumps(
                    {
                        "system": "loan-system",
                        "knowledge_skill": "shared-skill",
                        "apps_root": str(root),
                        "apps": {
                            "loan-api": {"path": "repos-a/my-loan-api"},
                            "loan-batch": {"path": str(root / "repos-b/my-loan-batch")},
                        },
                    }
                ),
                encoding="utf-8",
            )
            mapped = subprocess.run(
                [sys.executable, "-B", str(PROJECT / "kb_check.py"), "--env", str(env_file), "--json", "check"],
                capture_output=True,
                text=True,
                check=True,
                timeout=20,
            )
            self.assertEqual(json.loads(mapped.stdout)["status"], "ok")

    def test_skill_md_absolute_apps_root_and_nested_app_paths(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-nested-") as tmp:
            root = Path(tmp).resolve()
            nested_app = root / "workspace/parent/channel-app/src"
            nested_app.mkdir(parents=True)
            (nested_app / "router.py").write_text("def dispatch_v2():\n    return 'ok'\n", encoding="utf-8")
            (root / "workspace/parent/channel-app/application.yml").write_text(
                "loan:\n  route:\n    v2-enabled: true\n", encoding="utf-8"
            )
            (root / "legacy-spec").mkdir()  # Unregistered sibling folder should not pollute discovered_apps
            sql_dir = root / "blm-sql"
            sql_dir.mkdir()
            (sql_dir / "ddl.sql").write_text("CREATE TABLE T_LOAN_SUBSIDY (id INT);\n", encoding="utf-8")

            # Put the Skill outside `root` (simulating global ~/.agents/skills/<sys>-knowledge/)
            skill = root / "elsewhere/sys-knowledge"
            (skill / "business").mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: sys-knowledge\ndescription: test\n---\n\n"
                f"- **本地应用父目录**：`{root}`\n"
                "- **应用清单**：\n"
                "  - `workspace/parent/channel-app/`：渠道接入\n"
                "  - `blm-sql/`：数据库脚本\n",
                encoding="utf-8",
            )
            (skill / "business/routing.md").write_text(
                "# 路由\n\n"
                "- `workspace/parent/channel-app/src/router.py#dispatch_v2`\n"
                "- `workspace/parent/channel-app/application.yml#loan.route.v2-enabled`\n"
                "- `blm-sql/ddl.sql#T_LOAN_SUBSIDY`\n\n"
                "## 常见坑\n\n- 注意新老路由分流 `[未核验]`。\n",
                encoding="utf-8",
            )

            # Omit `--apps`: kb_check.py reads absolute apps root from SKILL.md!
            proc = subprocess.run(
                [sys.executable, "-B", str(PROJECT / "kb_check.py"), "--skill", str(skill), "--json", "check"],
                capture_output=True,
                text=True,
                check=True,
                timeout=20,
            )
            res = json.loads(proc.stdout)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["discovered_apps"], ["blm-sql", "workspace/parent/channel-app"])
            self.assertEqual(res["checked_anchors"], 3)
            self.assertEqual(res["unverified_count"], 1)

            aff = subprocess.run(
                [
                    sys.executable, "-B", str(PROJECT / "kb_check.py"),
                    "--skill", str(skill), "--json", "affected",
                    "--file", "workspace/parent/channel-app/src/router.py",
                ],
                capture_output=True,
                text=True,
                check=True,
                timeout=20,
            )
            aff_res = json.loads(aff.stdout)
            self.assertEqual([d["doc"] for d in aff_res["affected_docs"]], ["business/routing.md"])
            self.assertEqual(aff_res["affected_docs"][0]["hits"][0]["doc_line"], 3)
            self.assertIn("新老路由分流", aff_res["affected_docs"][0]["pitfalls"])

    def test_formatting_and_comments_cause_zero_false_alarms(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-noise-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"

            svc = root / "loan-api/src/drawdown/service.py"
            svc.write_text("# comment 1\n# comment 2\n# comment 3\n" + svc.read_text(encoding="utf-8"), encoding="utf-8")
            (root / "loan-api/src/health.py").write_text("# extra\n", encoding="utf-8")

            report_file = root / "validate-report.md"
            _, out, _ = run_check(skill, root, "--json", "check", "--report", str(report_file))
            self.assertEqual(json.loads(out)["status"], "ok")
            self.assertTrue(report_file.is_file())
            self.assertIn("通过", report_file.read_text(encoding="utf-8"))

    def test_broken_link_missing_file_and_renamed_symbol_caught(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-broken-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"

            # 1. Break a relative Markdown link in SKILL.md.
            skill_md = skill / "SKILL.md"
            skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n- [缺失文档](business/not-exists.md)\n", encoding="utf-8")
            # 2. Rename a cited symbol in loan-api.
            svc = root / "loan-api/src/drawdown/service.py"
            svc.write_text(svc.read_text(encoding="utf-8").replace("confirm_drawdown", "confirm_drawdown_v2"), encoding="utf-8")
            # 3. Delete a cited file in loan-batch.
            (root / "loan-batch/src/client/core_client.py").unlink()

            _, out, _ = run_check(skill, root, "--json", "check", expect_code=1)
            res = json.loads(out)
            self.assertEqual(res["status"], "failed")
            kinds = {item["kind"] for item in res["issues"]}
            self.assertEqual(kinds, {"broken_link", "missing_symbol", "missing_path"})

    def test_local_git_code_review_pipes_diff_into_affected_and_extracts_pitfalls(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-review-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"
            batch_repo = root / "loan-batch"

            run_git(batch_repo, "init", "-q", "-b", "main")
            run_git(batch_repo, "add", ".")
            run_git(
                batch_repo,
                "-c",
                "user.name=Dev",
                "-c",
                "user.email=dev@example.invalid",
                "commit",
                "-qm",
                "baseline",
            )
            run_git(batch_repo, "checkout", "-q", "-b", "feature/retry-change")
            job_file = batch_repo / "src/jobs/subsidy_sync.py"
            job_file.write_text(
                job_file.read_text(encoding="utf-8").replace("MAX_RETRY = 3", "MAX_RETRY = 1"),
                encoding="utf-8",
            )
            run_git(batch_repo, "add", ".")
            run_git(
                batch_repo,
                "-c",
                "user.name=Dev",
                "-c",
                "user.email=dev@example.invalid",
                "commit",
                "-qm",
                "lower retry threshold",
            )

            diff_files = run_git(batch_repo, "diff", "--name-only", "main...feature/retry-change")
            self.assertEqual(diff_files, "src/jobs/subsidy_sync.py")

            _, out, _ = run_check(
                skill,
                root,
                "--json",
                "affected",
                "--app",
                "loan-batch",
                "--stdin",
                stdin_text=diff_files + "\n",
            )
            res = json.loads(out)
            docs = {d["doc"]: d for d in res["affected_docs"]}
            self.assertIn("business/提款贴息同步.md", docs)
            self.assertIn("architecture.md", docs)
            self.assertIn("批任务先后顺序导致漏推", docs["business/提款贴息同步.md"]["pitfalls"])
            self.assertIn("批任务先后时序竞态", docs["architecture.md"]["pitfalls"])

    def test_parenthesized_anchors_fenced_blocks_and_unanchored_doc_reminder(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-edge-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"

            # 1. Parenthesized method anchor works + percent-encoded Chinese link works + fenced code block paths/links are ignored.
            (skill / "business/带括号与代码块.md").write_text(
                "# 带括号与代码块测试\n\n"
                "- 有效锚点：`loan-api/src/drawdown/service.py#confirm_drawdown()`\n"
                "- 编码中文互链：[提款贴息同步](%E6%8F%90%E6%AC%BE%E8%B4%B4%E6%81%AF%E5%90%8C%E6%AD%A5.md#业务结论与主链路)\n\n"
                "```sh\n"
                "# 代码块里的假锚点与假链接不应被误报\n"
                "echo `loan-api/src/not_exists.py#ghost_fn`\n"
                "# [假链接](not-exists.md)\n"
                "```\n",
                encoding="utf-8",
            )
            # 2. Zero-anchor business doc produces non-blocking reminder; INDEX.md does not.
            (skill / "business/纯文字说明.md").write_text("# 纯文字\n\n没有任何代码锚点。\n", encoding="utf-8")
            (skill / "business/INDEX.md").write_text("# 索引\n\n- [提款贴息同步](提款贴息同步.md)\n", encoding="utf-8")

            _, out, _ = run_check(skill, root, "--json", "check")
            res = json.loads(out)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["issues"], [])
            self.assertEqual(res["unanchored_business_docs"], ["business/纯文字说明.md"])

            # Parenthesized anchor is also matched by `affected`.
            _, aff_out, _ = run_check(
                skill, root, "--json", "affected", "--file", "loan-api/src/drawdown/service.py"
            )
            aff_docs = {d["doc"] for d in json.loads(aff_out)["affected_docs"]}
            self.assertIn("business/带括号与代码块.md", aff_docs)

            # Broken parenthesized symbol is caught instead of silently skipped.
            (skill / "business/带括号与代码块.md").write_text(
                "# 坏符号\n\n- `loan-api/src/drawdown/service.py#nonexistent_fn()`\n",
                encoding="utf-8",
            )
            _, bad_out, _ = run_check(skill, root, "--json", "check", expect_code=1)
            bad_res = json.loads(bad_out)
            self.assertEqual([i["kind"] for i in bad_res["issues"]], ["missing_symbol"])

    def test_pitfall_extraction_prefers_h2_merges_sections_and_supports_table_apps(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-pitfall-table-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"

            # Replace architecture.md app list with Markdown table format.
            (skill / "architecture.md").write_text(
                "# 贷款系统架构\n\n"
                "| 应用目录 | 职责 |\n"
                "| --- | --- |\n"
                "| `loan-api/` | 联机服务 |\n"
                "| **`loan-batch/`** | 日终批任务 |\n",
                encoding="utf-8",
            )
            # Business doc with a prose ### heading containing '风险', plus two ## sections and a fenced block.
            (skill / "business/提款贴息同步.md").write_text(
                "# 提款贴息同步\n\n"
                "## 业务结论与主链路\n\n"
                "### 风险校验逻辑\n\n"
                "这里是正文里的前置风控说明，不应抢占常见坑。\n\n"
                "## 代码与数据定位\n\n"
                "- `loan-batch/src/jobs/subsidy_sync.py#sync_subsidy_code`\n\n"
                "## 常见坑\n\n"
                "- 真正的常见坑 A。\n\n"
                "```python\n"
                "# 代码块里的注释不应截断本节\n"
                "x = 1\n"
                "```\n\n"
                "- 真正的常见坑 B。\n\n"
                "## 口径差异\n\n"
                "- 老文档写 5 次，代码实走 MAX_RETRY。\n",
                encoding="utf-8",
            )

            _, check_out, _ = run_check(skill, root, "--json", "check")
            check_res = json.loads(check_out)
            self.assertEqual(check_res["status"], "ok")
            self.assertEqual(check_res["discovered_apps"], ["loan-api", "loan-batch"])

            _, aff_out, _ = run_check(
                skill, root, "--json", "affected", "--file", "loan-batch/src/jobs/subsidy_sync.py"
            )
            docs = {d["doc"]: d for d in json.loads(aff_out)["affected_docs"]}
            pitfalls = docs["business/提款贴息同步.md"]["pitfalls"]
            self.assertNotIn("风险校验逻辑", pitfalls)
            self.assertIn("真正的常见坑 A", pitfalls)
            self.assertIn("真正的常见坑 B", pitfalls)
            self.assertIn("老文档写 5 次", pitfalls)

    def test_dollar_sign_identifiers_for_java_and_oracle_anchors(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-dollar-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"
            sql_file = root / "loan-api/src/drawdown/Oracle$Diag.sql"
            sql_file.write_text("SELECT SID FROM V$SESSION WHERE STATUS = 'ACTIVE';\n", encoding="utf-8")

            doc = skill / "business/oracle-diag.md"
            doc.write_text("# Oracle 诊断\n\n- 锚点：`loan-api/src/drawdown/Oracle$Diag.sql#V$SESSION`\n", encoding="utf-8")
            _, out, _ = run_check(skill, root, "--json", "check")
            self.assertEqual(json.loads(out)["status"], "ok")

            # Ensure V$SESSION does not falsely match V$SESSION_WAIT
            doc.write_text("# Oracle 诊断\n\n- 锚点：`loan-api/src/drawdown/Oracle$Diag.sql#V$SESSION_WAIT`\n", encoding="utf-8")
            _, bad_out, _ = run_check(skill, root, "--json", "check", expect_code=1)
            self.assertEqual([i["kind"] for i in json.loads(bad_out)["issues"]], ["missing_symbol"])

    def test_bloat_warnings_are_non_blocking_and_catch_bloat_and_high_churn_dirs(self):
        with tempfile.TemporaryDirectory(prefix="kb-check-bloat-") as tmp:
            root = Path(tmp).resolve()
            shutil.copytree(DEMO, root, dirs_exist_ok=True)
            skill = root / ".agents/skills/loan-knowledge"
            mig_dir = root / "loan-api/db/migration"
            mig_dir.mkdir(parents=True, exist_ok=True)
            (mig_dir / "V1__init.sql").write_text("SELECT 1;\n", encoding="utf-8")

            # Make SKILL.md > 30 lines
            skill_md = skill / "SKILL.md"
            skill_md.write_text(
                skill_md.read_text(encoding="utf-8") + "\n" + "\n".join(f"- extra line {i}" for i in range(32)) + "\n",
                encoding="utf-8",
            )
            # Make an oversized business doc with a high-churn dir anchor
            long_doc = skill / "business/long-flow.md"
            long_doc.write_text(
                "# 冗长流程\n\n- 迁移目录：`loan-api/db/migration`\n"
                + "\n".join(f"- detail {i}" for i in range(210))
                + "\n",
                encoding="utf-8",
            )
            # Make an unanchored business doc
            narrative = skill / "business/pure-narrative.md"
            narrative.write_text("# 纯叙事文档\n\n这里没有任何代码锚点。\n", encoding="utf-8")

            _, out, _ = run_check(skill, root, "--json", "check", expect_code=0)
            res = json.loads(out)
            self.assertEqual(res["status"], "ok")
            kinds = {w["kind"] for w in res["bloat_warnings"]}
            self.assertIn("skill_md_bloated", kinds)
            self.assertIn("doc_too_long", kinds)
            self.assertIn("high_churn_dir_anchor", kinds)
            self.assertIn("unanchored_business_doc", kinds)


if __name__ == "__main__":
    unittest.main()
