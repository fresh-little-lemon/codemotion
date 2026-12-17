"""Find exact action runs and cross-check the extraction boundary on aligned v8b records."""

from collections import defaultdict, Counter
from pathlib import Path
from hashlib import blake2b
import argparse
import json
import csv
from history_overlap import loads, keys, canonical, lineage


def matches(current, older):
    """Longest substring in an earlier trajectory, ignoring only the supervision switch."""
    best = {"turns": 0, "line": 0, "start": 0, "earlier_start": 0, "full_earlier": False}
    for n, sequence in older:
        positions = defaultdict(list)
        for j, key in enumerate(sequence):
            positions[key].append(j)
        for i, key in enumerate(current):
            for j in positions.get(key, ()):
                if i and j and current[i - 1] == sequence[j - 1]:
                    continue
                length = 1
                while (
                    i + length < len(current)
                    and j + length < len(sequence)
                    and current[i + length] == sequence[j + length]
                ):
                    length += 1
                full = j == 0 and length == len(sequence)
                if (full, length) > (best["full_earlier"], best["turns"]):
                    best = dict(turns=length, line=n, start=i, earlier_start=j, full_earlier=full)
    return best


def audit(root, run, split, output):
    bytask = defaultdict(list)
    with (output / (split + ".tsv")).open() as f:
        for r in csv.DictReader(f, delimiter="\t"):
            bytask[(r["id"].split("-w")[0], r["agent"])].append(r)
    lengths = {
        r["row"] + 1: r["offsets"] for r in map(loads, (run / (split + ".audit.jsonl")).open("rb"))
    }
    groups = defaultdict(Counter)
    obj = defaultdict(set)
    detail = []
    row_content = {}
    target_series = {}
    for (item, agent), seq in bytask.items():
        older = []
        seen = set()
        split_task = any(r["kind"] == "continuation" for r in seq)
        for r in sorted(seq, key=lambda x: x["id"]):
            row = loads((root / "raw" / (r["id"] + ".json")).read_bytes())
            msgs = row["messages"]
            meta = row["provenance"]
            first = meta["targets"][0]["position"]
            n = int(r["line"])
            lens = lengths[n]
            ids = keys(row)
            kept = [i for i, m in enumerate(msgs) if m["role"] in ("assistant", "tool")]
            points = [i for i in kept if msgs[i]["role"] == "assistant"]
            points.append(len(msgs))
            active = []
            amount = Counter()
            for start, end in zip(points, points[1:]):
                pos = [i for i in range(start, end) if msgs[i]["role"] in ("assistant", "tool")]
                active.append(msgs[start].get("loss", False))
            for i, m in enumerate(msgs):
                if ids[i] not in seen or m.get("loss"):
                    continue
                if i < points[0]:
                    continue
                part = "pre" if i < first else "post"
                amount[part + "_" + m["role"]] += lens[i + 1] - lens[i]
                amount[part + "_" + m["role"] + "_msgs"] += 1
            # The last assistant action in an earlier row can acquire its output only in the later row.
            # Compare the entire ordered assistant/tool stream and a separate assistant-only sequence.
            action_ids = tuple(ids[i] for i in points[:-1])
            hist = [(l, ts) for l, ts, k in older]
            match = matches(action_ids, hist)
            action_seq = tuple(ids[i] for i in kept)
            full_refs = [
                l for l, ts, k in older if len(k) <= len(action_seq) and action_seq[: len(k)] == k
            ]
            if full_refs:
                amount["exact_action_prefix"] = 1
            if len(full_refs) > 1:
                amount["more_than_one_prefix"] = 1
            equal = any(action_seq == k for _, _, k in older)
            dup = any(action_ids == ids0 for _, ids0, _ in older)
            amount["assistant_seq_duplicate"] = int(dup)
            amount["action_result_seq_duplicate"] = int(equal)
            if match["turns"]:
                a0 = match["start"]
                a1 = a0 + match["turns"]
                amount["any_run"] = 1
                amount["run_turns"] = match["turns"]
                amount["active_inside_run"] = sum(active[a0:a1])
                amount["at_least_2"] = int(match["turns"] >= 2)
                amount["at_least_10"] = int(match["turns"] >= 10)
                amount["full_earlier"] = int(match["full_earlier"])
                if match["full_earlier"]:
                    amount["full_turns"] = match["turns"]
            # Ordered exact action+observation matches: no repeated tokens or text fragments.
            # The same-step assistant/tool blocks must form one uninterrupted span, never paying twice for overlaps.
            overlap = set()
            longest = 0
            for _, _, previous in older:
                look = defaultdict(list)
                for j, k in enumerate(previous):
                    look[k].append(j)
                for i, k in enumerate(action_seq):
                    if msgs[kept[i]]["role"] != "assistant" or not msgs[kept[i]].get("tool_calls"):
                        continue
                    for j in look.get(k, ()):
                        m = 0
                        while (
                            i + m < len(action_seq)
                            and j + m < len(previous)
                            and action_seq[i + m] == previous[j + m]
                        ):
                            m += 1
                        if m >= 2 and msgs[kept[i + 1]]["role"] == "tool":
                            overlap.update(range(i, i + m))
                            longest = max(
                                longest,
                                sum(msgs[kept[r0]]["role"] == "assistant" for r0 in range(i, i + m)),
                            )
            amount["subspan"] = int(bool(overlap))
            amount["long_run"] = int(longest >= 2)
            amount["long_run10"] = int(longest >= 10)
            for pos in overlap:
                i = kept[pos]
                if msgs[i].get("loss"):
                    amount["supervised_in_ordered_repeat"] += 1
                amount[("pre" if i < first else "post") + "_span_tokens"] += lens[i + 1] - lens[i]
            amount["rows"] = 1
            amount["tokens"] = int(r["tokens"])
            amount["labels"] = int(r["labels"])
            amount["tool_turns"] = len(action_ids)
            # Compact identity for the cross-task precheck. Keys retain the real call IDs.
            fullkey = blake2b(
                canonical([(msgs[i]["role"], ids[i][0].decode(), ids[i][1]) for i in kept]),
                digest_size=16,
            ).digest()
            series = tuple(t["message"] for t in meta["targets"])
            if fullkey in row_content:
                amount["same_actions_global"] += 1
            if series in target_series:
                amount["same_target_series_global"] += 1
            row_content[fullkey] = n
            target_series[series] = n
            where = ["all", r["kind"]]
            if not split_task:
                where += ["unsplit_task", "unsplit_task." + r["kind"]]
            if lineage(r["id"]) == r["id"]:
                where.append("unsplit_row")
            for group in where:
                groups[group].update(amount)
                for k in ("exact_action_prefix", "long_run", "subspan"):
                    if amount[k]:
                        obj[group, k].add(item)
            detail.append(
                dict(
                    line=n,
                    name=r["id"],
                    kind=r["kind"],
                    split_task=split_task,
                    prefix=" ".join(map(str, full_refs)),
                    longest=longest,
                    pre=amount["pre_span_tokens"],
                    post=amount["post_span_tokens"],
                    labels=int(r["labels"]),
                )
            )
            older.append((n, action_ids, action_seq))
            seen.update(ids)
    for (g, k), tasks in obj.items():
        groups[g][k + "_tasks"] = len(tasks)
    (output / (split + ".actions.json")).write_text(json.dumps(groups, indent=2) + "\n")
    with (output / (split + ".actions.tsv")).open("w") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0]), delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(detail)
    print(
        split,
        "rows",
        len(detail),
        "identical",
        groups["all"]["same_actions_global"],
        "repeated_labels",
        groups["all"]["supervised_in_ordered_repeat"],
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("run", type=Path)
    p.add_argument("output", type=Path)
    cfg = p.parse_args()
    for split in ("train", "held"):
        audit(cfg.root, cfg.run, split, cfg.output)
