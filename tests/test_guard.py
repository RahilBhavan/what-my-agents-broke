"""Each incident the guard covers is reproduced here with real folders, processes and sockets in a temporary place."""
import contextlib
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import guard  # noqa: E402

LINUX = os.path.isdir("/proc/self")


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        self.state = os.path.join(self.base, "state")
        patch = mock.patch.object(guard, "STATE", self.state)
        patch.start()
        self.addCleanup(patch.stop)

    def folder(self, name):
        path = os.path.join(self.base, name)
        os.makedirs(path, exist_ok=True)
        return path

    def decide(self, command, session="mine", cwd=None, helper="", **options):
        return guard.decide(command, cwd or self.base, (session, helper), **options)


class SharedFolders(Case):
    """Incident 4: an agent deleted a parent folder that held another agent's live work."""

    def setUp(self):
        super().setUp()
        ram = mock.patch.object(guard.Machine, "ram_backed", return_value=None)     # the temporary folder may itself be in RAM
        ram.start()
        self.addCleanup(ram.stop)
        self.shared, self.other, self.mine = (self.folder(n) for n in ("shared", "shared/other", "shared/mine"))
        self.decide("ls", session="other", cwd=self.other)

    def test_deleting_the_parent_is_blocked(self):
        for command in (f"rm -rf {self.shared}", f"rm -r -f {self.shared}/", "cd shared/.. && rm -rf shared", "rm -rf shared/*",
                        f'D={self.shared}; rm -rf "$D"', f"bash -c 'rm -rf {self.shared}'", f"sudo rm -rf {self.shared}",
                        f"echo hi\nrm -rf {self.shared}", f"mv {self.shared} {self.base}/old", f"find {self.shared} -delete",
                        f"find {self.shared} -name 'oth*' -exec rm -rf {{}} +", f"git worktree remove --force {self.other}",
                        f"# now that we're done, clean up\nrm -rf {self.shared}", f"export D={self.shared}; rm -rf $D",
                        f"sudo -u root rm -rf {self.shared}", f"timeout -s KILL 5 rm -rf {self.shared}", f"rm -rf -- {self.shared}", f"(( x = 1 << 3 ))\nrm -rf {self.shared}", f"echo $'it\\'s'\nrm -rf {self.shared}",
                        f"for d in {self.shared} x; do rm -rf \"$d\"; done", f"if true; then rm -rf {self.shared}; fi",
                        f"mkdir -p {self.base}/x && mv -t {self.base}/x {self.shared}", f"find {self.shared} -mindepth 1 -execdir rm -rf {{}} +",
                        "rm -rf $PWD/shared", 'x=$(rm -rf shared)'):
            self.assertIn(self.other, self.decide(command) or "", command)

    def test_ordinary_work_is_allowed(self):
        for command in (f"rm -rf {self.mine}", f"rm {self.shared}/file.txt", f"ls {self.shared}", f"rm -rf {self.base}/missing",
                        f"find {self.shared} -name __pycache__ -exec rm -rf {{}} +", f"echo 'rm -rf {self.shared}'",
                        f"cat <<'EOF' > notes\nrm -rf {self.shared}\nEOF", f"git commit -m 'rm -rf {self.shared}'",
                        f"ls # rm -rf {self.shared}", f"cat <<\\END-IT\nrm -rf {self.shared}\nEND-IT", "cd shared/mine && rm -rf ../mine",
                        f"(cd {self.other} && ls); rm -rf mine", f"find {self.shared} -type f -mtime +30 -delete",
                        f"mv {self.mine} {self.shared}/renamed", f"mv -t {self.shared} {self.mine}",
                        f"D={self.shared}; rm -rf '$D'"):
            self.assertIsNone(self.decide(command), command)

    def test_folders_used_without_cd_are_protected(self):
        for name, command in (("a", "git clone https://example.com/a shared/a"), ("b", "git worktree add -b x shared/b"),
                              ("c", "git -C shared/c status")):
            folder = self.folder("lone-" + name)
            self.decide(command.replace("shared/", "lone-"), session="worker-" + name)
            self.assertIn(folder, self.decide(f"rm -rf {folder}") or "", command)

    def test_a_helper_is_protected_from_its_lead_until_it_stops(self):
        folder = self.folder("helper-work")
        self.decide("ls", session="lead", helper="h1", cwd=folder)
        self.assertIn(folder, self.decide(f"rm -rf {folder}", session="lead") or "")
        self.assertIn(folder, self.decide(f"rm -rf {folder}", session="lead", helper="h2") or "")
        guard.answer({"hook_event_name": "SubagentStop", "session_id": "lead"})                     # says nothing about which
        self.assertIn(folder, self.decide(f"rm -rf {folder}", session="lead") or "")
        guard.answer({"hook_event_name": "SubagentStop", "session_id": "lead", "agent_id": "h1"})
        self.assertIsNone(self.decide(f"rm -rf {folder}", session="lead"))

    def test_the_end_of_a_session_ends_protection(self):
        guard.answer({"hook_event_name": "SessionEnd", "session_id": "other", "reason": "clear"})
        self.assertIsNone(self.decide(f"rm -rf {self.shared}"))

    def test_the_same_session_may_delete_its_own_folder(self):
        self.assertIsNone(self.decide(f"rm -rf {self.shared}", session="other"))

    def test_a_folder_stops_being_protected_when_the_agent_has_ended(self):
        with open(guard.state_file("other")) as handle:
            state = json.load(handle)
        done = subprocess.Popen(["true"])
        done.wait()
        guard.write_state(guard.state_file("other"), dict(state, agent=[done.pid, "0"]))
        self.assertIsNone(self.decide(f"rm -rf {self.shared}"))

    def test_protection_ends_after_a_day(self):
        self.assertIsNone(self.decide(f"rm -rf {self.shared}", now=time.time() + 25 * 3600))

    def test_release(self):
        with contextlib.redirect_stdout(None):
            guard.release(self.shared)
        self.assertIsNone(self.decide(f"rm -rf {self.shared}"))


class LiveFolders(Case):
    """Incident 11: a clean-up moved a folder that held a live socket."""

    @unittest.skipUnless(LINUX, "reads /proc")
    def test_live_socket_blocks_and_a_dead_one_does_not(self):
        folder = self.folder("run")
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(os.path.join(folder, "s"))
        server.listen()
        self.assertIn("socket", self.decide(f"mv {folder} {self.base}/archive"))
        server.close()
        self.assertIsNone(self.decide(f"mv {folder} {self.base}/archive"))

    @unittest.skipUnless(LINUX, "reads /proc")
    def test_a_socket_opened_by_relative_path_is_seen(self):
        folder = self.folder("run")
        code = "import socket,time; s=socket.socket(socket.AF_UNIX); s.bind('rel.sock'); s.listen(); print('up', flush=True); time.sleep(30)"
        program = subprocess.Popen([sys.executable, "-c", code], cwd=folder, stdout=subprocess.PIPE)
        self.addCleanup(program.stdout.close)
        self.addCleanup(program.wait)
        self.addCleanup(program.kill)
        program.stdout.readline()
        self.assertIn("rel.sock", self.decide(f"mv {folder} {self.base}/archive"))

    @unittest.skipUnless(LINUX, "reads /proc")
    def test_a_program_started_by_someone_else_blocks(self):
        folder = self.folder("service")
        program = subprocess.Popen(["sleep", "30"], cwd=folder)
        self.addCleanup(program.wait)
        self.addCleanup(program.kill)
        with mock.patch.object(guard, "agent_process", return_value=[2 ** 30, None]):
            self.assertIn("sleep", self.decide(f"rm -rf {folder}"))


class RamDisk(Case):
    """Incident 2: clones and installs went to /tmp, which was RAM."""

    def setUp(self):
        super().setUp()
        self.ram, self.disk = self.folder("ram"), self.folder("disk")
        patch = mock.patch.object(guard.Machine, "ram_backed", lambda _, p: self.ram if guard.inside(os.path.realpath(p), self.ram) else None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_heavy_writes_are_blocked(self):
        for command in ("git clone https://example.com/a ram/a", "git clone --depth 1 -b main https://example.com/a ram/a",
                        "cd ram && git clone https://example.com/a", "cd ram && npm install", "npm --prefix ram ci",
                        "git worktree add -b fix ram/wt main", "git worktree add ram/wt -b fix", "python3 -m venv --prompt x ram/v",
                        "uv venv ram/v", "uv --directory ram sync", "cd ram && FOO=1 cargo build", "gh repo clone o/r ram/a",
                        "git clone \"$NOT_SET_REPO\" ram/a", "git clone https://example.com/a ram/a-$$", "cd ram && yarn",
                        "git clone https://example.com/a ram/$(date +%s)", "cd ram && npm run build", "x=$((1<<4))\ncd ram && npm i",
                        "cat <<< hello\ngit clone https://example.com/a ram/a", "cd ram # don't stop\nnpm install"):
            self.assertIn("RAM", self.decide(command) or "", command)

    def test_other_writes_are_allowed(self):
        for command in ("git clone https://example.com/a disk/a", "git clone https://example.com/ram", "cp notes.txt ram/",
                        "cd ram && ls", "npm install", "git -C ram status", "(cd ram && ls); npm install", "pushd ram; ls; popd; npm install",
                        "cd ram && npm install -g x", "cd ram && npm install --dry-run", "cd ram && yarn --version", "ls # git clone https://example.com/a ram/a", "git clone https://example.com/a $UNKNOWN_PLACE"):
            self.assertIsNone(self.decide(command), command)

    def test_only_large_copies_are_blocked(self):
        with open(os.path.join(self.disk, "big"), "wb") as handle:
            handle.write(os.urandom(3_000_000))
        with mock.patch.object(guard, "COPY_MB", 2):
            self.assertIn("RAM", self.decide("cp -r disk ram/copy"))
            self.assertIn("RAM", self.decide("rsync -a --exclude x disk ram/"))
        self.assertIsNone(self.decide("cp -r disk ram/copy"))

    @unittest.skipUnless(LINUX and os.path.isdir("/dev/shm"), "needs a RAM disk")
    def test_a_real_ram_disk_is_recognised(self):
        mock.patch.stopall()
        self.assertEqual(guard.Machine().ram_backed("/dev/shm/a/b"), "/dev/shm")
        self.assertIsNone(guard.Machine().ram_backed("/"))


class Volumes(Case):
    """Incident 7: removing containers without -v left their anonymous volumes on disk."""

    def test_only_containers_with_anonymous_volumes_are_blocked(self):
        tools = self.folder("bin")
        script = os.path.join(tools, "docker")
        with open(script, "w") as handle:
            handle.write("#!/bin/sh\ncase \"$*\" in *job*) echo 'volume %s';; *ps*) echo job;; *) echo 'volume data'; echo 'bind ';; esac\n" % ("a" * 64))
        os.chmod(script, 0o755)
        with mock.patch.dict(os.environ, PATH=tools + os.pathsep + os.environ["PATH"]):
            self.assertIn("rm -v", self.decide("docker rm -f job"))
            self.assertIn("rm -v", self.decide("docker container rm job"))
            self.assertIn("rm -v", self.decide("docker rm -f $(docker ps -aq)"))
            self.assertIn("rm -v", self.decide("docker ps -aq | xargs docker rm -f"))
            for command in ("docker rm -fv job", "docker rm --volumes job", "docker rm -f web", "docker ps", "docker volume rm job", 'docker rm -f "$NOT_SET_NAME"', "docker rm -f test-$$",
                            "id=$(docker run -d web); docker rm -f $id"):
                self.assertIsNone(self.decide(command), command)


class Hook(Case):
    def hook(self, text):
        return subprocess.run([sys.executable, str(ROOT / "guard.py")], input=text, capture_output=True, text=True,
                              env=dict(os.environ, AGENT_GUARD_STATE=self.state))

    def event(self, session, command, cwd):
        return json.dumps({"session_id": session, "cwd": cwd, "tool_name": "Bash", "hook_event_name": "PreToolUse",
                           "tool_input": {"command": command}})

    def test_two_sessions_through_the_real_hook(self):
        other = self.folder("shared/other")
        self.assertEqual(self.hook(self.event("a", "ls", other)).returncode, 0)
        blocked = self.hook(self.event("b", "rm -rf shared", self.base))
        self.assertEqual(blocked.returncode, 2)
        self.assertIn(other, blocked.stderr)
        self.assertEqual(blocked.stdout, "")

    def test_a_file_edit_protects_its_folder(self):
        folder = self.folder("edited")
        edit = json.dumps({"session_id": "a", "cwd": self.base, "tool_name": "Edit", "tool_input": {"file_path": folder + "/x.py"}})
        self.assertEqual(self.hook(edit).returncode, 0)
        self.assertEqual(self.hook(self.event("b", "rm -rf edited", self.base)).returncode, 2)

    def test_bad_input_never_blocks(self):
        for text in ("", "not json", "[]", "{}", '{"tool_input": null}', self.event("a", "echo 'unbalanced", "/nowhere")):
            self.assertEqual(self.hook(text).returncode, 0, text)

    def test_parallel_hooks_lose_nothing(self):
        folders = [self.folder(f"p{n}") for n in range(12)]
        events = [subprocess.Popen([sys.executable, str(ROOT / "guard.py")], stdin=subprocess.PIPE, text=True,
                                   env=dict(os.environ, AGENT_GUARD_STATE=self.state)) for _ in folders]
        for program, folder in zip(events, folders):
            program.stdin.write(self.event("a", "ls", folder))
            program.stdin.close()
        for program in events:
            program.wait()
        self.assertEqual(set(guard.read_state(guard.state_file("a"))["folders"]), set(folders))

    def test_hooks_take_turns_with_the_records(self):
        os.makedirs(self.state, mode=0o700)
        with guard.locked():
            waiting = subprocess.Popen([sys.executable, str(ROOT / "guard.py")], stdin=subprocess.PIPE, text=True,
                                       env=dict(os.environ, AGENT_GUARD_STATE=self.state))
            waiting.stdin.write(self.event("a", "ls", self.base))
            waiting.stdin.close()
            time.sleep(0.5)
            self.assertFalse(os.path.exists(guard.state_file("a")))
        waiting.wait()
        self.assertTrue(os.path.exists(guard.state_file("a")))

    def hook_state(self, number):
        os.makedirs(self.state, mode=0o700, exist_ok=True)
        guard.write_state(guard.state_file(f"s{number}"), {"agent": None, "folders": {f"/elsewhere/{number}": time.time()}})

    def test_the_time_limit_cannot_be_swallowed(self):
        def slow(*_):
            while True:
                with contextlib.suppress(Exception):
                    time.sleep(0.01)
        with mock.patch.object(guard, "LIMIT_S", 0.2), mock.patch.object(guard, "answer", slow), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")):
            begun = time.monotonic()
            guard.main([])
        self.assertLess(time.monotonic() - begun, 2)

    def test_doubling_variables_stay_small(self):
        begun = time.monotonic()
        self.decide('a="' + "y" * 1000 + '"; ' + 'a="$a$a"; ' * 30 + "rm -rf $a")
        self.assertLess(time.monotonic() - begun, 2)

    def test_many_targets_are_checked_quickly(self):
        for n in range(1000):
            os.makedirs(os.path.join(self.base, f"many/{n}"))
        for n in range(200):
            self.hook_state(n)
        self.hook(self.event("a", "ls", self.folder("many/999")))
        begun = time.monotonic()
        self.assertEqual(self.hook(self.event("b", "rm -rf many/*", self.base)).returncode, 2)
        self.assertLess(time.monotonic() - begun, 4)

    def test_a_missing_guard_does_not_block(self):
        text = subprocess.run([sys.executable, str(ROOT / "guard.py"), "config", "claude"], capture_output=True, text=True).stdout
        line = json.loads(text[text.index("{"):])["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        gone = line.replace(str(ROOT / "guard.py"), self.base + "/gone/guard.py")
        self.assertNotEqual(gone, line)
        self.assertEqual(subprocess.run(["sh", "-c", gone], input="{}", text=True).returncode, 0)

    def test_state_is_private(self):
        self.hook(self.event("a", "ls", self.base))
        self.assertEqual(os.stat(self.state).st_mode & 0o077, 0)

    def test_config_is_valid_json(self):
        for tool in ("claude", "codex"):
            text = subprocess.run([sys.executable, str(ROOT / "guard.py"), "config", tool], capture_output=True, text=True).stdout
            entry = json.loads(text[text.index("{"):])["hooks"]["PreToolUse"][0]
            self.assertTrue(entry["matcher"].startswith("Bash"))
            self.assertIn("guard.py", entry["hooks"][0]["command"])


if __name__ == "__main__":
    unittest.main()
