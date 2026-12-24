"""Synthetic logs in both formats, replayed by the real program against a temporary home folder."""
import datetime
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def at(minutes):
    return datetime.datetime.fromtimestamp(time.time() - 7200 + minutes * 60, datetime.timezone.utc).isoformat()


class Replay(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = pathlib.Path(os.path.realpath(temp.name))
        self.count = 0

    def claude(self, session, minutes, cwd, name="Bash", **given):
        self.count += 1
        path = self.home / ".claude/projects/p" / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as handle:
            handle.write(json.dumps({"timestamp": at(minutes), "sessionId": session, "cwd": cwd, "message": {"content": [
                {"type": "tool_use", "name": name, "id": f"t{self.count}", "input": given}]}}) + "\n")

    def codex(self, session, minutes, cwd, script):
        path = self.home / ".codex/sessions/2026" / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as handle:
            for kind, body in (("turn_context", {"cwd": cwd}),
                               ("response_item", {"type": "custom_tool_call", "name": "exec", "call_id": session, "input": script})):
                handle.write(json.dumps({"timestamp": at(minutes), "type": kind, "payload": body}) + "\n")

    def counts(self):
        done = subprocess.run([sys.executable, str(ROOT / "replay.py"), "--json"], capture_output=True, text=True,
                              env=dict(os.environ, HOME=str(self.home)))
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_a_running_session_is_protected_and_a_finished_one_is_not(self):
        self.claude("running", 0, "/w/shared/a", command="ls")
        self.claude("finished", 0, "/w/done", command="ls")
        self.claude("lead", 5, "/w", command="rm -rf /w/shared")
        self.claude("lead", 6, "/w", command="rm -rf /w/done")
        self.claude("running", 9, "/w/shared/a", command="ls")
        result = self.counts()
        self.assertEqual((result["counts"]["folder"], result["counts"]["finished"], result["counts"]["commands"]), (1, 1, 5))
        self.assertIn("/w/shared/a", result["hits"][0]["reason"])

    def test_an_edit_counts_as_use(self):
        self.claude("editor", 0, "/w", name="Write", file_path="/w/x/file.py")
        self.claude("lead", 5, "/w", command="rm -rf /w/x")
        self.claude("editor", 9, "/w", command="ls")
        result = self.counts()["counts"]
        self.assertEqual((result["folder"], result["edits"], result["commands"]), (1, 1, 2))

    def test_codex_script_calls_are_read(self):
        self.claude("running", 0, "/w/x", command="ls")
        self.codex("c", 5, "/w", 'text((await tools.exec_command({cmd:`cd /w && rm -rf "x"`, yield_time_ms: 5})).output)')
        self.claude("running", 9, "/w/x", command="ls")
        self.assertEqual(self.counts()["counts"]["folder"], 1)

    def test_a_folder_given_by_a_script_variable_is_unknown(self):
        self.claude("running", 0, "/w/x", command="ls")
        self.codex("c", 5, "/w", 'await tools.exec_command({cmd: "rm -rf x", workdir: place})')
        self.claude("running", 9, "/w/x", command="ls")
        self.assertEqual(self.counts()["counts"]["folder"], 0)

    def test_one_command_is_counted_once(self):
        self.claude("a", 0, "/dev/shm", command="git clone u a && git clone u b && git clone u c")
        with_ram = os.path.isdir("/dev/shm")
        counts = self.counts()["counts"]
        self.assertEqual((counts["commands"], counts["blocked"]), (1, int(with_ram)))

    def test_no_logs(self):
        done = subprocess.run([sys.executable, str(ROOT / "replay.py")], capture_output=True, text=True,
                              env=dict(os.environ, HOME=str(self.home)))
        self.assertEqual(done.returncode, 1)
        self.assertIn("No Claude Code or Codex", done.stderr)


if __name__ == "__main__":
    unittest.main()
