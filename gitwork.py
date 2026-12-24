"""What a git command, or deleting a repository, would lose that exists nowhere else and that this session did not make.

Everything here only reads. Git can be told by a repository's own settings to run programs, so every call goes through
`git`, which switches those settings off."""
import contextlib
import functools
import os
import re

import machine as machines
from machine import inside
from shell import UNKNOWN, letters, operands

RAW = re.compile(r":\d+ \d+ [0-9a-f]+ ([0-9a-f]+) [A-Z]\d*\0([^\0]*)")          # one row of `git log --raw -z`
OFF = ("--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "log.showSignature=false",
       "-c", "core.quotePath=false")
MADE = {"node_modules", ".venv", "venv", "__pycache__", "site-packages", "target", "dist", "build", "vendor", ".next", ".tox", ".cache", ".git",
        ".mypy_cache", ".pytest_cache", ".ruff_cache", ".turbo", ".parcel-cache"}
KEEP = re.compile(r"(^|/)(\.env[^/]*|[^/]*\.(db|sqlite3?|pem|key))$")          # ignored by git, but not rebuilt by a build


@functools.lru_cache(maxsize=None)
def own_settings(repo):
    """Names of the settings a repository brings with it. None if they cannot be read."""
    rows = machines.ask("git", "config", "--list", "--show-scope", "--name-only", "-z", cwd=repo)
    rows = None if rows is None else rows.split("\0")
    return rows and [name for scope, name in zip(rows[::2], rows[1::2]) if scope in ("local", "worktree")]


def git(*args, cwd, seconds=2):
    """The output of a git command that only reads, or None. Nothing named in the repository's own settings is run."""
    names = own_settings(cwd)
    if names is None:
        return None
    off = []
    for driver in {name.rpartition(".")[0] for name in names if name.startswith("filter.")}:
        if "=" in driver:           # cannot be switched off with -c, so do not look
            return None
        off += ["-c", f"{driver}.clean=", "-c", f"{driver}.process=", "-c", f"{driver}.required=false"]
    return machines.ask("git", *OFF, *off, *args, cwd=cwd, seconds=seconds)


def enclosing(folder):
    """The top folder of the repository that holds this folder, or None."""
    while not os.path.lexists(os.path.join(folder, ".git")):
        folder, before = os.path.dirname(folder), folder
        if folder == before:
            return None
    return folder


def status(repo, *where, new=True, seconds=2):
    """(two status letters, path from the top folder) for each change, without deletions, which lose nothing more. None if unknown."""
    rows = git("status", "--porcelain", "-z", "--no-renames", "--ignore-submodules=all", *([] if new else ["--untracked-files=no"]),
               "--", *where, cwd=repo, seconds=seconds)
    return None if rows is None else [(row[:2], row[3:]) for row in rows.split("\0") if len(row) > 3 and "D" not in row[:2]]


def changes(repo, *where, new=True):
    return status(repo, *where, new=new) or []


def stashes(root):
    """{commit: (time, {path: blob})} for each stash, with the new files it holds."""
    found = {}
    for row in (git("stash", "list", "--format=%H %ct", cwd=root) or "").splitlines()[:20]:
        commit, when = row.split()
        text = (git("diff", "--raw", "--no-abbrev", "--no-renames", "-z", commit + "^1", commit, cwd=root) or "") + (
            git("diff-tree", "--root", "-r", "--no-commit-id", "--raw", "--no-abbrev", "-z", commit + "^3", cwd=root) or "")
        found[commit] = int(when), {path: blob for blob, path in RAW.findall(text)}
    return found


def unsaved_since(root, known, without=None):
    """Those of these {path: [last commit then, when, blob]} that were not saved since: committed in this checkout, or put in a
    commit or a stash as they were. `without` is a stash that is about to go."""
    if not known:
        return {}
    begun = f"--since={int(min(when for _, when, _ in known.values()))}"
    here = [part.partition("\n") for part in (git("log", "-g", "-m", begun, "--format=%x01%H", "--name-only", "HEAD", cwd=root) or "").split("\1")]
    everywhere = git("log", "--exclude=refs/stash", "--all", "-m", begun, "--format=", "--raw", "--no-abbrev", "--no-renames", "-z", cwd=root) or ""
    blobs, held = {blob for blob, _ in RAW.findall(everywhere)}, {}
    for commit, (when, files) in stashes(root).items():
        if commit != without:
            blobs |= set(files.values())
            held.update({path: max(when, held.get(path, 0)) for path in files})
    left = {}
    for path, (head, when, blob) in known.items():
        named = {name for commit, _, names in here if commit != head for name in names.splitlines()}
        committed = path in named or path.endswith("/") and (any(name.startswith(path) for name in named) or (path + "\0") in everywhere)
        if not committed and blob not in blobs and not (without is None and held.get(path, 0) >= int(when)):
            left[path] = known[path]
    return left


def first_look(me, folders, now):
    """Write down what someone else had changed in each repository before this session, or this turn, first worked there."""
    roots = {enclosing(folder) for folder in folders} - {None} if me[0] else set()
    times = machines.spans(me, now)
    begun = max(end for _, end in times)

    def due(pending):
        looks = machines.first_looks(me[0])
        blank = {"when": 0, "changed": {}, "pending": False}
        return [(root, looks.get(root, blank)["changed"]) for root in roots
                if looks.get(root, blank)["when"] < begun or pending and looks[root]["pending"]]
    if not roots or not due(True):
        return
    with machines.locked("look"):           # a command that runs beside this one must not change files before they are written down
        for root, known in due(False):
            machines.keep_first_look(me, root, known, now, pending=True)        # so that a slow repository is only tried once
            rows = status(root, seconds=1)
            if rows is None:
                continue
            dirty = {path for _, path in rows[:2000]}
            stashed = {path for _, files in stashes(root).values() for path in files} if known else set()
            found = {path: known[path] for path in set(known) & stashed}       # it may come back
            found.update(unsaved_since(root, {path: known[path] for path in dirty if path in known}))
            new = [path for path in sorted(dirty - set(found)) if touched(os.path.join(root, path), times)][:500]
            head = (git("rev-parse", "-q", "--verify", "HEAD", cwd=root) or "").strip() if new else ""
            plain = [path for path in new if os.path.isfile(os.path.join(root, path))]
            blobs = dict(zip(plain, (git("hash-object", "--", *plain, cwd=root) or "").split())) if plain else {}
            found.update({path: [head, now, blobs.get(path, "")] for path in new})
            machines.keep_first_look(me, root, found, now)


def touched(path, times, budget=300):
    """Was anything here last changed at one of these times? Looks at up to `budget` files."""
    def then(name):
        with contextlib.suppress(OSError):
            return machines.during(os.lstat(name).st_ctime, times)
        return False
    if not os.path.isdir(path) or os.path.islink(path):
        return then(path)
    for base, _, files in os.walk(path):
        for name in files[:budget]:
            if then(os.path.join(base, name)):
                return True
        budget -= len(files)
        if budget <= 0:
            break
    return False


def not_ours(names, base, root, me, now):
    """Those of these changes that this session did not make. Its own edit to a file does not hide an older one."""
    times = machines.spans(me, now)
    found = [name for name in names if touched(os.path.join(base, name), times)]
    if found or not names:
        return found
    paths = {os.path.relpath(os.path.join(base, name), root) + ("/" if name.endswith("/") else ""): name for name in names}
    known = machines.first_looks(me[0]).get(root, {"changed": {}})["changed"]
    return [paths[path] for path in unsaved_since(root, {path: known[path] for path in paths if path in known})]


def repositories(folder, budget=3000):
    """Repositories in this folder, up to four levels down."""
    found = []
    for base, inner, _ in os.walk(folder):
        budget -= 1
        if budget < 0:
            break
        if os.path.lexists(os.path.join(base, ".git")):
            found.append(base)
        deep = os.path.relpath(base, folder).count(os.sep) >= 3
        inner[:] = [] if deep else [name for name in inner if name not in MADE]
    return found[:30]


def shown(names):
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def unsaved(target, me, now, emptied=False):
    """What deleting this folder would lose: (repository, what). `emptied` means its contents by `*`, which leaves .git."""
    git_folder, times, root = os.path.basename(target) == ".git", machines.spans(me, now), enclosing(target)
    if root and not git_folder and (emptied or root != target):         # a folder inside a repository
        # A whole new folder that is named was meant. New files beside others may have been overlooked.
        rows = [path for _, path in changes(root, target) if target == root or not inside(target, os.path.join(root, path.rstrip("/")))]
        if emptied:                 # `*` leaves names that start with a dot
            rows = [path for path in rows if not os.path.relpath(os.path.join(root, path), target).startswith(".")]
        old = not_ours(rows, root, root, me, now)
        if old:
            return root, f"uncommitted work ({shown(old)})"
    if emptied:
        return None
    for repo in [os.path.dirname(target)] if git_folder else repositories(target):
        old = [] if git_folder else not_ours([path for _, path in changes(repo)], repo, repo, me, now)
        if old:
            return repo, f"uncommitted work ({shown(old)})"
        # `description` is written once, when the repository is made. A worktree has a .git file, and its commits live elsewhere.
        if os.path.isdir(os.path.join(repo, ".git")) and touched(os.path.join(repo, ".git/description"), times):
            for one, many, command in (("commit", "commits", ("log", "--branches", "--not", "--remotes", "--format=%h")),
                                       ("stash", "stashes", ("stash", "list", "--format=%h"))):
                count = len((git(*command, cwd=repo) or "").split())
                if count:
                    return repo, f"{count} {one if count == 1 else many} that no remote has"
    return None


def at_risk(plain, args, repo):
    """What a git command would throw away: (paths, what they are, whether the command names each file).
    Paths start at the top folder, or at repo for clean."""
    flags = letters(args)

    def changed(*where, staged=True):
        """Tracked files with changes. Without `staged`, only what is not in the index, which stays."""
        named = bool(where) and not any(re.search(r"[*?:[]", p) or os.path.isdir(os.path.join(repo, p)) for p in where)
        return [path for state, path in changes(repo, *where, new=False) if staged or state[1] != " "], "uncommitted changes", named
    if plain[0] == "reset" and "--hard" in args:
        return changed()
    if plain[0] == "switch" and ("f" in flags or {"--force", "--discard-changes"} & set(args)):
        return changed()
    if plain[0] == "restore":
        index, files = "--staged" in args or "S" in flags, "--worktree" in args or "W" in flags
        return changed(*plain[1:], staged=index) if files or not index else ([], "", False)
    if plain[0] == "checkout":
        if "f" in flags or "--force" in args:
            return changed()
        if "--" in args:
            where = args[args.index("--") + 1:]
        else:
            where = [p for p in plain[1:] if p == "." or os.path.lexists(os.path.join(repo, p))
                     and git("rev-parse", "-q", "--verify", p, cwd=repo) is None]
        return changed(*where, staged=len(plain) - 1 > len(where)) if where else ([], "", False)        # from a commit, or from the index
    if plain[0] == "clean" and ("f" in flags or "--force" in args) and "n" not in flags and "--dry-run" not in args:
        again = [re.sub("[fq]", "", a) if re.match(r"^-[A-Za-z]+$", a) else a for a in args[args.index("clean") + 1:]]
        rows = git("clean", "-n", *[a for a in again if a not in ("-", "--force", "--quiet")], cwd=repo) or ""
        gone = [line[len("Would remove "):] for line in rows.splitlines() if line.startswith("Would remove ")]
        if "x" in flags.lower() and gone:
            ignored = set((git("check-ignore", "--", *gone, cwd=repo) or "").splitlines())
            gone = [name for g in gone for name in (kept_inside(repo, g) if g in ignored else [g])]
        return gone, "untracked files", False
    return [], "", False


def kept_inside(repo, name, budget=2000):
    """The files here that git ignores but no build makes again, such as .env and databases."""
    if KEEP.search(name):
        return [name]
    found = []
    for base, inner, names in os.walk(os.path.join(repo, name)) if name.rstrip("/") not in MADE else ():
        budget -= 1
        if budget < 0:
            break
        inner[:] = [n for n in inner if n not in MADE]
        found += [os.path.relpath(os.path.join(base, n), repo) for n in names if KEEP.search(n)]
    return found


def merged_whole(repo, commit, remote):
    """Did one commit on the main branch make all of this branch's changes, as a squash merge does?"""
    def lines(text):
        return [line for line in text.splitlines() if line[:1] in ("+", "-")]
    for main in (f"{remote}/HEAD", f"{remote}/main", f"{remote}/master"):
        base = (git("merge-base", main, commit, cwd=repo) or "").strip()
        if base:
            plain = ("--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
            files = [name for name in (git("diff", "--name-only", "-z", *plain, base, commit, cwd=repo) or "").split("\0") if name]
            ours = lines(git("diff", *plain, base, commit, cwd=repo) or "")
            there = (git("log", "-p", "-50", "--format=%x01", *plain, f"{base}..{main}", "--", *files, cwd=repo) or "").split("\1")
            return bool(ours) and any(lines(part) == ours for part in there)
    return False


def push_risk(plain, args, repo):
    """The reason a push would lose commits, or None. Asks the remote, because the local copy may be old."""
    flags = letters(args)
    if "--dry-run" in args or "n" in flags:
        return None
    remote, forced, delete = plain[1] if len(plain) > 1 else "origin", "--force" in args or "f" in flags, "--delete" in args or "d" in flags
    refs = []               # (what is pushed, branch there). Nothing is pushed when a branch is deleted.
    for ref in plain[2:]:
        source, colon, target = ref.lstrip("+").partition(":")
        if delete or colon and not source:
            refs.append(("", target or source))
        elif forced or ref.startswith("+"):
            refs.append((source, target or source))
    if forced and {"--all", "--mirror"} & set(args):
        refs = [(b, b) for b in (git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=repo) or "").split()[:20]]
    elif forced and not plain[2:]:
        refs = [("HEAD", "HEAD")]
    if not refs:
        return None
    here = (git("branch", "--show-current", cwd=repo) or "").strip()
    mine = {(git("config", key, cwd=repo) or "").strip() for key in ("user.email", "user.name")} - {""}
    programs = any(re.match(r"core\.gitproxy|credential\..*helper", name) for name in own_settings(repo) or [])
    for source, target in refs:
        target = here if target == "HEAD" else target.replace("refs/heads/", "")
        if not target or UNKNOWN in source + target:
            continue
        there = None if programs else git("ls-remote", "--upload-pack=git-upload-pack", remote, f"refs/heads/{target}", cwd=repo, seconds=3)
        there = (there or git("rev-parse", "-q", "--verify", f"refs/remotes/{remote}/{target}", cwd=repo) or "").split()[:1]
        if not there:
            continue            # a new branch
        main = target in ("main", "master")
        if main and not source:
            return f"This would delete {remote}/{target}. Ask the user."
        if source and git("merge-base", "--is-ancestor", there[0], source, cwd=repo) is not None:
            continue            # nothing would be lost
        if git("cat-file", "-e", there[0], cwd=repo) is None:
            return f"{remote}/{target} has commits you have not fetched, and this would erase them. Fetch first" + (
                ", then use --force-with-lease." if source else ".")
        elsewhere, form = ["--not", f"--exclude={remote}/{target}", "--remotes"], "--format=%ae%x09%an%x09%at%x09%s"
        if main:
            only = [f"{source}..{there[0]}"]
        elif source:                # not those that were only rebased
            only = ["--cherry-pick", "--right-only", "--no-merges", f"{source}...{there[0]}", *elsewhere]
        else:
            only = [there[0], *elsewhere, "--branches"]
        lost = [row.split("\t") for row in (git("log", form, *only, cwd=repo) or "").splitlines()]
        lost = lost if main else [row for row in lost if not mine & set(row[:2])]
        if lost and not main:
            if source:              # rebased with a conflict, but still there under the same name, time and title
                kept = (git("log", form, f"{there[0]}..{source}", cwd=repo) or "").splitlines()
                lost = [row for row in lost if "\t".join(row) not in kept]
            elif merged_whole(repo, there[0], remote):
                lost = []
        if lost:
            return (f"This would erase {len(lost)} commit{'s' if len(lost) != 1 else ''}{'' if main else ' by someone else'} "
                    f"from {remote}/{target}. {'Push to another branch' if source else 'If it was merged, fetch first'}, or ask the user.")
    return None


def work_rule(words, cwd, me, now, machine, earlier=()):
    if words[0] != "git":
        return None
    args = words[1:]
    plain, repo = operands("git", args, cwd)
    if not plain or plain[0] not in ("reset", "checkout", "switch", "restore", "clean", "stash", "push") or not repo or not os.path.isdir(repo):
        return None
    if plain[0] == "push":
        return push_risk(plain, args, repo)
    if plain[0] == "stash":
        if plain[1:2] not in (["drop"], ["clear"]):
            return None
        root, held = enclosing(os.path.realpath(repo)), list(stashes(repo).items())
        if any(w[0] == "git" and operands("git", w[1:], cwd)[0][:2] in (["stash"], ["stash", "push"], ["stash", "save"]) for w in earlier):
            theirs = not_ours([path for _, path in changes(repo, new=False)], root, root, me, now) if root else []      # stash && stash drop
            return f"This would discard changes the guard did not see this session make: {shown(theirs)}. Commit them first, or ask the user." if theirs else None
        if plain[1] == "drop":
            which = re.search(r"\d+", " ".join(plain[2:]))
            held = held[int(which[0]) if which else 0:][:1]
        away = machines.spans(me, now)
        old = sum(machines.during(when, away) and machines.during(when + 0.999, away) for _, (when, _) in held)     # git keeps whole seconds
        if old:
            return f"This would delete {old} stash{'es' if old > 1 else ''} the guard did not see this session make. Leave them or ask the user."
        known = machines.first_looks(me[0]).get(root, {"changed": {}})["changed"]
        for commit, (_, files) in held:
            theirs = list(unsaved_since(root, {path: known[path] for path in files if path in known}, without=commit))
            if theirs:
                return f"This stash holds changes the guard did not see this session make: {shown(theirs)}. Apply it or commit them first, or ask the user."
        return None
    if any(UNKNOWN in a for a in args):
        return None
    gone, what, named = at_risk(plain, args, repo)
    root = enclosing(os.path.realpath(repo)) if gone else None
    if not root:
        return None
    theirs = not_ours(gone, repo if plain[0] == "clean" else root, root, me, now)
    # Another agent in the same checkout. Its own worktree inside this one is not touched.
    other = None if theirs or named else machine.other_agent(me, root, now, fits=lambda where: enclosing(where) == root)
    if not other and not theirs:
        return None
    why = "the guard did not see this session make" if theirs else f"may belong to another running agent that uses {other[0]}"
    return (f"This would discard {what} that {why}: {shown(theirs or gone)}. Commit or stash them first, or name only the files you changed. "
            "If they must go, ask the user.")
