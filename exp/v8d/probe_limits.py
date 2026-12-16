"""In-container loopback capture of native Claude Code request budgets. No model access."""

import json, subprocess, os, tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from context_limits import limits


class Messages(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if "count_tokens" in self.path:
            result = {"input_tokens": 100}
        else:
            self.server.budgets.append(
                (body.get("model"), body.get("max_tokens"), len(body.get("tools", [])))
            )
            result = dict(
                type="message",
                id="msg_codemotion",
                model=body.get("model"),
                role="assistant",
                content=[dict(type="text", text="OK")],
                stop_reason="end_turn",
                stop_sequence=None,
                usage={"input_tokens": 100, "output_tokens": 1},
            )
        if body.get("stream"):
            events = [
                ("message_start", dict(message=dict(result, content=[], stop_reason=None))),
                ("content_block_start", dict(index=0, content_block={"type": "text", "text": ""})),
                ("content_block_delta", dict(index=0, delta=dict(type="text_delta", text="OK"))),
                ("content_block_stop", dict(index=0)),
                (
                    "message_delta",
                    dict(delta=dict(stop_reason="end_turn", stop_sequence=None), usage=result["usage"]),
                ),
                ("message_stop", {}),
            ]
            raw = "".join(
                "event: " + kind + "\ndata: " + json.dumps(dict(type=kind, **data)) + "\n\n"
                for kind, data in events
            ).encode()
            mime = "text/event-stream"
        else:
            raw = json.dumps(result).encode()
            mime = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def probe():
    with ThreadingHTTPServer(("127.0.0.1", 0), Messages) as srv:
        Thread(target=srv.serve_forever, daemon=True).start()
        cases = [
            (n, 32000)
            for n in (120000, 128000, 131072, 256000, 262144, 524288, 1000000, 1000001, 1048576)
        ]
        cases.extend([(262144, 64000), (1000000, 64000)])
        for window, medium in cases:
            with tempfile.TemporaryDirectory() as tmp:
                plan = limits(window, medium)
                env = dict(
                    os.environ,
                    HOME=tmp,
                    ANTHROPIC_BASE_URL=f"http://127.0.0.1:{srv.server_port}",
                    ANTHROPIC_API_KEY="local-probe",
                    ANTHROPIC_MODEL="deepseek-v4.1-flash",
                    CLAUDE_CODE_MAX_CONTEXT_TOKENS=str(window),
                    CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(plan.output),
                    CLAUDE_CODE_AUTO_COMPACT_WINDOW=str(plan.compact),
                    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                    DISABLE_TELEMETRY="1",
                    DISABLE_AUTOUPDATER="1",
                    DISABLE_ERROR_REPORTING="1",
                )
                srv.budgets = []
                r = subprocess.run(
                    [
                        "claude",
                        "-p",
                        "Reply only OK",
                        "--output-format",
                        "json",
                        "--effort",
                        "ultracode",
                    ],
                    cwd=tmp,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                try:
                    summary = json.loads(r.stdout)
                except ValueError:
                    summary = {}
                usage = summary.get("modelUsage", {}).get("deepseek-v4.1-flash", {})
                first = srv.budgets[0][1] if srv.budgets else None
                print(
                    json.dumps(
                        dict(
                            requested=vars(plan),
                            rc=r.returncode,
                            actual_output=first,
                            reported_context=usage.get("contextWindow"),
                        )
                    )
                )
                assert r.returncode == 0 and first is not None, r.stderr[:210]
                assert usage.get("contextWindow") == window
                assert first == plan.output and plan.output + plan.compact == window
        srv.shutdown()


if __name__ == "__main__":
    probe()
