"""Audit the published Swift lines against raw provenance, coverage and real token labels."""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

from .capture import loads
from .export import atomic
from .swift import dump


def write_report(root, report):
    # A late length repair can change row count and repeated context images.
    prepared = {
        k: {field: report[k][field] for field in ("rows", "targets", "images", "calls")}
        for k in ("train", "held")
    }
    atomic(root / ".build" / "prepared.json", json.dumps(prepared, indent=2) + "\n")
    atomic(root / ".build" / "verified.json", json.dumps(report, indent=2) + "\n")


def verify(root, audit):
    report = {}
    items = {r["id"]: r for r in map(loads, (root / ".build/sources.jsonl").open("rb"))}
    sources = {}
    all_ids = set()
    all_items = set()
    all_agents = collections.Counter()
    trained = set()
    visited = set()
    plan = loads((audit / "fit.json").read_bytes())["full"]
    for split in ("train", "held"):
        totals = collections.Counter()
        tokens = collections.Counter()
        keep = set()
        clips = set()
        messages = collections.Counter()
        status = {r["row"]: r for r in map(loads, (audit / f"{split}.audit.jsonl").open("rb"))}
        bins = loads((audit / "full" / f"{split}.bins").read_bytes())
        if sorted(i for group in bins for i in group) != list(range(len(status))):
            raise ValueError("packing coverage differs from template audit")
        if any(sum(status[i]["length"] for i in group) > 262144 for group in bins):
            raise ValueError("overlength pack")
        with (root / "training" / f"{split}.jsonl").open("rb") as rows, (
            root / "training" / f"{split}.index"
        ).open("rb") as index:
            for n, (line, idx) in enumerate(zip(rows, index, strict=True)):
                key = loads(idx)
                sample = key["id"]
                try:
                    row = loads(line)
                    entry = loads((root / "raw" / (sample + ".json")).read_bytes())
                    meta = entry.pop("provenance")
                    ref = items[meta["item"]]
                    if (
                        ref["split"] != split
                        or meta["split"] != split
                        or meta["source"] != ref["source_key"]
                    ):
                        raise ValueError("invalid split")
                    if key != {k: meta[k] for k in key}:
                        raise ValueError("line index mismatch")
                    if sample in all_ids or sources.setdefault(meta["source"], split) != split:
                        raise ValueError("duplicate row or source leakage")
                    all_ids.add(sample)
                    all_items.add(ref["id"])
                    clips.add(meta["clip"])
                    keep.add(meta["source"])
                    all_agents[meta["agent"]] += 1
                    row["tools"] = loads(row["tools"])
                    if entry != row:
                        raise ValueError("training and raw differ")
                    measured = status[n]
                    if measured["status"] != "ok" or measured["length"] > 262144:
                        raise ValueError("invalid token length")
                    for field in (
                        "length",
                        "labels",
                        "calls",
                        "images",
                        "image_tokens",
                        "targets",
                        "masked_turns",
                    ):
                        tokens[field] += measured[field]
                    active = [i for i, m in enumerate(row["messages"]) if m.get("loss")]
                    if active != [t["position"] for t in meta["targets"]] or measured["targets"] != len(
                        active
                    ):
                        raise ValueError("target positions differ")
                    for turn in meta["targets"]:
                        token = (ref["id"], meta["agent"], turn["ref"])
                        if token in trained:
                            raise ValueError("repeated target")
                        trained.add(token)
                    history = row["messages"]
                    pending = []
                    for i, m in enumerate(history):
                        role = m["role"]
                        messages[role] += 1
                        if role == "tool":
                            if not pending or pending.pop(0) != m["tool_call_id"]:
                                raise ValueError("unpaired or unordered tool result")
                        if role == "assistant":
                            if pending:
                                raise ValueError("missing tool result")
                            pending = [t["id"] for t in m.get("tool_calls", [])]
                        elif m.get("loss"):
                            raise ValueError("non-assistant supervision")
                    if sum(m["content"].count("<image>") for m in history) != len(
                        row["images"]
                    ) or measured["images"] != len(row["images"]):
                        raise ValueError("visual placeholders differ")
                    for name in row["images"]:
                        if name not in visited:
                            path = Path(name)
                            if (
                                not path.is_relative_to(root / "training/assets/image")
                                or not path.stat().st_size
                            ):
                                raise ValueError("invalid image")
                            visited.add(name)
                    totals["rows"] += 1
                except Exception as exc:
                    raise RuntimeError(f"{split} row={n} id={sample}") from exc
        if (
            len(status) != totals["rows"]
            or tokens["length"] != plan[split]["tokens"]
            or tokens["labels"] != plan[split]["labels"]
        ):
            raise ValueError("audit and packing totals disagree")
        report[split] = dict(
            **totals, **tokens, clips=len(clips), sources=len(keep), messages=messages, packs=len(bins)
        )
        print(split, report[split], flush=True)
    if all_items != items.keys():
        raise ValueError("session missing from training or validation")
    if all_ids != {p.stem for p in (root / "raw").glob("*.json")}:
        raise ValueError("raw file inventory mismatch")
    report.update(
        sessions=len(all_items),
        agents=all_agents,
        supervised_turns=len(trained),
        images_unique=len(visited),
        sources=len(sources),
    )
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("audit", type=Path)
    a = p.parse_args()
    report = verify(a.out.resolve(), a.audit.resolve())
    write_report(a.out.resolve(), report)
    print(dump(report))
