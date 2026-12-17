"""Restore supervision for complete tool-use turns from the original v8b export."""

import argparse
import collections
import json
import os
from pathlib import Path

from codemotion.trajectory.capture import loads
from codemotion.trajectory.export import atomic
from codemotion.trajectory.swift import dump, training_row


def call_ids(msg):
    return tuple(c["id"] for c in msg.get("tool_calls", ()))


def repair_group(root, ids, raw, previous, n, spans):
    original = raw[0]["provenance"].get("parent") or ids[0]
    if original != ids[0]:
        source = loads((root / ".build/prior-raw" / (original + ".json")).read_bytes())
    else:
        source = raw[0]
    meta = source["provenance"]
    if meta["id"] != original:
        raise ValueError("unexpected compact window")
    allowed = {e["ref"]: e for e in meta["targets"] + meta.get("observed_errors", [])}
    actual = {e["ref"] for r in raw for e in r["provenance"]["targets"]}
    if len(allowed) != previous or not actual.issubset(allowed):
        raise ValueError("unresolved original targets: " + original)
    lost = allowed.keys() - actual
    positions = {t["position"]: t for t in allowed.values() if t["ref"] in lost}
    feedback = {
        m["tool_call_id"]: m["content"].startswith("[Tool error]\n")
        for m in source["messages"]
        if m["role"] == "tool"
    }
    if lost:
        n["affected_windows"] += 1
    for oldpos, t in sorted(positions.items()):
        m = source["messages"][oldpos]
        ids_tuple = call_ids(m)
        if not ids_tuple or not any(feedback.get(k) for k in ids_tuple) or t.get("stop") != "tool_use":
            raise ValueError("unexpected missing target: " + original)
        matches = []
        for index, row in enumerate(raw):
            for j, candidate in enumerate(row["messages"]):
                if candidate.get("role") != "assistant" or call_ids(candidate) != ids_tuple:
                    continue
                if (
                    candidate.get("loss") is not False
                    or candidate["content"] != m["content"]
                    or candidate["tool_calls"] != m["tool_calls"]
                ):
                    raise ValueError("tool content mismatch: " + original)
                matches.append((index, j))
        if not matches:
            raise ValueError(f"missing cut target {original} {oldpos}")
        # Overlapping context is visible in later splits. Assign only the earliest occurrence.
        index, j = matches[0]
        r = raw[index]
        r["messages"][j]["loss"] = True
        r["provenance"]["targets"].append(dict(t, position=j))
        good = sum(feedback.get(k) is False for k in ids_tuple)
        bad = sum(bool(feedback.get(k)) for k in ids_tuple)
        n["restored_turns"] += 1
        n["failed_calls"] += bad
        n["parallel_ok_calls"] += good
        n["mixed_turns"] += int(good > 0)
        n["other_calls"] += len(ids_tuple) - good - bad
        n["overlap_copies"] += len(matches) - 1
        spans[ids[index]].append((j, bad, good))
    for row in raw:
        p = row["provenance"]
        p.pop("observed_errors", None)
        p["targets"].sort(key=lambda t: t["position"])
        if [t["position"] for t in p["targets"]] != [
            i for i, v in enumerate(row["messages"]) if v.get("loss")
        ]:
            raise ValueError("target mismatch")
    if sum(len(r["provenance"]["targets"]) for r in raw) != previous:
        raise ValueError("coverage differs from before-refine")
    return bool(lost)


def fix(root, target):
    folder = root / ".build"
    os.umask(0o077)
    target.mkdir()
    for sub in ["raw", "training", "receipts"]:
        (target / sub).mkdir()
    reports = {}
    spans = collections.defaultdict(list)
    groups = collections.defaultdict(list)
    for file in (folder / "before-refine").glob("*.json"):
        q = loads(file.read_bytes())
        groups[q["split"]].append(q)
    for split in ("train", "held"):
        n = collections.Counter()
        for job in groups[split]:
            item = job["id"]
            old = {v["id"]: v["targets"] for v in job["rows"]}
            rec = loads((folder / "receipts" / (item + ".json")).read_bytes())
            parts = collections.defaultdict(list)
            for r in rec["rows"]:
                parts[r["id"].split("-p0")[0]].append(r)
            if old.keys() != parts.keys():
                raise ValueError("window count mismatch: " + item)
            touched = False
            for key, entries in parts.items():
                ids = [v["id"] for v in entries]
                raw = [loads((root / "raw" / (rid + ".json")).read_bytes()) for rid in ids]
                if repair_group(root, ids, raw, old[key], n, spans):
                    touched = True
                for ref, r in zip(entries, raw, strict=True):
                    ref["targets"] = len(r["provenance"]["targets"])
                    path = target / "raw" / (ref["id"] + ".json")
                    if ref["id"] in spans or len(entries) > 1:
                        atomic(path, json.dumps(r, ensure_ascii=False, indent=2) + "\n")
                    else:
                        os.link(root / "raw" / path.name, path)
                    n["targets"] += ref["targets"]
                    n["rows"] += 1
            n["sessions"] += 1
            n["affected_sessions"] += int(touched)
            atomic(target / "receipts" / (item + ".json"), dump(rec) + "\n")
        print(split, dict(n), flush=True)
        with (root / "training" / (split + ".jsonl")).open("rb") as src, (
            root / "training" / (split + ".index")
        ).open("rb") as idx, (target / "training" / (split + ".jsonl")).open("wb") as dst, (
            target / (split + ".restored.jsonl")
        ).open(
            "w"
        ) as report:
            for lineno, (line, meta) in enumerate(zip(src, idx, strict=True), 1):
                ident = loads(meta)["id"]
                restored = spans.get(ident)
                if not restored:
                    dst.write(line)
                    continue
                row = loads(line)
                for i, bad, good in restored:
                    assert row["messages"][i]["loss"] is False
                    row["messages"][i]["loss"] = True
                raw = loads((target / "raw" / (ident + ".json")).read_bytes())
                assert row == training_row(raw)
                dst.write((dump(row) + "\n").encode())
                print(dump(dict(line=lineno, id=ident, restored=restored)), file=report)
                n["affected_rows"] += 1
        reports[split] = dict(n)
        print(split, reports[split], flush=True)
    atomic(target / "impact.json", json.dumps(reports, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("target", type=Path)
    args = p.parse_args()
    fix(args.out.resolve(), args.target.resolve())
