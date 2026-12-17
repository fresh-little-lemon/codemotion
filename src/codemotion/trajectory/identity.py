"""Check retained normal/summary rows and their global target identities in a finished dataset."""

from __future__ import annotations

import argparse
import itertools
from collections import Counter, defaultdict
from pathlib import Path

from .capture import loads
from .dedupe import is_prefix
from .export import atomic
from .refine import LIMIT
from .swift import dump
from .whole import summary_check


def audit(root, report):
    totals = Counter()
    by_kind = defaultdict(Counter)
    seen = defaultdict(set)
    groups = defaultdict(list)

    def register(attr, key):
        if key is None:
            return
        if key in seen[attr]:
            raise ValueError("duplicate " + attr)
        seen[attr].add(key)

    for split in ("train", "held"):
        measured = {r["row"]: r for r in map(loads, (report / (split + ".audit.jsonl")).open("rb"))}
        for n, line in enumerate((root / "training" / (split + ".index")).open("rb")):
            idx = loads(line)
            name = idx["id"]
            row = loads((root / "raw" / (name + ".json")).read_bytes())
            meta = row["provenance"]
            kind = "compact" if meta.get("compact_call") else "normal"
            st = measured[n]
            by_kind[split + "_" + kind].update(
                rows=1,
                targets=st["targets"],
                tokens=st["length"],
                labels=st["labels"],
                images=st["images"],
                calls=st["calls"],
            )
            keys = summary_check(row)
            if (
                meta.get("parent")
                or st["status"] != "ok"
                or len(keys) != st["targets"]
                or st["length"] > LIMIT
            ):
                raise ValueError("incomplete whole row " + name)
            if kind == "compact":
                if st["targets"] != 1 or st["calls"]:
                    raise ValueError("summary target mismatch " + name)
            else:
                groups[(meta["item"], meta["agent"], meta["compact_index"])].append(name)
            register("row", st["line_key"])
            register("target_list", tuple(keys))
            for _, ref, mid, ex in keys:
                register("ref", ref)
                register("response", mid)
                register("exchange", ex)
            for msg in row["messages"]:
                if msg.get("loss"):
                    for tool in msg.get("tool_calls", []):
                        register("tool", tool["id"])
            totals["exact_content_reviews"] += 1
    for names in groups.values():
        if len(names) < 2:
            continue
        rows = [loads((root / "raw" / (f + ".json")).read_bytes()) for f in names]
        for left, right in itertools.combinations(sorted(rows, key=lambda m: len(m["messages"])), 2):
            if is_prefix(left, right):
                raise ValueError("nested ordinary row " + left["provenance"]["id"])
            if left["tools"] != right["tools"]:
                totals["distinct_tools"] += 1
            elif left["images"] != right["images"][: len(left["images"])]:
                totals["distinct_images"] += 1
            else:
                totals["distinct_messages"] += 1
    return dict(totals=totals, by_kind=by_kind, distinct={k: len(v) for k, v in seen.items()})


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("report", type=Path)
    args = cli.parse_args()
    result = audit(args.root, args.report)
    atomic(args.report / "whole-identity.json", dump(result) + "\n")
    print(dump(result))
