import io
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".agents/skills/knowledge-log-analysis/scripts"))
from runtime import database_query as db
from runtime import oceanbase_oracle_query as ob
from runtime import oracle_query as ora


class Database(unittest.TestCase):
    def test_engines(self):
        base = dict(
            system="sys",
            application="api",
            environment="uat",
            username="reader",
            host="db.test",
            password="fixture",
        )
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            db.validate({"db": dict(base, engine="sqlite_snapshot")})
        sid = dict(base, engine="oracle19c", sid="TEST")
        with self.assertRaises(ValueError):
            ora.validate(dict(sid, service_name="other"))
        driver = Mock()
        driver.connect.return_value.version = "19.2"
        with patch.dict(sys.modules, {"oracledb": driver}), patch.object(ora.ssl, "create_default_context"):
            for protocol, port in [("tcp", 1521), ("tcps", 2484)]:
                ora.open_session(dict(sid, protocol=protocol))
                opts = driver.connect.call_args.kwargs
                self.assertEqual((opts["port"], opts["sid"]), (port, "TEST"))
                self.assertEqual("ssl_context" in opts, protocol == "tcps")
        spec = dict(base, engine="oceanbase_oracle", username="reader@tenant#cluster")
        ob.validate(spec)
        with self.assertRaises(ValueError):
            ob.validate(dict(spec, username="sys@tenant"))
        with patch.dict(sys.modules, {"pymysql": driver}):
            conn, _ = ob.open_ob(spec)
            self.assertTrue(driver.connect.call_args.kwargs["client_flag"] & (1 << 27))
            self.assertFalse(driver.connect.call_args.kwargs["client_flag"] & (1 << 16))
            conn.close()
        with patch.dict(sys.modules, {"oracledb": driver}):
            conn, _ = ob.open_ob(dict(spec, driver="oracledb_thick", lib_dir="lib", service_name="demo"))
            driver.init_oracle_client.assert_called_once_with(lib_dir="lib")
            conn.close()

    def test_request(self):
        for body in (
            b'{"sql":"DELETE FROM t"}',
            b'{"sql":"SELECT 1","sql":"SELECT 2"}',
            b'{"sql":"SELECT 1","params":{"a":[]}}',
        ):
            with self.assertRaises(ValueError):
                db.request(io.BytesIO(body))
