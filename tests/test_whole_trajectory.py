"""Whole-window and compact contracts using only synthetic, local data."""

from copy import deepcopy
import hashlib
from types import SimpleNamespace

import pytest

from codemotion.trajectory.compact import compact_row, recover
from codemotion.trajectory.dedupe import coalesce
from codemotion.trajectory.swift import dump
from codemotion.trajectory.whole import filter_measured, restore, summary_check


def row(key, steps, active):
    msgs = [dict(role="user", content="Review")]
    targets = []
    for step in range(steps):
        if step:
            msgs.append(dict(role="tool", tool_call_id=str(step - 1), content="<image>"))
        if step in active:
            targets.append(dict(ref=str(step), message="msg" + str(step), position=len(msgs)))
        msgs.append(
            dict(role="assistant", tool_calls=[dict(id=str(step))], content="", loss=step in active)
        )
    return dict(
        messages=msgs,
        images=[f"/{i}.png" for i in range(steps - 1)],
        tools=[],
        provenance=dict(id=key, item="session", agent="main", compact_index=0, targets=targets),
    )


def test_shuffled_nested_prefix_retains_every_label_once():
    a, b, c = row("a", 2, [0, 1]), row("b", 3, [2]), row("c", 4, [3])
    (only,) = coalesce([b, c, a])
    assert only["provenance"]["id"] == "c"
    assert [r[1] for r in summary_check(only)] == ["0", "1", "2", "3"]
    assert sum(bool(x.get("loss")) for x in c["messages"]) == 1


def test_collisions_never_imply_same_input():
    x = row("x", 2, [0, 1])
    y = row("y", 3, [2])
    for key, val in (("agent", "child"), ("session", "other"), ("compact_index", 1)):
        other = deepcopy(y)
        other["provenance"][key] = val
        assert len(coalesce([x, other])) == 2
    for key, val in (("tools", ["Monitor"]), ("images", ["other.png", "/1.png"])):
        assert len(coalesce([x, dict(y, **{key: val})])) == 2
    y["messages"][-3]["content"] = "different"
    assert len(coalesce([x, y])) == 2
    x2 = deepcopy(x)
    x2["provenance"]["targets"][0]["ref"] = "independent"
    with pytest.raises(ValueError, match="different real requests"):
        coalesce([x, x2])


def test_before_split_restore_old_failed_actions():
    original = row("x", 2, [0, 1])
    source = deepcopy(original)
    source["messages"][1]["loss"] = False
    source["provenance"]["observed_errors"] = [source["provenance"]["targets"].pop(0)]
    assert restore(source, [row("a", 1, [0]), row("b", 2, [1])]) == original


def test_compact_only_final_response_and_exact_transcript_pair(tmp_path):
    rec = dict(
        id="s",
        transcript="main.jsonl",
        session_id="sx",
        origins=[],
        source_key="film",
        lwm_clip_id="clip",
        video="v",
        split="train",
    )
    path = tmp_path / rec["transcript"]
    path.write_text(
        dump(dict(type="system", subtype="compact_boundary", uuid="abc"))
        + "\n"
        + dump(
            dict(
                type="user",
                isCompactSummary=True,
                uuid="b",
                message=dict(content="prefix chosen summary suffix"),
            )
        )
        + "\n"
    )

    def ans(key):
        txt = "chosen summary" if key == "ok" else "discarded retry"
        return dict(
            id=key,
            stop_reason="end_turn",
            content=[
                dict(
                    type="text",
                    text="<analysis>write <summary></analysis><summary>" + txt + "</summary>",
                )
            ],
        )

    cap = SimpleNamespace(
        response=ans,
        request=lambda eid: dict(
            messages=[
                dict(role="user", content="task"),
                dict(role="assistant", content="earlier"),
                dict(role="user", content="Summarize."),
            ]
        ),
    )
    (match,) = recover(rec, cap, tmp_path, ["wrong", "ok"])
    assert match["exchange"] == "ok"
    sample = compact_row(rec, cap, match, tmp_path)
    assert [m.get("loss") for m in sample["messages"]] == [None, False, None, True]
    assert len(summary_check(sample)) == 1
    assert sample["provenance"]["targets"][0]["kind"] == "compact"
    sample["messages"][1]["loss"] = True
    with pytest.raises(ValueError, match="mask drift"):
        summary_check(sample)


def test_whole_cutoff_inclusive_and_no_truncation(tmp_path):
    root = tmp_path / "next"
    work = root / ".build"
    audit = tmp_path / "audit"
    data = root / "training"
    for folder in (work / "receipts", root / "raw", data, audit):
        folder.mkdir(parents=True)
    sources = []
    for split in ("train", "held"):
        key = split
        sources.append(dict(id=key))
        ids = [key + "-a", key + "-compact001"]
        rec = dict(
            rows=[
                dict(id=rid, targets=1, kind="normal" if i == 0 else "compact")
                for i, rid in enumerate(ids)
            ]
        )
        (work / "receipts" / (key + ".json")).write_text(dump(rec))
        for rid in ids:
            (root / "raw" / (rid + ".json")).write_bytes(b"untouched")
        file = data / (split + ".jsonl")
        file.write_bytes(b"{}\n{}\n")
        file.with_suffix(".index").write_text("".join(dump(dict(id=it)) + "\n" for it in ids))
        meta = dict(
            source=dict(path=str(file), size=file.stat().st_size, mtime_ns=file.stat().st_mtime_ns),
            rows=2,
        )
        (audit / (split + ".summary.json")).write_text(dump(meta))
        entries = [
            dict(
                row=i,
                line_key=hashlib.sha256(b"{}\n").hexdigest(),
                length=262144 + i,
                status="ok" if not i else "overlength",
                labels=1,
                targets=1,
            )
            for i in range(2)
        ]
        (audit / (split + ".audit.jsonl")).write_text("".join(dump(v) + "\n" for v in entries))
    (work / "sources.jsonl").write_text("".join(dump(v) + "\n" for v in sources))
    filter_measured(root, audit)
    assert {f.name for f in (root / "raw").iterdir()} == {"train-a.json", "held-a.json"}
    assert all(f.read_bytes() == b"untouched" for f in (root / "raw").iterdir())
    assert len((work / "excluded.jsonl").read_text().splitlines()) == 2
