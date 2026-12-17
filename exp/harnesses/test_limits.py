"""Drive the native pressure checks with synthetic SSE usage. Does not contact the real model."""
from __future__ import annotations

import argparse
import http.server
import json
from pathlib import Path
import threading

from run import DATA, DRIVERS, Job, ProtocolError, capture, ident
from profiles import MODEL

MARKER = "CM_FIXTURE_SUMMARY_v1"


def responses(seq, tokens, summarize=False, *, tool="exec_command", payload=None, namespace=None):
    reply = dict(id=f"resp_{seq}", object="response", model=MODEL, status="in_progress", output=[])
    yield dict(type="response.created", response=reply)
    if summarize:
        item = dict(id=f"msg_{seq}", type="message", role="assistant", status="completed",
                    content=[dict(type="output_text", text=MARKER, annotations=[])])
        yield dict(type="response.output_item.added", output_index=0, item=dict(item, status="in_progress", content=[]))
        yield dict(type="response.output_text.delta", output_index=0, item_id=item["id"], content_index=0, delta=MARKER)
        yield dict(type="response.output_item.done", output_index=0, item=item)
        yield dict(type="response.completed", response=dict(reply, output=[item], status="completed",
                   usage=dict(input_tokens=tokens, output_tokens=16, total_tokens=tokens+16)))
        return
    args = json.dumps({"cmd": "pwd"} if payload is None else payload)
    call = dict(id=f"fc_{seq}", type="function_call", name=tool,
                call_id=f"call_{seq}", status="in_progress", arguments="")
    if namespace:
        call["namespace"] = namespace
    yield dict(type="response.output_item.added", output_index=0, item=call)
    yield dict(type="response.function_call_arguments.delta", output_index=0, item_id=call["id"], delta=args)
    yield dict(type="response.function_call_arguments.done", output_index=0, item_id=call["id"], arguments=args)
    item = dict(call, status="completed", arguments=args)
    yield dict(type="response.output_item.done", output_index=0, item=item)
    usage = dict(input_tokens=tokens, output_tokens=16, total_tokens=tokens + 16,
                 input_tokens_details={"cached_tokens": 0}, output_tokens_details={"reasoning_tokens": 0})
    yield dict(type="response.completed", response=dict(reply, output=[item], status="completed", usage=usage))


def messages(seq, tokens, summarize=False):
    usage = dict(input_tokens=tokens, cache_read_input_tokens=0, cache_creation_input_tokens=0, output_tokens=0)
    yield dict(type="message_start", message=dict(id=f"msg_{seq}", type="message", role="assistant",
               model=MODEL, content=[], stop_reason=None, stop_sequence=None, usage=usage))
    # dsh estimates pressure from local message text at four chars/token.
    # Simulated usage alone cannot exercise it. Add 20k synthetic tokens per step.
    yield dict(type="content_block_start", index=0, content_block=dict(type="text", text=""))
    if summarize:
        yield dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text=MARKER))
        yield dict(type="content_block_stop", index=0)
        yield dict(type="message_delta", delta=dict(stop_reason="end_turn", stop_sequence=None),
                   usage=dict(usage, output_tokens=16))
        yield dict(type="message_stop")
        return
    for _ in range(10):
        yield dict(type="content_block_delta", index=0, delta=dict(type="text_delta", text="fixture " * 1000))
    yield dict(type="content_block_stop", index=0)
    yield dict(type="content_block_start", index=1,
               content_block=dict(type="tool_use", id=f"tool_{seq}", name="bash", input={}))
    args = json.dumps({"description": "Show the fixture working directory", "command": "pwd"})
    yield dict(type="content_block_delta", index=1, delta=dict(type="input_json_delta", partial_json=args))
    yield dict(type="content_block_stop", index=1)
    yield dict(type="message_delta", delta=dict(stop_reason="tool_use", stop_sequence=None),
               usage=dict(usage, output_tokens=20016))
    yield dict(type="message_stop")


def chat(seq, tokens, summarize=False):
    chunk = dict(id=f"chatcmpl-{seq}", object="chat.completion.chunk", model=MODEL)
    role = {"role": "assistant"}
    action = {"index": 0, "id": f"call_{seq}", "type": "function",
              "function": {"name": "bash", "arguments": json.dumps({"command": "pwd"})}}
    tool = seq and not summarize
    role.update({"tool_calls": [action]} if tool else {"content": MARKER if summarize else "Pressure test"})
    yield dict(chunk, choices=[dict(index=0, delta=role, finish_reason=None)])
    yield dict(chunk, choices=[dict(index=0, delta={}, finish_reason="tool_calls" if tool else "stop")])
    yield dict(chunk, choices=[], usage=dict(prompt_tokens=tokens, completion_tokens=16, total_tokens=tokens + 16))


class Fixture(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        cli = self.server.job.cli
        body = data.get("input") or data.get("messages", [])
        tail = str(body[-1]) if body else ""
        summary = "CONTEXT CHECKPOINT COMPACTION" in tail or "Here is the conversation so far:" in tail
        is_title = cli == "opencode" and not summary and not data.get("tools") and "title" in str(body[:1]).lower()
        if not is_title:
            self.server.step += 1
        step = 0 if is_title else self.server.step
        if summary:
            self.server.summary_step = step
        if MARKER in str(body) or (not summary and step > (12 if cli == "dsh" else 2)):
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"type":"error","error":{"type":"invalid_request_error","message":"fixture complete"}}')
            return
        if summary or is_title:
            tokens = 256
        elif cli == "dsh":
            tokens = 12000 + (step - 1) * 20016
        else:
            tokens = self.server.job.limits.compact + (-4096 if step == 1 else 1024)
        events = {"opencode": chat, "dsh": messages, "codex": responses}[cli](step, tokens, summary)
        self.server.job.note("synthetic_usage", step=step, input=tokens)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for n, event in enumerate(events):
            if cli == "codex":
                event["sequence_number"] = n
            if cli != "opencode":
                self.wfile.write(b"event: " + event["type"].encode() + b"\n")
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        if cli == "opencode":
            self.wfile.write(b"data: [DONE]\n\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", choices=["codex", "dsh", "opencode"])
    parser.add_argument("--run", required=True, type=ident)
    args = parser.parse_args()
    args.mode, args.context = "pressure-fixture", 262144
    with (DATA / "v8d/h4/items.jsonl").open() as f:
        job = Job(args, json.loads(next(f)))
    job.prepare()
    job.objective = "Report your working directory twice using the shell tool."
    job.goal_file.write_text(job.objective)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        server.job, server.step, server.summary_step = job, 0, None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = "http://127.0.0.1:" + str(server.server_port)
        with capture(job.cli, job.trace_file, endpoint, job.limits.output) as job.sock:
            try:
                DRIVERS[job.cli](job, job.objective)
            except ProtocolError as error:
                job.note("fixture_rejection", error=str(error)[:300])
        server.shutdown()
    entries = [json.loads(line) for line in job.trace_file.open()]
    resumed = next(e for e in entries if e["response_status"] == 400)
    assert MARKER.encode() in Path(resumed["request_body_file"]).read_bytes(), "summary absent from next request"
    assert server.summary_step == (12 if job.cli == "dsh" else 3), "unexpected compaction location"
    job.note("compaction_ok", summary_step=server.summary_step, post_summary_request=resumed["n"])


if __name__ == "__main__":
    main()
