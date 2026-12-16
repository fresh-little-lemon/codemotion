"""Exercise OpenCode's native skill function and precise continuation with a local SSE fixture."""
from __future__ import annotations

import argparse
import http.server
import json
import threading

from run import DATA, Job, capture, ident
from drivers import opencode
from verify import check


class Fixture(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        tool = {"index": 0, "id": "call_cm", "type": "function",
                "function": {"name": "skill", "arguments": '{"name":"media2threejs"}'}}
        done = any(m["role"] == "tool" for m in data["messages"])
        use_tool = bool(data.get("tools")) and not done
        response = {"role": "assistant"}
        if use_tool:
            response["tool_calls"] = [tool]
        else:
            response["content"] = "Skill fixture"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        finish = "tool_calls" if use_tool else "stop"
        for delta, reason in ((response, None), ({}, finish)):
            chunk = {"id": "chatcmpl-fixture", "object": "chat.completion.chunk", "model": data["model"],
                     "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=ident)
    args = parser.parse_args()
    args.cli, args.mode, args.context = "opencode", "fixture", 262144
    with (DATA / "v8d/h4/items.jsonl").open() as f:
        job = Job(args, json.loads(next(f)))
    job.prepare()
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = "http://127.0.0.1:" + str(server.server_port)
        with capture(job.cli, job.trace_file, endpoint, job.limits.output) as job.sock:
            opencode(job, "Load media2threejs via the skill tool.")
            sid = job.session
            opencode(job, "Continue the same session, confirming the skill is available.")
        server.shutdown()
    events = [json.loads(line) for line in (job.logs / "opencode.stream.jsonl").open()]
    skills = [e["part"]["state"] for e in events if e.get("part", {}).get("tool") == "skill"]
    assert skills and all(s["status"] == "completed" and "media2threejs" in s["output"] for s in skills)
    assert {e["sessionID"] for e in events if "sessionID" in e} == {sid}
    job.note("fixture_ok", skill=skills[0]["status"])
    print(json.dumps(check(job.trace)))


if __name__ == "__main__":
    main()
