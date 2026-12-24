# Rules to paste into AGENTS.md or CLAUDE.md

Generated from `incidents.json`. Keep the ones that fit your machine. The number is the incident behind each rule.

- Never start a second copy of a service on its live port. Use another port and a scratch database. (1)
- Put clones, installs, builds and review copies in your own task folder on disk, not in /tmp. (2)
- Do not report a scheduled run as done from its status. Open the file or message it was meant to produce. (3)
- Delete only folders you created in this task. Never remove a shared parent folder, even if it looks empty of your work. (4)
- If you make a design or policy choice the rules already cover, open the rule first. Do not record the choice as an assumption. (5)
- Do not type into a shared desktop unless you have confirmed which window is in front and that nobody else is using it. (6)
- When you tear down test containers, remove their anonymous volumes too: docker rm -fv. (7)
- Do not wake a model to check whether something is ready. Write a script that checks, and act when it changes. (8)
- When an app feels slow, check swap, /tmp and duplicate containers before changing the app. (9)
- When an agent process dies, read the kernel log before you blame the agent or total memory. (10)
- Before a cleanup moves or deletes a folder, check it for sockets and named pipes, not only open files. (11)
- In configuration, point to a stable path for a tool. Do not name an exact installed version. (12)
