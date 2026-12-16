"""Read a finished job without contacting the model. Match each native session and wire exchange."""
from __future__ import annotations

import argparse
from collections import Counter
import io
import json
from pathlib import Path
import sqlite3
import sys

from run import DATA, HERE, MODEL, ident

sys.path.append(str(HERE.parents[1] / "env/v8c/libs"))


def rows(path):
    with path.open() as fp:
        for line in fp:
            yield json.loads(line)


def require(value, message):
    if not value:
        raise ValueError(message)


def native_session(cli, home, sid):
    if cli == "opencode":
        path = home / ".local/share/opencode/opencode.db"
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            require(db.execute("SELECT 1 FROM session WHERE id=?", (sid,)).fetchone(), "session missing")
            n = db.execute("SELECT count(*) FROM message WHERE session_id=?", (sid,)).fetchone()[0]
            parts = db.execute("SELECT count(*) FROM part WHERE session_id=?", (sid,)).fetchone()[0]
            require(n and parts, "no OpenCode message parts")
            return dict(path=str(path.relative_to(home)), messages=n, parts=parts)
    if cli == "codex":
        [path] = (home / ".codex/sessions").glob(f"**/rollout-*-{sid}.jsonl")
        records = rows(path)
        first = next(records)
        require(first["type"] == "session_meta" and first["payload"]["id"] == sid, "Codex session mismatch")
        counts = Counter(row["type"] for row in records)
        require(counts["response_item"], "missing Codex response items")
    else:
        import zstandard
        [path] = (home / ".dsh/sessions").glob(f"*/{sid}/session.v4.jsonl.zstd")
        counts = Counter()
        with path.open("rb") as fp, zstandard.ZstdDecompressor().stream_reader(fp) as reader:
            lines = io.TextIOWrapper(reader)
            first = json.loads(next(lines))
            require(first["type"] == "session" and first["id"] == sid, "dsh session mismatch")
            for i, line in enumerate(lines):
                row = json.loads(line)
                require(row["seq"] == i, f"dsh missing seq {i}")
                counts[row["type"]] += 1
        require(counts["goal/change"], "no dsh goal event")
    return dict(path=str(path.relative_to(home)), records=sum(counts.values()) + 1)


def check(trace):
    logs = trace / "log"
    meta = json.loads((logs / "run.json").read_text())
    cli, mode = meta["cli"], meta["mode"]
    status = list(rows(logs / "status.jsonl"))
    sessions = set(r["session"] for r in status if r.get("session"))
    require(len(sessions) == 1, "expected exactly one bound session")
    sid = sessions.pop()
    home = trace.parents[1] / "workspace" / trace.name
    native = native_session(cli, home, sid)
    events = sum(1 for _ in rows(logs / (cli + ".stream.jsonl")))
    require(events, "empty CLI events")
    wire = trace / (trace.name + ".jsonl")
    journal = list(rows(Path(str(wire) + ".journal.jsonl")))
    calls = [r["id"] for r in journal if r["event"] == "exchange_start"]
    records = list(rows(wire))
    require(calls and Counter(calls) == Counter(r["id"] for r in records), "unclosed journal exchanges")
    require(len(set(calls)) == len(calls), "duplicate exchange identity")
    statuses, routes = Counter(), Counter()
    incomplete = 0
    skill = False
    for r in records:
        for kind in ("request_body", "request_transfer_body", "response_body"):
            path = Path(r[kind + "_file"])
            if not path.is_file():
                # A copied intact trace tree may now have a different absolute prefix.
                path = trace / Path(*path.parts[-3:])
            require(path.stat().st_size == r[kind + "_bytes"], f"truncated {path.name}")
        statuses[str(r["response_status"])] += 1
        routes[r["request_target"]] += 1
        incomplete += int(not r["response_complete"])
        if cli == "codex":
            key = {k.lower(): v for k, v in r["request_headers"]}["x-codemotion-request"]
            header = json.loads((trace / "native" / (key + ".json")).read_text())
            require(all((trace / "native" / header[k]).is_file()
                        for k in ("request_body_file", "request_transfer_body_file")), "native bytes missing")
        if not skill:
            path = trace / Path(*Path(r["request_body_file"]).parts[-3:])
            request = json.loads(path.read_bytes())
            require(request["model"] == MODEL, "wrong model")
            limit = request.get("max_tokens", request.get("max_output_tokens"))
            require(limit == meta["limits"]["output"], f"unexpected request cap: {limit}")
            # The skill name in the user goal alone does not prove native discovery.
            skill = any(s in str(request) for s in ("- media2threejs: (file:", "<name>media2threejs</name>",
                                                      "- `media2threejs`: Rebuild"))
    require(skill, "skill not advertised")
    if mode == "offline":
        require(set(statuses) == {"400"} and status[-1]["event"] in {"failed", "expected_rejection"},
                "the offline fixture should produce a captured 400")
    return dict(cli=cli, item=trace.name, mode=mode, result=status[-1]["event"],
                session_id=sid, native=native, events=events, calls=len(calls), routes=routes,
                statuses=statuses, incomplete_responses=incomplete, skill_advertised=skill)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=ident)
    args = parser.parse_args()
    root = DATA / "harnesses" / args.run
    traces = sorted(root.glob("*/*/trace/*"))
    if not traces:
        parser.error("no job traces in run")
    failed = False
    for trace in traces:
        try:
            report = check(trace)
        except Exception as err:
            failed = True
            print(str(trace), str(err), file=sys.stderr)
        else:
            print(json.dumps(report), flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
