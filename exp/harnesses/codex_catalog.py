"""Build a pinned 0.178.0 native catalog in a networkless image layer, without a live model."""
from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

MODEL = "deepseek-v4.1-flash"


class RenderOnly(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if data["model"] != MODEL or data["input"][0]["role"] != "developer":
            raise RuntimeError("unexpected Codex fallback shape")
        [block] = data["input"][0]["content"]
        self.server.instructions = block["text"]
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"error":{"type":"invalid_request_error","message":"local metadata fixture"}}')


def local_instructions():
    # The rollout stores the unrendered instructions, which also describe
    # update_plan. Reuse precisely the text Codex renders for this toolset.
    with tempfile.TemporaryDirectory(dir="/home/node") as temp, http.server.HTTPServer(("127.0.0.1", 0), RenderOnly) as fixture:
        home = Path(temp)
        project = home / "project"
        project.mkdir()
        (home / "config.toml").write_text(f'''model = "{MODEL}"
model_provider = "whitebox"
approval_policy = "never"
sandbox_mode = "danger-full-access"
check_for_update_on_startup = false
[model_providers.whitebox]
name = "whitebox"
base_url = "http://127.0.0.1:{fixture.server_port}/v1"
wire_api = "responses"
env_key = "OPENAI_API_KEY"
requires_openai_auth = false
supports_websockets = false
''')
        threading.Thread(target=fixture.serve_forever, daemon=True).start()
        env = dict(os.environ, HOME=temp, CODEX_HOME=temp, OPENAI_API_KEY="EMPTY")
        with subprocess.Popen(["codex", "app-server"], cwd=project, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              env=env, text=True) as child:
            def send(**message):
                child.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
                child.stdin.flush()

            def receive(condition):
                for line in child.stdout:
                    event = json.loads(line)
                    if "id" in event and "error" in event:
                        raise RuntimeError(event["error"])
                    if condition(event):
                        return event
                raise RuntimeError("Codex closed before the render-only fixture finished")

            send(id=1, method="initialize", params={"clientInfo": {"name": "codemotion", "version": "1.0"},
                                                    "capabilities": {"experimentalApi": True}})
            receive(lambda e: e.get("id") == 1)
            send(method="initialized", params={})
            send(id=2, method="thread/start", params={"cwd": str(project), "model": MODEL,
                                                    "approvalPolicy": "never", "sandbox": "danger-full-access"})
            thread = receive(lambda e: e.get("id") == 2)["result"]["thread"]["id"]
            send(id=3, method="thread/goal/set", params={"threadId": thread, "objective": "Report the working directory.",
                                                        "status": "active"})
            receive(lambda e: e.get("method") == "turn/completed")
            child.stdin.close()
        fixture.shutdown()
        return fixture.instructions


def catalog():
    with tempfile.TemporaryDirectory(dir="/home/node") as temp:
        env = dict(os.environ, HOME=temp, CODEX_HOME=temp)
        if subprocess.check_output(["codex", "--version"], text=True, env=env).strip() != "codex-cli 0.178.0":
            raise ValueError("review the model_info_from_slug defaults for this Codex release")
        models = json.loads(subprocess.check_output(["codex", "debug", "models", "--bundled"], env=env))
    if any(m["slug"] == MODEL for m in models["models"]):
        raise ValueError("the target model already has a native descriptor")
    # Match rust-v0.178.0 codex-rs/models-manager/src/model_info.rs, including
    # the hidden model and absence of an explicit reasoning-effort override.
    models["models"].append(dict(
        slug=MODEL, display_name=MODEL, supported_reasoning_levels=[], shell_type="unified_exec",
        visibility="none", supported_in_api=True, priority=99,
        model_messages={"instructions_template": local_instructions()},
        include_skills_usage_instructions=False, include_plugin_usage_instructions=False,
        include_apps_usage_instructions=False, supports_reasoning_summary_parameter=True,
        default_reasoning_summary="auto", support_verbosity=False, web_search_tool_type="text",
        truncation_policy={"mode": "bytes", "limit": 10000}, supports_image_detail_original=False,
        context_window=262144, max_context_window=262144, auto_compact_token_limit=230144,
        effective_context_window_percent=100, experimental_supported_tools=[], input_modalities=["text", "image"],
        supports_search_tool=False, deferred_message_user_tools=False, supports_experimental_context=False,
        use_responses_lite=False, supports_reasoning_effort_updates=False,
        node_repl_auto_review_required=False, node_repl_disabled=False))
    return models


if __name__ == "__main__":
    json.dump(catalog(), sys.stdout, ensure_ascii=False)
