"""Compare against the original training log at equal optimizer steps. Does not launch a trainer."""
import argparse
import json
import math
from pathlib import Path
from statistics import mean,median

PROJ=Path(__file__).resolve().parents[3]
DEFAULT=PROJ/'output/v8b/v2-20261217-161448'


def records(f):
    with f.open() as lines:
        return [json.loads(l)for l in lines if l.endswith('\n') and l.strip()]


def curve(folder):
    return {int(r['iteration'].split('/')[0]):r for r in records(folder/'logging.jsonl')if 'loss'in r}


def summarize(rows,logs,n,start):
    subset=rows[start-1:n]
    elapsed=sum(x['wall_s']for x in subset)
    totals={k:sum(x['total'][k]for x in subset) for k in ('tokens','labels','images','padded')}
    times=[x['wall_s']for x in subset]
    return dict(first=start,last=n,interval_mean=mean(times),p50=median(times),min=min(times),max=max(times),
        tokens_per_s=totals['tokens']/elapsed,labels_per_s=totals['labels']/elapsed,
        tokens=totals['tokens'],labels=totals['labels'],images=totals['images'],
        system_s_per_step=logs[n]['train_speed(s/it)'],
        elapsed=elapsed,under_100=sum(t<100 for t in times),under_200=sum(t<200 for t in times))


def compare(run,ref,limit=0):
    folder,=list((run/'output').glob('v*'))
    logs,base=curve(folder),curve(ref)
    ranks=[records(folder/('timing-rank%d.jsonl'%i))for i in range(8)]
    control=records(ref/'timing-rank0.jsonl')
    n=limit or min([len(logs),len(base)]+list(map(len,ranks)))
    if n<=2:raise ValueError('Need three committed updates')
    for rank,series in enumerate(ranks):
        if len(series)<n:raise ValueError('Incomplete rank %s'%rank)
        for r,b in zip(series[:n],control[:n]):
            if (r['step']!=b['step']or not r['updated']or not b['updated']or
                r['batches']!=b['batches']or not r['complete_microbatches']or r['expected']!=5):
                raise ValueError(f'Update mismatch {rank} {r["step"]}')
    if any(logs[i]['learning_rate']!=base[i]['learning_rate']for i in range(1,n+1)):
        raise ValueError('Learning rate changed')
    d={}
    for key in ('loss','grad_norm'):
        v=[abs(logs[i][key]-base[i][key])for i in range(1,n+1)]
        if not all(math.isfinite(x)for x in v): raise ValueError('Non-finite logged '+key)
        d[key]=dict(mean_abs=mean(v),max_abs=max(v),relative_l1=sum(v)/sum(abs(base[i][key])for i in range(1,n+1)))
    memory=[x for f in run.glob('profile-*.jsonl')for x in records(f)if x['event']=='update' and x['step']<=n]
    d['alloc_GiB']=max(x['peak_alloc']for x in memory)/2**30
    d['reserved_GiB']=max(x['peak_reserved']for x in memory)/2**30
    d['NVML_entire_run_GiB']=max(int(x.split(',')[2]) for x in (run/'gpu.csv').read_text().splitlines()if x.count(',')==5)/1024
    d.update(batches_equal=True,updates_per_rank=n,ranks=8,all_lr_equal=True,
        run=run.name,ref=ref.name,source=run.as_posix(),swanlab=json.loads((run/'swanlab/run.json').read_text())['id'])
    for key,series,c in [('baseline',control,base),('candidate',ranks[0],logs)]:
        d[key]=dict(all=summarize(series,c,n,1),steady=summarize(series,c,n,3))
    d['speedup']=d['baseline']['all']['system_s_per_step']/d['candidate']['all']['system_s_per_step']
    return d


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('run',type=Path)
    ap.add_argument('--reference',type=Path,default=DEFAULT)
    ap.add_argument('--steps',type=int,default=0)
    args=ap.parse_args()
    print(json.dumps(compare(args.run,args.reference,args.steps),indent=2,allow_nan=False))
