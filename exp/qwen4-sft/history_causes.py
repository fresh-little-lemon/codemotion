"""Explain segments that share a compact window using original request metadata."""

from collections import Counter, defaultdict
from pathlib import Path
import argparse
import json
import csv
from history_overlap import keys, loads


def request_breaks(transcript, refs):
    reqs = {}
    stops = defaultdict(list)
    with transcript.open("rb") as f:
        for j, line in enumerate(f, 1):
            if b'"api-request"' not in line and b'"assistant"' not in line:
                continue
            r = loads(line)
            if r["type"] == "api-request":
                reqs[r["id"]] = (
                    r.get("base"),
                    r.get("keep", 0),
                    r.get("keep", 0) + len(r.get("tail", [])),
                    r.get("shapeHash"),
                    j,
                )
            elif r["type"] == "assistant" and r.get("requestRef"):
                ref = r["requestRef"]
                m = r["message"]
                stops[ref].extend(
                    (part.get("type"), m.get("stop_reason"))
                    for part in m["content"]
                    if type(part) == dict
                )
    prev, cur = refs
    if not (prev in reqs and cur in reqs):
        return ["unmapped"], []
    rel = reqs[cur]
    flags = set()
    skipped = []
    seen = set()
    while True:
        parent = reqs.get(rel[0])
        if not parent or rel[0] in seen:
            flags.add("broken_base")
            break
        if parent[3] != rel[3]:
            flags.add("schema_change")
        if parent[2] != rel[1]:
            flags.add("changed_keep")
        if rel[0] == prev:
            break
        seen.add(rel[0])
        resp = stops.get(rel[0], [])
        status = (
            "no_reply"
            if not resp
            else (
                "max_tokens"
                if any(k[1] == "max_tokens" for k in resp)
                else (
                    "thinking_only"
                    if all(k[0] in ("thinking", "redacted_thinking") for k in resp)
                    else "other"
                )
            )
        )
        skipped.append(status)
        rel = parent
    if not flags:
        flags.add("segment_boundary")
    return sorted(flags), skipped


def main(root, audit, split):
    base = root.parent
    groups = defaultdict(list)
    with (audit / (split + ".tsv")).open() as f:
        for r in csv.DictReader(f, delimiter="\t"):
            groups[(r["id"].split("-w")[0], r["window"], r["agent"])].append(r)
    result = []
    for rows in groups.values():
        if not any(t["kind"] == "new_chain" for t in rows):
            continue
        order = sorted(rows, key=lambda t: t["id"])
        for n, b in enumerate(order):
            if b["kind"] != "new_chain":
                continue
            a = order[n - 1]
            x, y = [loads((root / "raw" / (t["id"] + ".json")).read_bytes()) for t in [a, b]]
            p, q = x["provenance"], y["provenance"]
            why, skipped = request_breaks(
                base / q["transcript"], (p["targets"][-1]["ref"], q["targets"][0]["ref"])
            )
            ids = keys(x)
            prefix = x["tools"] == y["tools"] and keys(y)[: len(ids)] == ids
            result.append(
                dict(
                    before=int(a["line"]),
                    after=int(b["line"]),
                    name=b["id"],
                    why=why,
                    skipped=skipped,
                    full_prefix=prefix,
                    source_prefix_tokens=int(a["tokens"]) if prefix else 0,
                    repeated=int(b["repeat_all"]),
                    labels=int(b["labels"]),
                )
            )
    print(
        split,
        len(result),
        Counter("+".join(r["why"]) for r in result),
        Counter(t for r in result for t in r["skipped"]),
    )
    print(
        "full prefix",
        sum(r["full_prefix"] for r in result),
        sum(r["source_prefix_tokens"] for r in result),
    )
    print("example", [r for r in result if r["after"] == 5422])
    (audit / (split + ".causes.json")).write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("audit", type=Path)
    a = p.parse_args()
    for group in ("train", "held"):
        main(a.root, a.audit, group)
