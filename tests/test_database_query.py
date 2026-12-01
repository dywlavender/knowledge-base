from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
DIAG_CLI = BASE / ".agents/skills/knowledge-log-analysis/scripts/diagnostics.py"


class DatabaseCLI(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.config = self.root / "kb-env.json"
        self.cfg = json.loads((BASE / "kb-env.example.json").read_text())
        self.cfg["system"] = "request-portal"
        self.cfg["apps"] = {"portal-api": {"path": "portal-api"}}
        self.cfg["logs"]["sources"] = {
            "portal-api": self.cfg["logs"]["sources"]["loan-api"],
        }
        self.cfg["databases"] = {
            "portal-diagnostic-ro": {
                "engine": "sqlite_snapshot",
                "app": "portal-api",
                "environment": "fixture",
                "snapshot_file": "requests.sqlite",
                "tables": {"applications": ["app_id", "status"], "status_labels": ["status", "label"]},
            }
        }
        self.save()
        self.logs = self.root / ".kb-local/logs"
        self.db = self.logs/"database-snapshots"/"requests.sqlite"
        self.db.parent.mkdir(parents=True,mode=0o700)
        self.logs.chmod(0o700)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("""
                CREATE TABLE applications(app_id TEXT PRIMARY KEY, status TEXT, private_text TEXT);
                CREATE TABLE status_labels(status TEXT, label TEXT);
                CREATE TABLE out_of_scope(secret TEXT);
                INSERT INTO applications VALUES ('A-1','PENDING','never-output'),('A-2','FAILED','never-output');
                INSERT INTO status_labels VALUES ('PENDING','Waiting'),('FAILED','Failed');
                INSERT INTO out_of_scope VALUES ('secret');
            """)
        self.db.chmod(0o600)

    def save(self):
        self.config.write_text(json.dumps(self.cfg))
        self.config.chmod(0o600)

    def cli(self, sql=None, params=None, *, command="query-db", system="request-portal", environment="fixture", limit=None, extra=()):
        args = [sys.executable,"-B",str(DIAG_CLI),"--config",str(self.config),command,
                "--system",system,"--application","portal-api","--environment",environment]
        if limit is not None:
            args += ["--limit",str(limit)]
        args += list(extra)
        return subprocess.run(args,capture_output=True,text=True,input=json.dumps({"sql":sql,"params":params or {}}),timeout=15)

    def test_dynamic_join_cte_and_aggregation(self):
        res=self.cli("WITH x AS (SELECT status FROM applications WHERE app_id=:request) "
                     "SELECT label, count(*) FROM x JOIN status_labels USING(status) GROUP BY label",{"request":"A-1"})
        self.assertEqual(res.returncode,0,res.stderr)
        result=json.loads(res.stdout)
        self.assertEqual(result["rows"],[["Waiting",1]])
        self.assertEqual(result["tables_read"],["applications","status_labels"])
        self.assertEqual(result["snapshot_sha256"],hashlib.sha256(self.db.read_bytes()).hexdigest())
        self.assertIsNone(result["snapshot_captured_at"])
        self.assertNotIn("never-output",res.stdout)

    def test_dynamic_count_and_result_cap(self):
        count=self.cli("SELECT count(*) FROM applications")
        self.assertEqual(count.returncode,0,count.stderr)
        self.assertEqual(json.loads(count.stdout)["rows"],[[2]])
        result=json.loads(self.cli("SELECT app_id FROM applications ORDER BY app_id",limit=1).stdout)
        self.assertEqual(result["rows"],[["A-1"]])
        self.assertTrue(result["truncated"])
        projected=json.loads(self.cli("SELECT * FROM applications").stdout)
        self.assertEqual(projected["columns"],["app_id","status"])


    def test_statements_and_scope_rejected_without_database_changes(self):
        digest=hashlib.sha256(self.db.read_bytes()).hexdigest()
        for sql in ("UPDATE applications SET status='COMPLETE'", "CREATE TABLE extra (x int)",
                    "WITH x AS (SELECT status FROM applications) DELETE FROM applications",
                    "SELECT status FROM applications; SELECT label FROM status_labels",
                    "PRAGMA table_info(applications)", "SELECT private_text FROM applications",
                    "SELECT count(*) FROM out_of_scope", "SELECT sql FROM sqlite_schema",
                    "SELECT a.status FROM applications a JOIN status_labels b USING(private_text)",
                    "SELECT status FROM applications FOR UPDATE"):
            with self.subTest(sql=sql):
                p=self.cli(sql)
                self.assertEqual(p.returncode,2,p.stderr)
                self.assertEqual(p.stdout,"")
                self.assertNotIn("never-output",p.stderr)
        self.assertEqual(hashlib.sha256(self.db.read_bytes()).hexdigest(),digest)

    def test_schema_scope_and_unconfigured_environment(self):
        res=self.cli(command="describe-db")
        self.assertEqual(res.returncode,0,res.stderr)
        self.assertNotIn("requests.sqlite",res.stdout)
        self.assertNotIn("out_of_scope",res.stdout)
        self.assertIn("outside configured access",self.cli("SELECT status FROM applications",system="ledger").stderr)
        self.assertIn("No database registered",self.cli("SELECT status FROM applications",environment="production").stderr)
        self.assertFalse((self.logs/"database-audit").exists())

    def test_audit_contains_scope_not_parameters_or_results(self):
        p=self.cli("SELECT status FROM applications WHERE app_id=:request",{"request":"A-1"})
        self.assertEqual(p.returncode,0,p.stderr)
        q=json.loads(p.stdout)["query_id"]
        receipt=self.logs/"database-audit"/(q+".finished.json")
        self.assertEqual(receipt.stat().st_mode & 0o777,0o600)
        self.assertEqual(json.loads(receipt.read_text())["rows_returned"],1)
        for token in ("A-1","PENDING","SELECT"):
            self.assertNotIn(token,receipt.read_text())
        self.cli("SELECT private_text FROM applications")
        self.assertEqual(sorted(json.loads(p.read_text())["status"] for p in receipt.parent.glob("*.finished.json")),
                         ["database_read","rejected"])

    def test_snapshot_files_fail_closed(self):
        self.db.chmod(0o644)
        self.assertIn("owner-only SQLite snapshot",self.cli("SELECT status FROM applications").stderr)
        self.db.chmod(0o600)
        target=self.db.with_suffix(".other")
        self.db.rename(target)
        os.symlink(target,self.db)
        self.assertIn("owner-only SQLite snapshot",self.cli("SELECT status FROM applications").stderr)
        self.db.unlink()
        target.rename(self.db)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
        self.assertIn("not a live or WAL database",self.cli("SELECT status FROM applications").stderr)

    def test_log_evidence_and_db_observation_stay_separate(self):
        file=self.logs/"request-portal"/"portal-api"/"application.jsonl"
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps({"time":"2026-11-24T02:00:00Z","level":"ERROR","traceId":"trace-42",
                                   "errorCode":"RECORD_MISSING"})+"\n")
        file.chmod(0o600)
        log=subprocess.run([sys.executable,"-B",str(DIAG_CLI),"--config",str(self.config),
                            "search-logs","--system","request-portal","--application","portal-api","--source","application",
                            "--start","2026-11-24T02:00:00Z","--end","2026-11-24T02:15:00Z","--trace-id","trace-42"],
                           capture_output=True,text=True,timeout=10)
        self.assertEqual(log.returncode,0,log.stderr)
        event=json.loads(log.stdout)
        self.assertEqual(event["events"][0]["error_code"],"RECORD_MISSING")
        self.assertFalse(event["database_checked"])
        # The fixture's trusted correspondence supplies A-1 independently.
        db=json.loads(self.cli("SELECT status FROM applications WHERE app_id=:request",{"request":"A-1"}).stdout)
        self.assertEqual(db["rows"],[["PENDING"]])
        self.assertNotEqual(event["events"][0]["timestamp_utc"],db["observation_utc"])
        self.assertIsNone(db["snapshot_captured_at"])

    def test_long_query_is_interrupted(self):
        q=self.cli("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) "
                   "SELECT count(*) FROM n CROSS JOIN applications")
        self.assertEqual(q.returncode,2)
        self.assertIn("over execution budget",q.stderr)
        self.assertEqual(q.stdout,"")

    def test_discover_full_approved_snapshot_and_declared_relationships(self):
        spec = self.cfg["databases"]["portal-diagnostic-ro"]
        del spec["tables"]
        self.save()
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("CREATE TABLE PARENT(id INTEGER PRIMARY KEY); "
                             "CREATE TABLE CHILD(id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES PARENT);"
                             "INSERT INTO PARENT VALUES(5); INSERT INTO CHILD VALUES(2,5);")
        listing=json.loads(self.cli(command="describe-db").stdout)
        self.assertIn("CHILD",listing["tables"])
        child=json.loads(self.cli(command="describe-db",extra=("--table","child")).stdout)
        self.assertEqual(child["primary_key"],["id"])
        self.assertEqual(child["columns"][1]["type"],"INTEGER")
        self.assertIsNone(child["comment"])
        self.assertEqual(child["foreign_keys"],[{"columns":["parent_id"],"target_table":"PARENT","target_columns":["id"]}])
        result=json.loads(self.cli("SELECT PARENT.id FROM PARENT JOIN CHILD ON PARENT.id=CHILD.parent_id").stdout)
        self.assertEqual(result["rows"],[[5]])

    def test_metadata_respects_existing_column_scope(self):
        p=self.cli(command="describe-db",extra=("--table","applications"))
        self.assertEqual(p.returncode,0,p.stderr)
        out=json.loads(p.stdout)
        self.assertEqual(out["primary_key"],["app_id"])
        self.assertNotIn("private_text",p.stdout)
        self.assertNotIn("out_of_scope",p.stdout)

    def test_cross_application_config_rejected(self):
        self.cfg["databases"]["portal-diagnostic-ro"]["app"] = "unknown-app"
        self.save()
        self.assertIn("must reference a registered application", self.cli(command="describe-db").stderr)


if __name__ == "__main__":
    unittest.main()
