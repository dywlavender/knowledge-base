"""Offline CLI integration with fake SSH transport and database drivers."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import diagnostics


class Diagnostics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "kb-env.json"
        self.config = json.loads((Path(__file__).resolve().parents[5] / "kb-env.example.json").read_text())

    def cli(self, *args, body=None, code=0):
        self.path.write_text(json.dumps(self.config))
        self.path.chmod(0o600)
        out, err = io.StringIO(), io.StringIO()
        argv = ["diag", "--env", str(self.path), args[0], "--application", "loan-api", *args[1:]]
        with (
            patch.object(sys, "argv", argv),
            patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(body).encode()))),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                diagnostics.main()
                status = 0
            except SystemExit as e:
                status = e.code
        self.assertEqual(status, code, err.getvalue())
        for private in (
            "your_ssh_password",
            "192.0.2.",
            "logreader",
            "LOAN_RO",
            "your_ob_password",
            "drivers/",
        ):
            self.assertNotIn(private, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if status != 2 else err.getvalue()

    def test_ssh_cli(self):
        ssh = Mock()

        def execute(cmd, timeout):
            if "find " in cmd:
                raw = b"1 12 old.log.gz\0" + b"3 18 app.log\0" + b"4 99 private.txt\0"
            elif "grep " in cmd:
                raw = b"1:LOAN202601 /api/v1/a password=secret123\n2-Authorization: Bearer token123\n3- at com.app.Call\n"
            else:
                raw = b"stack\n"
            c = Mock()
            c.recv.side_effect = io.BytesIO(raw).read
            c.recv_exit_status.return_value = 0
            return None, SimpleNamespace(channel=c), None

        ssh.exec_command.side_effect = execute

        def connect(**kwargs):
            if kwargs["hostname"].endswith(".12"):
                raise TimeoutError("your_ssh_password")

        ssh.connect.side_effect = connect
        driver = Mock()
        driver.SSHClient.return_value = ssh
        with patch.dict(sys.modules, {"paramiko": driver}):
            self.assertEqual(len(self.cli("list-log-sources", "--environment", "uat")["sources"]), 2)
            node = ["--source", "uat-node1"]
            files = self.cli("list-log-files", *node, "--file-pattern", "*")["sources"][0]["files"]
            self.assertEqual([f["file"] for f in files], ["app.log", "old.log.gz"])
            self.assertTrue(files[1]["gzip"])
            res = self.cli(
                "search-logs",
                *node,
                "--source",
                "uat-node2",
                "--keyword",
                "LOAN202601",
                "--max-files",
                "1",
                code=1,
            )
            self.assertTrue(res["sources"][1]["command_timed_out"])
            hit = res["sources"][0]["matches"][0]
            self.assertEqual(hit["line"], 1)
            self.assertIn("LOAN202601 /api/v1/a", hit["text"])
            self.assertIn("com.app.Call", str(hit))
            self.assertNotIn("123", str(hit))
            res = self.cli(
                "read-log-lines", *node, "--file", "old.log.gz", "--start-line", "3", "--line-count", "2"
            )
            self.assertEqual(res["sources"][0]["lines"], ["stack"])
            self.assertIn("gzip -dc", ssh.exec_command.call_args.args[0])
            self.assertFalse(ssh.connect.call_args.kwargs["allow_agent"])
            for arg in ("../a.log", "x;echo", "other.txt"):
                self.cli("read-log-lines", *node, "--file", arg, code=2)
            self.cli("search-logs", *node, "--keyword", "bad\nline", code=2)
            self.cli("search-logs", *node, "--keyword", "(x+)+", "--mode", "regex", code=2)

    def test_live_adapters(self):
        for engine, env in (("oracledb", "uat"), ("pymysql", "sita"), ("jaydebeapi", "sita")):
            driver = Mock()
            driver.Error = Exception
            raw = driver.connect.return_value
            raw.version = "19.5"
            cur = raw.cursor.return_value
            del cur.ob_execute
            jdbc = engine == "jaydebeapi"

            if jdbc:
                self.config["databases"]["loan-sit-ob"].update(
                    driver="jaydebeapi", jdbc_jar="drivers/test.jar"
                )

            def execute(sql, params=None, **kw):
                upper = sql.upper()
                if "ALL_OBJECTS" in upper:
                    cur.fetchmany.return_value = [("APP", "ORDERS", "TABLE")]
                elif "ALL_TAB_COLUMNS" in upper:
                    cur.fetchmany.return_value = [("ID", "NUMBER", 18, 0, 0, None, "N", "单号", 22, None)]
                elif "ALL_TAB_COMMENTS" in upper:
                    cur.fetchmany.return_value = [("订单",)]
                elif "ALL_CONSTRAINTS" in upper:
                    cur.fetchmany.return_value = []
                else:
                    cur.fetchmany.return_value = [(7,)]
                    cur.description = (
                        [("ID",)]
                        if env == "sita"
                        else [SimpleNamespace(name="ID", type_code=SimpleNamespace(name="DB_TYPE_NUMBER"))]
                    )
                    cur._rs.getMetaData.return_value.getColumnTypeName.return_value = "NUMBER"

            cur.execute.side_effect = execute
            with patch.dict(sys.modules, {engine: driver}):
                scope = ["--environment", env]
                desc = self.cli("describe-db", *scope, "--schema", "APP", "--table", "ORDERS")
                self.assertEqual(desc["columns"][0]["comment"], "单号")
                payload = {"sql": "SELECT ID FROM APP.ORDERS WHERE ID=:id OR ID=:id", "params": {"id": 7}}
                res = self.cli("query-db", *scope, body=payload)
                self.assertEqual(res["rows"], [[7]])
                self.assertEqual(cur.execute.call_args_list[0].args[0], "SET TRANSACTION READ ONLY")
                if engine == "pymysql":
                    sql, values = cur.execute.call_args.args
                    self.assertEqual((sql.count("%(id)s"), values), (2, {"id": 7}))
                    raw.rollback.assert_called()
                elif jdbc:
                    sql, values = cur.execute.call_args.args
                    self.assertEqual((sql.count("?"), values), (2, [7, 7]))
                    self.assertNotIn("ORACLE_MAINTAINED", str(cur.execute.call_args_list))
                    raw.rollback.assert_called()
                    cur.execute.side_effect = RuntimeError("your_ob_password")
                    self.cli("query-db", *scope, body=payload, code=2)
                else:
                    self.assertEqual(driver.connect.call_args.kwargs["port"], 1521)
                raw.close.assert_called()
        self.assertEqual(len(list(self.path.parent.rglob("*.finished.json"))), 4)
