"""The rules behind guard.py: read a hook event, look at the machine, and answer."""
import contextlib
import json
import os
import re
import shlex
import signal
import stat
import sys
import time

import machine as machines
from gitwork import first_look, unsaved, work_rule
from machine import Machine, forget, inside, log_block, release, remember, rest, show_blocked
from shell import SOURCES, UNKNOWN, commands, letters, operands, paths

COPY_MB = float(os.environ.get("AGENT_GUARD_COPY_MB", "100"))    # largest folder copy allowed onto a RAM disk
LIMIT_S = 5                                                      # a slower answer than this allows the command
QUICK = re.compile(r"\b(rm|mv|find|git|gh|npm|pnpm|yarn|bun|uv|python[\d.]*|virtualenv|cargo|cp|rsync|docker|podman|cd|pushd"
                   r"|kill|pkill|killall|fuser|kill-port)\b")


class TooSlow(BaseException):
    """Not an Exception, so that no handler for ordinary problems can swallow it."""


# --- the rules -------------------------------------------------------------------------------------------

def find_targets(args):
    """Start folders and name limits of a `find` that deletes. Nothing if it only takes old files, empty folders or a path pattern."""
    deletes = "-delete" in args or any(a in ("-exec", "-execdir") and os.path.basename(b) == "rm" for a, b in zip(args, args[1:]))
    old = any(a in ("-mtime", "-mmin", "-ctime", "-atime") and b.startswith("+") for a, b in zip(args, args[1:]))
    files_only = any(a == "-type" and b == "f" for a, b in zip(args, args[1:]))
    if not deletes or (files_only and old) or {"-empty", "-path", "-wholename", "-regex"} & set(args):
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
    emptied = paths([t[:-1] for t in targets if t == "*" or t.endswith("/*")] if head != "find" else [], cwd)
    targets = [t for t in paths(targets, cwd, links=False) if machine.is_folder(t)]
    home = os.path.realpath(os.path.expanduser("~"))
    if any(inside(home, folder) for folder in emptied):
        return f"{verb} this would take the whole home folder. Ask the user."
    for target in targets:
        if inside(home, target) and not names:
            return f"{verb} {target} would take the whole home folder. Ask the user."
        found = machine.other_agent(me, target, now, names)
        if found:
            age = max(1, round((now - found[1]) / 60))
            ago = f"{age} min" if age < 90 else f"{round(age / 60)} h"
            return (f"{verb} {target} would take another agent's folder with it: {found[0]}, used {ago} ago. "
                    "That agent is still running. Remove only the folders you created in this task, by name. "
                    "If the whole folder must go, ask the user.")
    all_of_it = head == "rm" or head == "git" and ("f" in letters(args) or "--force" in args) or (      # git itself refuses otherwise
        head == "find" and not names and not {a for a in args if a.startswith("-") and len(a) > 1} - {"-delete", "-depth", "-mindepth", "-type", "-exec"})
    for target, inner in [(t, False) for t in targets[:20]] + [(t, True) for t in emptied] if all_of_it and not machine.past else []:
        lost = unsaved(target, me, now, inner)
        if lost:
            return (f"Deleting {target} would lose {lost[1]} in {lost[0]}, which the guard did not see this session make. "
                    "Commit and push it, or ask the user.")
    one_kind = names or head == "find" and "-type" in args and "d" not in args
    for target in targets if not one_kind else []:     # with names only some entries go, and these look at the whole folder
        sock = machine.live_socket(target)
        if sock:
            return (f"{target} holds a socket a running program is using: {sock}. Stop that program first, "
                    "or leave the folder alone.")
        name = machine.other_program(target, me[0])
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


def volume_rule(words, listed):
    """`listed` is true when the same command also lists containers, as in `docker rm $(docker ps -aq)`."""
    head, args = words[0], words[1:]
    if head not in ("docker", "podman") or not args:
        return None
    args = args[1:] if args[0] == "container" else args
    if args[:1] != ["rm"] or "v" in letters(args) or "--volumes" in args:
        return None
    names = [a for a in args[1:] if not a.startswith("-")]
    if listed and any(UNKNOWN in name for name in names):
        names = (machines.ask(head, "ps", "-aq") or "").split()
    found = [machines.ask(head, "inspect", "--format", "{{range .Mounts}}{{.Type}} {{.Name}}\n{{end}}", name) or ""
             for name in names[:20] if UNKNOWN not in name]
    count = len(re.findall(r"^volume [0-9a-f]{64}$", "\n".join(found), re.M))
    if not count:
        return None
    return (f"This would leave {count} anonymous volume{'s' if count > 1 else ''} behind on disk. "
            f"Use `{head} rm -v` (or `-fv`). Named volumes are kept either way.")


FINDERS = {"lsof", "pgrep", "pidof"}         # programs whose output is process numbers


def numbers(text):
    return [int(n) for n in re.findall(r"(?<![\w.])\d+(?![\w.])", text or "")]


def aims(head, args):
    """What kill, pkill or killall is pointed at: its arguments without the signal. None if it only asks (-0, -l)."""
    rest, sent, words = [], False, iter(args)
    for word in words:
        if word in ("-l", "-L", "--list"):
            return None
        if word == "--":
            return rest + list(words)
        if word == "--signal" or word == "-s" and head != "pkill" or word == "-n" and head == "kill":
            word = "-" + next(words, "")
        elif word.startswith("--signal="):
            word = "-" + word[len("--signal="):]
        if not (sent and head == "kill") and re.match(r"^-(\d+|(SIG)?[A-Z][A-Z0-9]+)$", word):
            sent = True
            if word == "-0":
                return None
        else:
            rest.append(word)
    return rest


def doomed_processes(words, cwd, machine, earlier):
    """The processes a command would stop. `earlier` holds the commands before it, for `kill $(lsof -ti:3000)`."""
    head, args = words[0], words[1:]
    if head == "fuser" and "k" in letters(args):
        return numbers(machines.ask("fuser", *[a for a in args if not a.startswith("-") and UNKNOWN not in a]))
    if head == "kill-port" or head in ("npx", "bunx", "pnpx") and "kill-port" in args:
        return [n for port in args if port.isdigit()
                for n in numbers(machines.ask("lsof", "-t", "-sTCP:LISTEN", f"-iTCP:{port}") or machines.ask("fuser", f"{port}/tcp"))]
    rest = aims(head, args) if head in ("kill", "pkill", "killall") else None
    if not rest:
        return []
    if head == "killall":
        return [n for a in rest if not a.startswith("-") and UNKNOWN not in a for n in numbers(machines.ask("pgrep", "-x", a))]
    if head == "pkill":         # pgrep takes the same options, except those that print
        rest = [re.sub("[ec]", "", a) if re.match(r"^-[a-z]+$", a) else a for a in rest if a not in ("--echo", "--count")]
        return [] if any(UNKNOWN in a for a in rest) else numbers(machines.ask("pgrep", *[a for a in rest if a != "-"]))
    found = [int(a) for a in rest if a.isdigit()]
    for group in [a[1:] for a in rest if re.match(r"^-\d+$", a)]:         # kill -- -N stops a group, and -1 stops everything
        found += list(machine.programs) if group == "1" else numbers(machines.ask("pgrep", "-g", group))
    for word in [a for a in rest if UNKNOWN in a]:
        text = SOURCES.get(word[word.index(UNKNOWN) + 1:][:1])          # $(...), or what came through a pipe
        text = re.sub(r"^\s*<", "cat ", text) if text else text
        found += listed([w for w, _ in commands(text, cwd, depth=1)] if text else earlier, cwd)
    return found


def listed(source, cwd):
    """The process numbers these commands print."""
    for at, words in reversed(list(enumerate(source))):
        if any(UNKNOWN in w for w in words):
            continue
        if words[0] in FINDERS:
            return numbers(machines.ask(*words))
        if words[0] in ("cat", "head", "tail") and len(words) > 1:
            with contextlib.suppress(OSError), open(os.path.join(cwd or "/", words[-1])) as handle:
                return numbers(handle.read(40))
        if words[0] == "ps":            # ps aux | grep NAME | grep -v grep | awk '{print $2}'
            for after in source[at + 1:]:
                plain, _ = operands(after[0], after[1:], cwd)
                pattern = plain[:1] if after[0] in ("grep", "egrep", "rg") and "v" not in letters(after[1:]) else re.findall(
                    r"/([^/]+)/", " ".join(plain)) if after[0] == "awk" else []
                if pattern:
                    return numbers(machines.ask("pgrep", "-f", "--", pattern[0]))
            return []
    return []


def process_rule(words, cwd, me, machine, earlier):
    others = []
    for pid in doomed_processes(words, cwd, machine, earlier):
        name = machine.programs.get(pid, (0, None))[1]
        if name is None or name in FINDERS or pid == os.getpid():       # another guard's pgrep can match the same words
            continue
        owner = machine.owner(pid, me[0])
        if owner == "self":
            return f"This would stop {name} (process {pid}), which this agent runs in. Name the exact process you want to stop."
        if owner in ("agent", "outside"):
            others.append((name, pid, owner))
    if not others:
        return None
    name, pid, owner = others[0]
    more = f" and {len(others) - 1} more" if len(others) > 1 else ""
    who = "another running agent started" if owner == "agent" else "you did not start"
    return (f"This would stop {name} (process {pid}){more}, which {who}. Use another port, or stop only processes you started, "
            "by number. If it must go, ask the user.")


def folders_used(words, cwd):
    """Folders a git command shows this agent is working in, besides the ones it changes into."""
    if words[0] != "git":
        return []
    plain, where = operands("git", words[1:], cwd)
    found = [where] if where != cwd else []
    if plain[:2] == ["worktree", "add"] or plain[:1] == ["clone"]:
        found += plain[2:3]
    return paths([f for f in found if f], where)


LISTING = re.compile(r"\b(docker|podman)\s+(container\s+)?(ps|ls)\b")


def decide(command, cwd, me, now=None, machine=None, record=True):
    """The reason to block, or None. `me` is (session, helper)."""
    now, machine = now or time.time(), machine or Machine()
    worked, listed, earlier = [os.path.realpath(cwd)] if cwd else [], LISTING.search(command), []
    if QUICK.search(command):
        with contextlib.suppress(ValueError):       # text a shell could not read either
            for words, where in commands(command, cwd):
                if words[0] in ("cd", "pushd", "popd"):
                    if where and machine.is_folder(where):
                        worked.append(os.path.realpath(where))
                    continue
                reason = (folder_rule(words, where, me, now, machine) or process_rule(words, where, me, machine, earlier)
                          or work_rule(words, where, me, now, machine, earlier) or ram_rule(words, where, machine) or volume_rule(words, listed))
                earlier.append(words)
                if reason:
                    return reason
                worked += folders_used(words, where)
    if record:
        note(me, worked, now)
    return None


def note(me, folders, now):
    remember(me, folders, now)
    first_look(me, folders, now)


# --- the command line ------------------------------------------------------------------------------------

HOME = os.path.expanduser("~/.local/share/agent-guard")
SETTINGS = {"claude": "~/.claude/settings.json", "codex": "~/.codex/hooks.json"}
MATCHER = {"claude": "Bash|Edit|Write|NotebookEdit", "codex": "Bash"}


def entries(tool, program):
    """The hooks to add, by event."""
    here = shlex.quote(program)
    # Without the test, deleting the guard would make every command fail with the code that means "block".
    hook = {"hooks": [{"type": "command", "command": f"[ ! -f {here} ] || python3 {here}", "timeout": 10}]}
    return {"PreToolUse": dict(matcher=MATCHER[tool], **hook), "SubagentStop": hook, "Stop": hook,
            "SessionEnd": {"hooks": [dict(hook["hooks"][0], timeout=3)]}}        # Codex allows no more than 3 seconds here


def config(tool):
    print(f"Merge this into {SETTINGS[tool]}" + (", then review and trust it with /hooks in Codex:" if tool == "codex" else ":"))
    print(json.dumps({"hooks": {event: [entry] for event, entry in entries(tool, os.path.join(os.path.dirname(os.path.realpath(__file__)), "guard.py")).items()}}, indent=2))


def replace(path, text, mode):
    temp = f"{path}.{os.getpid()}"
    with open(temp, "w") as handle:
        os.chmod(temp, mode)
        handle.write(text)
    os.replace(temp, path)


def change_settings(tool, add):
    """Add or remove only this guard's hooks. The file as it was before the guard is kept beside it."""
    path, mine, before = os.path.realpath(os.path.expanduser(SETTINGS[tool])), shlex.quote(os.path.join(HOME, "guard.py")), ""
    with contextlib.suppress(FileNotFoundError), open(path) as handle:
        before = handle.read()
    try:
        data = json.loads(before or "{}")
        hooks = data.setdefault("hooks", {})
        present = False
        for event, entry in entries(tool, os.path.join(HOME, "guard.py")).items():
            groups = []
            for group in hooks.get(event, []):
                rest = [h for h in group["hooks"] if mine not in h.get("command", "")]
                present = present or len(rest) < len(group["hooks"])
                if rest or not group["hooks"]:
                    groups.append(dict(group, hooks=rest))
            hooks[event] = groups + ([entry] if add else [])
            if not hooks[event]:
                del hooks[event]
    except (ValueError, KeyError, TypeError, AttributeError) as problem:
        sys.exit(f"{path} is not in the expected form ({problem}). Nothing was changed. Use `guard.py config {tool}` and paste it.")
    if not hooks:
        del data["hooks"]
    if data == json.loads(before or "{}") or not (add or present):
        return print(f"{path} needed no change")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode, kept = stat.S_IMODE(os.stat(path).st_mode) if before else 0o600, path + ".before-agent-guard"
    if before and not present:
        replace(kept, before, mode)
    replace(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n", mode)
    print(f"{'Added to' if add else 'Removed from'} {path}" + (f". The file from before is {kept}" if os.path.exists(kept) else ""))


def install(tool):
    source = os.path.dirname(os.path.realpath(__file__))
    os.makedirs(HOME, exist_ok=True)
    for name in ("shell.py", "machine.py", "gitwork.py", "rules.py", "guard.py"):
        with open(os.path.join(source, name)) as handle:
            replace(os.path.join(HOME, name), handle.read(), 0o644)
    change_settings(tool, True)
    print("New sessions use it. " + ("Codex asks you to trust it first: open /hooks in Codex." if tool == "codex" else
                                     "Check with /hooks in Claude Code."))


def answer(event):
    given, me = event.get("tool_input") or {}, (str(event.get("session_id") or ""), str(event.get("agent_id") or ""))
    if event.get("hook_event_name") in ("Stop", "SubagentStop", "SessionEnd"):
        if not me[0]:
            return None
        if event["hook_event_name"] == "SubagentStop":
            return forget(*me) if me[1] else None
        return rest(me[0], time.time(), over=event["hook_event_name"] == "SessionEnd")
    edited = given.get("file_path") or given.get("notebook_path")
    if isinstance(edited, str):         # a file edit is never blocked, only noted
        return note(me, [os.path.dirname(os.path.realpath(edited))], time.time())
    command = given.get("command")
    command = shlex.join(command) if isinstance(command, list) else command
    return decide(command, event.get("cwd") or os.getcwd(), me) if isinstance(command, str) else None


def main(argv, usage):
    if len(argv) == 2 and argv[1] in SETTINGS and argv[0] in ("config", "install", "uninstall"):
        return {"config": config, "install": install, "uninstall": lambda tool: change_settings(tool, False)}[argv[0]](argv[1])
    if len(argv) == 2 and argv[0] == "explain":
        reason = decide(argv[1], os.getcwd(), ("explain", ""), record=False)
        return print("BLOCK: " + reason if reason else "ALLOW")
    if len(argv) == 2 and argv[0] == "release":
        return release(argv[1])
    if argv == ["blocked"]:
        return show_blocked(20)
    if argv:
        print(usage.strip(), file=sys.stderr)
        return sys.exit(64)

    def too_slow(*_):
        raise TooSlow
    try:
        signal.signal(signal.SIGALRM, too_slow)
        signal.setitimer(signal.ITIMER_REAL, LIMIT_S)
        event = json.load(sys.stdin)
        reason = answer(event)
        signal.setitimer(signal.ITIMER_REAL, 0)
    except (Exception, TooSlow):        # a broken guard must never stop work
        return None
    if reason:
        log_block(str(event.get("session_id") or ""), str(event["tool_input"]["command"]), reason)
        print("Blocked by agent-guard. " + reason, file=sys.stderr)
        sys.exit(2)
    return None

