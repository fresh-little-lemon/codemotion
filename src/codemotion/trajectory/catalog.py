"""Map curated media digests to their original source before splitting."""

import argparse
import collections
import json
import random
import sqlite3
from pathlib import Path


def group_sources(items, db):
    by_digest = collections.defaultdict(list)
    for digest, platform, key, raw_id, source_hash, begin, end, clip_id in db.execute(
        "SELECT sha256,platform,source_key,raw_id,json_extract(metadata,'$.source.raw_sha256'),start,end,clip_id "
        "FROM published_clips WHERE variant='selected'"
    ):
        if digest in items:
            by_digest[digest].append((platform, key, raw_id, source_hash, begin, end, clip_id))
    # Identical clip content can have more than one upstream attribution.
    groups = {}

    def find(k):
        parent = groups.setdefault(k, k)
        if parent != k:
            groups[k] = find(parent)
        return groups[k]

    for digest, row in items.items():
        refs = by_digest[digest]
        if not refs:
            raise ValueError("Unresolved curated source " + digest)
        keys = set()
        for platform, source, raw_id, sha, begin, end, clip in refs:
            if source:
                keys.add(f"{platform}/{source}")
            if raw_id:
                keys.add("raw/" + raw_id)
            if sha:
                keys.add("sha/" + sha)
        if not keys:
            raise ValueError("No source identities " + digest)
        roots = sorted({find(k) for k in keys})
        for k in roots[1:]:
            groups[k] = roots[0]
        row["source_key"] = roots[0]
        row["origins"] = [
            dict(platform=r[0], source=r[1], raw_id=r[2], start=r[4], end=r[5], clip=r[6]) for r in refs
        ]
    for row in items.values():
        row["source_key"] = find(row["source_key"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("batch", type=Path)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--seed", type=int, default=20261216)
    parser.add_argument("--held-fraction", type=float, default=0.025)
    a = parser.parse_args()
    root = a.batch.resolve()
    rows = list(map(json.loads, (root / "training-index/completed.jsonl").read_text().splitlines()))
    items = {r["lwm_clip_id"]: r for r in rows}
    if len(items) != len(rows):
        raise ValueError("duplicate selected digest")
    with sqlite3.connect(a.catalog.resolve().as_uri() + "?mode=ro", uri=True) as db:
        group_sources(items, db)
    keys = sorted({t["source_key"] for t in rows})
    rng = random.Random(a.seed)
    rng.shuffle(keys)
    n = max(1, round(len(keys) * a.held_fraction))
    held = set(keys[:n])
    for r in rows:
        r["split"] = "held" if r["source_key"] in held else "train"
    print(
        "sources", len(keys), "held", n, "videos", dict(collections.Counter(t["split"] for t in rows))
    )
    out = root / "ms-swift-sft" / ".build"
    out.mkdir(parents=True, exist_ok=True)
    rng.shuffle(rows)
    with (out / "sources.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
