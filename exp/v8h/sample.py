"""Select the v8h H4 trial from the current catalog without modifying any dataset."""
from collections import Counter, defaultdict
from contextlib import closing
import json
import os
from pathlib import Path
import random
import re
import sqlite3

ROOT = Path(__file__).resolve().parents[2]
DATASETS = ROOT.parents[1] / "public/dataset"
SNAPSHOT = DATASETS / "lwm-video-curated-20261219T134546+0800"
TEST = DATASETS / "lwm-test-cases/20261124/manifest.json"
OUT = ROOT / "data/deepseek-v41-flash-1214/v8h/h4"
ITEMS = OUT / "items.jsonl"
SEED = 20261219
COUNT = 1000
BODY = (" If the torso, shoulders or head are visible, add createLabBody and pass "
        "body.shoulder(side) as each hand's shoulder.")


def split(rows, cases):
    sources, hashes, groups, clips = set(), set(), set(), set()
    for case in cases:
        origin = case["origin"]
        key = origin["source_id"].removeprefix("mechanics-")
        sources.add(key)
        groups.add(re.sub(r"_p\d+$", "", key) if key.startswith("BV") else key)
        hashes.update(origin[k] for k in ("source_raw_sha256", "source_sha256") if origin.get(k))
        clips.add(case["sha256"])
    for row in rows:
        if row["source_key"] in sources or row["raw_sha256"] in hashes:
            groups.add(row["source_group"])
    blocked = [r for r in rows if r["source_group"] in groups]
    clips.update(r["sha256"] for r in blocked)
    hashes.update(r["raw_sha256"] for r in blocked)
    holdout, pool = [], []
    for row in rows:
        omit = (row["source_group"] in groups or row["raw_sha256"] in hashes
                or row["sha256"] in clips)
        (holdout if omit else pool).append(row)
    return pool, holdout


def sample(rows, count, seed):
    # Preserve the domain and quality mix to within one clip per stratum.
    rng = random.Random(seed)
    buckets = defaultdict(list)
    for r in rows:
        buckets[r["domain"], r["tier"]].append(r)
    target = {k: divmod(len(v) * count, len(rows)) for k, v in buckets.items()}
    extras = count - sum(n for n, _ in target.values())
    more = set(sorted(target, key=lambda k: (-target[k][1], k))[:extras])
    seen, result = set(), []
    for key in sorted(buckets):
        pool = buckets[key]
        rng.shuffle(pool)
        needed = target[key][0] + (key in more)
        for row in pool:
            if not needed:
                break
            if row["sha256"] in seen:
                continue
            result.append(row)
            seen.add(row["sha256"])
            needed -= 1
        if needed:
            raise ValueError("too few unique videos")
    rng.shuffle(result)
    return result


def prepare():
    os.umask(0o077)
    index = json.loads((SNAPSHOT / "metadata/catalog.json").read_text())
    if index["version"] != "qwen4-rescreen-20261219-052614":
        raise ValueError("unexpected catalog version")
    cases = json.loads(TEST.read_text())["items"]
    with closing(sqlite3.connect((SNAPSHOT / "catalog.sqlite").as_uri() + "?immutable=1",
                                uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT clip_id, raw_id, domain, tier, source_key, source_group, raw_sha256,
                   sha256, frames, remote, byte_offset, bytes, start, end, offset_seconds
              FROM videos WHERE variant='selected' ORDER BY clip_id
        """).fetchall()
    pool, excluded = split(rows, cases)
    chosen = sample(pool, COUNT, SEED)
    info = dict(version=index["version"], seed=SEED, source=str(SNAPSHOT), variant="selected",
                test=str(TEST), test_count=len(cases), selected=len(rows), excluded=len(excluded),
                eligible=len(pool), sampled=len(chosen), groups=len({r["source_group"] for r in chosen}),
                mix=dict(Counter(r["domain"] + "-" + r["tier"] for r in chosen)),
                frames=sum(r["frames"] for r in chosen), bytes=sum(r["bytes"] for r in chosen))
    print(json.dumps(info), flush=True)
    src = OUT / "input"
    src.mkdir(parents=True, exist_ok=True)
    items = []
    for row in chosen:
        name = "v8h_" + row["clip_id"][:20]
        path = src / (name + ".mp4")
        n = row["frames"]
        if not path.exists():
            with (SNAPSHOT / row["remote"]).open("rb") as shard:
                shard.seek(row["byte_offset"])
                buf = shard.read(row["bytes"])
            if len(buf) != row["bytes"] or buf[4:8] != b"ftyp":
                raise ValueError(name)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(buf)
            tmp.replace(path)
        if path.stat().st_size != row["bytes"]:
            raise ValueError(name)
        items.append(dict(id=name, video=str(path), duration_s=n / 24, clip_start=0,
                          clip_seconds=n / 24, frames=n, fps="24/1", width=832, height=480,
                          bytes=row["bytes"], body_instruction=BODY, lwm_clip_id=row["clip_id"],
                          raw_id=row["raw_id"], domain=row["domain"], tier=row["tier"],
                          source_group=row["source_group"], source_key=row["source_key"],
                          source_start=row["start"], source_end=row["end"],
                          offset_seconds=row["offset_seconds"], media_sha256=row["sha256"]))
    if len({r["id"] for r in items}) != COUNT:
        raise ValueError("non-unique item IDs")
    body = "".join(json.dumps(item) + "\n" for item in items)
    if ITEMS.exists() and ITEMS.read_text() != body:
        raise ValueError("existing manifest belongs to a different sample")
    (OUT / "split.json").write_text(json.dumps(info, indent=2) + "\n")
    (OUT / "held-out.jsonl").write_text("".join(json.dumps(dict(r)) + "\n" for r in excluded))
    if not ITEMS.exists():
        with ITEMS.open("x") as f:
            f.write(body)


if __name__ == "__main__":
    prepare()
