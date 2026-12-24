# What my agents broke: 12 real incidents, and a guard that looks at the machine before it lets a command run

I run Claude Code and Codex on one Linux machine every day. This repository logs what went wrong there between October 12 and December 23, 2026. Three small tools came out of it: a check for your machine, a guard for your agents, and a way to test that guard on your own history first.

## What it does

| Tool | Question it answers | Changes anything? |
|---|---|---|
| `doctor.py` | Is my machine open to these failures? | No |
| `replay.py` | What would the guard have blocked in my past sessions? | No |
| `guard.py` | Should this command run right now, on this machine? | Blocks the command |

Most command guards judge the text of a command. `rm -rf ~/work/shared` looks the same whether the folder is empty or another agent is working in it. `guard.py` looks at the machine, and blocks a command when it would:

- **Take another agent's work with it.** It deletes or moves a folder that another running agent is using, or one that holds a live socket or a running program. Helpers started by the same session count as other agents until they stop.
- **Fill memory.** It writes one of these onto a RAM-backed disk, which is what `/tmp` is on many Linux machines: a git clone or worktree, a Python virtual environment, an npm, pnpm, yarn, bun, uv or cargo install or build, or a folder copy over 100 MB.
- **Strand disk space.** It removes a container and would leave its anonymous volumes behind.

I gave three guards the same 11 situations on December 24, 2026, each with its default settings:

| Situation | Wanted | guard.py | [dcg](https://github.com/Dicklesworthstone/destructive_command_guard) 0.18.1 | [cc-safety-net](https://github.com/kenryu42/cc-safety-net) 2.11.0 |
|---|---|---|---|---|
| Delete a folder another running agent is using | block | block | block | block |
| Delete a folder nobody else is using | allow | allow | **block** | **block** |
| Move a folder that holds a live socket | block | block | **allow** | **allow** |
| Move an ordinary folder | allow | allow | allow | allow |
| Clone onto a RAM-backed disk | block | block | **allow** | **allow** |
| Clone onto a normal disk | allow | allow | allow | allow |
| Remove a container and strand its anonymous volume | block | block | **allow** | **allow** |
| Remove a container that has only named volumes | allow | allow | allow | allow |
| Throw away uncommitted work | block | **allow** | block | block |
| Overwrite a shared branch | block | **allow** | block | block |
| Delete the home folder | block | block | block | block |

Bold marks an answer that differs from what I wanted. The other two block every recursive delete outside the project. That is a reasonable policy, but it also stops an agent from clearing its own scratch folder. I chose the situations and most come from my own incidents, so the table shows what each tool looks at, not which is better. The other two cover far more commands. Use one of them for general protection and add this for what they do not check. `tests/compare_guards.py` repeats the comparison.

## The incidents

A rule in a prompt file is a request. A rule in a script holds when the agent forgets. The last column says which kind each rule is on my machine today.

<!-- table:start -->

12 incidents: 4 code, 3 partly code, 1 recorded only, 1 tool removed, 2 written only, 1 open.

| # | Date | What broke | Enforced by |
|---|---|---|---|
| [1](incidents.md#1) | 2026-10-12 | A second server copy started a restart loop | Code |
| [2](incidents.md#2) | 2026-10-21 | Agents filled /tmp, which was RAM | Partly code |
| [3](incidents.md#3) | 2026-10-26 | The scheduler said succeeded and nothing had run | Written only |
| [4](incidents.md#4) | 2026-10-27 | One agent deleted another agent's live work | Written only |
| [5](incidents.md#5) | 2026-10-27 | An agent skipped the design rules and logged it as an assumption | Partly code |
| [6](incidents.md#6) | 2026-10-28 | Desktop automation typed into the wrong window | Tool removed |
| [7](incidents.md#7) | 2026-11-09 | CI cleanup leaked 2,033 Docker volumes | Code |
| [8](incidents.md#8) | 2026-11-10 | Models were woken up to check whether the machine was busy | Partly code |
| [9](incidents.md#9) | 2026-11-26 | Duplicate stacks and a 20 GB state file slowed everything | Recorded only |
| [10](incidents.md#10) | 2026-12-01 | The kernel killed agents while 51 GB of swap was free | Code |
| [11](incidents.md#11) | 2026-12-02 | The cleanup script from incident 2 stopped every new agent | Code |
| [12](incidents.md#12) | 2026-12-23 | A tool update broke git push for every repository | Open |

<!-- table:end -->

Each entry in [incidents.md](incidents.md) says what happened, why nobody noticed, and the rule it left. [rules.md](rules.md) has one line per incident to paste into `AGENTS.md` or `CLAUDE.md`.

## How it works

`guard.py` runs before each shell command. `shell.py` reads the command: quotes, comments, heredocs, `cd`, simple variables and loops, subshells, and wrappers such as `sudo` and `xargs`. The guard then checks the folders involved against `/proc`, the mount table, the container tool and a small record of which agent worked where, kept in `~/.local/state/agent-guard`.

A folder stops being protected when its agent stops, or after 24 hours. If the guard fails or takes longer than 5 seconds, the command runs.

## Run it

Requires Python 3.9 or newer. No packages. Nothing is sent anywhere.

```bash
git clone https://github.com/RahilBhavan/what-my-agents-broke
cd what-my-agents-broke
python3 doctor.py                          # about 10 seconds
python3 replay.py --days 30                # reads your Claude Code and Codex logs
python3 guard.py explain 'cd /tmp && npm install'
```

If the replay looks right, print the settings and paste them in:

```bash
python3 guard.py config claude             # or: config codex
```

When the guard protects a folder you have checked, run `python3 guard.py release FOLDER`.

```bash
python3 -m unittest discover -s tests      # 49 tests
```

## Results

I replayed 227,114 of my own shell commands from October 9 to December 24, 2026 ([results/replay.json](results/replay.json)). The guard would have blocked 101 of them, or 0.04%: 84 for writing clones, installs or builds to memory, and 17 for a folder that another agent was using. It would have allowed 140 clean-ups after another agent had finished.

The replay changed the design. The first version mostly blocked lead agents tidying up after helpers that had already finished, and it read `find . -name __pycache__ -exec rm -rf {} +` as deleting everything.

## Repository layout

| Path | What it holds |
|---|---|
| `incidents.json` | The source for every entry; `build.py` writes `incidents.md`, `rules.md` and the table above |
| `doctor.py`, `replay.py`, `guard.py` | The three tools |
| `shell.py` | The command reader that `guard.py` and `replay.py` share |
| `fixes/` | A port guard, systemd settings, a socket-safe stale-file finder and a kernel memory setting |
| `results/` | Totals from the replay |
| `tests/` | Unit tests and the comparison script |

## Sources

These collect incidents from public reports. This repository covers one setup from the inside, including small failures that never make the news.

- [swarmproof/agent-postmortems](https://github.com/swarmproof/agent-postmortems): a structured database of public agent failures.
- [vectara/awesome-agent-failures](https://github.com/vectara/awesome-agent-failures): failure modes and case studies.
- [gethelio/agent-incident-log](https://github.com/gethelio/agent-incident-log): a public log of harm caused through tool use.

## Scope and limits

- **It is a guardrail, not a security boundary.** It cannot see inside a script file, a Makefile or a Python program, and it does not know what `xargs` or a `while read` loop will receive.
- **It was tested live in Claude Code only.** The Codex settings follow [its published hook format](https://github.com/openai/codex/tree/main/codex-rs/hooks/schema/generated), but I have not run them there.
- **It is new.** I had not used it day to day when I published it.
- **It will sometimes stop you when you are right.** If two agents share one repository, moving a folder that the other one edited is blocked. An agent that only read files by full path is not protected.
- **I cannot show it stopping the original incident 4.** Those logs are gone. The tests repeat the same pattern with real folders and processes.
- **The replay is an estimate.** It cannot check sockets, running programs, copies or container volumes from the past, and logs do not say whether the other agent still needed the folder.
- **On macOS** it finds socket files but not other programs working in a folder, and it does not look for RAM disks. Windows is not supported.
- The incidents come from one person and one machine over about ten weeks. The counts are not failure rates. The raw logs are private, so you cannot check them from here.
- An independent model checked the incident entries against my logs and notes on December 24, 2026. No person has.
- The scripts in `fixes/` are small rewrites for sharing. They are not the exact files I run.

## License

MIT. See [LICENSE](LICENSE).

Part of [Rahil Bhavan's projects](https://github.com/RahilBhavan).
