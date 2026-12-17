"""Replay native goal completion after multiple compactions using only local Responses fixtures."""
from __future__ import annotations

import argparse
import http.server
import json
import threading

from run import DATA, Job, capture, ident
from drivers import codex
from test_limits import responses
from test_pause import OLD
from verify import check, rows


class GoalFixture(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv = self.server
        srv.counter += 1
        n = srv.counter
        body = request["input"]
        compact = "CONTEXT CHECKPOINT COMPACTION" in str(body[-1])
        methods = [t["name"] for group in request["tools"] if group.get("name") == "goals" for t in group["tools"]]
        persistent = any(srv.goal in m.get("output", "") for m in body if isinstance(m.get("output"), str))
        reminder = any("update_goal" in str(m.get("content")) for m in body if m.get("role") == "user")
        if n > 2 * srv.target + 8:
            self.send_error(400, "extra request in the offline fixture")
            return
        if compact:
            srv.summaries += 1
            label, events = "summary", responses(n, 128, summarize=True)
        elif srv.summaries < srv.target:
            label, events = "shell", responses(n, 231168)
        elif not srv.final:
            # An ordinary assistant final while the goal is still active.
            srv.final = True
            label, events = "plain_final", responses(n, 512, summarize=True)
        elif not srv.closed:
            srv.closed = True
            label = "complete"
            events = responses(n, 512, tool="update_goal", payload={"status":"complete"}, namespace="goals")
        else:
            label, events = "end", responses(n, 512, summarize=True)
        srv.history.append(dict(n=n, phase=label, objective=persistent, native_reminder=reminder, methods=methods))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for seq, event in enumerate(events):
            event["sequence_number"] = seq
            self.wfile.write(b"event: " + event["type"].encode() + b"\n")
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=ident, required=True)
    parser.add_argument("--original", action="store_true")
    args = parser.parse_args()
    args.cli, args.mode, args.context = "codex", "goal-fixture", 262144
    if args.original:
        args.image_id = OLD
    with (DATA / "v8d/h4/items.jsonl").open() as f:
        selected = 1 if args.original else 245
        job = Job(args, json.loads(next(line for i, line in enumerate(f, 1) if i == selected)))
    job.prepare()
    if args.original:
        cfg = job.ws / ".codex/config.toml"
        cfg.write_text("".join(s for s in cfg.read_text().splitlines(keepends=True) if not s.startswith("model_catalog_json")))
    with http.server.ThreadingHTTPServer(("127.0.0.1",0), GoalFixture) as server:
        server.counter = server.summaries = 0
        server.target = 8
        server.goal, server.history = job.objective.strip(), []
        server.closed = server.final = False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with capture("codex", job.trace_file, f"http://127.0.0.1:{server.server_port}", job.limits.output) as job.sock:
            codex(job, job.objective)
        server.shutdown()
    (job.logs/"goal-requests.json").write_text(json.dumps(server.history, indent=2)+"\n")
    statuses = [r["status"] for r in rows(job.logs/"status.jsonl") if r["event"]=="codex_goal"]
    turns = [e["params"]["turn"]["status"] for e in rows(job.logs/"codex.stream.jsonl")
             if e.get("method") == "turn/completed"]
    result = check(job.trace)
    assert server.summaries == server.target, server.summaries
    assert turns == ["completed","completed"], turns
    assert result["native_goal_state"] == "complete"
    assert all("update_goal" in h["methods"] for h in server.history if h["phase"]!="summary")
    job.note("fixture_ok", native_goal=statuses, turns=turns, compactions=server.summaries, calls=len(server.history))


if __name__ == "__main__":
    main()
