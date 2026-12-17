"""Summarize physical DP1 updates; do not multiply unique batches by TP ranks."""
from argparse import ArgumentParser
import json
from pathlib import Path
from statistics import mean


def read_rows(path,start,stop):
    records={}
    if not path.exists():
        return records
    with path.open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            record=json.loads(line)
            if start<=record["step"] and (stop is None or record["step"]<=stop):
                records[record["step"]]=record
    return records


def reduce_phases(records,key):
    names=set().union(*(r[key] for r in records))
    summary={}
    for phase in sorted(names):
        values=[d for r in records for d in r[key].get(phase,[]) if d is not None]
        count=sum(len(r[key].get(phase,[])) for r in records)
        if values:
            summary[phase]=dict(measured=len(values),calls=count,
                                mean_call_s=round(mean(values),4),
                                mean_update_s=round(sum(values)/len(records),4) if count==len(values) else None)
    return summary


def summarize(path,start=1,stop=None):
    records=read_rows(path/"timing-rank0.jsonl",start,stop)
    if not records:
        return {"updates":0}
    others=[read_rows(p,start,stop) for p in path.glob("timing-rank*.jsonl") if p.name!="timing-rank0.jsonl"]
    unmatched=[]
    skew=[]
    for i,r in records.items():
        siblings=[m[i] for m in others if i in m]
        if any(peer["batches"]!=r["batches"] for peer in siblings):
            unmatched.append(i)
        if len(siblings)==7:
            times=[peer["wall_s"] for peer in siblings]+[r["wall_s"]]
            skew.append(max(times)-min(times))
    rows=list(records.values())
    wall=sum(r["wall_s"] for r in rows)
    t={k:sum(r["total"][k] for r in rows) for k in ("tokens","labels","image_tokens","images","padded","pixel_bytes")}
    wait=sum(sum(r["host_s"]["get_batch"])-sum(r["host_s"]["prepare_batch"]) for r in rows)
    return dict(updates=len(rows),first=min(records),last=max(records),microbatches=sum(len(r["batches"]) for r in rows),
                incomplete=[k for k,r in records.items() if not r["complete_microbatches"]],
                skipped=[k for k,r in records.items() if r["updated"] is False],
                mismatched=unmatched,all_ranks=len(skew),mean_rank_spread_s=round(mean(skew),3) if skew else None,
                mean_update_s=round(wall/len(rows),3),mean_input_wait_s=round(wait/len(rows),3),
                total=t,input_tps=round(t["tokens"]/wall,2) if wall else None,
                labelled_tps=round(t["labels"]/wall,2) if wall else None,
                host_s=reduce_phases(rows,"host_s"),stream_s=reduce_phases(rows,"stream_s"))


if __name__=="__main__":
    p=ArgumentParser()
    p.add_argument("version",type=Path)
    p.add_argument("--start",type=int,default=1)
    p.add_argument("--stop",type=int)
    args=p.parse_args()
    print(json.dumps(summarize(args.version,args.start,args.stop),indent=2))
