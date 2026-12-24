#!/usr/bin/env python3
"""Pre-command hook for Claude Code and Codex. It looks at the machine, not only at the command text.

The same command is allowed or blocked depending on what it would really do here:
  folder   removing or moving a folder another running agent is working in, or one that holds a live
           socket or another program's working directory (incidents 4 and 11)
  process  stopping a program that this agent did not start
  work     losing work this agent did not make: git resets, clean-ups and forced pushes, dropped stashes, deleted
           repositories, or the home folder
  ram      cloning, installing, building or copying a large folder onto a RAM-backed disk (incident 2)
  volume   removing a container without its anonymous volumes (incident 7)

  guard.py                       read a hook event on stdin; exit 2 with a reason to block
  guard.py install claude|codex  copy the guard to ~/.local/share/agent-guard and add it to your settings
  guard.py uninstall claude|codex
  guard.py config claude|codex   print the settings instead, to paste yourself
  guard.py explain 'COMMAND'     say what a session that starts now would be told, without running anything
  guard.py blocked               list what it has stopped so far
  guard.py release FOLDER        drop the protection from a folder after you have checked it

Any internal error, or taking longer than LIMIT_S, allows the command. This is a guardrail, not a security boundary.
"""
# This file stays small because Python compiles it again on every run. The rest is cached.
import sys

import rules

if __name__ == "__main__":
    rules.main(sys.argv[1:], __doc__)
