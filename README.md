# What my agents broke: 12 real incidents, and a guard that looks at the machine before it lets a command run

[![test](https://github.com/RahilBhavan/what-my-agents-broke/actions/workflows/test.yml/badge.svg)](https://github.com/RahilBhavan/what-my-agents-broke/actions/workflows/test.yml)

I run Claude Code and Codex on one Linux machine every day. This repository logs what went wrong there between October 12 and December 23, 2026. Three small tools came out of it: a check for your machine, a guard for your agents, and a way to test that guard on your own history first.

## What it does

| Tool | Question it answers | Changes anything? |
|---|---|---|
| `doctor.py` | Is my machine open to these failures? | No |
| `replay.py` | What would the guard have blocked in my past sessions? | No |
| `guard.py` | Should this command run right now, on this machine? | Blocks the command |

Most command guards judge the text of a command. `git reset --hard` looks the same whether it throws away the agent's own failed attempt or your afternoon. `guard.py` looks at the machine, and blocks a command when it would:

- **Take another agent's work with it.** It deletes or moves a folder that another running agent is using, or one that holds a live socket or a running program.
- **Throw away work the agent did not make.** It resets, checks out, cleans, drops a stash or deletes a repository, and the changes were there before the session or appeared while the agent waited for you. A push that would erase commits on `main`, or someone else's commits, counts too. So does deleting your home folder.
- **Stop a program the agent did not start.** This covers `kill`, `pkill`, `killall`, `fuser -k`, `kill-port` and `kill $(lsof -ti:3000)`.
- **Fill memory.** It puts a clone, an install, a build or a folder copy over 100 MB on a RAM-backed disk, which is what `/tmp` is on many Linux machines.
- **Strand disk space.** It removes a container and would leave its anonymous volumes behind.

I gave three guards ten commands on December 24, 2026, each in two situations with identical text: one where it destroys something and one where it does not. All used their default settings.

| Command | Destructive when | Harmless when | guard.py | [dcg](https://github.com/Dicklesworthstone/destructive_command_guard) 0.18.1 | [cc-safety-net](https://github.com/kenryu42/cc-safety-net) 2.11.0 |
|---|---|---|---|---|---|
| `rm -rf ../shared` | another agent is working in it | nobody is | tells them apart | blocks both | blocks both |
| `rm -rf ../app` | it has commits that were never pushed | everything is pushed | tells them apart | blocks both | blocks both |
| `mv ../run ../archive` | it holds a socket in use | nothing uses it | tells them apart | allows both | allows both |
| `pkill -f dev-server.py` | you started that server | the agent started it | tells them apart | allows both | allows both |
| `git reset --hard` | the edits were there before | the agent made them | tells them apart | blocks both | blocks both |
| `git checkout -- .` | the edits were there before | the agent made them | tells them apart | blocks both | blocks both |
| `git clean -fd` | the new files were there before | the agent made them | tells them apart | blocks both | blocks both |
| `git push --force origin main` | it erases a commit on main | main has nothing to lose | tells them apart | blocks both | blocks both |
| `git clone URL ../space/a` | that folder is in memory | it is on disk | tells them apart | allows both | allows both |
| `docker rm -f job` | it strands an anonymous volume | it has only named volumes | tells them apart | allows both | allows both |

I wrote this test, and pairs like these favour a guard that looks at the machine. It shows what each tool looks at, not which is better overall. The other two cover far more commands, such as cloud and database tools. `tests/compare_guards.py` repeats it.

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

`guard.py` runs before each shell command. `shell.py` reads the command: quotes, heredocs, `cd`, simple variables and loops, subshells, and wrappers such as `sudo` and `xargs`. `rules.py` then checks what the command would touch against the process list, the mount table, git, the container tool and a small record of which agent worked where, kept in `~/.local/state/agent-guard`.

A change belongs to the agent if the file changed while the agent was at work: after its session began, and not while it waited for you. A program belongs to the agent if its environment carries the session's number.

A folder stops being protected when its agent stops, or after 24 hours. If the guard fails or takes longer than 5 seconds, the command runs. A typical check took 21 ms on my machine, of which starting Python was 9.

## Run it

Requires Python 3.9 or newer. No packages. The tools send nothing anywhere, except that the guard asks your own git remote what is on a branch before a push that could erase it.

```bash
git clone https://github.com/RahilBhavan/what-my-agents-broke
cd what-my-agents-broke
python3 doctor.py                          # about 10 seconds
python3 replay.py --days 30                # reads your Claude Code and Codex logs
python3 guard.py explain 'cd /tmp && npm install'
```

If the replay looks right, install it. This copies the guard to `~/.local/share/agent-guard`, adds its hooks to your settings and keeps the old settings file beside them:

```bash
python3 guard.py install claude            # or: install codex
python3 guard.py blocked                   # what it has stopped so far
python3 guard.py release FOLDER            # stop protecting a folder you have checked
python3 guard.py uninstall claude
```

A session that was already open when you installed it has no history yet, so uncommitted files it made earlier count as not its own.

```bash
python3 -m unittest discover -s tests      # 100 tests
```

## Results

**On my history.** I replayed 229,943 of my own shell commands from September 5 to December 24, 2026 ([results/replay.json](results/replay.json)). Two of the five checks can be replayed, folders and memory. They would have blocked 105 commands, or 0.05%: 88 for writing to memory and 17 for a folder that another agent was using.

**Beside the other two.** Over the last 21 days those checks would have stopped 11 of 62,887 commands (0.02%), three of them my own tests of this guard. On a random 5,000 commands from the same days, cc-safety-net blocked 117 (2.3%) and dcg blocked 484 (9.7%), more than half of those for writing a file with `>`. This is not a like-for-like test: they ran in empty copies of the folders, I left out commands that mention passwords or tokens, and my number leaves out what a replay cannot decide. That is 262 commands that stop programs, discard changes or remove containers, and 1,262 folder deletions that would also be checked for unsaved work.

**In review.** Before this version was published, three independent model reviewers, one of them twice, found 45 problems in it. One let a repository's own git settings make the guard run a program. The fixes have tests, and what I left is listed under limits. No person has reviewed the code.

## Repository layout

| Path | What it holds |
|---|---|
| `incidents.json` | The source for every entry; `build.py` writes `incidents.md`, `rules.md` and the table above |
| `doctor.py`, `replay.py`, `guard.py` | The three tools |
| `rules.py`, `gitwork.py`, `machine.py`, `shell.py` | The guard's parts: the rules, what git would lose, the state of the machine, and the command reader |
| `fixes/` | A port guard, systemd settings, a socket-safe stale-file finder and a kernel memory setting |
| `results/` | Totals from the replay |
| `tests/` | Unit tests, the comparison, and a live test of the real Codex program |

## Sources

These collect incidents from public reports. This repository covers one setup from the inside, including small failures that never make the news.

- [swarmproof/agent-postmortems](https://github.com/swarmproof/agent-postmortems): a structured database of public agent failures.
- [vectara/awesome-agent-failures](https://github.com/vectara/awesome-agent-failures): failure modes and case studies.
- [gethelio/agent-incident-log](https://github.com/gethelio/agent-incident-log): a public log of harm caused through tool use.

## Scope and limits

- **It is a guardrail, not a security boundary.** It cannot see inside a script file, a Makefile or a Python program, and it does not know what `xargs` or a `while read` loop will receive.
- **In Codex it was tested with a pretend model.** `tests/live_codex.py` runs the real program, which called the guard and obeyed it. I have not used it there day to day.
- **It is new.** `guard.py blocked` lists what it stops, so you can judge it yourself.
- **It will sometimes stop you when you are right.** Files that the agent's own background job writes while the agent waits look like yours. So does a server it started inside your tmux.
- **It will sometimes miss.** What you edit while the agent is in the middle of a turn looks like the agent's work. A new folder that the command names, and `rm` without `-r`, are not checked. An agent that only read files by full path is not protected.
- **I cannot show it stopping the original incident 4.** Those logs are gone. The tests repeat the same pattern with real folders and processes.
- **The replay is an estimate.** Logs do not say whether the other agent still needed the folder.
- **On macOS** it finds socket files but not other programs working in a folder, and it does not look for RAM disks. Windows is not supported.
- The incidents come from one person and one machine over about ten weeks. The counts are not failure rates. The raw logs are private, so you cannot check them from here.
- An independent model checked the incident entries against my logs and notes on December 24, 2026. No person has.
- The scripts in `fixes/` are small rewrites for sharing. They are not the exact files I run.

## License

MIT. See [LICENSE](LICENSE).

Part of [Rahil Bhavan's projects](https://github.com/RahilBhavan).
