"""Exercise identical native Codex tool loops with and without the pinned catalog. All SSE is local."""
import argparse
import http.server
import json
from pathlib import Path
import subprocess
import sys
import threading

from run import DATA, MODEL, Job, capture, ident
from drivers import codex
from test_limits import MARKER, responses
from verify import check, rows

CATALOG = "/opt/whitebox/codex-262144.json"


class Scenario(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.index += 1
        i = self.server.index
        if i > 11:
            self.send_error(400, "unexpected fixture request")
            return
        if i == 1:
            cmd = ("set -e\nhead -2 /home/node/.agents/skills/media2threejs/SKILL.md\n"
                   "apply_patch <<'PATCH'\n*** Begin Patch\n*** Add File: check.txt\n"
                   "+media2threejs proof\n*** End Patch\nPATCH\n"
                   'ffmpeg -v error -i "$WHITEBOX_REFERENCE_CLIP" -frames:v 1 /home/node/project/frame.png')
            reply = responses(i, 512, payload={"cmd": cmd, "login": True})
        elif i == 2:
            reply = responses(i, 1024, tool="view_image", payload={"path": "/home/node/project/frame.png"})
        elif i == 3:
            reply = responses(i, 4096, tool="get_goal", payload={}, namespace="goals")
        elif i in (4, 5):
            reply = responses(i, 226048 if i == 4 else 231168)
        elif i == 9:
            reply = responses(i, 4096, payload={"cmd": "cat check.txt"})
        elif i in (7, 10):
            reply = responses(i, 8192, tool="update_goal", payload={"status": "complete"}, namespace="goals")
        else:
            reply = responses(i, 256, summarize=True)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for n, event in enumerate(reply):
            event["sequence_number"] = n
            self.wfile.write(b"event: " + event["type"].encode() + b"\n")
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")


def requests_for(name):
    [trace] = (DATA / "harnesses" / name / "codex" / MODEL / "trace").iterdir()
    # Concurrent HTTP handlers publish in close order; proxy sequence is ingress order.
    records = sorted(rows(trace / (trace.name + ".jsonl")), key=lambda record: record["n"])
    return [json.loads(Path(r["request_body_file"]).read_bytes()) for r in records]


def exercise(name, image, enabled):
    image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
    args = argparse.Namespace(run=name, cli="codex", mode="catalog-fixture", context=262144, image_id=image_id)
    with (DATA / "v8d/h4/items.jsonl").open() as fp:
        job = Job(args, json.loads(next(fp)))
    job.prepare()
    cfg = job.ws / ".codex/config.toml"
    text = "".join(line for line in cfg.read_text().splitlines(keepends=True) if not line.startswith("model_catalog_json"))
    cfg.write_text((f'model_catalog_json = "{CATALOG}"\n' if enabled else "") + text)
    job.objective = "Test the skill, a file patch and image inspection. Complete the goal."
    job.goal_file.write_text(job.objective)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Scenario) as server:
        server.index = 0
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with capture("codex", job.trace_file, f"http://127.0.0.1:{server.server_port}", job.limits.output) as job.sock:
            codex(job, job.objective)
            sid = job.session
            codex(job, "Verify check.txt still exists, then complete this goal.")
            assert job.session == sid
        server.shutdown()
    assert (job.ws / "project/check.txt").read_text().strip() == "media2threejs proof"
    requests = requests_for(name)
    assert len(requests) == 11
    assert "name: media2threejs" in str(requests[1]["input"])
    assert "input_image" in str(requests[2]["input"])
    assert json.loads(requests[3]["input"][-1]["output"])["goal"]["status"] == "active"
    assert "CONTEXT CHECKPOINT COMPACTION" in str(requests[5]["input"][-1])
    assert MARKER in str(requests[6]["input"])
    assert "media2threejs proof" in str(requests[9]["input"][-1])
    goals = [r["status"] for r in rows(job.logs / "status.jsonl") if r["event"] == "codex_goal"]
    assert goals == ["complete", "complete"], goals
    report = check(job.trace)
    assert report["effective_context"] == (262144 if enabled else 249036), report
    job.note("fixture_ok", effective=report["effective_context"], native_goals=goals, requests=len(requests))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True, type=ident)
    ap.add_argument("--image", default="codemotion:harness-codex")
    ap.add_argument("--case", choices=["default", "catalog"], help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.case:
        exercise(args.run, args.image, args.case == "catalog")
        return
    # v8c binds the capture endpoint once per worker process.
    for case in ("default", "catalog"):
        subprocess.run([sys.executable, "-Bu", __file__, "--run", args.run + "-" + case, "--image", args.image,
                        "--case", case], check=True)
    old, new = [requests_for(args.run + "-" + case) for case in ("default", "catalog")]
    for i, (a, b) in enumerate(zip(old, new, strict=True), 1):
        for key in set(a) | set(b):
            if key not in {"input", "client_metadata", "prompt_cache_key"}:
                assert a.get(key) == b.get(key), (i, key)
        # IDs and shell timings vary. Compare actual instructions, images,
        # requested tools, ordering, goal inputs and summaries.
        for left, right in zip(a["input"], b["input"], strict=True):
            for key in ("type", "role", "name", "namespace", "arguments", "content"):
                assert left.get(key) == right.get(key), (i, key)
            if isinstance(left.get("output"), list):
                assert left["output"] == right["output"], (i, "image payload")
    print("11 request pairs match, tools, instructions, images, goals, resume and compaction verified.")


if __name__ == "__main__":
    main()
