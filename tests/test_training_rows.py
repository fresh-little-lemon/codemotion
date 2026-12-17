"""Exercise the same paths that publish and verify real CodeMotion trajectories."""

import hashlib
import json
import sys
from copy import deepcopy

import pytest

from codemotion.trajectory import publish, refine
from codemotion.trajectory.swift import dump, training_row
from codemotion.trajectory.verify import check_row


def example():
    def call(i):
        return {"id": i, "function": {"name": "Bash", "arguments": "{}"}}

    return {
        "messages": [
            {"role": "user", "content": "Render"},
            {"role": "assistant", "content": "Inspect", "tool_calls": [call("a"), call("b")], "loss": True},
            {"role": "tool", "content": "[Tool error]\nwrong path", "tool_call_id": "a"},
            {"role": "tool", "content": "ok", "tool_call_id": "b"},
            {"role": "assistant", "content": "Use the other directory", "loss": True},
        ],
        "tools": [{"type": "function", "function": {"name": "Bash"}}],
        "images": [],
        "provenance": {
            "id": "job-w000-0000", "item": "job", "source": "film", "split": "train",
            "agent": "main", "compact_index": 0, "targets": [
                {"position": 1, "ref": "a"}, {"position": 4, "ref": "b"},
            ],
        },
    }


def test_failed_and_successful_calls_remain_supervised(tmp_path, monkeypatch):
    raw = example()
    ref = raw["provenance"]["id"]
    for path in ("raw", "training", ".build/receipts", "audit"):
        (tmp_path / path).mkdir(parents=True)
    dst = tmp_path / "raw" / (ref + ".json")
    dst.write_text(dump(raw))
    work = tmp_path / ".build"
    src = {"id": "job", "split": "train", "source_key": "film"}
    (work / "sources.jsonl").write_text(dump(src) + "\n")
    (work / "receipts/job.json").write_text(dump(dict(split="train", rows=[dict(id=ref)])))
    monkeypatch.setattr(sys, "argv", ["publish", str(tmp_path)])
    publish.main()
    path = tmp_path / "training/train.jsonl"
    line = path.read_bytes()
    audit = dict(row=0, line_key=hashlib.sha256(line).hexdigest(), status="ok")
    (tmp_path / "audit/train.audit.jsonl").write_text(dump(audit) + "\n")
    (tmp_path / "training/held.index").touch()
    (tmp_path / "audit/held.audit.jsonl").touch()
    monkeypatch.setattr(sys, "argv", ["refine", str(tmp_path), str(tmp_path / "audit")])
    refine.main()
    monkeypatch.setattr(sys, "argv", ["publish", str(tmp_path)])
    publish.main()
    assert json.loads(dst.read_bytes()) == raw
    assert path.read_bytes() == line
    check_row(raw, json.loads(line), line, audit)


def test_review_fails_on_label_drift_or_stale_template_audit():
    entry = example()
    row = training_row(deepcopy(entry))
    line = dump(row).encode()
    audit = {"line_key": hashlib.sha256(line).hexdigest()}
    check_row(entry, row, line, audit)
    with pytest.raises(ValueError, match="another row"):
        check_row(entry, row, line + b" ", audit)
    row["messages"][1]["loss"] = False
    with pytest.raises(ValueError, match="training and raw"):
        check_row(entry, row, line, audit)
    entry["messages"][1]["loss"] = 0
    with pytest.raises(ValueError, match="non-boolean"):
        check_row(entry, training_row(entry), line, audit)
