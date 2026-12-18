import io
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

BASE = Path(__file__).resolve().parents[1]
DIAG_SCRIPTS = BASE / ".agents/skills/knowledge-log-analysis/scripts"
if str(DIAG_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(DIAG_SCRIPTS))

from runtime import oracle_query as adapter


class DriverError(Exception):
    pass


class DriverSession:
    version = "19.0.0.0.0"

    def __init__(self):
        self.commands = []
        self.closed = False
        self.call_timeout = 0

    def cursor(self):
        return DriverCursor(self)

    def close(self):
        self.closed = True


class DriverCursor:
    def __init__(self, connection):
        self.connection = connection

    def close(self):
        pass

    def execute(self, sql, params=None, **opts):
        self.connection.commands.append((sql, params, opts))
        self.rows = []
        if sql == adapter.OBJECTS:
            data = [("APP", "APPLICATIONS", "TABLE"), ("APP","STATUS_LABELS","VIEW")]
            self.rows = [r for r in data if (not params["owner"] or r[0]==params["owner"]) and (not params["obj"] or r[1]==params["obj"])]
        elif sql == adapter.COLUMNS:
            self.rows = [("APP_ID","NUMBER",18,0,0,None,"N","申请号",22,None)]
        elif sql == adapter.COMMENTS:
            self.rows = [("申请",)]
        elif sql == adapter.KEYS:
            self.rows = [("PK","P","ENABLED","VALIDATED",1,"APP_ID",None,None,None),
                         ("FK","R","ENABLED","VALIDATED",1,"STATUS","APP","STATUS_LABELS","STATUS"),
                         ("HIDDEN","R","ENABLED","VALIDATED",1,"OTHER_ID","OTHER","PRIVATE_TABLE","KEY")]
        elif sql.startswith(("WITH ", "SELECT ")):
            self.description=[SimpleNamespace(name="TOTAL",type_code=SimpleNamespace(name="DB_TYPE_NUMBER"))]
            self.rows=[(Decimal("123456789012345678.01"),),(Decimal("0"),)]

    def fetchmany(self, n):
        return self.rows[:n]


class OracleConnections(unittest.TestCase):
    def test_registered_endpoint_uses_thin_tcps_and_reports_driver_codes(self):
        config = json.loads((Path(__file__).resolve().parents[1] / "kb-env.example.json").read_text())
        spec = config["databases"]["loan-uat-oracle"]
        del spec["password"]
        spec.update(protocol="tcps",password_env="KB_TEST_PASS",ca_file_env="KB_TEST_CA",port=2484)
        driver = Mock(Error=DriverError)
        driver.is_thin_mode.return_value = True
        session = DriverSession()
        driver.connect.return_value = session
        environment = {spec["password_env"]: "fixture-only", spec["ca_file_env"]: "/fixture/ca.pem"}
        with patch.dict("sys.modules", {"oracledb": driver}), patch.dict("os.environ", environment), \
                patch.object(adapter.ssl, "create_default_context") as trust:
            self.assertIs(adapter.open_session(spec)[0], session)
            trust.assert_called_once_with(cafile="/fixture/ca.pem")
            params = driver.connect.call_args.kwargs
            self.assertEqual((params["host"], params["service_name"], params["port"]),
                             (spec["host"], spec["service_name"], spec["port"]))
            self.assertEqual((params["protocol"], params["ssl_server_dn_match"], params["ssl_context"]),
                             ("tcps", True, trust.return_value))
            session.version = "21.0.0.0.0"
            with self.assertRaisesRegex(ValueError, "not Oracle 19c"):
                adapter.open_session(spec)
            self.assertTrue(session.closed)
            driver.connect.side_effect = DriverError(SimpleNamespace(full_code="ORA-01017", message="private driver detail"))
            with self.assertRaisesRegex(ValueError, "ORA-01017") as rejection:
                adapter.open_session(spec)
            self.assertNotIn("private driver detail", str(rejection.exception))
            driver.is_thin_mode.return_value = False
            with self.assertRaisesRegex(ValueError, "Thin mode"):
                adapter.open_session(spec)

    def test_inline_password_and_ca_file_work_without_env_vars(self):
        spec = dict(
            engine="oracle19c", system="demo", application="portal", environment="test",
            host="db.example.test", service_name="pdbtest", username="APP_READER",
            protocol="tcps", password="inline-secret-pass", ca_file="/fixture/inline-ca.pem",
        )
        adapter.validate(spec)
        with self.assertRaises(ValueError):
            adapter.validate({**spec, "password_env": "KB_TEST_ONLY_PASSWORD"})
        with self.assertRaises(ValueError):
            adapter.validate({**spec, "ca_file_env": "KB_TEST_CA"})
        driver = Mock(Error=DriverError)
        driver.is_thin_mode.return_value = True
        session = DriverSession()
        driver.connect.return_value = session
        with patch.dict("sys.modules", {"oracledb": driver}), patch.dict("os.environ", {}, clear=True), \
                patch.object(adapter.ssl, "create_default_context") as trust:
            self.assertIs(adapter.open_session(spec)[0], session)
            trust.assert_called_once_with(cafile="/fixture/inline-ca.pem")
            self.assertEqual(driver.connect.call_args.kwargs["password"], "inline-secret-pass")


class OracleQuery(unittest.TestCase):
    def setUp(self):
        self.session = DriverSession()
        self.spec = dict(engine="oracle19c",system="demo",application="portal",environment="test",
                         host="db.example.test",service_name="pdbtest",username="APP_READER",password_env="KB_TEST_ONLY_PASSWORD")
        self.opened = patch.object(adapter,"open_session",return_value=(self.session,DriverError))
        self.open = self.opened.start()
        self.addCleanup(self.opened.stop)

    def test_data_dictionary_and_scope(self):
        out=adapter.describe(self.spec,"app","applications")
        self.assertEqual(self.session.commands[0][0],"SET TRANSACTION READ ONLY")
        self.assertEqual(out["comment"],"申请")
        self.assertEqual(out["columns"][0]["type"],"NUMBER")
        self.assertEqual(out["columns"][0]["precision"],18)
        self.assertEqual(out["columns"][0]["comment"],"申请号")
        by_name={row["name"]:row for row in out["keys"]}
        self.assertEqual(by_name["PK"]["columns"],["APP_ID"])
        self.assertEqual(by_name["FK"]["target"],{"schema":"APP","table":"STATUS_LABELS","columns":["STATUS"]})
        self.assertIsNone(by_name["HIDDEN"]["target"])
        self.assertNotIn("PRIVATE_TABLE",str(out))
        self.assertTrue(self.session.closed)

    def test_cte_and_bound_read_with_exact_decimal_and_truncation(self):
        out=adapter.read(self.spec,"WITH x AS (SELECT STATUS FROM APP.APPLICATIONS WHERE APP_ID=:id) "
                         "SELECT COUNT(*) FROM x JOIN APP.STATUS_LABELS USING (STATUS)",{"id":123},1)
        self.assertEqual(self.session.commands[0][0],"SET TRANSACTION READ ONLY")
        self.assertEqual(out["tables_read"],["APP.APPLICATIONS","APP.STATUS_LABELS"])
        self.assertEqual(self.session.commands[-1][1],{"id":123})
        self.assertEqual(out["rows"],[["123456789012345678.01"]])
        self.assertTrue(out["truncated"])
        self.assertEqual(out["evidence_kind"],"live_read_only")

    def test_documented_business_time_projection_preserves_offset_for_log_comparison(self):
        from datetime import datetime, timezone

        from runtime import database_query
        guide = BASE / ".agents/skills/knowledge-log-analysis/references/DATABASE-QUERY.md"
        example = next(line for line in guide.read_text().splitlines() if line.startswith('{"sql":"SELECT TO_CHAR(EVENT_TIME'))
        sql, params = database_query.request(io.BytesIO(example.encode()))
        self.assertEqual(params["fmt"], 'YYYY-MM-DD"T"HH24:MI:SS.FF6TZH:TZM')
        formatted = "2026-11-24T10:01:00.000000+08:00"

        class TimestampCursor(DriverCursor):
            def execute(self, statement, binds=None, **options):
                super().execute(statement, binds, **options)
                if options.get("fetch_decimals"):
                    self.description = [SimpleNamespace(name="EVENT_TIME_OFFSET",
                                                        type_code=SimpleNamespace(name="DB_TYPE_VARCHAR"))]
                    self.rows = [(formatted,)]

        with patch.object(self.session, "cursor", return_value=TimestampCursor(self.session)):
            result = adapter.read(self.spec, sql, params, 1)
        self.assertEqual(self.session.commands[-1][1], params)
        self.assertEqual(result["rows"], [[formatted]])
        self.assertEqual(datetime.fromisoformat(result["rows"][0][0]), datetime(2026,11,24,2,1,tzinfo=timezone.utc))

    def test_rejects_nonread_and_unapproved_syntax_before_connection(self):
        cases=("DELETE FROM APP.APPLICATIONS", "CREATE TABLE x (id NUMBER)",
               "SELECT STATUS FROM APP.APPLICATIONS FOR UPDATE", "SELECT STATUS FROM APP.APPLICATIONS; SELECT 1",
               "SELECT STATUS FROM APP.APPLICATIONS@remote", "SELECT APP.PKG.F(STATUS) FROM APP.APPLICATIONS",
               "SELECT STATUS FROM APP.APPLICATIONS /* comment */", "SELECT s.NEXTVAL FROM APP.APPLICATIONS",
               "WITH FUNCTION x RETURN NUMBER AS (SELECT 1) SELECT STATUS FROM APP.APPLICATIONS",
               "SELECT STATUS FROM APP.APPLICATIONS AS OF TIMESTAMP :t",
               "SELECT a.STATUS FROM APP.APPLICATIONS a, APP.STATUS_LABELS b")
        for sql in cases:
            with self.subTest(sql=sql), self.assertRaises(ValueError):
                adapter.read(self.spec,sql,{},1)
        self.open.assert_not_called()

    def test_ungranted_relation_never_reaches_query_execution(self):
        with self.assertRaisesRegex(ValueError,"outside this account"):
            adapter.read(self.spec,"SELECT STATUS FROM APP.APPLICATIONS WHERE EXISTS (SELECT ID FROM OTHER.PRIVATE_TABLE)",{},1)
        self.assertEqual([sql for sql,_,_ in self.session.commands],
                         ["SET TRANSACTION READ ONLY",adapter.OBJECTS,adapter.OBJECTS])
        self.assertTrue(self.session.closed)

    def test_rejects_unqualified_relation_and_bad_config(self):
        with self.assertRaisesRegex(ValueError,"OWNER.TABLE"):
            adapter.read(self.spec,"SELECT STATUS FROM APPLICATIONS",{},1)
        adapter.validate(self.spec)
        for change in ({"tables":{}},{"username":"SYSTEM"},{"host":"user:secret@host"},{"password_env":"bad-reference="}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                adapter.validate({**self.spec,**change})


    def test_project_commands_wire_scope_metadata_and_audit_without_logs(self):
        from diagnostics import Project

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            conf = root / "kb-env.json"
            db_spec = {k: v for k, v in self.spec.items() if k not in {"system", "application"}}
            db_spec["app"] = "portal"
            conf.write_text(
                json.dumps(
                    {
                        "system": "demo",
                        "apps": {"portal": {"path": "portal"}},
                        "logs": {"storage_dir": ".kb/logs"},
                        "databases": {"db-test": db_spec},
                    }
                )
            )
            conf.chmod(0o600)
            project = Project(conf)
            with self.assertRaisesRegex(ValueError,"No database registered"):
                project.describe_db("demo","portal","prod","APP","APPLICATIONS")
            self.open.assert_not_called()
            self.assertEqual(project.list_log_sources("demo","portal")["sources"],[])
            self.assertEqual(project.describe_db("demo","portal","test","APP","APPLICATIONS")["comment"],"申请")
            stdin=SimpleNamespace(buffer=io.BytesIO(b'{"sql":"SELECT COUNT(*) FROM APP.APPLICATIONS"}'))
            with patch("sys.stdin",stdin):
                result=project.query_db("demo","portal","test",1)
            self.assertEqual(result["scope"]["environment"],"test")
            audit=json.loads((project.storage["logs"]/"database-audit"/(result["query_id"]+".finished.json")).read_text())
            self.assertEqual(audit["tables_read"],["APP.APPLICATIONS"])
            self.assertNotIn("123456789",str(audit))
            self.assertNotIn("KB_TEST_ONLY_PASSWORD",str(audit))
