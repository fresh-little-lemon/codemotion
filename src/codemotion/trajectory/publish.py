"""Publish dataset lines and parallel provenance indexes from capture receipts."""

import argparse
import collections
import json
import os
import random
from pathlib import Path

from .capture import loads
from .swift import dump


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    args = p.parse_args()
    root = args.out.resolve()
    work = root / ".build"
    os.umask(0o077)
    split_by_source = {}
    groups = collections.defaultdict(list)
    for line in (work / "sources.jsonl").open("rb"):
        item = loads(line)
        rec = loads((work / "receipts" / (item["id"] + ".json")).read_bytes())
        if rec.get("issues"):
            raise ValueError("unresolved trace links: " + item["id"])
        assert rec["rows"] and rec["split"] == item["split"]
        assert item["split"] == split_by_source.setdefault(item["source_key"], item["split"])
        groups[item["split"]].extend(t["id"] for t in rec["rows"])
    target = root / "training"
    summary = {}
    for key, ids in groups.items():
        random.Random(20261216).shuffle(ids)
        stats = collections.Counter()
        seen = set()
        path = target / f"{key}.jsonl"
        idx = target / f"{key}.index"
        with path.with_suffix(".new").open("w") as out, idx.with_suffix(".idxnew").open("w") as audit:
            for ident in ids:
                raw = loads((root / "raw" / (ident + ".json")).read_bytes())
                meta = raw.pop("provenance")
                assert key == meta["split"] and ident == meta["id"]
                assert raw["messages"][-1]["role"] == "assistant"
                assert len(raw["images"]) == sum(m["content"].count("<image>") for m in raw["messages"])
                refs = {(meta["item"], meta["agent"], t["ref"]) for t in meta["targets"]}
                assert not seen.intersection(refs)
                seen.update(refs)
                assert len(refs) == sum(bool(m.get("loss")) for m in raw["messages"])
                raw["tools"] = dump(raw["tools"])
                out.write(dump(raw) + "\n")
                stats.update(
                    rows=1,
                    targets=len(refs),
                    images=len(raw["images"]),
                    calls=sum(len(m.get("tool_calls", [])) for m in raw["messages"] if m.get("loss")),
                )
                audit.write(
                    dump({k: meta[k] for k in ("id", "item", "source", "agent", "compact_index")})
                    + "\n"
                )
        path.with_suffix(".new").replace(path)
        idx.with_suffix(".idxnew").replace(idx)
        summary[key] = dict(stats)
        print(key, dict(stats), flush=True)
    (work / "prepared.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
