import gzip
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

scripts = Path(__file__).resolve().parents[1] / ".agents/skills/knowledge-log-analysis/scripts"
sys.path.insert(0, str(scripts))
from runtime import log_search as logs


def load_tests(loader, tests, pattern):
    spec = importlib.util.spec_from_file_location("cli_tests", scripts / "tests/test_diagnostics.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tests.addTests(loader.loadTestsFromModule(module))
    return tests


class Search(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "Linux shell templates")
    def test_real_shell(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            s = dict(log_dir=tmp, encoding="utf-8", file_globs=["*.log*"])
            keyword = "-编号 ' $(echo test); *"
            raw = ("before\n" + keyword + "\nafter\n").encode()
            for name in ["a.log", "a.log.gz"]:
                (Path(tmp) / name).write_bytes(gzip.compress(raw) if name.endswith(".gz") else raw)
                args = dict(keyword=keyword, mode="fixed", ignore_case=False, before_lines=1, after_lines=1)
                cmd = logs.read_command(s, name, "search-logs", args, 1)
                self.assertIn("2:" + keyword, subprocess.check_output(["sh", "-c", cmd]).decode())
                cmd = logs.read_command(s, name, "read-log-lines", dict(start_line=None, tail_lines=1), 0)
                self.assertEqual(subprocess.check_output(["sh", "-c", cmd]), b"after\n")
            # Verify files() listing command executes cleanly against a real POSIX shell (no fake mock).
            real_ssh = Mock()
            def real_exec(shell_cmd, timeout=5):
                proc = subprocess.run(["sh", "-c", shell_cmd], capture_output=True, check=False)
                chan = Mock()
                buf = [proc.stdout]
                chan.recv.side_effect = lambda n: buf.pop(0) if buf else b""
                chan.exit_status_ready.return_value = True
                chan.recv_exit_status.return_value = proc.returncode
                return None, Mock(channel=chan), None
            real_ssh.exec_command.side_effect = real_exec
            listed = logs.files(real_ssh, {**s, "command_timeout": 5}, "*.log*")
            self.assertEqual({item["file"] for item in listed}, {"a.log", "a.log.gz"})

    def test_cap(self):
        ssh = Mock()
        channel = Mock()
        channel.recv.side_effect = lambda n: b"x" * n
        ssh.exec_command.return_value = None, Mock(channel=channel), None
        raw, cut = logs.command(ssh, {"command_timeout": 2}, "test", logs.MAX_NODE)
        self.assertEqual(len(raw), logs.MAX_NODE)
        self.assertTrue(cut)
        channel.close.assert_called_once()
