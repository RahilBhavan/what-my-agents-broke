#!/usr/bin/env python3
"""Check whether this machine is open to the failures in incidents.md. Read-only: it changes nothing and sends nothing.

  doctor.py           print one line per check
  doctor.py --json    the same as JSON

Exit code 1 if anything is exposed. Linux with systemd gives the fullest answer. Other systems skip some checks.
"""
import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

import guard

EXPOSED, OK, SKIP, HAND = "exposed", "ok", "skipped", "by hand"


def run(*command, timeout=20):
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        return done.stdout if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def seconds(text):
    """systemd prints times such as '1min 30s', '100ms' or 'infinity'."""
    if text == "infinity":
        return float("inf")
    units = {"us": 1e-6, "ms": 1e-3, "s": 1, "min": 60, "h": 3600, "d": 86400, "w": 604800}
    return sum(float(n) * units.get(u, 0) for n, u in re.findall(r"([\d.]+)\s*(us|ms|min|s|h|d|w)", text))


def endless(unit):
    """True if systemd would restart this service forever: the start limit is off or can never be reached."""
    if unit.get("Restart", "no") == "no":
        return False
    window, burst = seconds(unit.get("StartLimitIntervalUSec", "0")), int(unit.get("StartLimitBurst", "0") or 0)
    return window == 0 or burst == 0 or seconds(unit.get("RestartUSec", "0")) * burst >= window


def restart_loops():
    listed = run("systemctl", "--user", "list-unit-files", "--type=service", "--state=enabled,static,linked,disabled",
                 "--no-legend", "--plain")
    home = os.path.expanduser("~/.config/systemd/user")
    if listed is None:
        return SKIP, "no systemd user services here", ""
    names = [line.split()[0] for line in listed.splitlines() if line.strip() and "@." not in line.split()[0]]
    names = [n for n in names if os.path.lexists(os.path.join(home, n))]        # yours, not the distribution's
    if not names:
        return OK, "no user services of your own", ""
    text = run("systemctl", "--user", "show", *names, "-p", "Id,Restart,RestartUSec,StartLimitBurst,StartLimitIntervalUSec")
    units = [dict(line.split("=", 1) for line in block.splitlines() if "=" in line) for block in (text or "").split("\n\n")]
    bad = sorted(u["Id"] for u in units if u.get("Id") and endless(u))
    if bad:
        return EXPOSED, f"{len(bad)} of {len(names)} services would never stop restarting if they kept failing: {some(bad)}", (
            "Right for a service that must always retry. For one that owns a port or a lock, set StartLimitIntervalSec "
            "above StartLimitBurst x RestartSec. See fixes/service.example.")
    return OK, f"all {len(names)} of your services stop after repeated failures", ""


def some(items, most=3):
    return ", ".join(items[:most]) + (f" and {len(items) - most} more" if len(items) > most else "")


def ram_disk():
    mount = guard.Machine().ram_backed("/tmp")
    if not mount:
        return OK, "/tmp is on disk", ""
    space = shutil.disk_usage("/tmp")
    detail = f"/tmp is RAM: {space.used / 1e9:.1f} of {space.total / 1e9:.1f} GB used"
    return (OK, detail + "; guard.py is installed", "") if hooked() else (
        EXPOSED, detail, "Install guard.py, and tell agents to use a task folder on disk.")


def hooked():
    """Is guard.py a hook in the Claude Code or Codex settings? Other mentions, such as a deny rule, do not count."""
    def command_lines(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from [item] if key == "command" and isinstance(item, str) else command_lines(item)
        elif isinstance(value, list):
            for item in value:
                yield from command_lines(item)

    lines = []
    for path in ("~/.claude/settings.json", "~/.codex/hooks.json"):
        try:
            with open(os.path.expanduser(path)) as handle:
                lines += command_lines(json.load(handle).get("hooks"))
        except (OSError, ValueError, AttributeError):
            pass
    try:
        with open(os.path.expanduser("~/.codex/config.toml")) as handle:
            lines += re.findall(r"^[^#\n]*\bcommand\s*=\s*(.+)$", handle.read(), re.M)
    except OSError:
        pass
    return any(re.search(r"(^|[/\s'\"])guard\.py($|[\s'\"\]])", line) for line in lines)


def shared_folders():
    if hooked():
        return OK, "guard.py is installed", ""
    return EXPOSED, "nothing checks whether another agent is using a folder before it is deleted", "Install guard.py."


def volumes():
    for tool in ("docker", "podman"):
        if shutil.which(tool):
            listed = run(tool, "volume", "ls", "-q", "-f", "dangling=true")
            if listed is None:
                continue
            count = len(re.findall(r"^[0-9a-f]{64}$", listed, re.M))
            return (EXPOSED, f"{count} anonymous {tool} volumes belong to no container",
                    f"Look first with `{tool} volume ls -f dangling=true`, then `{tool} volume prune`. Use `{tool} rm -fv` from now on."
                    ) if count else (OK, f"no leftover anonymous {tool} volumes", "")
    return SKIP, "Docker and Podman are not available", ""


def big_state(limit_gb=5, limit_s=10):
    big, stop, finished = [], time.monotonic() + limit_s, True
    queue = [os.path.expanduser(p) for p in ("~/.claude", "~/.codex", "~/.config", "~/.local/state", "~/.local/share")]
    while queue:
        if time.monotonic() > stop:
            finished = False
            break
        try:
            entries = list(os.scandir(queue.pop(0)))        # nearest folders first
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    queue.append(entry.path)
                elif entry.name.endswith((".sqlite", ".sqlite3", ".db", ".log", ".jsonl", "-wal")):
                    size = entry.stat(follow_symlinks=False).st_size
                    if size > limit_gb * 1e9:
                        big.append(f"{entry.path.replace(os.path.expanduser('~'), '~')} ({size / 1e9:.0f} GB)")
            except OSError:
                pass
    if big:
        return EXPOSED, f"{len(big)} database or log files over {limit_gb} GB: {some(big)}", "Trim or rebuild them while the tool is stopped."
    if not finished:
        return SKIP, f"found none over {limit_gb} GB in {limit_s} s, but the search did not finish", ""
    return OK, f"no database or log file over {limit_gb} GB in the usual places", ""


def killed():
    log = ("journalctl", "_TRANSPORT=kernel", "--since", "-30d", "-o", "short-iso", "--no-pager")     # -k covers one boot only
    first = re.search(r"^\d{4}-\d\d-\d\d", run(*log, "-n", "+1") or "", re.M)
    if not first:
        return SKIP, "no readable systemd kernel log", ""
    count = len(re.findall(r"Out of memory: Killed", run(*log, "-g", "Out of memory: Killed") or ""))
    if not count:
        return OK, f"none in the kernel log, which starts on {first[0]}", ""
    return EXPOSED, f"the kernel killed {count} programs for memory since {first[0]}", (
        "Read the kernel log for the failed order. If swap was free, see incident 10 and fixes/95-agent-box-memory.conf.")


def pinned_helper():
    text = run("git", "config", "--global", "--get-regexp", r"^credential\..*helper$")
    if text is None:
        return OK, "git has no global login helper", ""
    for line in text.splitlines():
        helper = line.partition(" ")[2].strip()
        program = (shlex.split(helper.lstrip("!")) or [""])[0]
        if "/" not in program:
            continue
        if not os.path.exists(os.path.expanduser(program)):
            return EXPOSED, f"git's login helper points at a missing program: {program}", "Run `gh auth setup-git` or use a stable path."
        if re.search(r"/v?\d+\.\d+[\d.]*(/|$)", program):
            return EXPOSED, f"git's login helper is tied to one version: {program}", "Point it at a path without the version number."
    return OK, "git's login helper does not depend on a version number", ""


CHECKS = [
    (1, "Restart loops", restart_loops),
    (2, "RAM-backed /tmp", ram_disk),
    (3, "False success", lambda: (HAND, "open one run your scheduler calls succeeded and find what it wrote", "")),
    (4, "Shared folders", shared_folders),
    (5, "Skipped rules", lambda: (HAND, "pick a rule agents must follow and ask what stops them if they skip it", "")),
    (6, "Desktop control", lambda: (HAND, "can an agent type into whichever window has focus?", "")),
    (7, "Docker volumes", volumes),
    (8, "Paid polling", lambda: (HAND, "does a scheduled job wake a model only to check whether it can run?", "")),
    (9, "Oversized state", big_state),
    (10, "Memory kills", killed),
    (11, "Clean-up scripts", lambda: (HAND, "does your clean-up skip folders with live sockets? fixes/stale_tmp.sh does", "")),
    (12, "Pinned tool path", pinned_helper),
]


def attempt(check):
    try:
        return check()
    except Exception as problem:        # one failed check must not hide the others
        return SKIP, f"the check failed: {type(problem).__name__}: {problem}", ""


def main():
    results = []
    with concurrent.futures.ThreadPoolExecutor() as pool:
        answers = list(pool.map(attempt, (check for _, _, check in CHECKS)))
    for (number, name, _), (status, detail, fix) in zip(CHECKS, answers):
        results.append({"incident": number, "check": name, "status": status, "detail": detail, "fix": fix})
    if "--json" in sys.argv[1:]:
        print(json.dumps(results, indent=1))
    else:
        for row in results:
            print(f"{row['incident']:>2}  {row['status']:<8} {row['check']:<17} {row['detail']}")
            if row["fix"]:
                print(f"{'':30}fix: {row['fix']}")
        count = sum(row["status"] == EXPOSED for row in results)
        print(f"\n{count} exposed. Numbers match incidents.md.")
    sys.exit(any(row["status"] == EXPOSED for row in results))


if __name__ == "__main__":
    main()
