"""Measure repeated trajectory context with the exact Swift token offsets, without touching data."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re
import statistics

try:
    import orjson

    loads = orjson.loads

    def canonical(obj):
        return orjson.dumps(obj, option=orjson.OPT_SORT_KEYS)

except ImportError:
    loads = json.loads

    def canonical(obj):
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def keys(row):
    """Tool IDs and the ordered image references belong to the action. Only ignore its loss flag."""
    output = []
    seen = 0
    for m in row["messages"]:
        n = m["content"].count("<image>")
        output.append(
            (
                canonical({k: v for k, v in m.items() if k != "loss"}),
                tuple(row["images"][seen : seen + n]),
            )
        )
        seen += n
    assert seen == len(row["images"])
    return output


def summary(values):
    v = sorted(values)
    if not v:
        return {}
    return {
        "total": sum(v),
        "mean": round(statistics.mean(v), 2),
        "min": v[0],
        "p50": statistics.median(v),
        "p90": v[int(len(v) * 0.9)],
        "max": v[-1],
    }


def lineage(name):
    return re.sub(r"(?:-p\d+)+$", "", name)


def one_task(root, entries):
    seen, schemas = {}, set()
    trained = defaultdict(set)
    records = []
    saved = Counter()
    results = Counter()
    windows = set()
    parents = set()
    action_uses = defaultdict(list)
    by_key = defaultdict(list)
    for name, lineno, audit in sorted(entries):
        raw = loads((root / "raw" / (name + ".json")).read_bytes())
        meta = raw["provenance"]
        actor = meta["agent"]
        window = meta["compact_index"]
        parent = lineage(name)
        window_key = (actor, window)
        kind = (
            "continuation"
            if parent in parents
            else "new_chain" if window_key in windows else "first" if not windows else "post_compact"
        )
        windows.add(window_key)
        parents.add(parent)
        offsets = audit["offsets"]
        msgs = raw["messages"]
        if len(offsets) != len(msgs) + 1 or offsets[-1] != audit["length"] or audit["status"] != "ok":
            raise ValueError((name, "offsets"))
        lens = [b - a for a, b in zip(offsets, offsets[1:])]
        ids = keys(raw)
        targets = {v["position"]: v for v in meta["targets"]}
        if sorted(targets) != [i for i, m in enumerate(msgs) if m.get("loss")]:
            raise ValueError((name, "loss mapping"))
        first = min(targets)
        header = offsets[0]
        prefix = next(i for i, m in enumerate(msgs) if m["role"] == "assistant")
        schema = canonical(raw["tools"])
        totals = Counter(
            rows=1,
            tokens=audit["length"],
            labels=audit["labels"],
            images=audit["images"],
            image_tokens=audit["image_tokens"],
            targets=len(targets),
            masked=audit["masked_turns"],
            calls=audit["calls"],
            header=header,
            conditioning=offsets[first],
            label_share_pct=round(audit["labels"] * 100 / audit["length"], 4),
        )
        if schema in schemas:
            totals["repeat_header"] += header
        schemas.add(schema)
        pending = {}
        prefix_hits = []
        active_tokens = 0
        num_calls = 0
        for i, (m, key, length) in enumerate(zip(msgs, ids, lens, strict=True)):
            role = m["role"]
            loss = m.get("loss", False)
            repeated = key in seen
            if role == "assistant":
                sig = tuple(c["id"] for c in m.get("tool_calls", []))
                if sig:
                    action_uses[(actor, sig)].append((lineno, loss))
                by_key[(actor, key)].append((lineno, loss, bool(sig), length))
                if loss:
                    active_tokens += length
                    t = targets[i]
                    num_calls += len(sig)
                    for label, values in (
                        ("ref", [t["ref"]]),
                        ("message", [t["message"]]),
                        ("exchange", [t["exchange"]]),
                        ("source_line", t["lines"]),
                        ("tool_id", sig),
                    ):
                        for value in values:
                            if value is None:
                                continue
                            ident = (actor, value)
                            if ident in trained[label]:
                                results["duplicate_" + label] += 1
                            trained[label].add(ident)
                else:
                    totals["masked_tokens_with_frame"] += length
                    if repeated:
                        totals["masked_seen"] += 1
                    else:
                        totals["masked_unseen"] += 1
            if repeated:
                prev = seen[key]
                if loss:
                    totals["equal_active_text"] += 1
                    totals["equal_active_tokens_with_frame"] += length
                else:
                    totals["repeat_context"] += length
                    totals["repeat_" + role] += length
                    totals["repeat_images"] += len(key[1])
                    cross = (
                        "same_segment"
                        if prev[0] == parent
                        else "same_window" if prev[1] == window_key else "cross_window"
                    )
                    totals["repeat_" + cross] += length
                    if i < prefix:
                        totals["repeat_intro"] += length
                    if i < first:
                        totals["repeat_before_first_target"] += length
                    if i >= prefix and i < first:
                        totals["repeat_prior_actions"] += length
                    if i >= first:
                        totals["repeat_after_target"] += length
            if i < first:
                prefix_hits.append(repeated)
            pending[key] = (parent, window_key)
        # Do not count a repeated command within the same row as splitter overhead.
        seen.update(pending)
        if num_calls != audit["calls"] or audit["targets"] != len(targets):
            raise ValueError((name, "tool or turn count mismatch"))
        if active_tokens - 5 * len(targets) != audit["labels"]:
            results["label_token_discrepancy_rows"] += 1
        totals["repeat_all"] = totals["repeat_context"] + totals["repeat_header"]
        totals["exact_prefix"] = (
            offsets[next((j for j, q in enumerate(prefix_hits) if not q), first)]
            if header == totals["repeat_header"]
            else 0
        )
        totals["repeat_pct"] = round(100 * totals["repeat_all"] / audit["length"], 4)
        totals["context_before_label"] = offsets[first]
        # A conservative lower bound: remove only leading carried complete pairs, retain
        # all initial instructions and the last k assistant -> observation groups.
        if kind in ("continuation", "new_chain"):
            turn_starts = [j for j in range(prefix, first) if msgs[j]["role"] == "assistant"]
            for keep in (1, 4, 8, 16, 32):
                cut = turn_starts[-keep] if len(turn_starts) > keep else prefix
                while cut > prefix and not all(prefix_hits[prefix:cut]):
                    cut = next((pos for pos in reversed(turn_starts) if pos < cut), prefix)
                saved[f"keep_{keep}"] += offsets[cut] - offsets[prefix]
        records.append(dict(id=name, line=lineno, kind=kind, agent=actor, window=window, **totals))
    for k, ids in trained.items():
        results["unique_" + k] += len(ids)
    for group in action_uses.values():
        if len(group) > 1:
            results["call_sequences_reused"] += 1
            results["call_sequences_multiple_loss"] += sum(b for _, b in group) > 1
            results["call_sequences_once"] += sum(b for _, b in group) == 1
            results["call_sequences_no_loss"] += sum(b for _, b in group) == 0
    for occurrences in by_key.values():
        touched = {n for n, loss, _, _ in occurrences if loss}
        if len(touched) > 1:
            results["same_content_multiple_rows"] += 1
            results["same_content_multiple_rows_with_tool"] += int(occurrences[0][2])
    results["windows"] += len(windows)
    results["chains"] += len(parents)
    results["split_tasks"] += any(r["kind"] == "continuation" for r in records)
    return records, results, saved


def run(root, audit_dir, destination, split="train"):
    destination.mkdir(parents=True, exist_ok=True)
    audit = {r["row"]: r for r in map(loads, (audit_dir / f"{split}.audit.jsonl").open("rb"))}
    bundles = loads((audit_dir / "full" / f"{split}.bins").read_bytes())
    if sorted(i for g in bundles for i in g) != list(range(len(audit))):
        raise ValueError("pack coverage")
    grouped = defaultdict(list)
    for i, meta in enumerate(map(loads, (root / "training" / f"{split}.index").open("rb"))):
        grouped[meta["item"]].append((meta["id"], i + 1, audit[i]))
    totals, sim = Counter(), Counter()
    records = []
    for n, (item, entries) in enumerate(grouped.items(), 1):
        rows, local, estimate = one_task(root, entries)
        totals.update(local)
        sim.update(estimate)
        records.extend(rows)
        if not n % 800:
            print(split, n, flush=True)
    if len(records) != len(audit):
        raise ValueError("inventory")
    fields = sorted(
        set().union(*(r.keys() for r in records)) - {"id", "line", "kind", "window", "agent"}
    )
    result = dict(sessions=len(grouped), sources=totals, what_if=sim)
    for key in ["all", "first", "post_compact", "new_chain", "continuation"]:
        subset = [r for r in records if r["kind"] == key or key == "all"]
        sums = {f: sum(r.get(f, 0) for r in subset) for f in fields if not f.endswith("pct")}
        sums["repeat_fraction"] = sums["repeat_all"] / max(sums["tokens"], 1)
        sums["one_target"] = sum(r["targets"] == 1 for r in subset)
        sums["labels_below_1pct"] = sum(r["labels"] * 100 < r["tokens"] for r in subset)
        sums["over_90pct_repeat"] = sum(r["repeat_all"] * 10 > r["tokens"] * 9 for r in subset)
        sums["hist"] = {
            f: summary([r.get(f, 0) for r in subset])
            for f in ("tokens", "labels", "targets", "repeat_all", "repeat_pct")
        }
        result[key] = sums
        print(
            split,
            key,
            {
                k: sums.get(k)
                for k in ("rows", "tokens", "labels", "repeat_all", "one_target", "over_90pct_repeat")
            },
            flush=True,
        )
    print("ids", totals, flush=True)
    result["packs"] = len(bundles)
    with (destination / f"{split}.tsv").open("w", encoding="utf8", newline="") as src:
        writer = csv.DictWriter(
            src, ["line", "id", "kind", "window", "agent", *fields], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        for r in sorted(records, key=lambda x: -x["repeat_all"]):
            writer.writerow(r)
    (destination / f"{split}.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("audit_dir", type=Path)
    p.add_argument("destination", type=Path)
    args = p.parse_args()
    for split in ("train", "held"):
        run(args.root, args.audit_dir, args.destination, split)
