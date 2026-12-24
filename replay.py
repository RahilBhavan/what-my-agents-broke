#!/usr/bin/env python3
"""Replay your own past agent sessions through guard.py before you install it.

  replay.py [--days 30] [--show 5] [--json]

It reads Claude Code and Codex logs on this machine, runs nothing and sends nothing. It answers one question:
how often would the guard have stopped a command, and for what?

What a replay can and cannot know:
  folder  uses the recorded times and folders of your agents. The guard protects a folder while the other agent is
          still running. Logs do not record that, so an agent counts as running until its last command. Sockets and
          programs from back then are gone, so those checks are skipped. A folder that is gone now is assumed to
          have existed.
  ram     uses today's mounts. Copies are skipped, because their size back then is unknown.
  process, work, volume  cannot be replayed, because the programs, files and containers of that moment are gone.
          Commands that would have been checked are counted instead.
"""
import argparse
import collections
import concurrent.futures
import datetime
import glob
import json
import os
import re
import shlex
import sys
import time

import machine
import rules
import shell


def claude_events(path):
    with open(path, "rb") as handle:
        for line in handle:
            if b'"tool_use"' not in line or not any(name in line for name in (b'"Bash"', b'"Edit"', b'"Write"')):
                continue
            try:
                entry = json.loads(line)
                blocks = entry["message"]["content"]
                when = stamp(entry["timestamp"])
            except (ValueError, KeyError, TypeError):
                continue
            for block in blocks if isinstance(blocks, list) else []:
                if block.get("type") != "tool_use":
                    continue
                given, session = block.get("input") or {}, (f"claude:{entry.get('sessionId')}", str(entry.get("agentId") or ""))
                if block.get("name") == "Bash" and isinstance(given.get("command"), str):
                    yield when, session, entry.get("cwd"), given["command"], block.get("id")
                elif block.get("name") in ("Edit", "Write") and isinstance(given.get("file_path"), str):
                    yield when, session, os.path.dirname(given["file_path"]), None, block.get("id")     # an edit


CODEX_CALL = re.compile(r"""["']?\b(cmd|workdir)["']?\s*:\s*(`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')""", re.S)


def script_calls(text):
    """Commands inside newer Codex logs: tools.exec_command({cmd: `...`, workdir: "..."})."""
    for part in text.split("exec_command(")[1:]:
        found = {}
        for key, value in CODEX_CALL.findall(part):
            found.setdefault(key, re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), value[1:-1], flags=re.S))
        if "cmd" in found:
            named = re.search(r"\bworkdir\b", part.replace(found["cmd"], ""))      # a folder given by a script variable is unknown
            yield found["cmd"], found.get("workdir", "" if named else None)


def codex_events(path):
    session, cwd = ("codex:" + os.path.basename(path), ""), None
    with open(path, "rb") as handle:
        for line in handle:
            head = line[:400]           # the type comes first, so long outputs are skipped without parsing
            if b'"session_meta"' not in head and b'"turn_context"' not in head and b'_call"' not in head:
                continue
            try:
                entry = json.loads(line)
                body = entry.get("payload") or {}
            except ValueError:
                continue
            if entry.get("type") in ("session_meta", "turn_context"):
                cwd = body.get("cwd") or cwd
            if body.get("type") == "custom_tool_call" and "exec_command(" in str(body.get("input")):
                for number, (command, folder) in enumerate(script_calls(body["input"])):
                    yield stamp(entry["timestamp"]), session, cwd if folder is None else folder, command, f"{body.get('call_id')}/{number}"
                continue
            if body.get("type") != "function_call" or body.get("name") not in ("exec_command", "shell", "shell_command"):
                continue
            try:
                args = json.loads(body.get("arguments") or "{}")
                when = stamp(entry["timestamp"])
            except (ValueError, KeyError):
                continue
            command = args.get("cmd") or args.get("command")
            if isinstance(command, list):
                command = command[-1] if len(command) == 3 and command[1] in ("-c", "-lc") else shlex.join(command)
            if isinstance(command, str):
                yield when, session, args.get("workdir") or cwd, command, body.get("call_id")


def stamp(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def read(path):
    return list((claude_events if "/.claude/" in path else codex_events)(path))


def load(days):
    since, events, seen = time.time() - days * 86400, [], set()
    files = [p for pattern in ("~/.claude/projects/**/*.jsonl", "~/.codex/sessions/**/*.jsonl")
             for p in glob.iglob(os.path.expanduser(pattern), recursive=True) if os.path.getmtime(p) >= since]
    with concurrent.futures.ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        for batch in pool.map(read, files, chunksize=8):
            for event in batch:
                if event[0] >= since and (event[4] is None or event[4] not in seen):    # resumed sessions repeat calls
                    seen.add(event[4])
                    events.append(event)
    return sorted(events, key=lambda e: e[0])


class Past(machine.Machine):
    """The machine as the logs show it, instead of as it is now."""

    past = True

    def __init__(self, events):
        self.used = collections.defaultdict(dict)       # folder -> {agent: last time}
        self.last = {me: when for when, me, *_ in events}
        self.after_finished = False

    def is_folder(self, path):
        return os.path.isdir(path) or not os.path.lexists(path)

    def live_socket(self, folder):
        return None

    def other_program(self, folder, session=""):
        return None

    def bigger_than(self, *_):
        return False

    def other_agent(self, me, folder, now, names=(), fits=None):
        latest = None
        for where in [w for w in self.used if machine.doomed(w, folder, names)]:
            for who, when in self.used[where].items():
                if who == me or now - when >= machine.HOURS * 3600:
                    continue
                if self.last[who] <= now:
                    self.after_finished = True
                elif latest is None or when > latest[1]:
                    latest = (where, when)
        return latest


def needs_the_moment(words, cwd, me, when, past, earlier):
    """Would the guard have asked about programs, changed files or containers, which the logs do not show?"""
    asked, real = [], machine.ask
    machine.ask = lambda *command, **_: asked.append(command)
    try:
        rules.work_rule(words, cwd if cwd and os.path.isdir(cwd) else "/", me, when, past)
        rules.volume_rule(words, False)
        return bool(rules.doomed_processes(words, cwd, past, earlier) or asked)
    finally:
        machine.ask = real


def replay(events):
    past, home = Past(events), os.path.realpath(os.path.expanduser("~"))
    counts, hits = collections.Counter(commands=0, edits=0, blocked=0, folder=0, ram=0, finished=0, not_replayable=0, deletions=0, unreadable=0), []
    for when, me, cwd, command, _ in events:
        counts["commands" if command is not None else "edits"] += 1
        worked, hit, checked, deletes, earlier = {os.path.realpath(cwd)} if cwd else set(), None, False, False, []
        past.after_finished = False
        try:
            for words, where in shell.commands(command or "", cwd):
                if words[0] in ("cd", "pushd", "popd"):
                    worked |= {os.path.realpath(where)} if where else set()
                    continue
                for rule, reason in (("folder", rules.folder_rule(words, where, me, when, past)),
                                     ("ram", rules.ram_rule(words, where, past))):
                    if reason and not hit:
                        hit = {"rule": rule, "when": when, "command": command, "reason": reason}
                if hit:         # the hook stops the whole command at the first reason
                    break
                checked = checked or needs_the_moment(words, where, me, when, past, earlier)
                deletes = deletes or words[0] == "rm" and "r" in shell.letters(words[1:]).lower() and any(
                    "mktemp-folder" not in path for path in shell.paths(shell.operands("rm", words[1:], where)[0], where))
                earlier.append(words)
                worked.update(rules.folders_used(words, where))
        except ValueError:
            counts["unreadable"] += 1
        counts["not_replayable"] += checked and not hit
        counts["deletions"] += deletes and not hit
        if hit:
            counts["blocked"] += 1
            counts[hit["rule"]] += 1
            hits.append(hit)
        else:
            counts["finished"] += past.after_finished
        for folder in worked - {"/", home}:             # the real command ran, so its folders count either way
            if "mktemp-folder" not in folder:           # stands for a new unnamed folder each time, so never shared
                past.used[folder][me] = when
    return dict(counts), hits


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--days", type=float, default=30)
    parser.add_argument("--show", type=int, default=5, help="examples to print for each rule")
    parser.add_argument("--json", action="store_true", help="print every hit as JSON (contains your commands)")
    args = parser.parse_args()
    events = load(args.days)
    if not events:
        sys.exit("No Claude Code or Codex shell commands found in that period.")
    counts, hits = replay(events)
    if args.json:
        json.dump({"counts": counts, "hits": hits}, sys.stdout, indent=1)
        return
    total = counts["commands"]
    print(f"{total:,} shell commands from {len({e[1][0] for e in events}):,} sessions in {args.days:g} days")
    print(f"{counts['blocked']} would have been blocked ({100 * counts['blocked'] / max(total, 1):.2f}%)")
    for rule in ("folder", "ram"):
        print(f"\n{rule}: {counts[rule]} blocked")
        for hit in [h for h in hits if h["rule"] == rule][-args.show:]:
            day = datetime.datetime.fromtimestamp(hit["when"]).strftime("%Y-%m-%d %H:%M")
            print(f"  {day}  {' '.join(hit['command'].split())[:110]}\n    {hit['reason'][:170]}")
    print(f"\nallowed: {counts['finished']} clean-ups after another agent that had finished")
    print(f"not replayable: {counts['not_replayable']} commands that stop programs, discard git changes or remove containers")
    print(f"partly replayable: {counts['deletions']} folder deletions. The guard would also have looked for sockets, programs and unsaved work")
    print(f"unreadable: {counts['unreadable']} commands had quoting the parser could not read; the guard allows those")


if __name__ == "__main__":
    main()
