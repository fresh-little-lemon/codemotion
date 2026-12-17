"""Compare plain -p, /goal and the native prompt-based Stop hook without calling a model."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import uuid

PROMPT = "Review the videos for object layout and timing and provide one finding per check."


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "count_tokens" in self.path:
            content = json.dumps({"input_tokens": 100}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        roles = [m["role"] for m in body["messages"]]
        text = json.dumps(body["messages"])
        config = body.get("output_config", {})
        schema = config.get("format", {}).get("schema", {}).get("properties", {})
        judge = "ok" in schema and "reason" in schema
        if judge:
            self.server.judges += 1
            answer = json.dumps(
                dict(
                    ok=self.server.judges > 1,
                    reason="Timing review complete" if self.server.judges > 1 else "MISSING_TIMING_CHECK",
                )
            )
        else:
            self.server.main += 1
            answer = (
                "Initial layout checked." if self.server.main == 1 else "Timing checked. Review complete."
            )
        self.server.cases.append(
            dict(
                judge=judge,
                model=body["model"],
                effort=config.get("effort"),
                roles=roles,
                ultra="Ultracode is on: optimize" in text,
                guide="# Workflow authoring reference" in text,
                goal="A session-scoped Stop hook is now active" in text,
                retry="MISSING_TIMING_CHECK" in text,
                tools=len(body.get("tools", [])),
            )
        )
        usage = dict(input_tokens=100, output_tokens=15)
        msg = dict(
            id="msg_" + uuid.uuid4().hex,
            type="message",
            role="assistant",
            model=body["model"],
            content=[],
            stop_reason=None,
            stop_sequence=None,
            usage=usage,
        )
        self.send_response(200)
        self.send_header("request-id", "req_" + uuid.uuid4().hex)
        self.send_header("Connection", "close")
        if body.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def send(name, **fields):
                encoded = json.dumps(dict(type=name, **fields))
                self.wfile.write(f"event: {name}\ndata: {encoded}\n\n".encode())

            send("message_start", message=msg)
            send("content_block_start", index=0, content_block=dict(type="text", text=""))
            send("content_block_delta", index=0, delta=dict(type="text_delta", text=answer))
            send("content_block_stop", index=0)
            send("message_delta", delta=dict(stop_reason="end_turn", stop_sequence=None), usage=usage)
            send("message_stop")
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    dict(msg, content=[dict(type="text", text=answer)], stop_reason="end_turn")
                ).encode()
            )


def test(route):
    with tempfile.TemporaryDirectory() as home, ThreadingHTTPServer(("127.0.0.1", 0), Messages) as srv:
        srv.main = srv.judges = 0
        srv.cases = []
        Thread(target=srv.serve_forever, daemon=True).start()
        env = dict(
            os.environ,
            HOME=home,
            ANTHROPIC_API_KEY="offline",
            ANTHROPIC_MODEL="deepseek-v4.1-flash",
            ANTHROPIC_SMALL_FAST_MODEL="deepseek-v4.1-flash",
            ANTHROPIC_BASE_URL=f"http://127.0.0.1:{srv.server_port}",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            CLAUDE_CODE_ATTRIBUTION_HEADER="0",
            DISABLE_AUTOUPDATER="1",
            DISABLE_TELEMETRY="1",
        )
        project = Path(home) / "project"
        project.mkdir()
        cli = [
            "claude",
            "--dangerously-skip-permissions",
            "--effort",
            "ultracode",
            "--output-format",
            "stream-json",
            "--verbose",
        ]
        if route == "hook":
            stop = dict(
                type="prompt",
                prompt="Only allow stopping if the following goal has been achieved: "
                + PROMPT
                + "\n$ARGUMENTS",
            )
            cli += ["--settings", json.dumps(dict(hooks=dict(Stop=[dict(hooks=[stop])])))]
        cli += ["-p", ("/goal " if route == "goal" else "") + PROMPT]
        r = subprocess.run(
            cli, env=env, cwd=project, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=90
        )
        srv.shutdown()
        # The fake evaluator refuses once, then accepts. Its refusal must reach the next turn.
        sequence = [v["judge"] for v in srv.cases]
        assert r.returncode == 0, r.returncode
        assert sequence == ([False] if route == "plain" else [False, True, False, True])
        primary = [v for v in srv.cases if not v["judge"]]
        if len(primary) == 2:
            assert primary[1]["retry"]
        for call in primary:
            assert call["effort"] == "xhigh"
            assert call["ultra"] == call["guide"] == (route != "goal")
            assert call["goal"] == (route == "goal")
        print(
            json.dumps(
                dict(
                    route=route,
                    rc=r.returncode,
                    calls=srv.cases,
                    result=[
                        m.get("subtype")
                        for m in map(json.loads, r.stdout.splitlines())
                        if m.get("type") == "result"
                    ],
                )
            ),
            flush=True,
        )


if __name__ == "__main__":
    for route in ["plain", "goal", "hook"]:
        test(route)
