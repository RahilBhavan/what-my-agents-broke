#!/usr/bin/env python3
"""Run the real Codex program against a pretend model, to see that it calls guard.py and obeys it.

  live_codex.py            needs `codex` on your PATH

No account, no model and no network. The pretend model asks Codex to run one command, and this prints what came back.
Codex gets its own settings in a temporary folder, so yours are not read or changed.
"""
import http.server
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading

GUARD = pathlib.Path(__file__).resolve().parent.parent / "guard.py"


class Model(http.server.BaseHTTPRequestHandler):
    run, results = "", []

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        back = [i["output"] for i in body["input"] if i.get("type") in ("function_call_output", "custom_tool_call_output")]
        tools = {t.get("name") for t in body.get("tools", [])}
        call = {"type": "function_call", "id": "f", "call_id": "c"}
        if back:
            Model.results = back
            item = {"type": "message", "role": "assistant", "id": "m", "content": [{"type": "output_text", "text": "done"}]}
        elif "exec_command" in tools:
            item = dict(call, name="exec_command", arguments=json.dumps({"cmd": self.run}))
        elif "shell_command" in tools:
            item = dict(call, name="shell_command", arguments=json.dumps({"command": self.run}))
        else:
            script = "text((await tools.exec_command({cmd:" + json.dumps(self.run) + "})).output)"
            item = {"type": "custom_tool_call", "id": "f", "call_id": "c", "name": "exec", "input": script}
        used = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2, "input_tokens_details": None, "output_tokens_details": None}
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for event in ({"type": "response.created", "response": {"id": "r"}},
                      {"type": "response.output_item.done", "output_index": 0, "item": item},
                      {"type": "response.completed", "response": {"id": "r", "usage": used}}):
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())


def main():
    if not shutil.which("codex"):
        sys.exit("codex is not on your PATH")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(dir=os.path.expanduser("~")) as base:
        env = dict({k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "OPENAI"))},
                   CODEX_HOME=base + "/codex", AGENT_GUARD_STATE=base + "/state")
        for name in ("codex", "work", "shared/other"):
            os.makedirs(os.path.join(base, name))
        with open(base + "/codex/config.toml", "w") as handle:
            handle.write(f'''model = "pretend"
model_provider = "local"
[model_providers.local]
name = "local"
base_url = "http://127.0.0.1:{server.server_port}/v1"
wire_api = "responses"
''')
        printed = subprocess.run([sys.executable, str(GUARD), "config", "codex"], capture_output=True, text=True, check=True).stdout
        with open(base + "/codex/hooks.json", "w") as handle:
            handle.write(printed[printed.index("{"):])
        other = {"session_id": "other", "cwd": base + "/shared/other", "hook_event_name": "PreToolUse", "tool_input": {"command": "ls"}}
        subprocess.run([sys.executable, str(GUARD)], input=json.dumps(other), text=True, env=env, check=True)
        failed = False
        for command, blocked in (("rm -rf ../shared", True), ("echo it-ran", False)):
            Model.run, Model.results = command, []
            subprocess.run(["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-s", "danger-full-access", "--dangerously-bypass-hook-trust",
                            "go"], cwd=base + "/work", env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            text = json.dumps(Model.results)
            right = ("Blocked by agent-guard" in text) == blocked and os.path.isdir(base + "/shared/other") and (blocked or "it-ran" in text)
            failed |= not right
            print(f"{'ok  ' if right else 'FAIL'} {command}\n     Codex told the model: {text[:300]}")
    sys.exit(failed)


if __name__ == "__main__":
    main()
