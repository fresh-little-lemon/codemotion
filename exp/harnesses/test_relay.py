"""Exercise the exact Codex image, relay and independent recovery against a local SSE fixture."""
import argparse
import http.server
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

from run import DATA, HERE, Job, capture, ident
from drivers import codex
from test_limits import responses
from relay_boundary import process
from verify import check, rows


def images(clock_test=None):
    items = []
    for index in range(76):
        if index == 0 and clock_test:
            events = list(responses(index+50, 5000, payload={"cmd": clock_test}))
        else:
            events = list(responses(index+50, 5000, tool="view_image", payload={"path": "/home/node/project/frame.png"}))
        if index == 0:
            yield events[0]
        for item in events[1:-1]:
            item["output_index"] = index
            yield item
        items.append(events[-1]["response"]["output"][0])
    events[-1]["response"]["output"] = items
    yield events[-1]


class Fake(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        size = int(self.headers["Content-Length"])
        self.rfile.read(size)
        server = self.server
        server.count += 1
        n = server.count
        print("fixture", n, size, time.time(), flush=True)
        if n == 1:
            job = server.job
            cid = subprocess.check_output(["docker", "inspect", job.name, "--format", "{{.Id}}"], text=True).strip()
            if hasattr(server, "pause_controller"):
                server.control = server.pause_controller(job, cid, server.hold)
            else:
                fd, pid, _ = process(cid, job.name, job.image_id)
                server.control = subprocess.Popen([sys.executable, "-Bu", str(HERE / "relay_boundary.py"),
                    "--run", job.run_id, "--item", job.id, "--control", "handoff", "--cid", cid,
                    "--relay-pid", str(pid), "--after", "1", "--maximum", str(server.hold+10),
                    "--simulate-exit", str(server.hold)])
            cmd = 'ffmpeg -v error -i "$WHITEBOX_REFERENCE_CLIP" -frames:v 1 frame.png && sleep 1 && pwd'
            reply = responses(n, 512, payload={"cmd": cmd})
        elif n == 2:
            reply = images(getattr(server, "clock_test", None))
        elif n == 3:
            reply = responses(n, 65536, tool="update_goal", payload={"status": "complete"}, namespace="goals")
        elif n == 4:
            reply = responses(n, 256, summarize=True)
        else:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for seq, event in enumerate(reply):
            event["sequence_number"] = seq
            self.wfile.write(b"event: " + event["type"].encode() + b"\n")
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=ident, required=True)
    ap.add_argument("--hold", type=int, default=120)
    args = ap.parse_args()
    args.cli, args.mode, args.context = "codex", "relay-fixture", 262144
    args.image_id = subprocess.check_output(["docker", "image", "inspect", "codemotion:harness-codex-33e4018d",
                                             "--format", "{{.Id}}"], text=True).strip()
    with (DATA / "v8d/h4/items.jsonl").open() as fp:
        job = Job(args, json.loads(next(fp)))
    job.prepare()
    cfg = job.ws / ".codex/config.toml"
    cfg.write_text("".join(s for s in cfg.read_text().splitlines(keepends=True) if not s.startswith("model_catalog_json")))
    job.objective = "Use the local frame for viewer tests and complete the goal."
    job.goal_file.write_text(job.objective)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake) as server:
        server.count, server.hold, server.job = 0, args.hold, job
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with capture("codex", job.trace_file, f"http://127.0.0.1:{server.server_port}", job.limits.output) as job.sock:
            codex(job, job.objective)
        server.shutdown()
        assert server.control.wait() == 97 and server.count == 4
    history = list(rows(DATA / "harnesses" / job.run_id / "handoff/events.jsonl"))
    assert any(r["event"] == "watchdog_resumed" for r in history)
    report = check(job.trace)
    assert report["native_goal_state"] == "complete" and report["incomplete_responses"] == 0
    events = sorted(rows(job.trace_file), key=lambda r: r["n"])
    assert events[2]["request_body_bytes"] >= 32 * 1024 * 1024
    stream = list(rows(job.logs / "codex.stream.jsonl"))
    assert not any(r.get("method") == "error" for r in stream)
    gap = events[2]["started_at"] - events[1]["timestamp"]
    assert gap >= args.hold
    job.note("fixture_ok", gap_s=gap, post_hold_bytes=events[2]["request_body_bytes"], **{
        "calls":report["calls"], "incomplete":report["incomplete_responses"], "native_goal":report["native_goal_state"]})


if __name__ == "__main__":
    main()
