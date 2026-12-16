"""Read a finished job without contacting the model. Match each native session and wire exchange."""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import io
import json
from pathlib import Path
import sqlite3
import subprocess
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


def inspect_events(cli, stream, sid):
    methods = set()
    total = 0
    window = None
    dsh_tools = {}
    for event in rows(stream):
        total += 1
        params = event.get("params") or {}
        if cli == "codex":
            if event.get("method") == "thread/tokenUsage/updated":
                window = params["tokenUsage"].get("modelContextWindow", window)
            item = params.get("item") or {}
            command = item.get("command", "")
            if (event.get("method") == "item/completed" and item.get("type") == "commandExecution"
                    and item.get("exitCode") == 0 and "SKILL.md" in command and "media2threejs" in command):
                methods.add("shell")
        elif cli == "opencode":
            if event.get("sessionID") != sid:
                continue
            part = event.get("part") or {}
            state = part.get("state") or {}
            args = state.get("input") or {}
            if state.get("status") == "completed":
                if part.get("tool") == "skill" and args.get("name") == "media2threejs":
                    methods.add("skill")
                if part.get("tool") == "read" and "media2threejs/SKILL.md" in args.get("filePath", ""):
                    methods.add("read")
        elif params.get("sessionId") == sid:
            inner = params.get("event") or {}
            data = inner.get("data") or {}
            if inner.get("type") == "tool/call" and "media2threejs" in str(data.get("arguments")):
                if data["name"] == "skill" or "SKILL.md" in str(data["arguments"]):
                    dsh_tools[data["callId"]] = data["name"]
            if inner.get("type") == "tool/result":
                msg = data["message"]
                if not msg.get("isError") and msg["toolCallId"] in dsh_tools:
                    methods.add(dsh_tools[msg["toolCallId"]])
    require(total, "empty CLI events")
    return dict(events=total, observed_skill_loads=sorted(methods), effective_context=window)


def request_files(trace: Path, key: str):
    base = trace / "native"
    header = json.loads((base / (key + ".json")).read_text())
    for field in ("request_body_file", "request_transfer_body_file"):
        require((base / header[field]).is_file(), f"{key}: native bytes missing")
    return base / header["request_body_file"]


def inspect_video(trace):
    """Read the delivered stream without giving the inspection container the workspace."""
    meta = json.loads((trace / "log" / "run.json").read_text())
    source = meta["item"]
    path = trace.parents[1] / "whitebox" / (trace.name + ".mp4")
    require(path.is_file(), "no published video")
    raw = subprocess.check_output([
        "docker", "run", "--pull", "never", "--rm", "--network", "none", "--cap-drop", "ALL",
        "-v", f"{path}:/video.mp4:ro", "--entrypoint", "ffprobe", meta["image_id"],
        "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height,avg_frame_rate,nb_frames,duration", "-of", "json", "/video.mp4",
    ])
    stream = json.loads(raw)["streams"][0]
    if source.get("frames"):
        stream["frames_match"] = int(stream["nb_frames"]) == int(source["frames"])
    if source.get("fps"):
        stream["source_fps"] = source["fps"]
        stream["fps_match"] = Fraction(stream["avg_frame_rate"]) == Fraction(source["fps"])
    return stream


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
    observed = inspect_events(cli, logs / (cli + ".stream.jsonl"), sid)
    wire = trace / (trace.name + ".jsonl")
    journal = list(rows(Path(str(wire) + ".journal.jsonl")))
    calls = [r["id"] for r in journal if r["event"] == "exchange_start"]
    records = list(rows(wire))
    require(calls and Counter(calls) == Counter(r["id"] for r in records), "unclosed journal exchanges")
    require(len(set(calls)) == len(calls), "duplicate exchange identity")
    statuses, routes = Counter(), Counter()
    incomplete = terminal_before_disconnect = 0
    native_ids = set()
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
        if not r["response_complete"]:
            incomplete += 1
            # Retain the transport failure. A terminal SSE event can nevertheless
            # prove the model completed before a CLI closed the HTTP connection.
            marker = {"codex": b"event: response.completed", "opencode": b"[DONE]",
                      "dsh": b"event: message_stop"}[cli]
            terminal_before_disconnect += int(marker in path.read_bytes())
        if cli == "codex":
            key = {k.lower(): v for k, v in r["request_headers"]}["x-codemotion-request"]
            request_files(trace, key)
            native_ids.add(key)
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
    local_files = trace / "native" / "files.jsonl"
    if local_files.exists():
        for entry in rows(local_files):
            key = entry["id"]
            require(request_files(trace, key).stat().st_size == entry["request_body_bytes"],
                    "truncated Files request")
            require((local_files.parent / (key + ".response.bin")).stat().st_size == entry["response_body_bytes"],
                    "truncated Files response")
            native_ids.add(key)
    require({p.stem for p in (trace / "native").glob("*.json")} == native_ids, "orphan native request")
    if mode == "offline":
        require(set(statuses) == {"400"} and status[-1]["event"] in {"failed", "expected_rejection"},
                "the offline fixture should produce a captured 400")
    return dict(cli=cli, item=trace.name, mode=mode, result=status[-1]["event"],
                session_id=sid, native=native, **observed, calls=len(calls), routes=routes,
                statuses=statuses, local_files_requests=len(native_ids) if cli == "dsh" else 0,
                incomplete_responses=incomplete, terminal_before_disconnect=terminal_before_disconnect,
                skill_advertised=skill)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=ident)
    parser.add_argument("--video", action="store_true", help="also compare published videos with source frames/fps")
    args = parser.parse_args()
    root = DATA / "harnesses" / args.run
    traces = sorted(root.glob("*/*/trace/*"))
    if not traces:
        parser.error("no job traces in run")
    failed = False
    for trace in traces:
        try:
            report = check(trace)
            if args.video and report["mode"] == "whitebox" and report["result"] == "delivered":
                report["video"] = inspect_video(trace)
        except Exception as err:
            failed = True
            print(str(trace), str(err), file=sys.stderr)
        else:
            print(json.dumps(report), flush=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
