#!/usr/bin/env python3
"""Pre-command hook for Claude Code and Codex. It looks at the machine, not only at the command text.

It blocks three things that pattern-based guards allow or cannot tell apart:
  folder  removing or moving a folder another running agent is working in, or one that holds a live
          socket or another program's working directory (incidents 4 and 11)
  ram     cloning, installing, building or copying a large folder onto a RAM-backed disk (incident 2)
  volume  removing a container without its anonymous volumes (incident 7)

  guard.py                       read a hook event on stdin; exit 2 with a reason to block
  guard.py config claude|codex   print the settings to paste
  guard.py explain 'COMMAND'     say what would happen, without running anything
  guard.py release FOLDER        drop the protection from a folder after you have checked it

Any internal error, or taking longer than LIMIT_S, allows the command. This is a guardrail, not a security boundary.
"""
import contextlib
import fcntl
import fnmatch
import functools
import glob
import hashlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import time

from shell import SHELLS, UNKNOWN, commands

STATE = os.path.expanduser(os.environ.get("AGENT_GUARD_STATE", "~/.local/state/agent-guard"))
HOURS = float(os.environ.get("AGENT_GUARD_HOURS", "24"))         # how long another agent's folder stays protected
COPY_MB = float(os.environ.get("AGENT_GUARD_COPY_MB", "100"))    # largest folder copy allowed onto a RAM disk
LIMIT_S = 5                                                      # a slower answer than this allows the command
QUICK = re.compile(r"\b(rm|mv|find|git|gh|npm|pnpm|yarn|bun|uv|python[\d.]*|virtualenv|cargo|cp|rsync|docker|podman|cd|pushd)\b")


class TooSlow(BaseException):
    """Not an Exception, so that no handler for ordinary problems can swallow it."""


def inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def doomed(where, folder, names):
    """Would deleting folder, limited to entries matching names, take where with it?"""
    if not inside(where, folder):
        return False
    parts = os.path.relpath(where, folder).split(os.sep)
    return not names or any(fnmatch.fnmatch(part, name) for part in parts for name in names)


# --- looking at the machine ------------------------------------------------------------------------------

def started(pid):
    """When a process started, so a reused process number is not mistaken for the old one. None if it has ended."""
    if os.path.isdir("/proc/self"):
        try:
            with open(f"/proc/{pid}/stat") as handle:
                text = handle.read()
            return text[text.rindex(")") + 2:].split()[19]
        except (OSError, ValueError, IndexError):
            return None
    done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
    return done.stdout.strip() or None


def parent(pid):
    """The parent process number and the program's name."""
    if os.path.isdir("/proc/self"):
        with open(f"/proc/{pid}/stat") as handle:
            text = handle.read()
        return int(text[text.rindex(")") + 2:].split()[1]), text[text.index("(") + 1:text.rindex(")")]
    up, name = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True).stdout.split(None, 1)
    return int(up), name.strip()


def agent_process():
    """The program that called this hook, past any shell in between, as [pid, start time]."""
    pid = os.getppid()
    while pid > 1:
        try:
            up, name = parent(pid)
        except (OSError, ValueError):
            return None
        with contextlib.suppress(OSError):      # a shell script's process carries the script's name
            name = os.readlink(f"/proc/{pid}/exe")
        if os.path.basename(name).lstrip("-") not in SHELLS:
            return [pid, started(pid)]
        pid = up
    return None


class Machine:
    """What is true on this machine right now. Each answer is looked up once per command."""

    def is_folder(self, path):
        return os.path.isdir(path)

    @functools.cached_property
    def mounts(self):
        try:
            with open("/proc/self/mounts") as handle:
                rows = [line.split()[1:3] for line in handle]
        except OSError:         # macOS keeps /tmp on disk
            return []
        return sorted(((place.replace("\\040", " "), kind) for place, kind in rows), key=lambda m: len(m[0]))

    def ram_backed(self, path):
        """The RAM-backed mount that holds path, or None."""
        path = os.path.realpath(path)
        holding = [m for m in self.mounts if inside(path, m[0])]
        return holding[-1][0] if holding and holding[-1][1] in ("tmpfs", "ramfs") else None

    def bigger_than(self, folder, megabytes, seconds=0.5):
        total, stop = 0, time.monotonic() + seconds
        for base, _, files in os.walk(folder):
            for name in files:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(base, name)).st_blocks * 512
            if total > megabytes * 1e6:
                return True
            if time.monotonic() > stop:
                break
        return False

    @functools.cached_property
    def sockets(self):
        """Paths of the Unix sockets in use, or None where the system does not list them."""
        try:
            with open("/proc/net/unix") as handle:
                rows = [line.rstrip("\n").split(None, 7) for line in handle]
        except OSError:
            return None
        paths = [row[7] for row in rows if len(row) == 8 and not row[7].startswith("@")]
        return [os.path.realpath(p) if p.startswith("/") else p for p in paths]

    @functools.cached_property
    def search_until(self):
        return time.monotonic() + 1     # shared by every folder in one command

    def live_socket(self, folder):
        for path in self.sockets or []:
            if path.startswith("/") and inside(path, folder):
                return path
        relative = None if self.sockets is None else {os.path.basename(p) for p in self.sockets if not p.startswith("/")}
        if relative == set():
            return None
        # Sockets opened by relative path, or any socket file where the system lists none.
        for base, _, files in os.walk(folder) if time.monotonic() < self.search_until else ():
            for name in files:
                with contextlib.suppress(OSError):
                    if (relative is None or name in relative) and stat.S_ISSOCK(os.lstat(os.path.join(base, name)).st_mode):
                        return os.path.join(base, name)
            if time.monotonic() > self.search_until:
                break
        return None

    @functools.cached_property
    def outsiders(self):
        """(folder, name) of each running program that this agent did not start. Linux only."""
        if not os.path.isdir("/proc/self"):
            return []
        up, names = {}, {}
        for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
            with contextlib.suppress(OSError, ValueError):
                up[pid], names[pid] = parent(pid)
        agent = (agent_process() or [0])[0]
        above, pid = set(), agent
        while pid in up:
            above.add(pid)
            pid = up[pid]
        found = []
        for pid in up:
            line = pid
            while line in up and line != agent:
                line = up[line]
            if line != agent and pid not in above and pid != os.getpid():
                with contextlib.suppress(OSError):
                    found.append((os.readlink(f"/proc/{pid}/cwd"), names[pid]))
        return found

    def other_program(self, folder):
        return next((name for where, name in self.outsiders if inside(where, folder)), None)

    @functools.cached_property
    def records(self):
        """(file, folder, last used) for every agent that is still running."""
        found, alive = [], {}
        for path in glob.glob(os.path.join(STATE, "*.json")):
            state = read_state(path)
            agent = state.get("agent")
            if agent:
                if agent[0] not in alive:
                    alive[agent[0]] = started(agent[0])
                if alive[agent[0]] != agent[1]:
                    continue
            found += [(path, where, when) for where, when in state["folders"].items()]
        return found

    def other_agent(self, me, folder, now, names=()):
        """The latest (folder, time) inside this folder used by another running agent."""
        mine = state_file(*me)
        found = [(where, when) for path, where, when in self.records
                 if path != mine and now - when < HOURS * 3600 and doomed(where, folder, names)]
        return max(found, key=lambda f: f[1], default=None)


# --- which agent worked where ----------------------------------------------------------------------------
# One file for each agent: a session's main agent, or one of its helpers.

def short(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def state_file(session, helper=""):
    return os.path.join(STATE, f"{short(session)}-{short(helper) if helper else 'main'}.json")


def read_state(path):
    try:
        with open(path) as handle:
            state = json.load(handle)
        return state if isinstance(state.get("folders"), dict) else {"folders": {}}
    except (OSError, ValueError, AttributeError):
        return {"folders": {}}


def write_state(path, state):
    temp = f"{path}.{os.getpid()}"
    with open(temp, "w") as handle:
        json.dump(state, handle)
    os.replace(temp, path)


@contextlib.contextmanager
def locked():
    """Parallel hooks take turns to read and rewrite the records."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(os.path.join(STATE, "lock"), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def remember(me, folders, now):
    path, agent = state_file(*me), agent_process()
    with locked():
        old = read_state(path)
        fresh = {f: t for f, t in old["folders"].items() if now - t < HOURS * 3600}
        if old.get("agent") == agent and all(now - fresh.get(f, 0) < 60 for f in folders):
            return
        fresh.update({f: now for f in folders})
        write_state(path, {"agent": agent, "folders": fresh})


def note(me, folders, now):
    home = os.path.realpath(os.path.expanduser("~"))
    folders = {f for f in folders if f not in ("/", home)}
    if me[0] and folders:
        remember(me, folders, now)


def forget(session, helper=""):
    """A helper stopped, or a whole session ended."""
    with locked():
        for path in [state_file(session, helper)] if helper else glob.glob(os.path.join(STATE, short(session) + "-*.json")):
            with contextlib.suppress(OSError):
                os.unlink(path)


def release(folder):
    folder, count = os.path.realpath(os.path.expanduser(folder)), 0
    with locked():
        for path in glob.glob(os.path.join(STATE, "*.json")):
            state = read_state(path)
            keep = {w: t for w, t in state["folders"].items() if not inside(w, folder)}
            if len(keep) != len(state["folders"]):
                count += len(state["folders"]) - len(keep)
                write_state(path, dict(state, folders=keep))
    print(f"Released {count} record{'' if count == 1 else 's'} under {folder}")


# --- reading arguments -----------------------------------------------------------------------------------

# Options that take a value in the next word, so `git clone --depth 1 URL DIR` is read correctly.
VALUED = {"git": "--depth -b -B --branch -o --origin -u --upload-pack -c --config -j --jobs --reference --reference-if-able "
                 "--separate-git-dir --template --filter --shallow-since --shallow-exclude --server-option --reason --git-dir "
                 "--work-tree", "rsync": "-e --rsh -f --filter --exclude --include --exclude-from --include-from --files-from",
          "python": "--prompt --upgrade-deps", "virtualenv": "-p --python --prompt", "uv": "-p --python --prompt",
          "cp": "-S --suffix", "mv": "-S --suffix", "gh": "-u --upstream-remote-name", "cargo": "-p --package -j --jobs --features --target"}
FOLDER = {"git": "-C", "npm": "--prefix -C", "pnpm": "--dir -C", "yarn": "--cwd", "bun": "--cwd", "uv": "--directory --project"}


def operands(head, args, cwd):
    """Arguments that are not options or option values, and the folder the command works in."""
    kind, plain, words, options = "python" if head.startswith("python") else head, [], iter(args), True
    for word in words:
        name, _, value = word.partition("=")
        if options and word == "--":
            options = False
        elif options and name in FOLDER.get(kind, "").split():
            value = value or next(words, UNKNOWN)
            cwd = None if UNKNOWN in value else os.path.join(cwd or "/", value)
        elif options and word in VALUED.get(kind, "").split():
            next(words, None)
        elif word and not (options and word.startswith("-")):
            plain.append(word)
    return plain, cwd


def letters(args):
    return "".join(a[1:] for a in args if re.match(r"^-[A-Za-z]+$", a))


def paths(words, cwd):
    """Real paths for these words, with globs expanded. Unknown ones are left out."""
    found = []
    for word in words:
        if UNKNOWN in word or not (cwd or os.path.isabs(word)):
            continue
        word = os.path.join(cwd or "/", word)
        found += glob.glob(word) if glob.has_magic(word) else [word]
    return [os.path.realpath(p) for p in found]


# --- the three rules -------------------------------------------------------------------------------------

def find_targets(args):
    """Start folders and name limits of a `find` that deletes. Nothing if it only takes old files, or a path pattern."""
    deletes = "-delete" in args or any(a in ("-exec", "-execdir") and os.path.basename(b) == "rm" for a, b in zip(args, args[1:]))
    old = any(a in ("-mtime", "-mmin", "-ctime", "-atime") and b.startswith("+") for a, b in zip(args, args[1:]))
    files_only = any(a == "-type" and b == "f" for a, b in zip(args, args[1:]))
    if not deletes or (files_only and old) or {"-path", "-wholename", "-regex"} & set(args):
        return [], []
    starts = []
    for arg in args:
        if arg.startswith(("-", "(", "!")):
            break
        starts.append(arg)
    names = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-name", "-iname") and (i == 0 or args[i - 1] not in ("!", "-not"))]
    return starts or ["."], names


def folder_rule(words, cwd, me, now, machine):
    head, args, names = words[0], words[1:], []
    plain, _ = operands(head, args, cwd)
    if head == "rm" and ("r" in letters(args).lower() or "--recursive" in args):
        targets = plain
    elif head == "mv":
        targets = plain if "-t" in args or any(a.startswith("--target-directory") for a in args) else plain[:-1]
        if "-t" in args[:-1]:
            targets = [p for p in plain if p != args[args.index("-t") + 1]]
    elif head == "find":
        targets, names = find_targets(args)
    elif head == "git" and plain[:2] == ["worktree", "remove"]:
        targets, cwd = plain[2:], operands(head, args, cwd)[1]
    else:
        return None
    verb = "Moving" if head == "mv" else "Deleting"
    targets = [t for t in paths(targets, cwd) if machine.is_folder(t)]
    for target in targets:
        found = machine.other_agent(me, target, now, names)
        if found:
            age = max(1, round((now - found[1]) / 60))
            ago = f"{age} min" if age < 90 else f"{round(age / 60)} h"
            return (f"{verb} {target} would take another agent's folder with it: {found[0]}, used {ago} ago. "
                    "That agent is still running. Remove only the folders you created in this task, by name. "
                    "If the whole folder must go, ask the user.")
    for target in targets if not names else []:     # with names only some entries go, and these look at the whole folder
        sock = machine.live_socket(target)
        if sock:
            return (f"{target} holds a socket a running program is using: {sock}. Stop that program first, "
                    "or leave the folder alone.")
        name = machine.other_program(target)
        if name:
            return (f"A running program you did not start ({name}) is working inside {target}. "
                    "Leave the folder alone or ask the user.")
    return None


INSTALL = {"npm": {"install", "i", "ci", "add"}, "pnpm": {"install", "i", "add"}, "yarn": {"install", "add"},
           "bun": {"install", "i", "add"}, "uv": {"sync"}, "cargo": {"build", "test", "run"}}
ELSEWHERE = {"-g", "--global", "--dry-run", "-h", "--help"}         # these write nothing in the working folder


def ram_rule(words, cwd, machine):
    head, args = words[0], words[1:]
    plain, cwd = operands(head, args, cwd)
    where, what = None, None
    if head == "git" and plain[:1] == ["clone"] and len(plain) > 1:
        where, what = plain[2] if len(plain) > 2 else cwd, "A clone"
    elif head == "gh" and plain[:2] == ["repo", "clone"] and len(plain) > 2:
        where, what = plain[3] if len(plain) > 3 else cwd, "A clone"
    elif head == "git" and plain[:2] == ["worktree", "add"] and len(plain) > 2:
        where, what = plain[2], "A worktree"
    elif head == "uv" and plain[:1] == ["venv"]:
        where, what = plain[1] if len(plain) > 1 else cwd, "A virtual environment"
    elif (head == "virtualenv" or (head.startswith("python") and args[:2] == ["-m", "venv"])) and len(plain) > (head != "virtualenv"):
        where, what = plain[-1], "A virtual environment"
    elif head in INSTALL and not ELSEWHERE & set(args) and (
            plain[:1] and plain[0] in INSTALL[head] or head == "yarn" and not plain and not {"-v", "--version"} & set(args)
            or head in ("npm", "pnpm", "yarn", "bun") and plain[:1] == ["run"] and plain[1:] and plain[1].startswith("build")):
        where, what = cwd, "An install or build"
    elif head in ("cp", "rsync") and len(plain) > 1 and ":" not in plain[-1] and (
            re.search("[raR]", letters(args)) or {"--recursive", "--archive"} & set(args)):
        target = paths(plain[-1:], cwd)
        if target and machine.ram_backed(target[0]) and any(
                machine.is_folder(s) and not machine.ram_backed(s) and machine.bigger_than(s, COPY_MB) for s in paths(plain[:-1], cwd)):
            where, what = target[0], f"A folder copy over {COPY_MB:.0f} MB"
    if not where or where.startswith(UNKNOWN) or not (cwd or os.path.isabs(where)):
        return None
    where = os.path.join(cwd or "/", where.split(UNKNOWN)[0])       # /tmp/review-$$ is still under /tmp
    mount = machine.ram_backed(where)
    if not mount:
        return None
    return (f"{what} in {where} would use memory: {mount} is a RAM-backed disk on this machine. "
            "Use a task folder on disk, such as one under your home folder.")


LISTING = re.compile(r"\b(docker|podman)\s+(container\s+)?(ps|ls)\b")


def volume_rule(words, listed):
    """`listed` is true when the same command also lists containers, as in `docker rm $(docker ps -aq)`."""
    head, args = words[0], words[1:]
    if head not in ("docker", "podman") or not args:
        return None
    args = args[1:] if args[0] == "container" else args
    if args[:1] != ["rm"] or "v" in letters(args) or "--volumes" in args:
        return None
    names = [a for a in args[1:] if not a.startswith("-")]

    def ask(*command):
        return subprocess.run([head, *command], capture_output=True, text=True, timeout=3).stdout

    try:
        if listed and any(UNKNOWN in name for name in names):
            names = ask("ps", "-aq").split()
        names = [name for name in names if UNKNOWN not in name]
        found = ask("inspect", "--format", "{{range .Mounts}}{{.Type}} {{.Name}}\n{{end}}", *names) if names else ""
    except (OSError, subprocess.SubprocessError):
        return None
    count = len(re.findall(r"^volume [0-9a-f]{64}$", found, re.M))
    if not count:
        return None
    return (f"This would leave {count} anonymous volume{'s' if count > 1 else ''} behind on disk. "
            f"Use `{head} rm -v` (or `-fv`). Named volumes are kept either way.")


def folders_used(words, cwd):
    """Folders a git command shows this agent is working in, besides the ones it changes into."""
    if words[0] != "git":
        return []
    plain, where = operands("git", words[1:], cwd)
    found = [where] if where != cwd else []
    if plain[:2] == ["worktree", "add"] or plain[:1] == ["clone"]:
        found += plain[2:3]
    return paths([f for f in found if f], where)


def decide(command, cwd, me, now=None, machine=None, record=True):
    """The reason to block, or None. `me` is (session, helper)."""
    now, machine = now or time.time(), machine or Machine()
    worked, listed = [os.path.realpath(cwd)] if cwd else [], LISTING.search(command)
    if QUICK.search(command):
        with contextlib.suppress(ValueError):       # text a shell could not read either
            for words, where in commands(command, cwd):
                if words[0] in ("cd", "pushd", "popd"):
                    if where and machine.is_folder(where):
                        worked.append(os.path.realpath(where))
                    continue
                reason = folder_rule(words, where, me, now, machine) or ram_rule(words, where, machine) or volume_rule(words, listed)
                if reason:
                    return reason
                worked += folders_used(words, where)
    if record:
        note(me, worked, now)
    return None


# --- the command line ------------------------------------------------------------------------------------

def config(tool):
    here = shlex.quote(os.path.realpath(__file__))
    # Without the test, deleting this folder would make every command fail with the code that means "block".
    hook = {"hooks": [{"type": "command", "command": f"[ ! -f {here} ] || python3 {here}", "timeout": 10}]}
    matcher = {"claude": "Bash|Edit|Write", "codex": "Bash"}[tool]
    place = {"claude": "~/.claude/settings.json", "codex": "~/.codex/hooks.json"}[tool]
    print(f"Merge this into {place}" + (", then review and trust it with /hooks in Codex:" if tool == "codex" else ":"))
    print(json.dumps({"hooks": {"PreToolUse": [dict(matcher=matcher, **hook)], "SubagentStop": [hook], "SessionEnd": [hook]}}, indent=2))


def answer(event):
    given, me = event.get("tool_input") or {}, (str(event.get("session_id") or ""), str(event.get("agent_id") or ""))
    if event.get("hook_event_name") in ("SubagentStop", "SessionEnd"):
        return forget(*me) if me[0] and (me[1] or event["hook_event_name"] == "SessionEnd") else None
    if isinstance(given.get("file_path"), str):         # a file edit is never blocked, only noted
        return note(me, [os.path.dirname(os.path.realpath(given["file_path"]))], time.time())
    command = given.get("command")
    command = shlex.join(command) if isinstance(command, list) else command
    return decide(command, event.get("cwd") or os.getcwd(), me) if isinstance(command, str) else None


def main(argv):
    if len(argv) == 2 and argv[0] == "config" and argv[1] in ("claude", "codex"):
        return config(argv[1])
    if len(argv) == 2 and argv[0] == "explain":
        reason = decide(argv[1], os.getcwd(), ("explain", ""), record=False)
        return print("BLOCK: " + reason if reason else "ALLOW")
    if len(argv) == 2 and argv[0] == "release":
        return release(argv[1])
    if argv:
        print(__doc__.strip(), file=sys.stderr)
        return sys.exit(64)

    def too_slow(*_):
        raise TooSlow
    try:
        signal.signal(signal.SIGALRM, too_slow)
        signal.setitimer(signal.ITIMER_REAL, LIMIT_S)
        reason = answer(json.load(sys.stdin))
        signal.setitimer(signal.ITIMER_REAL, 0)
    except (Exception, TooSlow):        # a broken guard must never stop work
        return None
    if reason:
        print("Blocked by agent-guard. " + reason, file=sys.stderr)
        sys.exit(2)
    return None


if __name__ == "__main__":
    main(sys.argv[1:])
