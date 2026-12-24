#!/usr/bin/env bash
# List top-level items in a folder that look safe to archive. Prints paths; never moves or deletes.
# Usage: stale_tmp.sh [folder] [days]     Default: /tmp, 3 days.
# Skips anything changed within the window, and any item that is or contains a socket or named
# pipe, because a live server may own it (incident 11). Linux and macOS.
set -euo pipefail
root=${1:-/tmp}
days=${2:-3}
[ -d "$root" ] || { echo "not a folder: $root" >&2; exit 2; }
case $days in ''|*[!0-9]*) echo "days must be a whole number" >&2; exit 2;; esac

find "$root" -mindepth 1 -maxdepth 1 -user "$(id -un)" -print0 | while IFS= read -r -d '' item; do
  # If part of the tree cannot be read, treat the item as live.
  live=$(find "$item" \( -type s -o -type p \) -print 2>/dev/null) || continue
  [ -n "$live" ] && continue
  recent=$(find "$item" -mtime "-$days" -print 2>/dev/null) || continue
  [ -n "$recent" ] && continue
  printf '%s\n' "$item"
done
