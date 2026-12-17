"""Reconstruct the exact TP8, DP1 Swift order from CPU audit counters and native bins."""
import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import sys

import torch


def replay(run, data_seed=42):
    groups = json.loads((run/"full/train.bins").read_text())
    records = {}
    fields = ("length", "labels", "images", "image_tokens")
    with (run/"train.audit.jsonl").open() as source:
        for record in map(json.loads,source):
            assert record["status"]=="ok"
            records[record["row"]] = tuple(record[k] for k in fields)
    assert sorted(i for g in groups for i in g)==list(range(len(records)))
    info = json.loads((run/"fit.json").read_text())["full"]
    assert len(groups)==info["train"]["packs"]
    gbs=info["global_batch_size"]
    assert len(groups)%gbs==0
    # Load just the installed sampler class, without CUDA or distributed init.
    module=Path(torch.__file__).parent.parent/"swift/megatron/trainers/batch_sampler.py"
    source=ast.parse(module.read_text())
    cls=next(x for x in source.body if isinstance(x,ast.ClassDef) and x.name=="MegatronPretrainingRandomSampler")
    scope={"torch":torch}
    exec(compile(ast.Module([cls],type_ignores=[]),"swift-sampler","exec"),scope)
    sampler=scope[cls.name](groups,total_samples=len(groups),consumed_samples=0,micro_batch_size=1,
                            data_parallel_rank=0,data_parallel_size=1,data_sharding=False,
                            shuffle=True,group_by_length=False,seed=data_seed)
    order=[idx for idx, in sampler]
    assert order==torch.randperm(len(groups),generator=torch.Generator().manual_seed(data_seed)).tolist()
    for j,idx in enumerate(order):
        rows=groups[idx]
        values=dict(zip(fields,map(sum,zip(*(records[i] for i in rows))),strict=True))
        yield dict(step=j//gbs+1,micro=j%gbs+1,pack=idx,rows=rows,**values)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("run",type=Path)
    p.add_argument("--data-seed",type=int,default=42)
    p.add_argument("--steps",type=int,help="report only a prefix of optimizer steps")
    args=p.parse_args()
    counts=Counter()
    for record in replay(args.run,args.data_seed):
        if args.steps and record["step"]>args.steps:
            break
        counts.update(packs=1,rows=len(record["rows"]),tokens=record["length"],labels=record["labels"],
                      image_tokens=record["image_tokens"],images=record["images"])
        print(json.dumps(record,separators=(",",":")))
    print(json.dumps(counts),file=sys.stderr)


if __name__=="__main__":
    main()
