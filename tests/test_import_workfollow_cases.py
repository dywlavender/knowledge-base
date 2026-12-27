import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "evals" / "import_workfollow_cases.py"


class ImportWorkfollowCasesTests(unittest.TestCase):
    def test_import_extracts_git_diff_and_scores_positive_and_negative_cases(self):
        with tempfile.TemporaryDirectory(prefix="wf-eval-import-") as tmp:
            root = Path(tmp).resolve()
            repo = root / "apps" / "loan-core"
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)

            target = repo / "src" / "RepayService.java"
            target.parent.mkdir(parents=True)
            target.write_text("class RepayService { void settle() {} }\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
            base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            target.write_text(
                "class RepayService { String token = 'secret123456'; void settle() { charge(); } }\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add charge"], cwd=repo, check=True)
            head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

            exported = {
                "exported_at": "2026-12-26T21:00:00",
                "positives": [
                    {
                        "id": "i-1",
                        "topic_title": "DEV-1001",
                        "story_id": "DEV-1001",
                        "source_branch": "DEV-1001",
                        "base_commit": f"loan-core:{base_sha[:8]}",
                        "head_commit": f"loan-core:{head_sha[:8]}",
                        "title": "提前结清重试会重复扣款",
                        "location": "loan-core/src/RepayService.java#settle:1",
                        "severity": "P0",
                        "category": "正确性",
                        "status": "ADOPTED",
                        "mechanism_text": "settle 缺少幂等键校验",
                        "impact_text": "并发重试触发重复扣款",
                    }
                ],
                "negatives": [
                    {
                        "id": "i-2",
                        "topic_title": "DEV-1001",
                        "story_id": "DEV-1001",
                        "source_branch": "DEV-1001",
                        "title": "未校验渠道鉴权头",
                        "location": "loan-core/src/RepayService.java#settle:1",
                        "severity": "P1",
                        "category": "渠道安全",
                        "status": "REJECTED",
                        "decision_reason": "FRAMEWORK_GUARD",
                        "decision_note": "网关层 AuthFilter 已统一验签鉴权",
                    }
                ],
            }
            in_file = root / "eval-dataset.json"
            in_file.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
            out_dir = root / "suite"

            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "import", "--input", str(in_file), "--output", str(out_dir), "--apps", str(root / "apps"), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["total_cases"], 2)
            self.assertEqual(summary["positives"], 1)
            self.assertEqual(summary["negatives"], 1)
            self.assertEqual(summary["extracted_diffs"], 1)

            patch_text = (out_dir / "diffs" / "wf-pos-001.patch").read_text(encoding="utf-8")
            self.assertIn("[REDACTED]", patch_text)
            self.assertNotIn("secret123456", patch_text)

            results_file = root / "candidate.json"
            results_file.write_text(
                json.dumps(
                    {
                        "cases": {
                            "wf-pos-001": {
                                "findings": [
                                    {
                                        "title": "重试缺少幂等键导致重复扣款",
                                        "location": "loan-core/src/RepayService.java#settle:1",
                                        "mechanism": "settle 缺少幂等键校验",
                                        "impact": "并发重试重复扣款",
                                    }
                                ]
                            },
                            "wf-neg-001": {"findings": []},
                        }
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            score_proc = subprocess.run(
                [sys.executable, str(SCRIPT), "score", "--cases", str(out_dir / "cases.jsonl"), "--results", str(results_file), "--json"],
                capture_output=True,
                text=True,
                check=True,
            )
            score = json.loads(score_proc.stdout)
            self.assertEqual(score["positive_recall"], 1.0)
            self.assertEqual(score["negative_fp_rate"], 0.0)


if __name__ == "__main__":
    unittest.main()
