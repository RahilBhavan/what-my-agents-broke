#!/usr/bin/env python3
"""Rebuild the README table and rules.md from incidents.json. `--check` fails if they are out of date."""
import collections
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent
START, END = "<!-- table:start -->", "<!-- table:end -->"
LABEL = {"code": "Code", "partial": "Partly code", "recorded": "Recorded only", "removed": "Tool removed",
         "written": "Written only", "open": "Open"}


def render(data):
    rows = data["incidents"]
    counts = collections.Counter(r["enforcement"] for r in rows)
    order = [k for k in LABEL if counts[k]]
    lines = [START, "", f"{len(rows)} incidents: " + ", ".join(f"{counts[k]} {LABEL[k].lower()}" for k in order) + ".", "",
             "| # | Date | What broke | Enforced by |", "|---|---|---|---|"]
    lines += [f"| [{r['id']}](incidents.md#{r['id']}) | {r['date']} | {r['title']} | {LABEL[r['enforcement']]} |" for r in rows]
    table = "\n".join(lines + ["", END])

    detail = ["# Incidents", "", "Generated from `incidents.json` by `build.py`.", ""]
    for r in rows:
        detail += [f'<a id="{r["id"]}"></a>', "", f"## {r['id']}. {r['title']}", "", f"{r['date']} · {LABEL[r['enforcement']]}", "",
                   f"**What happened.** {r['what']}", "", f"**Why it was missed.** {r['missed']}", "",
                   f"**Rule.** {r['rule']}", ""]
        if r["fix"]:
            detail += ["**Fix here.** " + ", ".join(f"`{f}`" for f in r["fix"].split(", ")), ""]
        detail += [f"**Basis.** {r['evidence'][0].upper() + r['evidence'][1:]}.", ""]

    rules = ["# Rules to paste into AGENTS.md or CLAUDE.md", "",
             "Generated from `incidents.json`. Keep the ones that fit your machine. The number is the incident behind each rule.", ""]
    rules += [f"- {r['agent_rule']} ({r['id']})" for r in rows if r.get("agent_rule")]
    return table, "\n".join(detail).rstrip() + "\n", "\n".join(rules) + "\n"


def main():
    data = json.loads((ROOT / "incidents.json").read_text())
    table, detail, rules = render(data)
    readme = (ROOT / "README.md").read_text()
    head, rest = readme.split(START)
    want = {"README.md": head + table + rest.split(END)[1], "incidents.md": detail, "rules.md": rules}
    if "--check" in sys.argv:
        stale = [n for n, text in want.items() if not (ROOT / n).exists() or (ROOT / n).read_text() != text]
        if stale:
            sys.exit("Out of date, run build.py: " + ", ".join(stale))
        return
    for name, text in want.items():
        (ROOT / name).write_text(text)


if __name__ == "__main__":
    main()
