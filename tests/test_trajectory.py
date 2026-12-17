"""Small deterministic contracts for the transcript/capture join."""

import json
import sqlite3
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from codemotion.trajectory.capture import decode_message
from codemotion.trajectory.catalog import group_sources
from codemotion.trajectory.export import assemble, segment
from codemotion.trajectory.refine import split
from codemotion.trajectory.swift import Renderer
from codemotion.trajectory.transcript import lineage, streams, windows, workflow_parents


def text(value):
    return {"type": "text", "text": value}


def event(name, **kwargs):
    return dict(type=name, **kwargs)


def wire(*events):
    return b"".join(("data: " + json.dumps(e) + "\n\n").encode() for e in events)


def test_wire_join_and_cut():
    raw = wire(
        event("ping"),
        event("message_start", message=dict(id="a", content=[])),
        event(
            "content_block_start",
            index=0,
            content_block=dict(type="tool_use", input={}, id="T", name="Read"),
        ),
        event(
            "content_block_delta", index=0, delta=dict(type="input_json_delta", partial_json='{"p":')
        ),
        event(
            "content_block_delta", index=0, delta=dict(type="input_json_delta", partial_json='"test"}')
        ),
        event("message_delta", delta=dict(stop_reason="tool_use")),
        event("message_stop"),
    )
    assert decode_message(raw)["content"][0]["input"] == {"p": "test"}
    with pytest.raises(ValueError, match="no_message_stop"):
        decode_message(raw[: raw.rindex(b"data:")])


def request(name, **kwargs):
    return event("api-request", id=name, shapeHash="s", **kwargs)


def reply(name, **kwargs):
    return event(
        "assistant",
        requestRef=name,
        requestId="r" + name,
        apiBlockIndex=0,
        message=dict(id="m" + name, content=[text(name)], stop_reason="end_turn"),
        **kwargs
    )


def write(path, rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
    return path


def test_sidechains_compaction_and_order(tmp_path):
    main = write(
        tmp_path / "m.jsonl",
        [
            request("a", tail=["x"]),
            request("b", tail=["y"], agentId="other"),
            reply("b", agentId="other"),
            reply("a"),
            request("c", base="a", keep=1, tail=["old", "feedback"]),
            reply("c"),
            event("system", subtype="compact_boundary"),
            request("d", tail=["summary"]),
            reply("d"),
        ],
    )
    child = write(tmp_path / "m/subagents/agent-test.jsonl", [request("y", tail=["x"]), reply("y")])
    assert list(streams(main)) == [(main, "main"), (child, "subagents/agent-test")]
    seen = {
        (index, chain[0].role, tuple(c.ref for c in chain)) for index, chain, _ in windows(main, "main")
    }
    assert seen == {(0, "main", ("a", "c")), (1, "main", ("d",)), (0, "other", ("b",))}
    assert next(windows(child, "subagents/agent-test"))[1][0].role == "subagents/agent-test"


def test_nested_workflow_lineage(tmp_path):
    main = write(
        tmp_path / "session.jsonl",
        [
            event("user", toolUseResult={"taskType": "local_workflow", "runId": "wf_run"},
                  message={"content": [{"type": "tool_result", "tool_use_id": "call_wf"}]}),
            event("user", toolUseResult={"taskType": "local_bash", "runId": "wf_run"},
                  message={"content": [{"type": "tool_result", "tool_use_id": "ignore"}]}),
        ],
    )
    folder = tmp_path / "session/subagents/workflows/wf_run"
    actor = write(folder / "agent-motion.jsonl", [request("m", tail=["x"]), reply("m")])
    write(folder / "journal.jsonl", [event("started", agentId="motion")])
    actor.with_suffix(".meta.json").write_text(
        json.dumps(dict(agentType="general-purpose", description="motion", workflowPhase="review",
                        spawnDepth=1))
    )
    assert list(streams(main)) == [(main, "main"), (actor, "subagents/workflows/wf_run/agent-motion")]
    info = lineage(actor, workflow_parents(main))
    assert info == dict(agent_type="general-purpose", spawn_depth=1, workflow_run_id="wf_run",
                        workflow_phase="review", workflow_label="motion", workflow_tool_call_id="call_wf")
    assert "parent_tool_call_id" not in info
    assert "workflow_tool_call_id" not in lineage(actor, {"wf_else": "different"})


def test_overlapping_request_ids_in_one_file(tmp_path):
    parent = reply("same")
    child = reply("same", agentId="child")
    child["message"]["id"] = "child-only"
    path = write(
        tmp_path / "shared.jsonl",
        [
            request("same", tail=["root"]),
            request("same", tail=["work"], agentId="child"),
            child,
            parent,
        ],
    )
    bindings = {(chain[0].role, chain[0].mid) for _, chain, _ in windows(path, "main")}
    assert bindings == {("main", "msame"), ("child", "child-only")}


def test_old_sidechain_needs_a_unique_wire_id(tmp_path):
    row = reply("y", agentId="y", isSidechain=True)
    del row["requestRef"], row["requestId"]
    path = write(tmp_path / "agent-y.jsonl", [row])
    errors = []
    assert not list(windows(path, "agent-y", None, errors))
    assert errors[0]["reason"] == "unmatched_sidechain"
    body = {"role": "user", "content": "child request"}
    cap = SimpleNamespace(
        by_message_id=lambda m: ("e", 0, True) if m == "my" else None,
        request=lambda e: {"messages": [body]},
        response=lambda e: row["message"],
        gaps=set(),
        exchange=lambda rid: None,
    )
    _, chain, _ = next(windows(path, "agent-y", cap))
    _, history, targets, eid = assemble(cap, chain, Counter())
    assert eid == "e" and history[0] == body and list(targets) == [1] and chain[0].role == "y"


def test_no_duplicate_user_prompt_or_supervision(tmp_path):
    path = write(
        tmp_path / "main.jsonl",
        [
            request("a", tail=["x"]),
            reply("a"),
            request("b", base="a", keep=1, tail=["a", "y"]),
            reply("b"),
        ],
    )
    _, chain, stats = next(windows(path, "main"))
    cap = SimpleNamespace(
        request=lambda e: dict(
            messages=[
                dict(role="user", content="x"),
                dict(role="assistant", content=[text("a")]),
                dict(role="user", content="y"),
            ]
        ),
        response=lambda e: reply("b")["message"],
        gaps={"ea"},
        exchange=lambda k: ("e" + k[1:], 1, True),
    )
    issues = []
    [(row, targets, _, _)] = list(segment(cap, chain, stats, tmp_path, issues))
    assert stats["restored_history"] == 1 and not issues
    assert [m["content"] for m in row["messages"]] == ["x", "a", "y", "b"]
    assert [t["ref"] for t in targets] == ["a", "b"]


def test_parallel_tools_and_media_order(tmp_path):
    def call(key):
        return dict(type="tool_use", name="Read", id=key, input={"path": key})

    def result(key, value):
        return dict(
            type="tool_result",
            tool_use_id=key,
            content=[
                dict(type="image", source=dict(type="base64", media_type="image/png", data=value))
            ],
        )

    inputs = [
        dict(role="user", content="quote <image>"),
        dict(role="assistant", content=[call("a"), call("b")]),
        dict(role="user", content=[result("b", "Yg=="), result("a", "YQ==")]),
        dict(role="assistant", content="done"),
    ]
    row = Renderer(tmp_path).render({}, inputs, {3: dict(ref="end")})
    assert [m.get("tool_call_id") for m in row["messages"][2:4]] == ["a", "b"]
    assert [Path(img).read_bytes() for img in row["images"]] == [b"a", b"b"]
    assert row["messages"][1]["loss"] is False
    assert sum(m["content"].count("<image>") for m in row["messages"]) == 2
    inputs[2]["content"].pop()
    with pytest.raises(ValueError, match="tool_pairing"):
        Renderer(tmp_path).render({}, inputs, {3: dict(ref="end")})


def test_split_preserves_supervision_and_observations():
    raw = dict(
        messages=[dict(role="user", content="instruction")],
        images=[],
        provenance={"targets": [], "id": "1"},
    )
    for i in range(4):
        if i:
            raw["messages"].append(dict(role="tool", tool_call_id=str(i - 1), content="<image>"))
            raw["images"].append(str(i))
        raw["provenance"]["targets"].append(dict(position=2 * i + 1, ref=str(i)))
        raw["messages"].append(
            dict(role="assistant", content="call", loss=True, tool_calls=[{"id": str(i)}])
        )
    parts = split(raw, list(range(9)), limit=6)
    assert [t["ref"] for v in parts for t in v["provenance"]["targets"]] == ["0", "1", "2", "3"]
    assert len(parts) == 2 and parts[1]["messages"][1]["loss"] is False
    assert parts[1]["images"] == ["2", "3"]


def test_no_source_overlap():
    db = sqlite3.connect(":memory:")
    db.execute(
        "create table published_clips(sha256,platform,source_key,raw_id,metadata,start,end,clip_id,variant)"
    )
    for i, source, raw in [(1, "a", "one"), (2, "b", "one"), (3, "b", "other"), (4, "d", "four")]:
        db.execute(
            "insert into published_clips values(?, 'x', ?, ?, '{}', 0, 1, ?, 'selected')",
            (i, source, raw, i),
        )
    items = {i: {} for i in range(1, 5)}
    group_sources(items, db)
    assert items[1]["source_key"] == items[3]["source_key"] != items[4]["source_key"]
