"""Fit Qwen4 windows at complete action boundaries and preserve all valid targets once."""

import argparse
import collections
import hashlib
import json
import os
from pathlib import Path

from .capture import loads
from .export import atomic
from .swift import dump

LIMIT = 262144


def padded(raw):
    from PIL import Image

    adjustments = []
    for k, name in enumerate(raw["images"]):
        path = Path(name)
        with Image.open(path) as im:
            w, h = im.size
            if max(w, h) <= 200 * min(w, h):
                continue
            side = max(32, (max(w, h) + 198) // 199)
            result = Image.new("RGB", (max(w, side), max(h, side)), "white")
            img = im.convert("RGBA")
            result.paste(img, ((result.width - w) // 2, (result.height - h) // 2), img.getchannel("A"))
            dest = path.with_name(path.stem + "-padded.png")
            result.save(dest)
            raw["images"][k] = str(dest)
            adjustments.append(dict(position=k, original=name, original_size=(w, h), size=result.size))
    if not adjustments:
        raise ValueError("unexpected encoding error in " + raw["provenance"]["id"])
    raw["provenance"]["padded_images"] = adjustments
    return len(adjustments)


def slice_row(raw, keep, active, part):
    provenance = raw["provenance"]
    targets = {v["position"]: v for v in provenance["targets"]}
    msgs = []
    images = []
    new_targets = []
    seen = 0
    for i, m in enumerate(raw["messages"]):
        n = m["content"].count("<image>")
        if i in keep:
            msg = dict(m)
            if m["role"] == "assistant":
                msg["loss"] = i in active
                if i in active:
                    new_targets.append(dict(targets[i], position=len(msgs)))
            msgs.append(msg)
            images.extend(raw["images"][seen : seen + n])
        seen += n
    assert seen == len(raw["images"]) and new_targets and msgs[-1]["loss"]
    name = provenance["id"]
    return dict(
        raw,
        messages=msgs,
        images=images,
        provenance=dict(provenance, id=f"{name}-p{part:02d}", parent=name, targets=new_targets),
    )


def split(raw, offsets, limit=LIMIT):
    ms = raw["messages"]
    if len(offsets) != len(ms) + 1:
        raise ValueError("template changed message count")
    assistant = [i for i, m in enumerate(ms) if m["role"] == "assistant"]
    first = assistant[0]
    stack = [v["position"] for v in raw["provenance"]["targets"]]
    result = []
    # Keep initial user instructions and all initial system turns. Drop whole
    # older action+response pairs from the overlap of a continuation if needed.
    while stack:
        target = stack[0]
        max_end = offsets[target + 1]
        starts = [
            i for i in assistant if i <= target and offsets[first] + max_end - offsets[i] <= limit
        ]
        if not starts:
            raise ValueError("single action does not fit " + raw["provenance"]["id"])
        start = starts[0]
        if start != first and start == target and len(starts) == 1:
            raise ValueError("continuation without observations")
        admitted = [i for i in stack if offsets[first] + offsets[i + 1] - offsets[start] <= limit]
        # Once a continuation is needed, retain the longest possible recent
        # history for the rest of the window, avoiding repeated near-full copies.
        if start != first:
            candidates = [
                i
                for i in starts
                if i < target and offsets[first] + offsets[stack[-1] + 1] - offsets[i] <= limit
            ]
            if candidates:
                start = candidates[0]
                admitted = stack[:]
        keep = set(range(first)) | set(range(start, admitted[-1] + 1))
        result.append(slice_row(raw, keep, set(admitted), len(result)))
        stack = stack[len(admitted) :]
    assert [x["ref"] for r in result for x in r["provenance"]["targets"]] == [
        x["ref"] for x in raw["provenance"]["targets"]
    ]
    return result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("audit", type=Path)
    p.add_argument("--keep-errors", action="store_true")
    args = p.parse_args()
    root = args.out.resolve()
    train = root / "training"
    work = root / ".build"
    os.umask(0o077)
    backup = work / "before-refine"
    if backup.exists():
        raise ValueError("refinement already applied")
    status = {}
    for key in ("train", "held"):
        ids = [loads(l)["id"] for l in (train / (key + ".index")).open("rb")]
        for line in (args.audit / (key + ".audit.jsonl")).open("rb"):
            rec = loads(line)
            status[ids[rec["row"]]] = rec
    receipts = list((work / "receipts").glob("*.json"))
    assert len(receipts) == sum(1 for l in (work / "sources.jsonl").open())
    stats = collections.Counter()
    active = set()
    for file in receipts:
        receipt = loads(file.read_bytes())
        updated = []
        for info in receipt["rows"]:
            rid = info["id"]
            path = root / "raw" / (rid + ".json")
            raw = loads(path.read_bytes())
            ms = raw["messages"]
            sig = hashlib.sha256(
                (
                    dump(dict(messages=ms, tools=dump(raw["tools"]), images=raw["images"])) + "\n"
                ).encode()
            ).hexdigest()
            data = status.get(rid, {})
            valid = data.get("line_key") == sig
            kind = data.get("status") if valid else "changed"
            stats[kind] += 1
            if kind == "ValueError":
                stats["padded"] += padded(raw)
            if kind not in ("ok", "overlength", "changed", "ValueError"):
                raise ValueError((rid, kind))
            if not args.keep_errors:
                bad = set(
                    m.get("tool_call_id")
                    for m in ms
                    if m["role"] == "tool" and m["content"].startswith("[Tool error]\n")
                )
                affected = {
                    i
                    for i, m in enumerate(ms)
                    if m.get("loss") and any(c["id"] in bad for c in m.get("tool_calls", []))
                }
                if affected and len(affected) < len(raw["provenance"]["targets"]):
                    stats["error_turns"] += len(affected)
                    raw["provenance"]["observed_errors"] = [
                        v for v in raw["provenance"]["targets"] if v["position"] in affected
                    ]
                    raw["provenance"]["targets"] = [
                        v for v in raw["provenance"]["targets"] if v["position"] not in affected
                    ]
                    for i in affected:
                        ms[i]["loss"] = False
                elif affected:
                    stats["context_only_rows"] += 1
                    continue
            if kind == "overlength":
                parts = split(raw, data["offsets"])
            else:
                parts = [raw]
            for part in parts:
                meta = part["provenance"]
                name = meta["id"]
                assert name not in active
                active.add(name)
                if part is not raw or kind == "ValueError" or raw["provenance"].get("observed_errors"):
                    atomic(
                        root / "raw" / (name + ".json"),
                        json.dumps(part, ensure_ascii=False, indent=2) + "\n",
                    )
                updated.append(
                    dict(info, id=name, images=len(part["images"]), targets=len(meta["targets"]))
                )
                stats["targets"] += len(meta["targets"])
                stats["rows"] += 1
        if not updated:
            raise ValueError("no training rows for " + file.name)
        receipt["rows"] = updated
        atomic(work / "refined" / file.name, dump(receipt) + "\n")
    (work / "receipts").rename(backup)
    (work / "refined").rename(work / "receipts")
    old = work / "prior-raw"
    old.mkdir(exist_ok=True)
    for path in (root / "raw").glob("*.json"):
        if path.stem not in active:
            path.rename(old / path.name)
    atomic(work / "refine.json", json.dumps(stats, indent=2) + "\n")
    print(dict(stats), flush=True)


if __name__ == "__main__":
    main()
