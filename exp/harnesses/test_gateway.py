"""Offline old-image regression of Responses error frames and 15-second heartbeat recovery."""
from __future__ import annotations

import argparse
import http.server
import json
from pathlib import Path
import threading
import time

from run import DATA, Job, capture, ident
from drivers import codex, ProtocolError
from test_limits import responses
from test_pause import OLD
from verify import check, rows

TEXT = "CM_PARTIAL_TEXT_7fe1"
ARG = "CM_PARTIAL_ARG_3ea8"
EXEC = {"cmd": "printf 'durable-action\\n' >> executions.log; wc -l executions.log"}
ERROR = {"type": "error", "code": "server_error", "message": "Inference failed before completion. Retry the request in full.",
         "param": None}
PING = b": ping\n\n"


def interrupted(case):
    seq = 1
    base = list(responses(seq, 512, payload=EXEC))
    yield base[0]
    yield dict(type="response.in_progress", response=base[0]["response"])
    if case == "text":
        text = dict(type="output_text", text="", annotations=[], logprobs=[])
        yield dict(type="response.output_item.added", output_index=0,
                   item=dict(type="message", id="msg_partial", role="assistant", content=[], status="in_progress"))
        yield dict(type="response.content_part.added", output_index=0, item_id="msg_partial", content_index=0, part=text)
        yield dict(type="response.output_text.delta", output_index=0, item_id="msg_partial",
                   content_index=0, delta=TEXT, logprobs=[])
    elif case == "argument":
        yield base[1]
        yield dict(type="response.function_call_arguments.delta", output_index=0,
                   item_id="fc_1", delta='{"cmd":"printf ' + ARG + ' >> partial.log')
    else:
        # A separate edge case: a completed action is already observable before
        # the response fails. A brand-new call id on replay could duplicate it.
        yield from base[1:-1]
    time.sleep(.5)
    yield ERROR


class FakeGateway(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def chunk(self, raw):
        self.wfile.write(f"{len(raw):x}\r\n".encode() + raw + b"\r\n")
        self.wfile.flush()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server = self.server
        server.index += 1
        index = server.index
        attempt = index if server.case == "wait" else index-1
        if attempt > 4:
            self.send_error(400, "unexpected fixture request")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        print("request", index, time.time(), flush=True)
        if attempt == 0:
            events = interrupted(server.case)
        else:
            if attempt == 1:
                deadline = time.monotonic()
                for _ in range(server.hold // 15):
                    deadline += 15
                    time.sleep(max(0, deadline - time.monotonic()))
                    self.chunk(PING)
            had_action = any(item.get("type") == "function_call_output" and item.get("call_id") == "call_1"
                             for item in body["input"])
            if attempt == 1 and had_action:
                server.already_committed = True
            stage = attempt + int(server.already_committed)
            if stage == 1:
                events = responses(index+1, 2048, payload=EXEC)
            elif stage == 2:
                events = responses(index+1, 3072, tool="update_goal", payload={"status": "complete"}, namespace="goals")
            else:
                events = responses(index+1, 3584, summarize=True)
        for number, event in enumerate(events):
            event = dict(event, sequence_number=number)
            payload = f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
            self.chunk(payload)
        # Normal HTTP EOF after a Responses error, no completion or DONE frame.
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


def evidence(job, args, failure):
    calls = sorted(rows(job.trace_file), key=lambda r: r["n"])
    responses_raw = [Path(item["response_body_file"]).read_bytes() for item in calls]
    requests = []
    for item in calls:
        key = dict((k.lower(), v) for k,v in item["request_headers"])["x-codemotion-request"]
        requests.append((job.trace/"native"/(key+".request.bin")).read_bytes())
    details = check(job.trace)
    native = list(rows(job.ws / details["native"]["path"]))
    stream = list(rows(job.logs/"codex.stream.jsonl"))
    project = job.ws/"project"
    count = len((project/"executions.log").read_text().splitlines()) if (project/"executions.log").exists() else 0
    retried = args.case != "wait" and len(requests)>1
    retry_body = json.loads(requests[1]) if retried else {}
    first = json.loads(requests[0])
    retry_fields = [f for f in set(first) | set(retry_body) if first.get(f)!=retry_body.get(f)] if retried else None
    markers = [TEXT, ARG]
    contains = lambda value: any(marker in str(value) for marker in markers)
    trace = dict(case=args.case, hold_s=args.hold, old_image=job.image_id, session=job.session,
                 native_goal=details["native_goal_state"], root_ids=sorted(set(
                     e.get("params",{}).get("thread",{}).get("id") for e in stream if e.get("method")=="thread/started")),
                 terminal_failure=failure, calls=len(calls), http_status=[x["response_status"] for x in calls],
                 body_bytes=[x["response_body_bytes"] for x in calls],
                 injected_errors=[x.count(b"event: error\n") for x in responses_raw],
                 complete_events=[x.count(b"event: response.completed\n") for x in responses_raw],
                 transport_incomplete=details["incomplete_responses"], ping_counts=[x.count(PING) for x in responses_raw],
                 elapsed_s=[round(x["duration_s"],3) for x in calls], retry_started=retried,
                 retry_body_equal=(requests[0]==requests[1] if retried else None),
                 retry_json_equal=(first == retry_body if retried else None),
                 appended_input_types=([x.get("type") for x in retry_body["input"][len(first["input"]):]]
                                       if retried else []),
                 retry_input_equal=(retry_body.get("input")==first["input"] if retried else None),
                 retry_changed_fields=sorted(retry_fields) if retried else None,
                 retry_after_s=(round(calls[1]["started_at"]-calls[0]["timestamp"],3) if retried else None),
                 marker_in_retry=(contains(retry_body) if retried else None),
                 marker_in_rollout=[row['type'] for row in native if contains(row)],
                 marker_in_app_events=[e.get("method") for e in stream if contains(e)],
                 retry_notifications=sum(e.get("method")=="error" and bool(e["params"].get("willRetry")) for e in stream),
                 actions=count, incomplete_action_ran=(project/"partial.log").exists(),
                 command_completions=sum(e.get("method")=="item/completed" and e["params"]["item"]["type"]=="commandExecution" for e in stream))
    (job.logs/"gateway-result.json").write_text(json.dumps(trace,indent=2)+"\n")
    print(json.dumps(trace),flush=True)
    assert trace["root_ids"] == [job.session] and native[0]["payload"]["id"] == job.session
    assert trace["native_goal"] == "complete" and failure is None
    assert trace["actions"] == trace["command_completions"] == 1 and not trace["incomplete_action_ran"]
    assert sum(trace["ping_counts"]) == args.hold // 15 and all(s == 200 for s in trace["http_status"])
    assert trace["transport_incomplete"] == 0 and trace["retry_notifications"] == int(args.case != "wait")
    if args.case == "wait":
        assert len(calls) == 3 and trace["complete_events"] == [1, 1, 1]
    else:
        assert trace["injected_errors"][0] == 1 and trace["complete_events"][0] == 0
        assert b"[DONE]" not in responses_raw[0] and not trace["marker_in_retry"] and not trace["marker_in_rollout"]
        if args.case == "committed":
            assert len(calls) == 3 and trace["appended_input_types"] == ["function_call", "function_call_output"]
        else:
            assert len(calls) == 4 and trace["retry_json_equal"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=ident)
    parser.add_argument("--case", required=True, choices=["text","argument","committed","wait"])
    parser.add_argument("--hold", type=int, choices=[120,300], default=120)
    parser.add_argument("--check-only", action="store_true", help="validate a completed fixture without replay")
    args = parser.parse_args()
    args.cli, args.mode, args.context, args.image_id = "codex", "gateway-fixture", 262144, OLD
    with (DATA/"v8d/h4/items.jsonl").open() as f:
        job=Job(args,json.loads(next(f)))
    if args.check_only:
        state = list(rows(job.logs / "status.jsonl"))[-1]
        assert state["event"] == "fixture_result" and state["case"] == args.case and state["hold"] == args.hold
        job.session = state["session"]
        return evidence(job,args,state["error"])
    job.prepare()
    cfg=job.ws/".codex/config.toml"
    cfg.write_text("".join(s for s in cfg.read_text().splitlines(keepends=True) if not s.startswith("model_catalog_json")))
    job.objective="Perform the one local fixture action exactly once and complete this goal."
    job.goal_file.write_text(job.objective)
    failure = None
    with http.server.ThreadingHTTPServer(("127.0.0.1",0),FakeGateway) as server:
        server.case,server.hold,server.index,server.already_committed = args.case,args.hold,0,False
        threading.Thread(target=server.serve_forever,daemon=True).start()
        with capture(job.cli,job.trace_file,f"http://127.0.0.1:{server.server_port}",job.limits.output) as job.sock:
            try:
                codex(job,job.objective)
            except ProtocolError as error:
                failure = str(error)
        server.shutdown()
    job.note("fixture_result",case=args.case,hold=args.hold,error=failure)
    evidence(job,args,failure)


if __name__=="__main__":
    main()
