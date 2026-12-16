"""Repack newly recovered rows if the real tokenizer needs a second split."""

import argparse
import json
import os
from pathlib import Path

from .capture import loads
from .export import atomic
from .refine import split
from .swift import dump


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("audit", type=Path)
    a = ap.parse_args()
    root = a.out.resolve()
    work = root / ".build"
    train = root / "training"
    os.umask(0o077)
    n = 0
    for k in ("train", "held"):
        meta = loads((a.audit / f"{k}.summary.json").read_bytes())
        file = train / f"{k}.jsonl"
        refs = (train / (k + ".index")).read_text().splitlines()
        assert meta["rows"] == len(refs) and meta["source"]["mtime_ns"] == file.stat().st_mtime_ns
        extra = {}
        summary_path = work / "prepared.json"
        summary = loads(summary_path.read_bytes())
        added_images = 0
        for row in map(loads, (a.audit / f"{k}.audit.jsonl").open("rb")):
            if row["status"] == "ok":
                continue
            if row["status"] != "overlength":
                raise ValueError((k, row["row"], row["status"]))
            line = row["row"]
            key = loads(refs[line])
            input_path = root / "raw" / (key["id"] + ".json")
            rec = loads(input_path.read_bytes())
            parts = split(rec, row["offsets"])
            added_images += sum(len(p["images"]) for p in parts) - len(rec["images"])
            source = work / "receipts" / (key["item"] + ".json")
            receipt = loads(source.read_bytes())
            pos = next(j for j, info in enumerate(receipt["rows"]) if info["id"] == key["id"])
            insert = []
            expanded = []
            for r in parts:
                m = r["provenance"]
                target = root / "raw" / (m["id"] + ".json")
                atomic(target, json.dumps(r, indent=2, ensure_ascii=False) + "\n")
                insert.append(
                    dict(
                        id=m["id"],
                        window=m["compact_index"],
                        agent=m["agent"],
                        targets=len(m["targets"]),
                        images=len(r["images"]),
                    )
                )
                expanded.append(
                    (
                        dump(dict(key, id=m["id"])),
                        dump(dict(messages=r["messages"], tools=dump(r["tools"]), images=r["images"])),
                    )
                )
            receipt["rows"][pos : pos + 1] = insert
            atomic(source, dump(receipt) + "\n")
            input_path.rename(work / "prior-raw" / input_path.name)
            extra[line] = expanded
            n += 1
        if not extra:
            continue
        with file.open("rb") as src, (train / (k + ".new")).open("wb") as dst, (
            train / (k + ".idxnew")
        ).open("w") as idx:
            for j, buf in enumerate(src):
                if j not in extra:
                    dst.write(buf)
                    idx.write(refs[j] + "\n")
                else:
                    for key, text in extra[j]:
                        dst.write((text + "\n").encode())
                        idx.write(key + "\n")
        (train / (k + ".new")).replace(file)
        (train / (k + ".idxnew")).replace(train / (k + ".index"))
        summary[k]["rows"] = len(refs) + sum(len(y) - 1 for y in extra.values())
        summary[k]["images"] += added_images
        atomic(summary_path, json.dumps(summary, indent=2) + "\n")
        print(k, len(refs), "->", summary[k]["rows"], flush=True)
    print("split rows", n, flush=True)


if __name__ == "__main__":
    main()
