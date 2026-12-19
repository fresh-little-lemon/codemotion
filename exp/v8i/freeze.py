"""Render an immutable copy of an unfinished control scene. Never mutate or count it as a delivered run."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import json
import shutil
import subprocess as sp
import time
from cases import OUT,LEGACY,inputs
refs=inputs()


def bake(item):
    label,name=item
    case=name.split('_')[1];root=OUT/label/LEGACY
    if (root/'whitebox'/(name+'.mp4')).is_file():return
    dest=OUT/'interim'/label/name
    if dest.exists():
        if (dest/'result/whitebox.mp4').exists():return
        status=dest/'.whitebox/render-status.json'
        if not status.is_file() or json.loads(status.read_text()).get('state')!='failed':return
        # Keep the failed snapshot and retry only if the in-progress control changed.
        active=root/'workspace'/name/'project/scene/src/main.ts'
        if not active.is_file() or active.stat().st_mtime<=status.stat().st_mtime:return
        dest.rename(dest.with_name(name+'.failed.'+str(int(status.stat().st_mtime))))
    src=root/'workspace'/name/'project/scene'
    if not (src/'index.html').exists():return
    dest.mkdir(parents=True)
    shutil.copytree(src,dest/'scene',symlinks=True,ignore=shutil.ignore_patterns('node_modules','dist','.vite'))
    (dest/'scene/node_modules').symlink_to('/opt/npmdeps/node_modules')
    (dest/'result').mkdir()
    video=refs[case]
    args=['docker','run','--init','--rm','--pull','never','--user','1001:1001','--runtime=runc',
          '--network=none','--cpus','5','--memory','16g','--memory-swap','16g','--shm-size','1g',
          '-e','HOME=/home/node','-e','WHITEBOX_SCENE_DIR=/home/node/project/scene',
          '-e','WHITEBOX_RESULTS_DIR=/home/node/project/result','-e','WHITEBOX_REFERENCE_CLIP=/input.mp4',
          '-e','WHITEBOX_CPUS=5','-e','OMP_NUM_THREADS=1','-e','OPENBLAS_NUM_THREADS=1',
          '-v',str(dest)+':/home/node/project','-v',video['video']+':/input.mp4:ro',
          '--entrypoint','whitebox-render','codemotion:v8c-fps','--foreground',
          '--width',str(video['width']),'--height',str(video['height'])]
    (dest/'snapshot.json').write_text(json.dumps(dict(official_delivery=False,case=case,copied_at=time.time(),
                    original=str(src),command=args),indent=2))
    with (dest/'bake.log').open('w')as f:
        code=sp.run(args,stdout=f,stderr=sp.STDOUT).returncode
    print(label,name,code,flush=True)


if __name__=='__main__':
    pending=[]
    for label in ['control','full-control']:
        for r in map(json.loads,(OUT/label/'items.jsonl').open()):
            pending.append((label,r['id']))
    with ThreadPoolExecutor(4)as e:list(e.map(bake,pending))
