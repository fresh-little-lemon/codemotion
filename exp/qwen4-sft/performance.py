"""Read-only analysis of Swift wall time, Q4 phase timings and memory on H5."""
from argparse import ArgumentParser
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import statistics

from timing_report import read_rows, summarize


def native(path):
    # --report_to print on this Swift build registers two print callbacks.
    # Native train_speed is elapsed time / completed steps, including earlier eval.
    by_step={}
    with (path/"logging.jsonl").open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            record=json.loads(line)
            if "loss" in record and "iteration" in record and "train_speed(s/it)" in record:
                step=int(record["iteration"].split("/")[0])
                by_step[step]=record
    elapsed={0:0.,**{i:r["train_speed(s/it)"]*i for i,r in by_step.items()}}
    return {i:(elapsed[i]-elapsed[i-1],by_step[i]) for i in by_step if i-1 in elapsed}


def pin_samples(path):
    result={}
    with path.open(errors="replace") as stream:
        for line in stream:
            # tqdm can insert a carriage return between the print prefix and
            # the JSON body. Match the metric keys in the body itself.
            start=line.find('{"stage":"train","step":')
            if start<0 or '"residual_copies":' not in line:
                continue
            try:
                row,_=json.JSONDecoder().raw_decode(line[start:])
            except ValueError:
                continue
            if row["stage"]=="train":
                result[row["step"]]=row
    return result


def snapshot():
    info={k:int(v.split()[0]) for k,v in (line.split(":",1) for line in Path("/proc/meminfo").read_text().splitlines())}
    vm={k:int(v) for k,v in (line.split() for line in Path("/proc/vmstat").read_text().splitlines())}
    pinned=(vm["nr_foll_pin_acquired"]-vm["nr_foll_pin_released"])*os.sysconf("SC_PAGE_SIZE")
    psi=Path("/proc/pressure/memory").read_text().splitlines()
    return dict(available_gib=round(info["MemAvailable"]/2**20,2),swap_free_gib=round(info["SwapFree"]/2**20,2),
                shmem_gib=round(info["Shmem"]/2**20,2),host_pinned_gib=round(pinned/2**30,2),
                psi_full_10s_pct=float(psi[1].split()[1].split("=")[1]),oom_kill=vm.get("oom_kill"))


def correlation(xs,ys):
    if len(xs)<3 or len(set(xs))==1 or len(set(ys))==1:
        return None
    return round(statistics.correlation(xs,ys),4)


def compare(path,prior,replay,log,start,stop,include_micro=False):
    by_step=read_rows(path/"timing-rank0.jsonl",start,stop)
    if not by_step:
        return {"updates":0}
    current=native(path)
    baseline=native(prior) if prior else {}
    original=defaultdict(list)
    if replay:
        with replay.open() as f:
            for row in map(json.loads,f):
                original[row["step"]].append(row)
    mismatch=[]
    paired=[]
    old_tokens=old_labels=new_labels=0
    micros=[]
    for i,row in by_step.items():
        if not row["complete_microbatches"]:
            continue
        for j,b in enumerate(row["batches"]):
            times=row["stream_s"]
            f,g=times["forward"][j],times["backward"][j]
            if f is not None and g is not None:
                micros.append(dict(step=i,micro=j+1,lengths=b["lengths"],tokens=b["tokens"],labels=b["labels"],images=b.get("images",0),
                                   image_tokens=b.get("image_tokens",0),rows=len(b["lengths"]),
                                   squared=sum(x*x for x in b["lengths"]),elapsed=round(f+g,6)))
        if i not in baseline or i not in current or i not in original:
            continue
        fresh=[(b["tokens"],b.get("images",0),b.get("image_tokens",0)) for b in row["batches"]]
        old=[(b["length"],b["images"],b["image_tokens"]) for b in original[i]]
        if fresh!=old:
            mismatch.append(i)
            continue
        paired.append(i)
        old_tokens+=sum(b["length"] for b in original[i])
        old_labels+=sum(b["labels"] for b in original[i])
        new_labels+=row["total"]["labels"]
    summary=summarize(path,start,stop)
    summary["nonfinite"]=[i for i,(t,r) in current.items() if i in by_step and
                          not all(math.isfinite(r[k]) for k in ("loss","grad_norm","learning_rate"))]
    if micros:
        summary["forward_backward_micro_r"]={key:correlation([b[key] for b in micros],[b["elapsed"] for b in micros])
                    for key in ("tokens","labels","images","image_tokens","rows","squared")}
        if include_micro:
            summary["per_microbatch"]=micros
    if paired:
        before=sum(baseline[i][0] for i in paired)
        after=sum(current[i][0] for i in paired)
        summary["paired_native"]=dict(steps=len(paired),mismatched=mismatch,
                old_mean_s=round(before/len(paired),3),new_mean_s=round(after/len(paired),3),
                old_input_tps=round(old_tokens/before,2),new_input_tps=round(old_tokens/after,2),
                old_label_tps=round(old_labels/before,2),new_label_tps=round(new_labels/after,2),
                input_rate_delta_pct=round((before/after-1)*100,2),
                label_delta=new_labels-old_labels)
    elif mismatch:
        summary["paired_native"]={"steps":0,"mismatched":mismatch}
    if log:
        samples=pin_samples(log)
        values=[samples[i] for i in by_step if i in samples]
        if values:
            summary["memory"]=dict(rank0_last=values[-1],
                peak_reserved_mib=max(v["pinned_reserved_mib"] for v in values),
                min_host_available_mib=min(v["host_free_mib"] for v in values))
    return summary


if __name__=="__main__":
    p=ArgumentParser()
    p.add_argument("version",type=Path)
    p.add_argument("--before",type=Path)
    p.add_argument("--replay",type=Path)
    p.add_argument("--log",type=Path,help="the full run's captured container log")
    p.add_argument("--start",type=int,default=1)
    p.add_argument("--stop",type=int)
    p.add_argument("--host",action="store_true",help="read the current Linux host counters, separate from historical metrics")
    p.add_argument("--per-micro",action="store_true",help="include lengths and measured forward + backward for each pack")
    args=p.parse_args()
    result=compare(args.version,args.before,args.replay,args.log,args.start,args.stop,args.per_micro)
    if args.host:
        result["host_now"]=snapshot()
    print(json.dumps(result,indent=2))
