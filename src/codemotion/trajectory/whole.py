"""Build immutable, whole Swift rows and exclude overlength examples after exact template measurement."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path

from .capture import loads
from .dedupe import coalesce, identity, no_loss
from .export import atomic
from .refine import LIMIT
from .swift import dump


def targets(row):
    meta = row["provenance"]
    matches = [t["position"] for t in meta["targets"]]
    if matches != [i for i, m in enumerate(row["messages"]) if m.get("loss")]:
        raise ValueError("mask drift " + meta.get("id", meta["item"]))
    return [(meta["agent"], *identity(t)) for t in meta["targets"]]


def restore(source, parts):
    """Use the original full window and the corrected label ownership of its child parts."""
    meta = source["provenance"]
    allowed = {t["ref"]: t for t in meta["targets"] + meta.get("observed_errors", [])}
    active = {}
    for part in parts:
        for t in part["provenance"]["targets"]:
            orig = allowed[t["ref"]]
            i = orig["position"]
            if (
                i in active
                or identity(t) != identity(orig)
                or no_loss(source["messages"][i]) != no_loss(part["messages"][t["position"]])
            ):
                raise ValueError("split source drift " + meta["id"])
            active[i] = orig
    if len(active) != len(allowed):
        raise ValueError("lost split target " + meta["id"])
    meta.pop("observed_errors", None)
    meta["targets"] = [active[k] for k in sorted(active)]
    for i, m in enumerate(source["messages"]):
        if m["role"] == "assistant":
            m["loss"] = i in active
    return source


def restore_task(src, receipt):
    groups = defaultdict(list)
    for row in receipt["rows"]:
        raw = loads((src / "raw" / (row["id"] + ".json")).read_bytes())
        meta = raw["provenance"]
        groups[meta.get("parent", meta["id"])].append(raw)
    result = []
    for root, parts in groups.items():
        if len(parts) == 1 and parts[0]["provenance"]["id"] == root:
            result.append(parts[0])
        else:
            result.append(
                restore(loads((src / ".build/prior-raw" / (root + ".json")).read_bytes()), parts)
            )
    return result


def image_paths(row, src, dest, adjusted):
    before = src / "training/assets/image"
    after = dest / "training/assets/image"
    images = []
    for value in row["images"]:
        original = Path(value)
        path = after / original.relative_to(before) if original.is_relative_to(before) else original
        if not path.is_relative_to(after) or not path.is_file():
            raise ValueError("image_not_in_destination")
        images.append(adjusted.get(str(path), str(path)))
    row["images"] = images


def summary_check(row):
    meta = row["provenance"]
    if meta.get("compact_call"):
        t = meta["targets"]
        if (
            len(t) != 1
            or t[0].get("kind") != "compact"
            or t[0]["position"] != len(row["messages"]) - 1
            or row["messages"][-1].get("tool_calls")
        ):
            raise ValueError("summary must have exactly one final answer")
    return targets(row)


def entry(row):
    meta = row["provenance"]
    return dict(
        id=meta["id"],
        window=meta["compact_index"],
        agent=meta["agent"],
        targets=len(meta["targets"]),
        images=len(row["images"]),
        kind="compact" if meta.get("compact_call") else "normal",
    )


def build_one(args):
    src, dest, key, adjusted = args
    work = dest / ".build"
    receipt = loads((src / ".build/receipts" / (key + ".json")).read_bytes())
    if receipt.get("issues"):
        raise ValueError("unresolved source " + key)
    ordinary = restore_task(src, receipt)
    original = Counter(q for row in ordinary for q in targets(row))
    stats = Counter(original=len(ordinary))
    for row in ordinary:
        image_paths(row, src, dest, adjusted)
    merged = coalesce(ordinary, stats)
    if Counter(q for row in merged for q in targets(row)) != original:
        raise ValueError("target coverage changed " + key)
    items = loads((work / "compact" / (key + ".json")).read_bytes())["items"]
    for info in items:
        if info["status"] == "incomplete":
            stats["incomplete_compact"] += 1
            continue
        if info["status"] != "matched":
            raise ValueError("unmatched compact " + key)
        row = loads((work / "compact/rows" / (info["id"] + ".json")).read_bytes())
        image_paths(row, src, dest, adjusted)
        merged.append(row)
    pending = []
    seen = set()
    for row in merged:
        refs = summary_check(row)
        if any(q in seen for q in refs):
            raise ValueError("duplicate label " + key)
        seen.update(refs)
        e = entry(row)
        stats[e["kind"]] += 1
        stats[e["kind"] + "_targets"] += len(refs)
        atomic(dest / "raw" / (e["id"] + ".json"), json.dumps(row, ensure_ascii=False, indent=2) + "\n")
        pending.append(e)
    receipt.update(rows=pending, stats=stats)
    atomic(work / "receipts" / (key + ".json"), dump(receipt) + "\n")
    return stats


def materialize(src, dest, workers):
    if dest == src or (dest / "raw").exists():
        raise ValueError("use a fresh destination")
    work = dest / ".build"
    before = src / ".build/sources.jsonl"
    atomic(work / "sources.jsonl", before.read_text())
    keys = [r["id"] for r in map(loads, before.open("rb"))]
    adjusted = {}
    for padded in (dest / "training/assets/image").glob("*/*-padded.png"):
        for original in padded.parent.glob(padded.name.removesuffix("-padded.png") + ".*"):
            adjusted[str(original)] = str(padded)
    totals = Counter()
    with mp.get_context("fork").Pool(workers, maxtasksperchild=100) as pool:
        for n, result in enumerate(
            pool.imap_unordered(build_one, ((src, dest, k, adjusted) for k in keys)), 1
        ):
            totals.update(result)
            if n % 400 == 0 or n == len(keys):
                print("merged", n, dict(totals), flush=True)
    atomic(work / "merged.json", dump(totals) + "\n")


def filter_measured(root, audit):
    """Filter only after matching exact audited template rows. Never split, crop or truncate."""
    drop = {}
    work = root / ".build"
    counts = Counter()
    for split in ("train", "held"):
        f = root / "training" / (split + ".jsonl")
        summary = loads((audit / (split + ".summary.json")).read_bytes())
        source = summary["source"]
        if (
            source["path"] != str(f)
            or source["mtime_ns"] != f.stat().st_mtime_ns
            or source["size"] != f.stat().st_size
        ):
            raise ValueError("stale source")
        current = {r["row"]: r for r in map(loads, (audit / (split + ".audit.jsonl")).open("rb"))}
        with f.open("rb") as data, (f.with_suffix(".index")).open("rb") as idx:
            for n, (line, ref) in enumerate(zip(data, idx, strict=True)):
                key = loads(ref)
                row = current[n]
                if (
                    row["status"] not in ("overlength", "ok")
                    or row["line_key"] != hashlib.sha256(line).hexdigest()
                ):
                    raise ValueError((split, n, key["id"], row["status"]))
                if (row["length"] > LIMIT) != (row["status"] == "overlength"):
                    raise ValueError("length mismatch")
                if row["length"] > LIMIT:
                    drop[key["id"]] = dict(
                        **key,
                        split=split,
                        length=row["length"],
                        labels=row["labels"],
                        targets=row["targets"],
                    )
                    counts[split + ("_compact" if "-compact" in key["id"] else "_normal")] += 1
        if n + 1 != len(current) or len(current) != summary["rows"]:
            raise ValueError("incomplete audit")
    atomic(work / "excluded.jsonl", "".join(dump(x) + "\n" for x in drop.values()))
    retained = []
    excluded = []
    sources = work / "sources.jsonl"
    for record in map(loads, sources.open("rb")):
        file = work / "receipts" / (record["id"] + ".json")
        rec = loads(file.read_bytes())
        kept = [q for q in rec["rows"] if q["id"] not in drop]
        if kept:
            retained.append(record)
        else:
            excluded.append(record["id"])
        if len(kept) != len(rec["rows"]):
            rec["rows"] = kept
            rec["stats"] = dict(
                rows=len(kept),
                targets=sum(k["targets"] for k in kept),
                compact=sum(k["kind"] == "compact" for k in kept),
            )
            atomic(file, dump(rec) + "\n")
    for key in drop:
        if Path(key).name != key or not key:
            raise ValueError("invalid row id")
        (root / "raw" / (key + ".json")).unlink()
    atomic(work / "accepted-sessions.jsonl", "".join(dump(x) + "\n" for x in retained))
    if excluded:
        sources.rename(work / "all-sessions.jsonl")
        (work / "accepted-sessions.jsonl").replace(sources)
    print("overlength", dict(counts), "excluded_sessions", len(excluded), flush=True)
    atomic(work / "filter.json", dump(dict(counts=counts, sessions=excluded)) + "\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--from-export", type=Path)
    g.add_argument("--filter-audit", type=Path)
    p.add_argument("--workers", type=int, default=8)
    a = p.parse_args()
    os.umask(0o077)
    if a.from_export:
        materialize(a.from_export.resolve(), a.root.resolve(), a.workers)
    else:
        filter_measured(a.root.resolve(), a.filter_audit.resolve())


if __name__ == "__main__":
    main()
