# Incidents

Generated from `incidents.json` by `build.py`.

<a id="1"></a>

## 1. A second server copy started a restart loop

2026-10-12 · Code

**What happened.** A second process held the port a local service needed. The service manager restarted the service 8,854 times. The loop wrote about 5.5 million usage rows and grew the database to 9.3 GB.

**Why it was missed.** Nothing limited the restarts, so the loop kept going.

**Rule.** If the port is taken, exit with a code the service manager will not retry. Stop after 5 failed starts in 10 minutes. Agents never start a second copy on the live port.

**Fix here.** `doctor.py`, `fixes/port_guard.py`, `fixes/service.example`

**Basis.** Service unit, server source and usage table.

<a id="2"></a>

## 2. Agents filled /tmp, which was RAM

2026-10-21 · Partly code

**What happened.** /tmp on this machine is a 16 GB in-memory disk. Agents put review copies there. It reached 11 GB on October 17 and 13 GB on October 21, with 210 review folders, and pushed the machine into swap.

**Why it was missed.** Agents treat /tmp as free disk space.

**Rule.** Clones, installs and builds go in a task folder on disk. A hook stops Claude Code from cloning, installing or adding a worktree under /tmp. Plain copies and Codex are not covered. A daily job archives items left untouched for 3 days, except live app folders.

**Fix here.** `guard.py`, `fixes/stale_tmp.sh`

**Basis.** Hook source, timer state and cleanup notes.

<a id="3"></a>

## 3. The scheduler said succeeded and nothing had run

2026-10-26 · Written only

**What happened.** Scheduled agent tasks reported success on October 26 and 27 while the runs failed at workspace setup. Runs on November 8 and 13 also reported success and produced no file.

**Why it was missed.** Succeeded meant the task was sent, not that the work finished.

**Rule.** Count a run only after opening what it produced. A status field is not evidence.

**Basis.** Scheduler notes and loop register.

<a id="4"></a>

## 4. One agent deleted another agent's live work

2026-10-27 · Written only

**What happened.** An agent finished its task and removed the whole shared scratch folder with rm -rf. Another agent's live worktree and research were inside it.

**Why it was missed.** The cleanup rule named the project folder. It did not say whose files were in it.

**Rule.** Each agent works in its own task folder and deletes only folders it created.

**Fix here.** `guard.py`

**Basis.** Rules file and incident note.

<a id="5"></a>

## 5. An agent skipped the design rules and logged it as an assumption

2026-10-27 · Partly code

**What happened.** An agent built a page in another project's visual style. It recorded that choice as an assumption and never opened the design guide.

**Why it was missed.** The check only ran on files that already named the design guide.

**Rule.** A visual file must use the design guide, or name another owner and the reason. A hook flags anything else in Claude Code, and a commit check in the main repository refuses it. Codex has no such hook.

**Basis.** Hook source.

<a id="6"></a>

## 6. Desktop automation typed into the wrong window

2026-10-28 · Tool removed

**What happened.** An agent was driving a Mac while the author was using it. Its keystrokes landed in a chat window and queued a message. The agent cancelled it.

**Why it was missed.** The tool typed into whichever window was in front.

**Rule.** No blind typing into a shared desktop. The tool was removed on December 22, for other reasons.

**Basis.** Incident note and tool removal record.

<a id="7"></a>

## 7. CI cleanup leaked 2,033 Docker volumes

2026-11-09 · Code

**What happened.** Local CI ran a nested Docker daemon for each job. Teardown removed the containers but not their anonymous volumes. Removing the leftovers and other unused volumes took used disk space from 452 GB to 324 GB.

**Why it was missed.** docker rm -f leaves anonymous volumes behind. The containers were gone, so cleanup looked complete.

**Rule.** Tear down with docker rm -fv. Named volumes survive it.

**Fix here.** `guard.py`, `docker rm -fv "$job" "$job-dind"`

**Basis.** Runner teardown script and disk receipt.

<a id="8"></a>

## 8. Models were woken up to check whether the machine was busy

2026-11-10 · Partly code

**What happened.** An audit found 145 agent turns whose only action was a capacity check. They used 62.0 million input tokens, 61.1 million of them cached.

**Why it was missed.** Each turn returned quietly, so it looked free.

**Rule.** For two long build loops, a script checks the condition every minute and a model wakes only when the answer changes. Other schedules are not covered.

**Basis.** Token audit and timer state.

<a id="9"></a>

## 9. Duplicate stacks and a 20 GB state file slowed everything

2026-11-26 · Recorded only

**What happened.** The agent app felt slow. The machine had 48 GB in swap. Duplicate container stacks were running, 12.5 GB of scratch files sat in RAM, and the app's own database had grown to 20 GB.

**Why it was missed.** The app got the blame first. The host was the problem.

**Rule.** Check swap and /tmp before blaming the app. A five-minute check now records swap, RAM-backed scratch, state-file size and duplicate stacks in a status file. It does not send a notice for them.

**Fix here.** `doctor.py`

**Basis.** Host check source and incident note.

<a id="10"></a>

## 10. The kernel killed agents while 51 GB of swap was free

2026-12-01 · Code

**What happened.** Agents died twice in one afternoon. It looked like agent crashes. The desktop had asked the kernel for a 32 KB contiguous block, memory was too fragmented to supply one, and the out-of-memory killer picked an agent.

**Why it was missed.** Total free memory looked fine. The kernel log had the real reason.

**Rule.** Keep 512 MB in reserve, use huge pages only where a program asks, and read the kernel log before blaming RAM or the agent.

**Fix here.** `doctor.py`, `fixes/95-agent-box-memory.conf`

**Basis.** System settings and incident note.

<a id="11"></a>

## 11. The cleanup script from incident 2 stopped every new agent

2026-12-02 · Code

**What happened.** The daily /tmp cleanup archived a folder that looked old. It held a live socket the agent app used to start processes. After that no agent could start, and each one reported that its executable was not installed.

**Why it was missed.** The script checked for open files. An idle socket does not show up that way.

**Rule.** Never move a folder that holds a socket or a named pipe. The app needed a restart.

**Fix here.** `guard.py`, `fixes/stale_tmp.sh`

**Basis.** Cleanup script and incident note.

<a id="12"></a>

## 12. A tool update broke git push for every repository

2026-12-23 · Open

**What happened.** Git's login helper pointed at an exact version of the GitHub CLI. An update removed that version. Pushes and private fetches over HTTPS failed, and 57 repositories used that route.

**Why it was missed.** The GitHub CLI itself still worked, so the tool looked healthy.

**Rule.** Point configuration at a path without a version number. The helper works again, but it still names an exact version.

**Fix here.** `doctor.py`

**Basis.** Tool audit and git configuration.
