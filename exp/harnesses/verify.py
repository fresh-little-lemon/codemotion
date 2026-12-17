"""Read a finished job without contacting the model. Match each native session and wire exchange."""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
import io
import json
from pathlib import Path
import sqlite3
import sys

from run import DATA, HERE, MODEL, ident
from archive import Bodies, relative
from delivery import check_video
from lineage import opencode_tables, session_tree

sys.path.append(str(HERE.parents[1] / "env/v8c/libs"))


def rows(path):
    with path.open() as fp:
        for line in fp:
            yield json.loads(line)


def require(value, message):
    if not value:
        raise ValueError(message)


def native_session(cli, home, sid, *, path_hint=None, parent=None, children=None):
    if cli in {"opencode", "opencode-v2"}:
        path = home / ".local/share/opencode/opencode.db"
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            sessions, messages, parts_table = opencode_tables(db)
            require(db.execute(f"SELECT 1 FROM {sessions} WHERE id=?", (sid,)).fetchone(), "session missing")
            n = db.execute(f"SELECT count(*) FROM {messages} WHERE session_id=?", (sid,)).fetchone()[0]
            parts = db.execute(f"SELECT count(*) FROM {parts_table} WHERE session_id=?", (sid,)).fetchone()[0]
            if sessions == "session_v2":
                require(n, "no OpenCode v2 messages")
                tools = [json.loads(row[0]) for row in db.execute(
                    "SELECT data FROM session_part WHERE session_id=? AND type='tool'", (sid,))]
                if children is not None:
                    for tool in tools:
                        if tool.get("name") == "subagent":
                            child = (tool["state"].get("metadata") or {}).get("sessionID")
                            if child:
                                require(child in children, f"missing OpenCode v2 child {child}")
                methods = set()
                for tool in tools:
                    state = tool.get("state") or {}
                    if state.get("status") != "completed":
                        continue
                    args = state.get("input") or {}
                    if tool["name"] == "skill" and args.get("id") == "media2threejs":
                        methods.add("skill")
                    if tool["name"] == "read" and args.get("path", "").endswith("media2threejs/SKILL.md"):
                        methods.add("read")
                detail = dict(path=str(path.relative_to(home)), messages=n, parts=parts,
                              skill_loaded=bool(methods), skill_methods=sorted(methods))
                if not parent:
                    folder = home / ".local/state/codemotion"
                    for file in (folder / (sid + ".json"), folder / (sid + ".sse")):
                        if file.is_file():
                            if file.suffix == ".sse":
                                with file.open("rb") as feed:
                                    detail["sse_events"] = sum(line.startswith(b"data: ") for line in feed)
                            else:
                                data = json.loads(file.read_text())["data"]
                                require(data["info"]["id"] == sid, "v2 session export mismatch")
                                detail["export_messages"] = len(data["messages"])
                return detail
            require(n and parts, "no OpenCode message parts")
            if children is not None:
                refs = db.execute("""SELECT json_extract(data,'$.state.metadata.sessionId')
                                     FROM part WHERE session_id=? AND json_extract(data,'$.tool')='task'""",
                                  (sid,))
                for (child,) in refs:
                    if child:
                        require(child in children, f"missing OpenCode child {child}")
            return dict(path=str(path.relative_to(home)), messages=n, parts=parts)
    if cli == "codex":
        if path_hint:
            path = home / path_hint
        else:
            [path] = (home / ".codex/sessions").glob(f"**/rollout-*-{sid}.jsonl")
        records = rows(path)
        first = next(records)
        require(first["type"] == "session_meta" and first["payload"]["id"] == sid, "Codex session mismatch")
        counts = Counter(row["type"] for row in records)
        require(counts["response_item"], "missing Codex response items")
    else:
        import zstandard
        if path_hint:
            path = home / path_hint
        else:
            [path] = (home / ".dsh/sessions").glob(f"*/{sid}/session.v4.jsonl.zstd")
        counts = Counter()
        with path.open("rb") as fp, zstandard.ZstdDecompressor().stream_reader(fp) as reader:
            lines = io.TextIOWrapper(reader)
            first = json.loads(next(lines))
            require(first["type"] == "session" and first["id"] == sid, "dsh session mismatch")
            for i, line in enumerate(lines):
                row = json.loads(line)
                require(row["seq"] == i, f"dsh missing seq {i}")
                if row["type"] == "subagent/catalog" and children is not None:
                    child = row["data"]["childId"]
                    require(child in children, f"missing dsh child {child}")
                counts[row["type"]] += 1
        if not parent:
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
            if inner.get("type") == "request/context":
                window = data.get("contextWindow", window)
            if inner.get("type") == "tool/call" and "media2threejs" in str(data.get("arguments")):
                if data["name"] == "skill" or "SKILL.md" in str(data["arguments"]):
                    dsh_tools[data["callId"]] = data["name"]
            if inner.get("type") == "tool/result":
                msg = data["message"]
                if not msg.get("isError") and msg["toolCallId"] in dsh_tools:
                    methods.add(dsh_tools[msg["toolCallId"]])
    require(total, "empty CLI events")
    return dict(events=total, observed_skill_loads=sorted(methods), effective_context=window)


def request_files(trace: Path, key: str, bodies):
    base = trace / "native"
    header = json.loads((base / (key + ".json")).read_text())
    for field in ("request_body_file", "request_transfer_body_file"):
        bodies.size("native/" + header[field])
    return "native/" + header["request_body_file"]


def inspect_video(trace):
    """Repeat the exact gate, including for jobs completed before it shipped."""
    meta = json.loads((trace / "log" / "run.json").read_text())
    path = trace.parents[1] / "whitebox" / (trace.name + ".mp4")
    # Read historical OpenCode videos with the current v8c-based media tools.
    image = "codemotion:harness-opencode-v2" if meta["cli"] == "opencode" else meta["image_id"]
    result = check_video(image, Path(meta["item"]["video"]), path)
    require(result["ok"], "video gate failed: " + str(result["problems"]))
    video = result["info"]
    stream, source = video["video"], video["source"]
    stream["frames_match"] = stream["frames"] == source["frames"]
    stream["source_fps"] = source["avg_frame_rate"]
    stream["fps_match"] = Fraction(stream["avg_frame_rate"]) == Fraction(source["avg_frame_rate"])
    return stream


def check(trace):
    with Bodies(trace) as bodies:
        return check_records(trace, bodies)


def check_records(trace, bodies):
    logs = trace / "log"
    meta = json.loads((logs / "run.json").read_text())
    cli, mode = meta["cli"], meta["mode"]
    status = list(rows(logs / "status.jsonl"))
    sessions = set(r["session"] for r in status if r.get("session"))
    require(len(sessions) == 1, "expected exactly one bound session")
    sid = sessions.pop()
    home = trace.parents[1] / "workspace" / trace.name
    tree = list(session_tree(cli, home, sid))
    sessions = []
    for node in tree:
        child_ids = {child["id"] for child in tree if child["parent"] == node["id"]}
        details = native_session(cli, home, node["id"], path_hint=node["path"], parent=node["parent"],
                                 children=child_ids)
        sessions.append({**node, **details})
    native = sessions[0]
    observed = inspect_events(cli, logs / (cli + ".stream.jsonl"), sid)
    if native.get("skill_loaded"):
        observed["observed_skill_loads"] = native["skill_methods"]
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
            name = relative(r[kind + "_file"])
            require(bodies.size(name) == r[kind + "_bytes"], f"truncated {name}")
        statuses[str(r["response_status"])] += 1
        routes[r["request_target"]] += 1
        if not r["response_complete"]:
            incomplete += 1
            # Retain the transport failure. A terminal SSE event can nevertheless
            # prove the model completed before a CLI closed the HTTP connection.
            marker = {"codex": b"event: response.completed", "opencode": b"[DONE]", "opencode-v2": b"[DONE]",
                      "dsh": b"event: message_stop"}[cli]
            terminal_before_disconnect += int(marker in bodies.read(relative(r["response_body_file"])))
        if cli == "codex":
            key = {k.lower(): v for k, v in r["request_headers"]}["x-codemotion-request"]
            request_files(trace, key, bodies)
            native_ids.add(key)
        if not skill:
            request = json.loads(bodies.read(relative(r["request_body_file"])))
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
            require(bodies.size(request_files(trace, key, bodies)) == entry["request_body_bytes"],
                    "truncated Files request")
            require(bodies.size("native/" + key + ".response.bin") == entry["response_body_bytes"],
                    "truncated Files response")
            native_ids.add(key)
    require({p.stem for p in (trace / "native").glob("*.json")} == native_ids, "orphan native request")
    if mode == "offline":
        require(set(statuses) == {"400"} and status[-1]["event"] in {"failed", "expected_rejection"},
                "the offline fixture should produce a captured 400")
    goal_states = [r.get("status") or r.get("reason") for r in status
                   if r["event"] in {"codex_goal", "dsh_goal", "opencode_goal"}]
    return dict(cli=cli, item=trace.name, mode=mode, result=status[-1]["event"],
                goal_mode=meta["goal_mode"], native_goal_state=goal_states[-1] if goal_states else None,
                session_id=sid, native=native, descendants=sessions[1:], **observed, calls=len(calls), routes=routes,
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
