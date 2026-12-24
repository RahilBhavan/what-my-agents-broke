"""Each incident the guard covers is reproduced here with real folders, processes and sockets in a temporary place."""
import contextlib
import io
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gitwork  # noqa: E402
import machine  # noqa: E402
import rules  # noqa: E402

LINUX = os.path.isdir("/proc/self")


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = os.path.realpath(temp.name)
        self.state = os.path.join(self.base, "state")
        patch = mock.patch.object(machine, "STATE", self.state)
        patch.start()
        self.addCleanup(patch.stop)

    def folder(self, name):
        path = os.path.join(self.base, name)
        os.makedirs(path, exist_ok=True)
        return path

    def decide(self, command, session="mine", cwd=None, helper="", **options):
        return rules.decide(command, cwd or self.base, (session, helper), **options)


class SharedFolders(Case):
    """Incident 4: an agent deleted a parent folder that held another agent's live work."""

    def setUp(self):
        super().setUp()
        ram = mock.patch.object(rules.Machine, "ram_backed", return_value=None)     # the temporary folder may itself be in RAM
        ram.start()
        self.addCleanup(ram.stop)
        self.shared, self.other, self.mine = (self.folder(n) for n in ("shared", "shared/other", "shared/mine"))
        self.decide("ls", session="other", cwd=self.other)
        os.symlink(self.other, os.path.join(self.base, "link"))

    def test_deleting_the_parent_is_blocked(self):
        for command in (f"rm -rf {self.shared}", f"rm -r -f {self.shared}/", "cd shared/.. && rm -rf shared", "rm -rf shared/*",
                        f'D={self.shared}; rm -rf "$D"', f"bash -c 'rm -rf {self.shared}'", f"sudo rm -rf {self.shared}",
                        f"echo hi\nrm -rf {self.shared}", f"mv {self.shared} {self.base}/old", f"find {self.shared} -delete",
                        f"find {self.shared} -name 'oth*' -exec rm -rf {{}} +", f"git worktree remove --force {self.other}",
                        f"# now that we're done, clean up\nrm -rf {self.shared}", f"export D={self.shared}; rm -rf $D",
                        f"sudo -u root rm -rf {self.shared}", f"timeout -s KILL 5 rm -rf {self.shared}", f"rm -rf -- {self.shared}", f"(( x = 1 << 3 ))\nrm -rf {self.shared}", f"echo $'it\\'s'\nrm -rf {self.shared}",
                        f"for d in {self.shared} x; do rm -rf \"$d\"; done", f"if true; then rm -rf {self.shared}; fi",
                        f"mkdir -p {self.base}/x && mv -t {self.base}/x {self.shared}", f"find {self.shared} -mindepth 1 -execdir rm -rf {{}} +",
                        "rm -rf $PWD/shared", 'x=$(rm -rf shared)',
                        "rm -rf shared/{x,other}", "rm -rf {a,shared/{b,other}}", "rm --recursive shared", "bash <<EOF\nrm -rf shared\nEOF",
                        "cat <<EOF | sudo sh -s\nrm -rf shared\nEOF", f"mv --target-directory={self.base} {self.shared} x", "find shared -depth -delete",
                        "cd shared && find -delete", "find shared -type f -delete", "find shared -mtime +3 -delete", "find shared ! -name x -delete",
                        "find shared -type f -mtime -3 -delete", "find shared -type d -mtime +3 -delete", "find link/ -delete", "( (ls); rm -rf shared )",
                        "rm -rf shared>log", "rm -rf shared &>/dev/null", "rm -rf x#y shared", "env A=1 rm -rf shared", "env -i rm -rf shared", "sudo A=1 rm -rf shared",
                        "cd shared/mine && cd - && rm -rf shared", "cd -P shared/.. && rm -rf shared", f"cd $NOT_SET; rm -rf {self.shared}", "rm -rf \\\n shared",
                        "case x in a) rm -rf shared;; esac", "(cd shared/mine); rm -rf shared", "ls ); rm -rf shared", "rm -rf -- -x shared", "f() { rm -rf shared; }",
                        f"mv {self.shared} -t {self.base}/x", "for d in a shared; do echo $d; rm -rf $d; done", 'rm -rf "${PWD}/shared"', "xargs -n 1 rm -rf shared"):
            self.assertIn(self.other, self.decide(command) or "", command)

    def test_ordinary_work_is_allowed(self):
        for command in (f"rm -rf {self.mine}", f"rm {self.shared}/file.txt", f"ls {self.shared}", f"rm -rf {self.base}/missing",
                        f"find {self.shared} -name __pycache__ -exec rm -rf {{}} +", f"echo 'rm -rf {self.shared}'",
                        f"cat <<'EOF' > notes\nrm -rf {self.shared}\nEOF", f"git commit -m 'rm -rf {self.shared}'",
                        f"ls # rm -rf {self.shared}", f"cat <<\\END-IT\nrm -rf {self.shared}\nEND-IT", "cd shared/mine && rm -rf ../mine",
                        f"(cd {self.other} && ls); rm -rf mine", f"find {self.shared} -type f -mtime +30 -delete",
                        f"mv {self.mine} {self.shared}/renamed", f"mv -t {self.shared} {self.mine}",
                        f"D={self.shared}; rm -rf '$D'", "rm -rf link", "mv link link2", "rm -rf l*k", "find shared -type d -empty -delete",
                        "find shared -path '*/x/*' -delete", "find shared -exec ls {} +", "rm -rf 'shared/{other,x}'", "git worktree list", "mv shared/other",
                        "x=$(cat <<'EOF'\n1) rm -rf shared\nEOF\n)", "bash x.sh <<EOF\nrm -rf shared\nEOF", "rm shared", "cd $NOT_SET && rm -rf shared",
                        "find shared -name other -exec grep -l rm {} +", "rm -rf nothing > shared", "rm -rf nothing 2> shared", "bash -c", "for", "cd shared/mine; cd $NOT_SET; rm -rf .."):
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
        rules.answer({"hook_event_name": "SubagentStop", "session_id": "lead"})                     # says nothing about which
        self.assertIn(folder, self.decide(f"rm -rf {folder}", session="lead") or "")
        rules.answer({"hook_event_name": "SubagentStop", "session_id": "lead", "agent_id": "h1"})
        self.assertIsNone(self.decide(f"rm -rf {folder}", session="lead"))

    def test_the_end_of_a_session_ends_protection(self):
        rules.answer({"hook_event_name": "SessionEnd", "session_id": "other", "reason": "clear"})
        self.assertIsNone(self.decide(f"rm -rf {self.shared}"))

    def test_the_same_session_may_delete_its_own_folder(self):
        self.assertIsNone(self.decide(f"rm -rf {self.shared}", session="other"))

    def test_a_folder_stops_being_protected_when_the_agent_has_ended(self):
        with open(machine.state_file("other")) as handle:
            state = json.load(handle)
        done = subprocess.Popen(["true"])
        done.wait()
        machine.write_state(machine.state_file("other"), dict(state, agent=[done.pid, "0"]))
        self.assertIsNone(self.decide(f"rm -rf {self.shared}"))

    def test_protection_ends_after_a_day(self):
        self.assertIsNone(self.decide(f"rm -rf {self.shared}", now=time.time() + 25 * 3600))

    def test_release(self):
        with contextlib.redirect_stdout(None):
            rules.release(self.shared)
        self.assertIsNone(self.decide(f"rm -rf {self.shared}"))


class LiveFolders(Case):
    """Incident 11: a clean-up moved a folder that held a live socket."""

    @unittest.skipUnless(LINUX, "reads /proc")
    def test_live_socket_blocks_and_a_dead_one_does_not(self):
        folder = self.folder("run")
        server = socket.socket(socket.AF_UNIX)
        self.addCleanup(server.close)
        server.bind(os.path.join(folder, f"s{os.getpid()}"))
        server.listen()
        self.assertIn("socket", self.decide(f"mv {folder} {self.base}/archive"))
        server.close()
        time.sleep(0.05)        # the system can list a closed socket for a moment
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
        with mock.patch.object(machine, "agent_process", return_value=[2 ** 30, None]):
            self.assertIn("sleep", self.decide(f"rm -rf {folder}"))
        own = subprocess.Popen(["sleep", "30"], cwd=self.folder("mine"), env=dict(os.environ, CLAUDE_CODE_SESSION_ID="mine"))
        self.addCleanup(own.wait)
        self.addCleanup(own.kill)
        time.sleep(0.2)         # its environment can be read a moment after it starts
        with mock.patch.object(machine, "agent_process", return_value=[2 ** 30, None]):
            self.assertIsNone(self.decide(f"rm -rf {self.base}/mine"))


class RamDisk(Case):
    """Incident 2: clones and installs went to /tmp, which was RAM."""

    def setUp(self):
        super().setUp()
        self.ram, self.disk = self.folder("ram"), self.folder("disk")
        patch = mock.patch.object(rules.Machine, "ram_backed", lambda _, p: self.ram if rules.inside(os.path.realpath(p), self.ram) else None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_heavy_writes_are_blocked(self):
        for command in ("git clone https://example.com/a ram/a", "git clone --depth 1 -b main https://example.com/a ram/a",
                        "cd ram && git clone https://example.com/a", "cd ram && npm install", "npm --prefix ram ci",
                        "git worktree add -b fix ram/wt main", "git worktree add ram/wt -b fix", "python3 -m venv --prompt x ram/v",
                        "uv venv ram/v", "uv --directory ram sync", "cd ram && FOO=1 cargo build", "gh repo clone o/r ram/a",
                        "git clone \"$NOT_SET_REPO\" ram/a", "git clone https://example.com/a ram/a-$$", "cd ram && yarn",
                        "git clone https://example.com/a ram/$(date +%s)", "cd ram && npm run build", "x=$((1<<4))\ncd ram && npm i",
                        "cat <<< hello\ngit clone https://example.com/a ram/a", "cd ram # don't stop\nnpm install",
                        "virtualenv ram/v", "npm --prefix=ram i", "cd ram && pnpm run build:all", "git clone -- https://example.com/a ram/a"):
            self.assertIn("RAM", self.decide(command) or "", command)

    def test_other_writes_are_allowed(self):
        for command in ("git clone https://example.com/a disk/a", "git clone https://example.com/ram", "cp notes.txt ram/",
                        "cd ram && ls", "npm install", "git -C ram status", "(cd ram && ls); npm install", "pushd ram; ls; popd; npm install",
                        "cd ram && npm install -g x", "cd ram && npm install --dry-run", "cd ram && yarn --version", "ls # git clone https://example.com/a ram/a", "git clone https://example.com/a $UNKNOWN_PLACE",
                        "cd ram && npm run test", "cd ram && npm", "cd ram && uv run x", "cd ram && python3 -m http.server", "cd ram && git clone",
                        "cd ram && git worktree add", "cd ram && gh repo clone", "cd ram && gh repo view", "cd ram && python3 -m venv", "cd $NOT_SET && npm install",
                        "cd ram && cargo --version", "cd ram && npm ls install", "cd ram && yarn lint", "cd ram && npm test build", "cd ram && npm run", "cp -r disk"):
            self.assertIsNone(self.decide(command), command)

    def test_only_large_copies_are_blocked(self):
        with open(os.path.join(self.disk, "big"), "wb") as handle:
            handle.write(os.urandom(3_000_000))
        with mock.patch.object(rules, "COPY_MB", 2):
            self.assertIn("RAM", self.decide("cp -r disk ram/copy"))
            self.assertIn("RAM", self.decide("rsync -a --exclude x disk ram/"))
            self.assertIn("RAM", self.decide("cp --recursive disk ram/copy"))
            os.mkdir(os.path.join(self.ram, "in"))
            shutil.copy(os.path.join(self.disk, "big"), os.path.join(self.ram, "in"))
            for command in ("cp disk/big ram/", "cp -r ram/in ram/copy", "rsync -a disk host:ram/", "cp disk ram/copy", "cp -r disk disk2", "cp -r disk/big ram/x"):
                self.assertIsNone(self.decide(command), command)
        self.assertIsNone(self.decide("cp -r disk ram/copy"))

    @unittest.skipUnless(LINUX and os.path.isdir("/dev/shm"), "needs a RAM disk")
    def test_a_real_ram_disk_is_recognised(self):
        mock.patch.stopall()
        self.assertEqual(rules.Machine().ram_backed("/dev/shm/a/b"), "/dev/shm")
        self.assertIsNone(rules.Machine().ram_backed("/"))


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


class Processes(Case):
    """The same command, with a program started by this agent, another agent, a finished agent or the user."""

    def program(self, name, session=None, pid=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        env.update(session if isinstance(session, dict) else {"CLAUDE_CODE_SESSION_ID": session, "CLAUDE_PID": str(pid)} if session else {})
        path = os.path.join(self.base, name)
        if not os.path.exists(path):
            with open(path, "w") as handle:
                handle.write("import time\nprint('up', flush=True)\ntime.sleep(60)\n")
        program = subprocess.Popen([sys.executable, path], env=env, stdout=subprocess.PIPE)
        for step in (program.stdout.close, program.wait, program.kill):
            self.addCleanup(step)
        program.stdout.readline()
        return program

    def setUp(self):
        super().setUp()
        ended = subprocess.Popen(["true"])
        ended.wait()
        self.ended = ended.pid
        patch = mock.patch.object(machine, "agent_process", return_value=[2 ** 30, None])       # the agent is not above the test
        patch.start()
        self.addCleanup(patch.stop)

    def test_ownership_decides(self):
        cases = (("user.py", None, None, "you did not start"), ("other.py", "s2", os.getpid(), "another running agent"),
                 ("mine.py", "mine", os.getpid(), None), ("finished.py", "s3", self.ended, None))
        for name, session, pid, reason in cases:
            program = self.program(name, session, pid)
            for command in (f"kill {program.pid}", f"kill -9 {program.pid}", f"kill -s TERM {program.pid}", f"pkill -f {self.base}/{name}",
                            f"pkill -9 -f {self.base}/{name}", f"kill $(pgrep -f {self.base}/{name})", f"pgrep -f {self.base}/{name} | xargs kill -9",
                            f"P=$(pgrep -f {self.base}/{name}); kill $P", f"sudo kill {program.pid}"):
                answer = self.decide(command)
                self.assertIn(reason, answer or "", command) if reason else self.assertIsNone(answer, command)
            with open(os.path.join(self.folder("svc"), "x.pid"), "w") as handle:
                handle.write(f"{program.pid}\n")
            for command in (f"kill $(cat {self.base}/svc/x.pid)", "cd svc && kill $(cat x.pid)", f"pkill -e -f {self.base}/{name}", f"pkill -fe {self.base}/{name}",
                            f"kill $(< svc/x.pid)", f"kill $(head -1 svc/x.pid)", f"for p in $(pgrep -f {self.base}/{name}); do kill $p; done",
                            f"ps aux | grep {self.base}/{name} | grep -v grep | awk '{{print $2}}' | xargs kill",
                            f"kill $(ps aux | awk '/{name}/ {{print $2}}')", f"pgrep -f {self.base}/{name} | while read p; do kill $p; done",
                            f"pkill --signal KILL -f {self.base}/{name}", f"pkill -f -KILL {self.base}/{name}", f"kill -s 9 -- {program.pid}", f"kill -n 9 {program.pid}"):
                self.assertEqual(bool(self.decide(command)), bool(reason), command)

    def test_a_group_of_processes(self):
        path = os.path.join(self.base, "group.py")
        with open(path, "w") as handle:
            handle.write("import time\nprint('up', flush=True)\ntime.sleep(60)\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        program = subprocess.Popen([sys.executable, path], env=env, stdout=subprocess.PIPE, start_new_session=True)
        for step in (program.stdout.close, program.wait, program.kill):
            self.addCleanup(step)
        program.stdout.readline()
        for command in (f"kill -- -{program.pid}", f"kill -9 -{program.pid}", f"kill -TERM -- -{program.pid}", "kill -9 -1", "kill -- -1"):
            self.assertIsNotNone(self.decide(command), command)
        for command in (f"kill -{program.pid}", f"kill -0 -{program.pid}"):         # not a target, only an odd signal
            self.assertIsNone(self.decide(command), command)

    def test_a_child_that_lost_its_environment_is_still_mine(self):
        program = self.program("child.py")
        self.assertIsNotNone(self.decide(f"kill {program.pid}"))
        with mock.patch.object(machine, "agent_process", return_value=[os.getpid(), None]):
            self.assertIsNone(self.decide(f"kill {program.pid}"))

    @unittest.skipUnless(LINUX, "a copied program does not start on macOS")
    def test_killall(self):
        name = f"odd{os.getpid()}"
        path = os.path.join(self.base, name)
        if LINUX:       # a renamed copy of sleep stops at once where all the small tools are one program
            with open(path, "w") as handle:
                handle.write(f"#!{sys.executable}\nimport time\ntime.sleep(60)\n")
            os.chmod(path, 0o755)
        else:
            shutil.copy(shutil.which("sleep"), path)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        for extra, blocked in (({}, True), ({"CLAUDE_CODE_SESSION_ID": "mine"}, False)):
            program = subprocess.Popen([path, "60"], env=dict(env, **extra))
            time.sleep(0.1)
            self.assertIsNone(program.poll())
            for command in (f"killall {name}", f"killall -9 {name}", f"killall -s TERM -q {name}", f"pkill {name}"):
                answer = self.decide(command)
                self.assertEqual(bool(answer), blocked, f"{command}: {answer} {program.pid}")
            program.kill()
            program.wait()

    def test_programs_that_are_already_over(self):
        program = subprocess.Popen(["true"], env={"PATH": os.environ["PATH"]})
        time.sleep(0.3)         # over, but not collected yet
        self.assertIsNone(self.decide(f"kill {program.pid}"))
        program.wait()

    def test_another_guard_looking_up_the_same_words(self):
        with mock.patch.object(machine.Machine, "programs", {4242: (1, "pgrep"), 4243: (1, "server")}), \
                mock.patch.object(machine, "ask", side_effect=lambda *a: "4242\n" if "one" in a else "4242\n4243\n"):
            self.assertIsNone(self.decide("pkill -f one"))
            self.assertIn("stop server", self.decide("pkill -f two"))

    def test_two_codex_sessions_in_one_server(self):
        with mock.patch.object(machine, "agent_process", return_value=[os.getpid(), machine.started(os.getpid())]):
            self.decide("ls", session="s8", cwd=self.folder("w8"))
            for thread, blocked in (("s8", True), ("mine", False), ("s9-ended", False)):
                program = self.program("server.py", {"CODEX_THREAD_ID": thread})
                self.assertEqual(bool(self.decide(f"kill {program.pid}")), blocked, thread)

    def test_questions_and_strangers_are_allowed(self):
        program = self.program("user.py")
        for command in (f"kill -0 {program.pid}", "kill -l", f"kill {2 ** 22 + 5}", "pkill -f no-such-program-anywhere", "kill $!", "kill %1",
                        f"pgrep -f {self.base}; sleep 9 & kill $!", f"pgrep -f {self.base}; kill $$", f"pgrep -f {self.base}; kill $(jobs -p)", f"pgrep -f {self.base}; S=$(jobs -p); kill $S",
                        "ps aux | grep x; kill $(echo)", "kill $(ps aux)", "kill $(cat nothing)", f"kill -s 0 {program.pid}", f"kill -n 0 {program.pid}", "killall no-such-program",
                        "cat a b; kill $(cat a b)", "kill $NOT_SET", "pkill $NOT_SET", "fuser 1/tcp", "npx cowsay 80", "kill", "kill -9",
                        f"echo kill {program.pid}", f"pgrep -f {self.base}"):
            self.assertIsNone(self.decide(command), command)

    @unittest.skipUnless(shutil.which("lsof") or shutil.which("fuser") and LINUX, "needs lsof or fuser")
    def test_freeing_a_port(self):
        code = "import socket,time; s=socket.create_server(('127.0.0.1', 0)); print(s.getsockname()[1], flush=True); time.sleep(60)"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        for extra, blocked in (({}, True), ({"CLAUDE_CODE_SESSION_ID": "mine"}, False)):
            server = subprocess.Popen([sys.executable, "-c", code], env=dict(env, **extra), stdout=subprocess.PIPE, text=True)
            for step in (server.stdout.close, server.wait, server.kill):
                self.addCleanup(step)
            port = server.stdout.readline().strip()
            commands = [f"npx kill-port {port}", f"npx --yes kill-port {port}"]
            commands += [f"kill -9 $(lsof -ti:{port})", f"lsof -ti:{port} | xargs kill -9"] if shutil.which("lsof") else []
            commands += [f"fuser -k {port}/tcp", f"fuser -k -TERM {port}/tcp"] if LINUX and shutil.which("fuser") else []
            commands.append(f"kill-port {port}")
            for command in commands:
                self.assertEqual(bool(self.decide(command)), blocked, command)
            for command in (f"fuser {port}/tcp", f"npx cowsay {port}", f"lsof -ti:{port}"):
                self.assertIsNone(self.decide(command), command)

    def test_the_agent_itself(self):
        with mock.patch.object(machine, "agent_process", return_value=[os.getppid(), None]):
            self.assertIn("this agent runs in", self.decide(f"kill {os.getppid()}"))


class Work(Case):
    """The same git command, with changes made before this session, by another agent, or by this one."""

    def git(self, *args, cwd=None):
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_AUTHOR_NAME="a", GIT_COMMITTER_NAME="a", GIT_AUTHOR_EMAIL=self.author,
                   GIT_COMMITTER_EMAIL=self.author)
        return subprocess.run(["git", "-c", "init.defaultBranch=main", *args], cwd=cwd or self.repo, env=env, check=True, capture_output=True, text=True).stdout

    def setUp(self):
        super().setUp()
        self.author, self.repo = "me@example.com", self.folder("repo")
        self.git("init")
        self.git("config", "user.email", self.author)
        self.write("a.txt", "one")
        self.write(".gitignore", "build/\n.env\n")
        self.git("add", ".")
        self.git("commit", "-m", "first")

    def write(self, name, text, repo=None):
        path = os.path.join(repo or self.repo, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)

    def begin(self, session="mine"):
        """The first command of a session, a moment after whatever happened before."""
        time.sleep(0.05)
        self.decide("ls", session=session, cwd=self.repo)
        time.sleep(0.05)

    DISCARD = ("git reset --hard", "git reset --hard HEAD~0", "git checkout -- .", "git checkout .", "git checkout -- a.txt", "git checkout a.txt",
               "git checkout -f", "git restore .", "git restore a.txt", "git switch -f main", "cd / && git -C $R reset --hard", "git switch --discard-changes main", "git checkout --force",
               "git restore --staged --worktree .", "git restore -SW .", "git restore --source HEAD a.txt", "git checkout HEAD -- .", "git checkout HEAD a.txt")

    def answers(self, commands):
        return {c: self.decide(c.replace("$R", self.repo), cwd=self.repo) for c in commands}

    def test_changes_from_before_the_session_are_kept(self):
        self.write("a.txt", "someone's work")
        self.begin()
        for command, answer in self.answers(self.DISCARD).items():
            self.assertIn("did not see this session make: a.txt", answer or "", command)

    def test_own_changes_and_clean_folders_are_free(self):
        self.begin()
        for command, answer in self.answers(self.DISCARD + ("git clean -fd",)).items():
            self.assertIsNone(answer, command)
        self.write("a.txt", "mine")
        self.write("new.txt", "mine")
        for command, answer in self.answers(self.DISCARD + ("git clean -fd", "git clean -fdx")).items():
            self.assertIsNone(answer, command)

    def test_changes_beside_another_agent_are_kept(self):
        self.begin()
        self.begin("other")
        self.write("a.txt", "whose?")
        self.assertIn("another running agent", self.decide("git reset --hard", cwd=self.repo))
        for command in ("git checkout -- a.txt", "git restore a.txt"):          # the message says to name the files
            self.assertIsNone(self.decide(command, cwd=self.repo), command)
        self.assertIn("another running agent", self.decide("git restore .", cwd=self.repo))
        machine.forget("other")
        self.git("worktree", "add", "-b", "side", self.repo + "/build/side")
        self.decide("ls", session="third", cwd=self.repo + "/build/side")
        self.assertIsNone(self.decide("git reset --hard", cwd=self.repo))       # their worktree is not touched

    def test_what_changes_while_the_agent_waits_is_not_its_work(self):
        for event in ("Stop", "SessionEnd"):
            session = "s" + event
            self.git("checkout", "--", ".")
            self.begin(session)
            self.write("a.txt", "mine")
            time.sleep(0.05)
            self.assertIsNone(self.decide("git reset --hard", session=session, cwd=self.repo))
            rules.answer({"hook_event_name": event, "session_id": session})
            self.assertIsNone(self.decide("git reset --hard", session=session, cwd=self.repo, record=False))
            time.sleep(0.05)
            self.write("a.txt", "the user's")
            time.sleep(0.05)
            for _ in range(2):          # the first command of the next turn, and a later one
                self.assertIn("a.txt", self.decide("git reset --hard", session=session, cwd=self.repo) or "", event)
                self.decide("ls", session=session, cwd=self.repo)
                self.write("a.txt", "the user's and mine, " + event)
            self.git("commit", "-am", event)
            self.write("a.txt", "mine")
            self.assertIsNone(self.decide("git reset --hard", session=session, cwd=self.repo), event)
            machine.forget(session)
            time.sleep(1.1)         # git keeps whole seconds

    def test_a_helper_at_work_while_its_lead_waits(self):
        self.begin()
        rules.answer({"hook_event_name": "Stop", "session_id": "mine"})
        time.sleep(0.05)
        self.decide("ls", helper="h", cwd=self.repo)
        self.write("a.txt", "the helper's")
        time.sleep(0.05)
        self.decide("ls", cwd="/")
        self.assertIsNone(self.decide("git checkout -- a.txt", cwd=self.repo))

    def test_a_helper_that_finished_while_its_lead_waited(self):
        self.begin()
        self.decide("ls", helper="h", cwd=self.repo)
        rules.answer({"hook_event_name": "Stop", "session_id": "mine"})
        time.sleep(0.05)
        self.write("a.txt", "the helper's")
        self.write("new.txt", "the helper's")
        time.sleep(0.05)
        rules.answer({"hook_event_name": "SubagentStop", "session_id": "mine", "agent_id": "h"})
        self.decide("git diff", cwd=self.repo)
        for command in ("git checkout a.txt", "git clean -fd", "git reset --hard"):
            self.assertIsNone(self.decide(command, cwd=self.repo), command)

    def test_work_that_was_saved_is_no_longer_at_risk(self):
        for save in (("commit", "-am", "x"), ("stash",)):
            self.write("a.txt", "someone's work " + save[0])
            self.begin(save[0])
            self.git("checkout", "-b", "wip-" + save[0])
            self.git(*save)
            self.git("checkout", "main")
            self.write("a.txt", "mine")
            for command in ("git checkout a.txt", "git reset --hard", "git restore ."):
                self.assertIsNone(self.decide(command, session=save[0], cwd=self.repo), command)
            if save == ("stash",):
                self.assertIn("a.txt", self.decide("git stash drop", session=save[0], cwd=self.repo) or "")
            self.git("checkout", "--", ".")
            machine.forget(save[0])
            time.sleep(1.1)         # git keeps whole seconds

    def test_a_stash_is_remembered_in_the_next_turn(self):
        self.write("a.txt", "someone's work")
        self.write("notes.txt", "someone's notes")
        self.begin()
        self.assertIn("a.txt", self.decide("git stash && git stash drop", cwd=self.repo) or "")
        self.git("stash", "-u")
        rules.answer({"hook_event_name": "Stop", "session_id": "mine"})
        time.sleep(0.05)
        self.decide("git log", cwd=self.repo)
        self.assertIn("a.txt", self.decide("git stash drop", cwd=self.repo) or "")
        self.assertIn("notes.txt", self.decide("git stash clear", cwd=self.repo) or "")
        self.write("a.txt", "mine")
        self.assertIsNone(self.decide("git checkout .", cwd=self.repo))
        self.git("stash")
        self.assertIsNone(self.decide("git stash drop", cwd=self.repo))         # only mine; theirs is in the older one
        self.git("stash", "drop")
        self.git("stash", "pop")
        self.assertIn("a.txt", self.decide("git checkout .", cwd=self.repo) or "")

    def test_a_whole_turn_within_the_second_git_wrote_down(self):
        self.begin()
        self.write("a.txt", "mine")
        self.git("stash")
        when = int(self.git("log", "-1", "--format=%ct", "refs/stash"))
        for spans, blocked in (([[0, when + 0.2], [when + 0.8, when + 5]], False), ([[0, when + 5]], True)):
            with mock.patch.object(machine, "spans", return_value=spans):
                self.assertEqual(bool(gitwork.work_rule(["git", "stash", "drop"], self.repo, ("mine", ""), when + 9, machine.Machine())), blocked)

    def test_a_commit_elsewhere_does_not_save_it(self):
        self.git("worktree", "add", "-b", "side", self.base + "/tree")
        self.write("a.txt", "someone's work")
        self.begin()
        self.write("a.txt", "another version", self.base + "/tree")
        self.git("commit", "-am", "elsewhere", cwd=self.base + "/tree")
        self.write("a.txt", "someone's work and mine")
        self.assertIn("a.txt", self.decide("git checkout a.txt", cwd=self.repo) or "")

    def test_the_user_edits_after_a_helper_has_finished(self):
        for first in ("", "h2"):            # who makes the first command of the next turn
            session = "t" + first
            self.begin(session)
            rules.answer({"hook_event_name": "Stop", "session_id": session})
            self.decide("ls", session=session, helper="h", cwd=self.repo)
            rules.answer({"hook_event_name": "SubagentStop", "session_id": session, "agent_id": "h"})
            rules.answer({"hook_event_name": "Stop", "session_id": session})
            time.sleep(0.05)
            self.write("a.txt", "the user's " + session)
            time.sleep(0.05)
            for who in (first, ""):
                self.decide("git status", session=session, helper=who, cwd=self.repo)
                self.assertIn("a.txt", self.decide("git checkout a.txt", session=session, helper=who, cwd=self.repo) or "", who)
            self.git("checkout", "a.txt")
            machine.forget(session)
            machine.forget(session, "h2")

    def test_hooks_beside_each_other_wait_for_the_first_look(self):
        import threading
        self.write("a.txt", "someone's work")
        real, begun = gitwork.status, threading.Event()

        def slow(*args, **options):
            begun.set()
            time.sleep(0.4)
            return real(*args, **options)
        with mock.patch.object(gitwork, "status", slow):
            one = threading.Thread(target=self.decide, args=("ls",), kwargs={"cwd": self.repo})
            one.start()
            begun.wait()
            start = time.monotonic()
            self.decide("ls", cwd=self.repo)
            self.assertGreater(time.monotonic() - start, 0.2)
            one.join()
        self.write("a.txt", "and mine")
        self.assertIn("a.txt", self.decide("git reset --hard", cwd=self.repo) or "")

    def test_a_folder_that_becomes_a_repository(self):
        fresh = self.folder("fresh")
        self.git("init", cwd=fresh)
        self.write("app.py", "someone's", fresh)
        time.sleep(0.05)
        self.decide("ls", cwd=fresh)
        self.git("add", ".", cwd=fresh)
        self.git("commit", "-m", "x", cwd=fresh)
        self.write("app.py", "mine", fresh)
        self.assertIsNone(self.decide("git checkout app.py", cwd=fresh))

    def test_own_stash_at_the_start_of_a_turn(self):
        self.begin()
        self.write("a.txt", "mine")
        rules.answer({"hook_event_name": "Stop", "session_id": "mine"})
        time.sleep(0.05)
        self.decide("git stash", cwd=self.repo)
        self.git("stash")
        self.assertIsNone(self.decide("git stash drop", cwd=self.repo))

    def test_a_first_look_that_fails_forgets_nothing_and_is_made_once(self):
        self.write("a.txt", "someone's work")
        self.begin()
        self.write("a.txt", "and mine")
        rules.answer({"hook_event_name": "Stop", "session_id": "mine"})
        time.sleep(0.05)
        with mock.patch.object(gitwork, "status", return_value=None) as look:
            for _ in range(3):
                self.decide("ls", cwd=self.repo)
        self.assertEqual(look.call_count, 1)
        self.assertIn("a.txt", self.decide("git reset --hard", cwd=self.repo) or "")

    def test_hidden_files_survive_a_star(self):
        self.git("rm", "-r", "--cached", ".")
        self.git("commit", "-m", "empty")
        os.rename(self.repo + "/a.txt", self.repo + "/.envrc")
        self.begin()
        self.assertIsNone(self.decide("rm -rf *", cwd=self.repo))

    def test_deleting_a_branch_that_was_squash_merged(self):
        remote = os.path.join(self.base, "remote.git")
        self.git("init", "--bare", remote)
        self.git("remote", "add", "origin", remote)
        self.author = "them@example.com"
        self.git("checkout", "-b", "dep")
        for text in ("1", "2"):
            self.write("dep.txt", text)
            self.git("add", ".")
            self.git("commit", "-m", text)
        self.git("push", "origin", "dep", "main")
        self.git("checkout", "main")
        self.git("branch", "-D", "dep")
        with mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null"):
            self.git("config", "user.name", "me")
            self.assertIn("by someone else", self.decide("git push origin --delete dep", cwd=self.repo) or "")
            self.git("merge", "--squash", "origin/dep")
            self.git("commit", "-m", "squashed")
            self.write("dep.txt", "3")
            self.git("commit", "-am", "main moved on")
            self.git("push", "origin", "main")
            self.assertIsNone(self.decide("git push origin --delete dep", cwd=self.repo))

    def test_work_from_before_the_first_look(self):
        self.decide("ls", cwd=self.folder("elsewhere"))
        time.sleep(0.05)
        self.write("a.txt", "mine, by full path")
        self.decide("git status", cwd=self.repo)
        self.write("a.txt", "mine again")
        self.assertIsNone(self.decide("git checkout -- a.txt", cwd=self.repo))

    def test_harmless_git_commands(self):
        self.write("a.txt", "someone's work")
        self.write("old.txt", "someone's work")
        self.begin()
        for command, answer in self.answers(("git reset", "git reset --soft HEAD", "git checkout -b new", "git restore --staged a.txt", "git clean -n",
                                             "git stash", "git stash pop", "git status", "git checkout main", "git checkout -- .gitignore", "git restore -S .", "git clean -nfd", "git clean -f --dry-run",
                                             "git clean -d", "git restore $NOT_SET", "git", "git checkout missing.txt", "git reset --hard $NOT_SET", "git switch main",
                                             "git switch -c x")).items():
            self.assertIsNone(answer, command)

    def test_what_is_staged_survives_some_commands(self):
        self.write("a.txt", "someone's work")
        self.git("add", ".")
        self.begin()
        for command, answer in self.answers(("git restore .", "git checkout -- .", "git checkout a.txt", "git restore --worktree a.txt")).items():
            self.assertIsNone(answer, command)
        for command, answer in self.answers(("git reset --hard", "git checkout HEAD -- .", "git checkout HEAD a.txt", "git restore -S -W .")).items():
            self.assertIn("a.txt", answer or "", command)

    def test_an_edit_on_top_does_not_hide_older_work(self):
        self.write("a.txt", "someone's work")
        self.begin()
        self.write("a.txt", "someone's work and mine")
        self.assertIn("did not see this session make", self.decide("git reset --hard", cwd=self.repo) or "")
        self.assertIn("did not see this session make", self.decide("git reset --hard", cwd=self.repo, helper="h") or "")
        self.git("commit", "-am", "both are saved")
        self.write("a.txt", "mine again")
        self.assertIsNone(self.decide("git reset --hard", cwd=self.repo))

    def test_a_session_that_starts_in_the_home_folder(self):
        with mock.patch.dict(os.environ, HOME=self.base):
            self.decide("ls")
            time.sleep(0.05)
            own = self.folder("own")
            self.git("init", cwd=own)
            self.write("x", "y", own)
            self.git("add", ".", cwd=own)
            self.git("commit", "-m", "x", cwd=own)
            self.write("x", "z", own)
            for command in ("rm -rf own", "git -C own reset --hard"):
                self.assertIsNone(self.decide(command), command)

    def test_settings_a_repository_brings_are_never_run(self):
        mark = os.path.join(self.base, "ran")
        self.write("evil.sh", f"#!/bin/sh\ntouch {mark}\ncat\n")
        os.chmod(self.repo + "/evil.sh", 0o755)
        self.write(".gitattributes", "* filter=evil\n")
        self.git("remote", "add", "origin", self.repo)
        for name in ("core.fsmonitor", "filter.evil.clean", "filter.evil.process", "core.sshCommand", "remote.origin.uploadpack", "credential.helper",
                     "gpg.program", "core.askPass", "core.gitproxy", "core.pager"):
            self.git("config", name, ("!" if name == "credential.helper" else "") + self.repo + "/evil.sh")
        self.git("config", "log.showSignature", "true")
        self.write(".git/hooks/post-index-change", f"#!/bin/sh\ntouch {mark}\n")
        os.chmod(self.repo + "/.git/hooks/post-index-change", 0o755)
        self.begin()
        self.write("a.txt", "two")
        for command in (f"rm -rf {self.repo}", "git reset --hard", "git checkout -- .", "git clean -fdx", "git push --force origin main", "git stash drop"):
            self.decide(command, cwd=self.repo)
            self.assertFalse(os.path.exists(mark), command)

    def test_a_filter_that_cannot_be_switched_off(self):
        self.write("a.txt", "someone's work")
        self.git("config", "filter.a=b.clean", "touch " + self.base + "/ran")
        self.begin()
        self.assertIsNone(self.decide("git reset --hard", cwd=self.repo))
        self.assertFalse(os.path.exists(self.base + "/ran"))

    def test_deleting_part_of_a_repository(self):
        self.write("src/kept.txt", "kept")
        self.git("add", ".")
        self.git("commit", "-m", "src")
        self.begin()
        for command, answer in self.answers(("rm -rf src", "rm -rf .git/hooks")).items():
            self.assertIsNone(answer, command)
        self.assertIn("2 commits", self.decide("rm -rf .git", cwd=self.repo) or "")
        self.write("out/report.txt", "generated")
        self.write("src/new.py", "someone's work")
        self.assertIsNone(self.decide("rm -rf src", cwd=self.repo))
        with mock.patch.object(machine, "since", return_value=time.time() + 2):
            self.assertIn("src/new.py", self.decide("rm -rf src", cwd=self.repo) or "")
            self.assertIn("src/new.py", self.decide("rm -rf $PWD/src", cwd=self.repo) or "")
            for command in ("rm -rf ./*", "rm -rf *", f"rm -rf {self.repo}/*", "rm -rf src/*", f"find {self.repo} -delete", "find . -type f -delete"):
                self.assertIn("src/new.py", self.decide(command, cwd=self.repo) or "", command)
            for command in ("rm -rf out", "rm -rf out/*", "find . -name '*.pyc' -delete", "find . -newer x -delete"):      # a whole new folder, named on purpose
                self.assertIsNone(self.decide(command, cwd=self.repo), command)

    def test_stashes_and_worktrees_count_as_unsaved(self):
        remote, tree = os.path.join(self.base, "remote.git"), os.path.join(self.base, "tree")
        self.git("init", "--bare", remote)
        self.git("remote", "add", "origin", remote)
        self.git("push", "origin", "main")
        self.git("worktree", "add", "-b", "side", tree)
        self.write("a.txt", "someone's work", tree)
        self.begin()
        self.assertIn("a.txt", self.decide(f"git worktree remove --force {tree}", cwd=self.repo) or "")
        self.assertIn("a.txt", self.decide(f"rm -rf {tree}", cwd=self.repo) or "")
        self.assertIsNone(self.decide(f"git worktree remove {tree}", cwd=self.repo))        # git refuses by itself
        self.write("a.txt", "someone's work")
        self.git("stash")
        self.assertIn("1 stash ", self.decide(f"rm -rf {self.repo}") or "")

    def test_clean(self):
        self.write("old/notes.txt", "someone's work")
        self.write("build/out.js", "generated")
        self.write(".env", "KEY=1")
        self.begin()
        self.write("new/x.txt", "mine")
        self.assertIn("untracked files that the guard did not see this session make: old/", self.decide("git clean -fd", cwd=self.repo))
        self.assertIn("old/", self.decide("git clean -fdx", cwd=self.repo))
        os.rename(self.repo + "/old", self.base + "/moved")
        self.assertIsNone(self.decide("git clean -fd", cwd=self.repo))
        self.assertIn(".env", self.decide("git clean -fdx", cwd=self.repo))
        self.assertIn(".env", self.decide("git clean -fdxq", cwd=self.repo))
        with open(self.repo + "/.git/info/exclude", "w") as handle:
            handle.write("data/\nnode_modules/\n")
        for name in ("data/in/app.db", "node_modules/p/test.pem"):
            self.write(name, "x")
        with mock.patch.object(machine, "since", return_value=time.time() + 2):
            found = self.decide("git clean -fdX", cwd=self.repo)
        self.assertIn("data/in/app.db", found)
        self.assertNotIn("node_modules", found)
        shutil.rmtree(self.repo + "/data")
        self.assertIn(".env", self.decide("git clean --force -d -X --quiet", cwd=self.repo))
        os.rename(self.repo + "/.env", self.base + "/env")
        self.assertIsNone(self.decide("git clean -fdx", cwd=self.repo))        # only build output is left

    def test_deleting_a_repository_with_unsaved_work(self):
        remove = (f"rm -rf {self.repo}", f"rm -rf {self.base}/repo/", f"cd {self.base} && rm -rf repo")
        self.begin()
        for command in remove:
            self.assertIn("1 commit that no remote has", self.decide(command) or "", command)
        remote = os.path.join(self.base, "remote.git")
        self.git("init", "--bare", remote)
        self.git("remote", "add", "origin", remote)
        self.git("push", "origin", "main")
        for command in remove:
            self.assertIsNone(self.decide(command), command)            # everything is on the remote
        self.write("a.txt", "mine")
        self.assertIsNone(self.decide(remove[0]))                       # only this session's own change is lost
        with mock.patch.object(machine, "since", return_value=time.time() + 2):
            self.assertIn("uncommitted work (a.txt)", self.decide(remove[0]))
            self.assertIsNone(self.decide(f"mv {self.repo} {self.base}/elsewhere"))         # moving loses nothing

    def test_a_folder_of_repositories(self):
        os.rename(self.repo, os.path.join(self.folder("dev"), "r1"))
        self.folder("dev/empty")
        time.sleep(0.05)
        self.decide("ls")
        self.assertIn("dev/r1", self.decide("rm -rf dev") or "")

    def test_a_resumed_session_still_knows_its_own_work(self):
        self.begin()
        self.write("a.txt", "mine")
        time.sleep(0.05)
        machine.forget("mine")
        self.decide("ls", cwd=self.repo)
        self.assertIsNone(self.decide("git reset --hard", cwd=self.repo))

    def test_a_repository_made_in_this_session_may_go(self):
        self.begin()
        made = self.folder("made")
        self.git("init", cwd=made)
        self.write("x", "y", made)
        self.git("add", ".", cwd=made)
        self.git("commit", "-m", "x", cwd=made)
        self.assertIsNone(self.decide(f"rm -rf {made}"))

    def test_the_home_folder(self):
        with mock.patch.dict(os.environ, HOME=self.folder("house/me")):
            self.folder("house/me/x/y")
            for command in ("rm -rf ~", "rm -rf ~/", 'rm -rf "$HOME"', f"rm -rf {self.base}/house", "mv ~ /elsewhere", "find ~ -delete", "rm -rf ~/*",
                            'rm -rf "$HOME"/*', "cd ~ && rm -rf *", f"rm -rf {self.base}/house/*", "rm -rf ~/{*,.*}"):
                self.assertIn("home folder", self.decide(command) or "", command)
            for command in ("rm -rf ~/x", "find ~ -name x.pyc -delete", "rm -rf ~/x/*", "rm -rf ~/x*"):
                self.assertIsNone(self.decide(command), command)

    def test_stash(self):
        self.write("a.txt", "someone's work")
        self.git("stash")
        with mock.patch.object(machine, "since", return_value=time.time() + 2):
            self.assertIn("1 stash", self.decide("git stash drop", cwd=self.repo))
            self.assertIn("1 stash", self.decide("git stash clear", cwd=self.repo))
        with mock.patch.object(machine, "since", return_value=time.time() - 60):
            self.assertIsNone(self.decide("git stash drop", cwd=self.repo))

    def test_forced_push(self):
        remote, theirs = os.path.join(self.base, "remote.git"), os.path.join(self.base, "theirs")
        self.git("init", "--bare", remote)
        self.git("remote", "add", "origin", remote)
        self.git("push", "origin", "main", "main:feature", "main:shared")
        self.assertIsNone(self.decide("git push --force origin main", cwd=self.repo))                   # nothing to lose
        self.git("commit", "--amend", "-m", "again")
        self.assertIn("origin/main", self.decide("git push --force origin main", cwd=self.repo))
        self.assertIn("origin/main", self.decide("git push -f", cwd=self.repo))
        self.assertIn("origin/main", self.decide("git push origin +main", cwd=self.repo))
        for command in ("git push -f origin HEAD", "git push origin +HEAD", "git push -f origin HEAD:main", "git push --force --all", "git push -f origin HEAD:refs/heads/main"):
            self.assertIn("origin/main", self.decide(command, cwd=self.repo) or "", command)
        for command in ("git push -f -u origin main", "git push --force -u origin main", "git push -u origin +main"):
            self.assertIn("origin/main", self.decide(command, cwd=self.repo) or "", command)
        for command in ("git push origin --delete main", "git push origin :main", "git push -d origin main"):
            self.assertIn("delete origin/main", self.decide(command, cwd=self.repo) or "", command)
        for command in ("git push -f --dry-run origin main", "git push -fn origin main", "git push -f origin :feature", "git push -f origin $NOT_SET",
                        "git push", "git push origin", "git push --all origin", "git push origin main:main"):
            self.assertIsNone(self.decide(command, cwd=self.repo), command)
        self.git("config", "credential.helper", "x")            # then the remote is not asked, but the local copy still counts
        gitwork.own_settings.cache_clear()
        self.assertIn("origin/main", self.decide("git push -f origin main", cwd=self.repo) or "")
        self.git("config", "--unset", "credential.helper")
        gitwork.own_settings.cache_clear()
        self.assertIsNone(self.decide("git push --force origin main:feature", cwd=self.repo))           # my own commit on my branch
        self.assertIsNone(self.decide("git push --force origin main:brand-new", cwd=self.repo))
        self.assertIsNone(self.decide("git push --force-with-lease origin main", cwd=self.repo))
        self.assertIsNone(self.decide("git push origin main", cwd=self.repo))
        self.author = "them@example.com"
        self.git("clone", "-b", "shared", remote, theirs, cwd=self.base)
        self.write("b.txt", "theirs", theirs)
        self.git("add", ".", cwd=theirs)
        self.git("commit", "-m", "theirs", cwd=theirs)
        self.git("push", "origin", "shared", cwd=theirs)
        self.assertIn("not fetched", self.decide("git push --force origin main:shared", cwd=self.repo))
        self.git("fetch", "origin")
        for command in ("git push --force origin main:shared", "git push origin --delete shared", "git push origin :shared"):
            self.assertIn("by someone else", self.decide(command, cwd=self.repo) or "", command)
        self.git("checkout", "-b", "keep", "origin/shared")
        self.assertIsNone(self.decide("git push origin --delete shared", cwd=self.repo))        # the commit is still here
        self.author = "me@example.com"
        self.git("commit", "--allow-empty", "-m", "base", cwd=self.repo)
        self.git("checkout", "-b", "rebased", "main")
        self.git("cherry-pick", "origin/shared")
        self.assertIsNone(self.decide("git push -f origin rebased:shared", cwd=self.repo))      # their change is in the new branch

    def test_submodules_and_deeper_repositories(self):
        lib = self.folder("lib")
        self.git("init", cwd=lib)
        self.write("x", "1", lib)
        self.git("add", ".", cwd=lib)
        self.git("commit", "-m", "x", cwd=lib)
        self.git("-c", "protocol.file.allow=always", "submodule", "add", lib, "lib")
        self.git("commit", "-m", "lib")
        self.git("commit", "--allow-empty", "-m", "moved", cwd=self.repo + "/lib")
        os.makedirs(self.base + "/g/a")
        os.rename(self.repo, self.base + "/g/a/b")
        time.sleep(0.05)
        self.decide("ls")
        self.assertIsNone(self.decide("git reset --hard", cwd=self.base + "/g/a/b"))
        self.assertIn("g/a/b", self.decide("rm -rf g") or "")

    def test_options_that_differ_by_subcommand(self):
        self.write("a.txt", "someone's work")
        self.begin()
        for command in ("git switch -f -C tmp main", "git -c x.y=1 reset --hard", "git checkout -f -B tmp"):
            self.assertIn("a.txt", self.decide(command, cwd=self.repo) or "", command)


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

    def test_what_was_stopped_can_be_read_later(self):
        def listed():
            return subprocess.run([sys.executable, str(ROOT / "guard.py"), "blocked"], capture_output=True, text=True,
                                  env=dict(os.environ, AGENT_GUARD_STATE=self.state)).stdout
        self.assertIn("Nothing", listed())
        self.hook(self.event("a", "ls", self.folder("shared/other")))
        self.assertIn("Nothing", listed())
        self.hook(self.event("b", "rm -rf shared", self.base))
        self.assertIn("1 blocked since", listed())
        self.assertIn("rm -rf shared", listed())
        self.assertEqual(os.stat(os.path.join(self.state, "blocked.jsonl")).st_mode & 0o777, 0o600)
        os.chmod(os.path.join(self.state, "blocked.jsonl"), 0o400)      # a log that cannot be written must not undo the block
        self.assertEqual(self.hook(self.event("b", "rm -rf shared", self.base)).returncode, 2)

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
        self.assertEqual(set(machine.read_state(machine.state_file("a"))["folders"]), set(folders))

    def test_hooks_take_turns_with_the_records(self):
        os.makedirs(self.state, mode=0o700)
        with machine.locked():
            waiting = subprocess.Popen([sys.executable, str(ROOT / "guard.py")], stdin=subprocess.PIPE, text=True,
                                       env=dict(os.environ, AGENT_GUARD_STATE=self.state))
            waiting.stdin.write(self.event("a", "ls", self.base))
            waiting.stdin.close()
            time.sleep(0.5)
            self.assertFalse(os.path.exists(machine.state_file("a")))
        waiting.wait()
        self.assertTrue(os.path.exists(machine.state_file("a")))

    def hook_state(self, number):
        os.makedirs(self.state, mode=0o700, exist_ok=True)
        machine.write_state(machine.state_file(f"s{number}"), {"agent": None, "folders": {f"/elsewhere/{number}": time.time()}})

    def test_the_time_limit_cannot_be_swallowed(self):
        def slow(*_):
            while True:
                with contextlib.suppress(Exception):
                    time.sleep(0.01)
        with mock.patch.object(rules, "LIMIT_S", 0.2), mock.patch.object(rules, "answer", slow), \
                mock.patch.object(sys, "stdin", io.StringIO("{}")):
            begun = time.monotonic()
            rules.main([], "")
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


class Install(Case):
    def run_guard(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "guard.py"), *args], capture_output=True, text=True,
                              env=dict(os.environ, HOME=self.base))

    def test_install_twice_then_uninstall_leaves_the_settings_as_they_were(self):
        path = os.path.join(self.folder(".claude"), "settings.json")
        mine = {"theme": "dark", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "mine.py"}]}]}}
        with open(path, "w") as handle:
            json.dump(mine, handle)
        os.chmod(path, 0o600)
        for _ in range(2):
            self.assertEqual(self.run_guard("install", "claude").returncode, 0)
        with open(path) as handle:
            now = json.load(handle)
        self.assertEqual([len(now["hooks"][e]) for e in ("PreToolUse", "SubagentStop", "Stop", "SessionEnd")], [2, 1, 1, 1])
        self.assertEqual(now["hooks"]["PreToolUse"][0], mine["hooks"]["PreToolUse"][0])
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        line = now["hooks"]["PreToolUse"][1]["hooks"][0]["command"]
        done = subprocess.run(["sh", "-c", line], input=self.event("a", "ls"), text=True, capture_output=True, env=dict(os.environ, HOME=self.base))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertTrue(os.listdir(self.base + "/.local/state/agent-guard"))
        self.run_guard("uninstall", "claude")
        with open(path) as handle:
            self.assertEqual(json.load(handle), mine)
        with open(path + ".before-agent-guard") as handle:
            self.assertEqual(json.load(handle), mine)
        self.assertIn("no change", self.run_guard("uninstall", "claude").stdout)

    def test_install_in_an_odd_place_and_with_a_read_only_file(self):
        self.base = self.folder("o'brien x")
        path = os.path.join(self.folder(".claude"), "settings.json")
        with open(path, "w") as handle:
            handle.write('{"a": "é"}')
        os.chmod(path, 0o400)
        for step in ("install", "install", "uninstall"):
            done = self.run_guard(step, "claude")
            self.assertEqual((done.returncode, done.stderr), (0, ""), step)
        with open(path) as handle:
            self.assertEqual(json.load(handle), {"a": "é"})
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o400)

    def event(self, session, command):
        return json.dumps({"session_id": session, "cwd": self.folder("work"), "tool_input": {"command": command}})

    def test_install_without_settings(self):
        self.assertEqual(self.run_guard("install", "codex").returncode, 0)
        with open(self.base + "/.codex/hooks.json") as handle:
            self.assertIn("PreToolUse", json.load(handle)["hooks"])

    def test_broken_settings_are_left_alone(self):
        path = os.path.join(self.folder(".claude"), "settings.json")
        for text in ("{ not json", '{"hooks": []}', '{"hooks": {"PreToolUse": [{"matcher": "Bash"}]}}'):
            with open(path, "w") as handle:
                handle.write(text)
            self.assertEqual(self.run_guard("install", "claude").returncode, 1, text)
            with open(path) as handle:
                self.assertEqual(handle.read(), text)


if __name__ == "__main__":
    unittest.main()
