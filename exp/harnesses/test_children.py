"""Offline fixture for parent/child storage. All replies come from local deterministic SSE."""
from __future__ import annotations

import argparse
import http.server
import json
import re
import threading

from run import DATA, DRIVERS, Job, capture, ident
from test_limits import responses, chat, messages
from verify import check

NOTE = "CM_LINEAGE_CHILD_FIXTURE"
TASK = {"description": "Child persistence test", "prompt": NOTE}


def tool_messages(index, name, payload):
    yield dict(type="message_start", message=dict(id=f"m{index}", type="message", role="assistant",
               model="deepseek-v4.1-flash", content=[], stop_reason=None, stop_sequence=None,
               usage=dict(input_tokens=512, output_tokens=0)))
    yield dict(type="content_block_start", index=0,
               content_block=dict(type="tool_use", id=f"call_{index}", name=name, input={}))
    yield dict(type="content_block_delta", index=0, delta=dict(type="input_json_delta", partial_json=json.dumps(payload)))
    yield dict(type="content_block_stop", index=0)
    yield dict(type="message_delta", delta=dict(stop_reason="tool_use", stop_sequence=None),
               usage=dict(input_tokens=512, output_tokens=20))
    yield dict(type="message_stop")


def invoke(cli, step, request):
    if cli == "codex":
        if step == 1:
            return responses(step, 512, tool="spawn_agent", payload={"message": NOTE, "fork_context": False},
                             namespace="multi_agent_v1")
        if step == 2:
            result = json.loads(request["input"][-1]["output"])
            return responses(step, 512, tool="wait_agent", payload={"targets": [result["agent_id"]]},
                             namespace="multi_agent_v1")
        if step == 3:
            return responses(step, 512, tool="update_goal", payload={"status": "complete"}, namespace="goals")
        return responses(step, 512, summarize=True)
    if cli == "dsh":
        if step == 1:
            return tool_messages(step, "subagent", TASK)
        if step == 2:
            return tool_messages(step, "get_goal", {})
        if step == 3:
            goal_id = re.search(r"goal-[a-f0-9-]{36}", str(request["messages"][-1]))[0]
            return tool_messages(step, "update_goal", {"goal_id": goal_id, "revision": 1, "action": "complete"})
        return messages(step, 512, summarize=True)
    if step == 1:
        reply = list(chat(step, 512))
        call = reply[0]["choices"][0]["delta"]["tool_calls"][0]["function"]
        call.update(name="task", arguments=json.dumps(dict(TASK, subagent_type="explore")))
        return reply
    return chat(step, 512, summarize=True)


class Fixture(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        cli = self.server.cli
        body = request.get("input", request.get("messages", []))
        child = NOTE in str(body) and "call_1" not in str(body)
        if child:
            self.server.children += 1
            reply = invoke(cli, 5, request)
        else:
            self.server.root += 1
            if self.server.root > 6:
                self.send_error(400, "unexpected fixture request")
                return
            try:
                reply = invoke(cli, self.server.root, request)
            except (ValueError, KeyError, TypeError) as e:
                self.send_error(400, str(e))
                return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for n, event in enumerate(reply):
            if cli == "codex":
                event["sequence_number"] = n
            if cli != "opencode":
                self.wfile.write(b"event: " + event["type"].encode() + b"\n")
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        if cli == "opencode":
            self.wfile.write(b"data: [DONE]\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", choices=["codex", "dsh", "opencode"], help="For v2 use test_opencode2.py")
    parser.add_argument("--run", type=ident, required=True)
    args = parser.parse_args()
    args.mode, args.context = "fixture", 262144
    with (DATA / "v8d/h4/items.jsonl").open() as fp:
        job = Job(args, json.loads(next(fp)))
    job.prepare()
    job.objective = "Exercise the local child-session storage and finish."
    job.goal_file.write_text(job.objective)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.cli, server.root, server.children = job.cli, 0, 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with capture(job.cli, job.trace_file, f"http://127.0.0.1:{server.server_port}", job.limits.output) as job.sock:
            DRIVERS[job.cli](job, job.objective)
        server.shutdown()
    job.note("fixture_ok", child_calls=server.children, root_calls=server.root)
    assert server.children >= 1
    print(json.dumps(check(job.trace)))


if __name__ == "__main__":
    main()
