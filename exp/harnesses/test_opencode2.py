"""Offline OpenCode 2.x: exercise a provider failure, native goal recovery, review and child sessions."""
import argparse
import http.server
import json
import subprocess
import threading
import time

from run import DATA, MODEL, Job, capture, ident
from archive import recording
from drivers import ProtocolError, opencode_v2
from verify import check, rows

CHILD = "CM_CHILD_STORAGE_TEST"
TASK = "Exercise the media2threejs skill and the local child-session fixture."


class Scenario(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def chunk(self, raw):
        self.wfile.write(f"{len(raw):x}\r\n".encode() + raw + b"\r\n")
        self.wfile.flush()

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = self.server
        server.calls += 1
        index = server.calls
        if server.fail or index > 14:
            raw = b'{"error":{"message":"fixture provider unavailable","type":"invalid_request_error"}}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        assert data["model"] == MODEL and data["max_tokens"] == 32000
        msgs = data["messages"]
        delta = {"role": "assistant"}
        tokens = 4200
        if "verdict" in str(msgs[-1]):
            server.judges += 1
            result = {"verdict": "done", "reason": "continuation complete"} if server.judges > 1 or server.pressure else {
                "verdict": "continue", "reason": "confirm storage", "next_step": "verify child completion"}
            delta["content"] = json.dumps(result)
        elif server.pressure:
            latest = msgs[-1].get("content", "")
            if "You MUST summarize" in str(latest):
                server.summary = index
                headings = [s for s in latest.splitlines() if s.startswith("##")]
                delta["content"] = "\n\n".join(title + "\n- CM_PRESSURE_MARKER" for title in headings)
            elif index <= 2:
                tokens = 226048 if index == 1 else 231168
                delta["tool_calls"] = [{"index": 0, "id": f"call_pressure_{index}", "type": "function",
                                        "function": {"name": "shell", "arguments": '{"command":"pwd"}'}}]
            else:
                server.reentered = "CM_PRESSURE_MARKER" in str(msgs)
                delta["content"] = "Local exercise complete."
        elif CHILD in str(msgs) and "call_parent" not in str(msgs):
            delta["content"] = "Child fixture complete."
            server.children += 1
        elif index in (1, 2):
            name, args = ("skill", {"id": "media2threejs"}) if index == 1 else (
                "subagent", {"agent": "explore", "description": "Check session storage", "prompt": CHILD})
            delta["tool_calls"] = [{"index": 0, "id": f"call_parent_{index}", "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(args)}}]
        else:
            delta["content"] = "Local exercise complete."
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        base = dict(id=f"chatcmpl-{index}", object="chat.completion.chunk", model=MODEL, created=int(time.time()))
        stop = "tool_calls" if delta.get("tool_calls") else "stop"
        for item in [dict(base, choices=[dict(index=0, delta=delta, finish_reason=None)]),
                     dict(base, choices=[dict(index=0, delta={}, finish_reason=stop)]),
                     dict(base, choices=[], usage=dict(prompt_tokens=tokens, completion_tokens=15, total_tokens=tokens+15))]:
            self.chunk(b"data: " + json.dumps(item).encode() + b"\n\n")
        self.chunk(b"data: [DONE]\n\n")
        time.sleep(.25)
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=ident)
    parser.add_argument("--stage", choices=["failure", "resume", "normal", "pressure"], default="normal")
    parser.add_argument("--storage", choices=["raw", "compact"], default="raw")
    return exercise(**vars(parser.parse_args()))


def exercise(run, stage, storage="raw"):
    args = argparse.Namespace(run=run, stage=stage, storage=storage, image="codemotion:harness-opencode-v2")
    args.cli, args.mode, args.context = "opencode-v2", "fixture", 262144
    args.resume = args.stage == "resume"
    args.image_id = subprocess.check_output(["docker", "image", "inspect", args.image,
                                             "--format", "{{.Id}}"], text=True).strip()
    with (DATA / "v8d/h4/items.jsonl").open() as fp:
        job = Job(args, json.loads(next(fp)))
    if args.resume:
        job.restore()
    job.prepare()
    if not args.resume:
        job.objective = TASK
        job.goal_file.write_text(TASK)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Scenario) as server:
        server.fail, server.calls, server.judges, server.children = args.stage == "failure", 0, 0, 0
        server.pressure = args.stage == "pressure"
        server.summary, server.reentered = 0, False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with recording(job.trace, args.storage == "compact"), capture(
                    job.cli, job.trace_file, f"http://127.0.0.1:{server.server_port}", job.limits.output) as job.sock:
                opencode_v2(job, job.objective)
        except ProtocolError as exc:
            job.note("failed", error=str(exc))
            if not server.fail:
                raise
            return
        finally:
            server.shutdown()
    if server.pressure:
        assert server.summary == 3 and server.reentered and server.judges
        job.note("fixture_ok", calls=server.calls, judges=server.judges, summary=server.summary,
                 resumed_with_marker=server.reentered)
        return
    assert not server.fail and server.children > 0 and server.judges >= 2
    job.note("fixture_ok", child_calls=server.children, judges=server.judges)
    report = check(job.trace)
    print(json.dumps(report))
    assert report["native_goal_state"] == "complete" and len(report["descendants"]) == 1
    assert report["native"]["skill_loaded"] and not report["incomplete_responses"]
    if args.resume:
        goals = [r for r in rows(job.logs / "status.jsonl") if r["event"] == "opencode_goal"]
        assert len({r["goal_id"] for r in goals}) == 1 and any(r["status"] == "paused" for r in goals)


if __name__ == "__main__":
    main()
