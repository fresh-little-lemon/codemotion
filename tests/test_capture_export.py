"""Exercise the same compressed wire layout as the production capture store."""

import json
import sqlite3
from pathlib import Path

import pytest
import zstandard as zstd

from codemotion.trajectory.capture import Capture
from codemotion.trajectory.export import export_job
from codemotion.trajectory.verify import write_report


def write_lines(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")


def build_fixture(root):
    meta = dict(
        id="x",
        source_key="demo",
        origins=[],
        lwm_clip_id="clip",
        split="train",
        session_id="abc",
        video="source.mp4",
        capture="wire.db",
        trace="trace.jsonl",
        transcript="t.jsonl",
    )
    trace = []
    compressor = zstd.ZstdCompressor()
    with sqlite3.connect(root / "wire.db") as db:
        db.executescript(
            """
            create table exchanges (id,request,response);
            create table files (path,size);
            create table chunks (key,data);
            create table gaps (id);
            create table spans (path,off,key);
        """
        )
        for actor in ("main", "child", "next"):
            x = "exchange-" + actor
            trace.append(
                dict(
                    record_type="exchange",
                    id=x,
                    request_target="/v1/messages?beta=true",
                    response_status=200,
                    started_at=0,
                    response_complete=True,
                    response_headers=[["Request-Id", "req-" + actor]],
                )
            )
            db.execute("insert into exchanges values (?,?,?)", (x, x + ".in", x + ".out"))
            question = dict(messages=[dict(role="user", content=actor + " prompt")])
            answer = dict(
                id="m-" + actor,
                content=[dict(type="text", text=actor + " answer")],
                stop_reason="end_turn",
            )
            for name, value in ((x + ".in", question), (x + ".out", answer)):
                blob = json.dumps(value).encode()
                db.execute("insert into files values (?,?)", (name, len(blob)))
                for off in range(0, len(blob), 23):
                    idx = f"{name}-{off}"
                    db.execute(
                        "insert into chunks values (?,?)",
                        (idx, compressor.compress(blob[off : off + 23])),
                    )
                    db.execute("insert into spans values (?,?,?)", (name, off, idx))
    write_lines(root / "trace.jsonl", reversed(trace))

    def pair(actor, ref):
        return [
            dict(type="api-request", id=ref, tail=[actor + " prompt"]),
            dict(
                type="assistant",
                requestRef=ref,
                requestId="req-" + actor,
                message=dict(
                    id="m-" + actor,
                    content=[dict(type="text", text=actor + " answer")],
                    stop_reason="end_turn",
                ),
            ),
        ]

    write_lines(
        root / "t.jsonl",
        [*pair("main", "1"), dict(type="system", subtype="compact_boundary"), *pair("next", "2")],
    )
    write_lines(root / "t/subagents/agent-child.jsonl", pair("child", "1"))
    return meta


def test_distinct_actor_with_same_request_ref_and_real_capture(tmp_path):
    meta = build_fixture(tmp_path)
    _, stats, issues = export_job((tmp_path, meta, False))
    assert not issues and stats["subagent_rows"] == 1 and stats["targets"] == 3
    rows = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in (tmp_path / "ms-swift-sft/raw").glob("*.json")
    ]
    answers = {
        (r["provenance"]["agent"], r["provenance"]["compact_index"]): r["messages"][-1]["content"]
        for r in rows
    }
    assert answers == {
        ("main", 0): "main answer",
        ("main", 1): "next answer",
        ("subagents/agent-child", 0): "child answer",
    }


def test_subagent_retains_parent_tool_and_role(tmp_path):
    meta = build_fixture(tmp_path)
    child = tmp_path / "t/subagents/agent-child.meta.json"
    child.write_text(
        json.dumps(dict(agentType="reviewer", toolUseId="agent01", spawnDepth=1, description="ignored"))
    )
    _, stats, issues = export_job((tmp_path, meta, False))
    assert not issues and stats["subagent_rows"] == 1
    records = [
        json.loads(file.read_text())["provenance"]
        for file in (tmp_path / "ms-swift-sft/raw").glob("*.json")
    ]
    [link] = [r for r in records if r.get("parent_tool_call_id")]
    assert (link["agent_type"], link["parent_tool_call_id"], link["spawn_depth"]) == (
        "reviewer",
        "agent01",
        1,
    )
    assert "description" not in link


def test_corrupt_capture_fragment_fails_closed(tmp_path):
    meta = build_fixture(tmp_path)
    with sqlite3.connect(tmp_path / "wire.db") as db:
        db.execute("delete from spans where path='exchange-main.out' and off=23")
    reader = Capture(tmp_path, meta)
    try:
        with pytest.raises(ValueError, match="offset_gap"):
            reader.response("exchange-main")
    finally:
        reader.close()


def test_verified_summary_replaces_pre_split_counts(tmp_path):
    (tmp_path / ".build").mkdir()
    (tmp_path / ".build/prepared.json").write_text('{"train":{"rows":1}}')
    report = {k: dict(rows=2, targets=5, images=7, calls=3, packs=2) for k in ("train", "held")}
    write_report(tmp_path, report)
    assert json.loads((tmp_path / ".build/prepared.json").read_text())["train"] == dict(
        rows=2, targets=5, images=7, calls=3
    )
