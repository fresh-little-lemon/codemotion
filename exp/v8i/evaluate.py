"""H4 sidecar for completed renders. Read-only references, offline CPU features, atomic per-item reports."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from cases import OUT,ROOT,LEGACY,CASES,DATA
from screen import screen

IMAGE='lwm-swift:qwen4-validated-deps-261208'


def evaluate(groups):
    metrics=OUT/'metrics'
    metrics.mkdir(exist_ok=True,parents=True)
    public=ROOT.parents[1]/'public'
    bind=[ROOT,public/'models/dinov2-large',public/'dataset/lwm-test-cases/20261124',
          public/'dataset/lwm-video-curated-20261219T134546+0800/catalog.sqlite']
    subprocess.run(['/usr/bin/python3','-Bu',str(Path(__file__).with_name('usage.py')),*groups],check=True)
    cmd=['docker','run','--rm','--pull','never','--runtime=runc','--network=none','--user',f'{os.getuid()}:{os.getgid()}',
         '--cpus','12','--memory','30g','-e','OPENBLAS_NUM_THREADS=1','-e','OMP_NUM_THREADS=10','-e','HF_HUB_OFFLINE=1','-e','HOME=/tmp']
    for f in bind: cmd+=['-v',f'{f}:{f}:ro']
    cmd+=['-v',f'{metrics}:{metrics}:rw','--entrypoint','python',IMAGE,'-Bu',str(Path(__file__).with_name('visual.py')),*groups]
    subprocess.run(cmd,check=True)
    for name in groups:
        for folder in (OUT/'metrics'/name).glob('*'):
            if not folder.is_dir():continue
            row=screen(folder)
            if row:
                print('screen',name,folder.name,row['grade'],flush=True)


def completed(groups):
    keys=[]
    for g in groups:
        base=DATA/g/'h4' if g in ('v8h','v8h-pre-rsi') else OUT/g
        for mp4 in (base/LEGACY/'whitebox').glob('*.mp4'):
            if g in ('v8h','v8h-pre-rsi') and mp4.stem not in CASES.values():continue
            if not (OUT/'metrics'/g/mp4.stem/'screen.json').exists(): keys.append(mp4)
    return keys


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('groups',nargs='+')
    ap.add_argument('--until-closed',action='store_true',help='finish when these managers exit')
    args=ap.parse_args()
    while True:
        live=any((OUT/g/'manager.pid').is_file() and Path('/proc', (OUT/g/'manager.pid').read_text().strip()).is_dir()
                 for g in args.groups)
        pending=completed(args.groups)
        if pending or not live or not args.until_closed:
            evaluate(args.groups)
        if not args.until_closed or not live:
            missing=completed(args.groups)
            if missing:
                print('evaluation incomplete',list(map(str,missing)),file=sys.stderr)
                return 1
            break
        time.sleep(30)
    return 0


if __name__=='__main__':raise SystemExit(main())
