"""What is true on this machine right now: folders, sockets, processes, and which agent worked where.

It changes nothing outside its own folder, STATE. That holds one file for each agent (the folders it used, when it began,
and what was already changed in each repository) and a list of the commands that were blocked."""
import contextlib
import fcntl
import fnmatch
import functools
import json
import os
import re
import stat
import time

from shell import SHELLS

STATE = os.path.expanduser(os.environ.get("AGENT_GUARD_STATE", "~/.local/state/agent-guard"))
BLOCKED = os.path.join(STATE, "blocked.jsonl")
HOURS = float(os.environ.get("AGENT_GUARD_HOURS", "24"))         # how long another agent's folder stays protected
SESSION = re.compile(r"(?:^|[\0 ])(CLAUDE_CODE_SESSION_ID|CODEX_THREAD_ID)=([^\0 ]+)")
AGENT_PID = re.compile(r"(?:^|[\0 ])CLAUDE_PID=(\d+)")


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
    return ps("-o", "lstart=", "-p", str(pid)).strip() or None


def ended(pid):
    """Is this process over, and only waiting for its parent to notice?"""
    with open(f"/proc/{pid}/stat") as handle:
        text = handle.read()
    rest = text[text.rindex(")") + 2:].split()
    return rest[0] in "ZX" and int(rest[17]) <= 1       # more threads: only the first one is over


def parent(pid):
    """The parent process number and the program's name."""
    if os.path.isdir("/proc/self"):
        with open(f"/proc/{pid}/stat") as handle:
            text = handle.read()
        return int(text[text.rindex(")") + 2:].split()[1]), text[text.index("(") + 1:text.rindex(")")]
    up, name = ps("-o", "ppid=,comm=", "-p", str(pid)).split(None, 1)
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


def environment(pid):
    """The variables a process was started with, as one string. Empty if they cannot be read."""
    try:
        with open(f"/proc/{pid}/environ", errors="replace") as handle:
            return handle.read()
    except OSError:
        pass
    if os.path.isdir("/proc/self"):
        return ""
    return ps("eww", "-o", "command=", "-p", str(pid))


class Machine:
    """Each answer is looked up once per command."""
    past = False        # replay.py sets this, because files from back then cannot be checked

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
    def programs(self):
        """{pid: (parent, name)} for every process that is still running."""
        found = {}
        if os.path.isdir("/proc/self"):
            for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
                with contextlib.suppress(OSError, ValueError):
                    if not ended(pid):
                        found[pid] = parent(pid)
            return found
        for line in ps("-axo", "pid=,ppid=,stat=,comm=").splitlines():
            pid, up, state, name = line.split(None, 3)
            if not state.startswith("Z"):
                found[int(pid)] = int(up), os.path.basename(name)
        return found

    @functools.cached_property
    def agent(self):
        return (agent_process() or [0])[0]

    def line(self, pid):
        """A process and everything above it."""
        seen = []
        while pid in self.programs and pid not in seen:
            seen.append(pid)
            pid = self.programs[pid][0]
        return seen

    def owner(self, pid, session):
        """Who started a process: "me", "self" (this agent or a program above it), "agent" (another running agent),
        "finished" (an agent that has ended) or "outside" (the user or the system)."""
        if pid in self.line(self.agent):
            return "self"
        text = environment(pid)
        told = dict(SESSION.findall(text))
        below = self.agent in self.line(pid)
        # One Codex server can run several sessions, so being below it proves nothing. Its session number does.
        if below and told.get("CODEX_THREAD_ID", session) == session or session in told.values():
            return "me"
        if not told:
            return "outside"
        agent = AGENT_PID.search(text)
        running = agent and int(agent[1]) in self.programs or any(
            os.path.basename(path).startswith(short(number)) for path, *_ in self.records for number in told.values())
        return "agent" if running else "finished"

    def other_program(self, folder, session=""):
        """The name of a program working in folder that this agent did not start. Linux only."""
        if not os.path.isdir("/proc/self"):
            return None
        for pid, (_, name) in self.programs.items():
            with contextlib.suppress(OSError):
                if inside(os.readlink(f"/proc/{pid}/cwd"), folder) and self.owner(pid, session) in ("agent", "outside"):
                    return name
        return None

    @functools.cached_property
    def records(self):
        """(file, folder, last used) for every agent that is still running."""
        found, alive = [], {}
        for path in files():
            state = read_state(path)
            agent = state.get("agent")
            if agent:
                if agent[0] not in alive:
                    alive[agent[0]] = started(agent[0])
                if alive[agent[0]] != agent[1]:
                    continue
            found += [(path, where, when) for where, when in state["folders"].items()]
        return found

    def other_agent(self, me, folder, now, names=(), fits=lambda where: True):
        """The latest (folder, time) inside this folder used by another running agent."""
        mine = state_file(*me)
        found = [(where, when) for path, where, when in self.records
                 if path != mine and now - when < HOURS * 3600 and doomed(where, folder, names) and fits(where)]
        return max(found, key=lambda f: f[1], default=None)


# --- which agent worked where ----------------------------------------------------------------------------
# One file for each agent: a session's main agent, or one of its helpers.

def short(text):
    """A session number as a file name."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", text)[:80]


def files(pattern="*.json"):
    with contextlib.suppress(OSError):
        return [os.path.join(STATE, name) for name in os.listdir(STATE) if fnmatch.fnmatch(name, pattern)]
    return []


def ask(*command, cwd=None, seconds=2):
    """The output of a command that only reads, or None if it failed."""
    import subprocess       # only some commands need it, and it slows down every start
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_SSH_COMMAND="ssh -o BatchMode=yes", GIT_ASKPASS="true",
               GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="file:git:http:https:ssh", LC_ALL="C")
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=seconds, cwd=cwd, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def ps(*args):
    return ask("ps", *args) or ""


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
def locked(name="lock"):
    """Parallel hooks take turns to read and rewrite the records."""
    os.makedirs(STATE, mode=0o700, exist_ok=True)
    with open(os.path.join(STATE, name), "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def remember(me, folders, now):
    """Note the folders this agent works in. The first note of a session also fixes when it began."""
    if not me[0]:
        return
    home, path, agent = os.path.realpath(os.path.expanduser("~")), state_file(*me), agent_process()
    folders = {f for f in folders if f not in ("/", home)}
    with locked():
        old = read_state(path)
        fresh = {f: t for f, t in old["folders"].items() if now - t < HOURS * 3600}
        if not me[1] and old.get("since") and old.get("agent") == agent and "waiting" not in old and all(now - fresh.get(f, 0) < 60 for f in folders):
            return
        fresh.update({f: now for f in folders})
        waiting, away, begin = old.pop("waiting", None), old.get("away", []), idle_from(me[0], now)
        if begin and not me[1]:
            away = away[-200:] + [[begin, now]]
        elif begin and not old.get("since"):            # a new helper starts before its lead does anything in this turn
            lead = read_state(state_file(me[0]))
            write_state(state_file(me[0]), dict(lead, away=lead.get("away", [])[-200:] + [[begin, now]], waiting=now))
        seen = {"seen": now} if me[1] else {}
        write_state(path, dict(old, agent=agent, since=old.get("since") or now, folders=fresh, away=away, **seen))


def rest(session, now, over=False):
    """The agent waits for the user from here on, or the session is over. What changes until its next command is not its work."""
    path = state_file(session)
    with locked():
        state = read_state(path)
        if state.get("since"):
            write_state(path, dict(state, waiting=state.get("waiting") or now))
    if over:
        forget(session)


def idle_from(session, now):
    """Since when neither this session nor a helper has worked. None if one is at work."""
    waiting = read_state(state_file(session)).get("waiting")
    for path in files(short(session) + "-*.json") if waiting else ():
        state = read_state(path)
        if state.get("seen"):
            if state.get("agent") and now - state["seen"] < 3600:
                return None
            waiting = max(waiting, state["seen"])
    return waiting


def spans(me, now):
    """The times when this session was not at work: before it began, and while it waited for the user."""
    begin = idle_from(me[0], now)
    return [[0, since(me, now)]] + read_state(state_file(me[0])).get("away", []) + ([[begin, now]] if begin else [])


def during(moment, times):
    return any(begin <= moment < end for begin, end in times)


def first_looks(session):
    """{top folder: {"when", "changed": {path: [last commit then, when, blob]}}} for this session and its helpers."""
    found = {}
    for path in files(short(session) + "-*.json"):
        for root, look in read_state(path).get("looks", {}).items():
            known = found.setdefault(root, {"when": 0, "changed": {}, "pending": False})
            found[root] = {"when": max(known["when"], look["when"]), "changed": dict(look["changed"], **known["changed"]),
                           "pending": known["pending"] or look.get("pending", False)}
    return found


def keep_first_look(me, root, changed, now, pending=False):
    path = state_file(*me)
    with locked():
        state = read_state(path)
        write_state(path, dict(state, looks=dict(state.get("looks", {}), **{root: {"when": now, "changed": changed, "pending": pending}})))


def since(me, now):
    """When this session was first seen. What is older was here before it."""
    return min([read_state(path).get("since") or now for path in files(short(me[0]) + "-*.json")], default=now)


def forget(session, helper="", days=7):
    """A helper stopped, or a whole session ended. Its folders are free. The rest stays in case it is resumed."""
    with locked():
        for path in [state_file(session, helper)] if helper else files(short(session) + "-*.json"):
            state = read_state(path)
            if state.get("since"):
                seen = {"seen": time.time()} if helper else {}
                write_state(path, {k: v for k, v in dict(state, folders={}, **seen).items() if k != "agent"})
        for path in files():
            with contextlib.suppress(OSError):
                if time.time() - os.stat(path).st_mtime > days * 86400:
                    os.unlink(path)


def log_block(session, command, reason):
    """Keep what was stopped, so you can judge the guard later. The command may hold secrets, so only you can read the file."""
    with contextlib.suppress(OSError):
        os.makedirs(STATE, mode=0o700, exist_ok=True)
        with open(os.open(BLOCKED, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a") as handle:
            handle.write(json.dumps({"when": time.time(), "session": session, "command": command[:400], "reason": reason}) + "\n")


def show_blocked(count):
    rows = []
    with contextlib.suppress(OSError), open(BLOCKED) as handle:
        rows = [json.loads(line) for line in handle if line.endswith("}\n")]
    print(f"{len(rows)} blocked since {time.strftime('%Y-%m-%d', time.localtime(rows[0]['when']))}" if rows else "Nothing has been blocked yet.")
    for row in rows[-count:]:
        print(f"\n{time.strftime('%Y-%m-%d %H:%M', time.localtime(row['when']))}  {' '.join(row['command'].split())[:150]}\n  {row['reason']}")


def release(folder):
    folder, count = os.path.realpath(os.path.expanduser(folder)), 0
    with locked():
        for path in files():
            state = read_state(path)
            keep = {w: t for w, t in state["folders"].items() if not inside(w, folder)}
            if len(keep) != len(state["folders"]):
                count += len(state["folders"]) - len(keep)
                write_state(path, dict(state, folders=keep))
    print(f"Released {count} record{'' if count == 1 else 's'} under {folder}")
