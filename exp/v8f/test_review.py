"""Run native Agent calls against a deterministic Messages fixture, with zero GPU use."""

import argparse
from contextlib import contextmanager
import json
import os
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from review import ROOT, ROLES, ident, run


class Fixture(BaseHTTPRequestHandler):
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        lead = any(tool.get("name") == "Agent" for tool in req.get("tools", []))
        done = any(
            block.get("type") == "tool_result"
            for msg in req["messages"]
            if isinstance(msg.get("content"), list)
            for block in msg["content"]
        )
        mid = "msg_" + uuid.uuid4().hex
        outputs = []
        if lead and not done:
            for role in ROLES:
                outputs.append(
                    (
                        dict(type="tool_use", id="toolu_" + role, name="Agent", input={}),
                        dict(
                            type="input_json_delta",
                            partial_json=json.dumps(
                                dict(
                                    description="Review " + role,
                                    prompt="Independently assess the measurements and vote.",
                                    subagent_type=role,
                                )
                            ),
                        ),
                    )
                )
        else:
            reply = (
                "4120 control for this fixture."
                if not lead
                else json.dumps(
                    dict(decision="hold", code=4120, evidence="No improvement in the fixture.")
                )
            )
            outputs.append((dict(type="text", text=""), dict(type="text_delta", text=reply)))
        usage = dict(input_tokens=85, output_tokens=28)
        message = dict(
            id=mid,
            type="message",
            role="assistant",
            model=req["model"],
            content=[],
            stop_reason=None,
            stop_sequence=None,
            usage=usage,
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("request-id", "req_" + uuid.uuid4().hex)
        self.send_header("Connection", "close")
        self.end_headers()

        def send(name, **fields):
            pack = json.dumps(dict(type=name, **fields))
            self.wfile.write(("event: " + name + "\ndata: " + pack + "\n\n").encode())

        send("message_start", message=message)
        for index, (block, delta) in enumerate(outputs):
            send("content_block_start", index=index, content_block=block)
            send("content_block_delta", index=index, delta=delta)
            send("content_block_stop", index=index)
        send(
            "message_delta",
            delta=dict(stop_reason="tool_use" if lead and not done else "end_turn", stop_sequence=None),
            usage=usage,
        )
        send("message_stop")


@contextmanager
def fixture():
    with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()


def exercise(folder):
    run(folder, {"synthetic": [], "real_windows": [], "fixture": True}, False, fixture())
    sessions = list((folder / "home/.claude/projects").glob("*/*.jsonl"))
    assert len(sessions) == 1
    children = list(sessions[0].with_suffix("").rglob("agent-*.jsonl"))
    print("native transcripts", len(sessions), len(children))
    assert len(children) == len(ROLES)
    from codemotion.trajectory.export import export_job

    item = folder.name
    # No training data is published. Use the compacted native trace directly.
    rec = dict(
        id=item,
        transcript=str(sessions[0].relative_to(folder)),
        trace=f"trace/{item}/{item}.jsonl",
        capture=f"wire-store/{item}.sqlite",
        origins=[],
        source_key="fixture",
        lwm_clip_id="fixture",
        video=None,
        session_id=sessions[0].stem,
        split="test",
    )
    _, stats, issues = export_job((folder, rec, True))
    print("joined", stats, "issues", issues)
    assert (
        not issues and stats["subagent_rows"] == len(children) and stats["targets"] == len(children) + 2
    )


if __name__ == "__main__":
    os.umask(0o077)
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=ident, required=True)
    args = ap.parse_args()
    exercise(ROOT / "data/deepseek-v41-flash-1214/v8f/review" / args.run)
