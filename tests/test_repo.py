import json
import os
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "incidents.json").read_text())


def stale(folder, days="3"):
    return subprocess.run([str(ROOT / "fixes/stale_tmp.sh"), str(folder), days], capture_output=True, text=True)


def age(path, days):
    when = time.time() - days * 86400
    os.utime(path, (when, when))


class Log(unittest.TestCase):
    def test_generated_files_match_the_source(self):
        done = subprocess.run([sys.executable, str(ROOT / "build.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_entries_are_complete_and_in_order(self):
        rows = DATA["incidents"]
        self.assertEqual([r["id"] for r in rows], list(range(1, len(rows) + 1)))
        self.assertEqual([r["date"] for r in rows], sorted(r["date"] for r in rows))
        for r in rows:
            self.assertIn(r["enforcement"], DATA["enforcement_values"])
            for key in ("title", "what", "missed", "rule", "evidence", "agent_rule"):
                self.assertTrue(r[key].strip(), (r["id"], key))
            for name in r["fix"].split(", "):
                if re.fullmatch(r"[\w./-]+\.\w+", name):
                    self.assertTrue((ROOT / name).exists(), name)


class StaleTmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def folder(self, name, days, inner_days=None):
        path = self.root / name
        path.mkdir()
        (path / "file").write_text("x")
        age(path / "file", days if inner_days is None else inner_days)
        age(path, days)
        return path

    def test_lists_old_and_skips_recent(self):
        old = self.folder("old one", 10)
        self.folder("new", 0)
        self.folder("old folder, new file", 10, inner_days=0)
        self.assertEqual(stale(self.root).stdout.splitlines(), [str(old)])

    def test_skips_a_folder_holding_a_socket(self):
        path = self.folder("live", 10)
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(str(path / "s"))
        age(path / "s", 10)
        age(path, 10)
        self.assertEqual(stale(self.root).stdout, "")

    def test_skips_a_named_pipe_and_moves_nothing(self):
        path = self.folder("pipe", 10)
        os.mkfifo(path / "p")
        age(path / "p", 10)
        age(path, 10)
        kept = self.folder("old", 10)
        self.assertEqual(stale(self.root).stdout.splitlines(), [str(kept)])
        self.assertTrue(kept.exists())

    def test_rejects_bad_input(self):
        self.assertEqual(stale(self.root / "missing").returncode, 2)
        self.assertEqual(stale(self.root, "-1").returncode, 2)


class PortGuard(unittest.TestCase):
    def test_exits_75_when_the_port_is_taken(self):
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen()
            done = subprocess.run([sys.executable, str(ROOT / "fixes/port_guard.py"), str(held.getsockname()[1])],
                                  capture_output=True, text=True, timeout=10)
        self.assertEqual(done.returncode, 75)
        self.assertIn("already in use", done.stderr)


if __name__ == "__main__":
    unittest.main()
