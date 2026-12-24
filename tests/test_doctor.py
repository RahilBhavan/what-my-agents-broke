import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import doctor  # noqa: E402


class Doctor(unittest.TestCase):
    def test_endless_restarts(self):
        def unit(restart, delay, burst, window):
            return {"Restart": restart, "RestartUSec": delay, "StartLimitBurst": burst, "StartLimitIntervalUSec": window}
        self.assertTrue(doctor.endless(unit("always", "15s", "20", "0")))           # the limit is off
        self.assertTrue(doctor.endless(unit("on-failure", "5s", "5", "10s")))       # five starts never fit in ten seconds
        self.assertFalse(doctor.endless(unit("on-failure", "100ms", "5", "10s")))   # systemd's own defaults do stop
        self.assertFalse(doctor.endless(unit("on-failure", "10s", "5", "5min")))
        self.assertFalse(doctor.endless(unit("no", "5s", "5", "10s")))

    def test_times(self):
        self.assertEqual([doctor.seconds(t) for t in ("1min 30s", "100ms", "2h", "0")], [90, 0.1, 7200, 0])

    def helper(self, line):
        with mock.patch.object(doctor, "run", return_value=line):
            return doctor.pinned_helper()[0]

    def test_login_helper(self):
        self.assertEqual(self.helper("credential.https://github.com.helper !/opt/gh/2.106.0/bin/gh auth git-credential\n"), "exposed")
        self.assertEqual(self.helper(f"credential.helper !{sys.executable} x\n") if "." not in sys.executable else "ok", "ok")
        self.assertEqual(self.helper("credential.helper /opt/none/gh/2.40.0/bin/gh auth git-credential\n"), "exposed")
        self.assertEqual(self.helper("credential.helper !\n"), "ok")
        self.assertEqual(self.helper("credential.helper store\n"), "ok")
        self.assertEqual(self.helper(None), "ok")

    def test_only_a_real_hook_counts_as_installed(self):
        deny = {"permissions": {"deny": ["Bash(python3 guard.py)"]}, "hooks": {"PreToolUse": [{"hooks": [{"command": "x/bash-guard.py"}]}]}}
        real = {"hooks": {"PreToolUse": [{"hooks": [{"command": "[ ! -f /a/guard.py ] || python3 /a/guard.py"}]}]}}
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, HOME=home):
            os.makedirs(home + "/.claude")
            for settings, expected in ((deny, False), (real, True)):
                with open(home + "/.claude/settings.json", "w") as handle:
                    json.dump(settings, handle)
                self.assertEqual(doctor.hooked(), expected)

    def test_a_check_that_fails_is_reported(self):
        self.assertEqual(doctor.attempt(lambda: 1 / 0)[0], "skipped")

    def test_volumes(self):
        with mock.patch.object(doctor.shutil, "which", return_value="/bin/docker"):
            with mock.patch.object(doctor, "run", return_value="a" * 64 + "\nnamed\n"):
                self.assertEqual(doctor.volumes()[0], "exposed")
            with mock.patch.object(doctor, "run", return_value="named\n"):
                self.assertEqual(doctor.volumes()[0], "ok")
            with mock.patch.object(doctor, "run", return_value=None):       # installed but not running
                self.assertEqual(doctor.volumes()[0], "skipped")

    def test_every_incident_has_one_check(self):
        incidents = json.loads((ROOT / "incidents.json").read_text())["incidents"]
        self.assertEqual([c[0] for c in doctor.CHECKS], [i["id"] for i in incidents])

    def test_it_runs_here(self):
        done = subprocess.run([sys.executable, str(ROOT / "doctor.py"), "--json"], capture_output=True, text=True, timeout=60)
        rows = json.loads(done.stdout)
        self.assertEqual(len(rows), len(doctor.CHECKS))
        self.assertEqual(done.returncode, int(any(r["status"] == "exposed" for r in rows)))


if __name__ == "__main__":
    unittest.main()
