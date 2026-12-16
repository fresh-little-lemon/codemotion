"""Read-only adjacent-request evidence for a known Codex gateway switch boundary."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from run import DATA, MODEL, ident
from archive import Bodies, relative


def utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None


def complete_lines(path):
    with path.open() as fp:
        for line in fp:
            if line.endswith("\n"):
                yield json.loads(line)


def inspect(trace, boundary):
    log = trace / (trace.name + ".jsonl")
    starts = [e for e in complete_lines(Path(str(log) + ".journal.jsonl")) if e["event"] == "exchange_start"]
    records = list(complete_lines(log))
    owners = {e["proxy_run_id"] for e in records}
    if len(owners) != 1:
        raise ValueError("this report needs a single uninterrupted proxy sequence")
    sessions = {r.get("session") for r in complete_lines(trace / "log/status.jsonl") if r.get("session")}
    errors = [dict(time_ms=e.get("emittedAtMs"), retry=e["params"].get("willRetry"))
              for e in complete_lines(trace / "log/codex.stream.jsonl") if e.get("method") == "error"]
    report = dict(collected_utc=utc(time.time()), boundary=boundary, proxy=next(iter(owners)),
                  sessions=sorted(sessions), exchanges=len(records), started=len(starts),
                  native_requests=len(list((trace / "native").glob("*.json"))),
                  native_errors=errors, http_status=Counter(r["response_status"] for r in records),
                  incomplete=sum(not r["response_complete"] for r in records), rows=[])
    with Bodies(trace) as bodies:
        for row in sorted(records, key=lambda x:x["n"]):
            if not boundary-1 <= row["n"] <= boundary+5:
                continue
            key = {name.lower():v for name,v in row["request_headers"]}["x-codemotion-request"]
            response = bodies.read(relative(row["response_body_file"]))
            events = [line for line in response.splitlines() if line.startswith(b"event: ")]
            report["rows"].append(dict(
                n=row["n"], exchange_id=row["id"], start=utc(row["started_at"]),
                response_head=utc(row.get("response_head_at")), end=utc(row["timestamp"]),
                duration=round(row["duration_s"], 3), status=row["response_status"], complete=row["response_complete"],
                native_bytes=bodies.size("native/" + key + ".request.bin"), forwarded_bytes=row["request_body_bytes"],
                response_bytes=len(response), heartbeat_count=response.count(b": ping\n\n"),
                before_first_event=response.split(b"event: ", 1)[0].count(b": ping\n\n"),
                sse_error=events.count(b"event: error"), last_event=events[-1].decode() if events else None))
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=ident, required=True)
    parser.add_argument("--item", type=ident, required=True)
    parser.add_argument("--boundary", type=int, required=True)
    args = parser.parse_args()
    root = DATA / "harnesses" / args.run / "codex" / MODEL
    print(json.dumps(inspect(root / "trace" / args.item, args.boundary), indent=2))
