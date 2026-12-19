"""Prepare, inspect or finish a shot with the installed Three.js renderer. No network."""
import argparse
import base64
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile

import cv2
import numpy as np

HERE=Path(__file__).resolve().parent
SHOT=Path('/opt/shot')
HOME=Path('/home/node/project')
ROOT=HOME/'scene'
KIT=Path('/opt/lwm-kit/src')
DEPS=Path('/opt/npmdeps')
IMAGES=('ref.jpg','notes.txt','data.json')


def setup():
    src=ROOT/'src'
    src.mkdir(parents=True,exist_ok=True)
    for f in ('package.json','package-lock.json'):
        shutil.copy(DEPS/f,ROOT/f)
    if not (ROOT/'node_modules').exists():
        (ROOT/'node_modules').symlink_to(DEPS/'node_modules',target_is_directory=True)
    for f in ('stage.ts','lab.ts','actors.ts','studio.ts','composition.ts','head.json'):
        shutil.copyfile(HERE/f,src/f)
    shutil.copytree(KIT,src/'kit',dirs_exist_ok=True)
    shutil.copyfile(SHOT/'data.json',src/'data.json')
    (ROOT/'index.html').write_text('<!DOCTYPE html><html><head><meta charset="utf-8"><style>body{margin:0;overflow:hidden}canvas{display:block}</style></head><body><script type="module" src="./src/main.ts"></script></body></html>')
    print('Scene helpers ready. Write shot.json.')


def browser_review(ref, output, info):
    from playwright.sync_api import sync_playwright
    from whitebox_runtime.render.browser import CHROMIUM_ARGS
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self,*a):pass
    with tempfile.TemporaryDirectory() as sub:
        r=sp.run([str(ROOT/'node_modules/.bin/vite'),'build','--outDir',sub,'--emptyOutDir','--base','./','--logLevel','error'],
                 cwd=ROOT,capture_output=True,text=True)
        if r.returncode: raise ValueError((r.stderr+r.stdout)[:960])
        http=ThreadingHTTPServer(('127.0.0.1',0),lambda *a:Quiet(*a,directory=sub))
        th=Thread(target=http.serve_forever,daemon=True);th.start()
        with sync_playwright() as pl:
            chrome=pl.chromium.launch(headless=True,args=CHROMIUM_ARGS)
            page=chrome.new_page(viewport={'width':info['width'],'height':info['height']})
            errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto('http://127.0.0.1:%d/'%http.server_port,wait_until='load')
            if not page.evaluate('!!window.__MOTION__') or errors:
                raise RuntimeError(str(errors[:2])+'; end with play(t=>{ ... })')
            # Poses and collision events at every native frame, without rasterizing all frames twice.
            states=page.evaluate('(a)=>Array.from({length:a.frames},(_,i)=>window.__MOTION__(i/a.fps))',
                                 dict(frames=info['frames'],fps=info['fps']))
            if errors:raise RuntimeError(errors[0])
            summary=inspect(states,info)
            worst=[a['frame']for a in summary['events'][:2]]
            frames=sorted(set([0,info['frames']-1]+worst+info['indices'][2::2]))
            source=cv2.VideoCapture(str(ref))
            rows=[]
            for i in frames:
                source.set(1,i)
                ok,img=source.read()
                if not ok:raise ValueError(f'frame {i} not readable')
                data=page.evaluate('(t)=>{window.__RENDER_AT__(t);return document.querySelector("canvas").toDataURL("image/jpeg",.94)}',i/info['fps'])
                pred=cv2.imdecode(np.frombuffer(base64.b64decode(data.split(',')[-1]),np.uint8),1)
                h=max(1,round(396*img.shape[0]/img.shape[1]))
                pair=np.hstack([cv2.resize(im,(396,h),interpolation=cv2.INTER_AREA)for im in (img,pred)])
                cv2.putText(pair,'%.2fs'%(i/info['fps']),(4,18),0,.52,(0,0,0),3,cv2.LINE_AA)
                cv2.putText(pair,'%.2fs'%(i/info['fps']),(4,18),0,.52,(255,255,255),1,cv2.LINE_AA)
                rows.append(pair)
            source.release()
            if errors:raise RuntimeError(errors[0])
            chrome.close()
        http.shutdown();http.server_close()
    output.mkdir(parents=True,exist_ok=True)
    (output/'geometry.json').write_text(json.dumps(summary,indent=2))
    (output/'pose.json').write_text(json.dumps(states,separators=(',',':')))
    cv2.imwrite(str(output/'proof.jpg'),np.vstack(rows))
    print(f'Checked {len(states)} poses. See {output}/proof.jpg (source | scene).')
    for e in summary['events'][:5]: print(f"{e['code']} {e['id']} worst at {e['seconds']:.2f}s, {e['frames']} frames, value {e['value']:.2f} {e['detail']}")
    print('Overlap proxies are conservative. Inspect proof once for important visual errors, fix them together, then run finish. Avoid repeated measurement.')


def inspect(states,info):
    rows=defaultdict(list)
    for i,s in enumerate(states):
        if not s['objects']:rows[('empty_scene','scene','no tracked objects')].append((i,1))
        for d in s['defects']:
            rows[(d['code'],d['id'],d['detail'])].append((i,d['value']))
        for k,h in s['hands'].items():
            if h['bend']>66:rows[('wrist_bend',k,'deg')].append((i,h['bend']))
            if i and k in states[i-1]['hands']:
                a=states[i-1]['hands'][k]
                step=np.linalg.norm(np.subtract(h['wrist'],a['wrist']))
                if step>.15*info['width']:rows[('wrist_jump',k,'px')].append((i,step))
        if i:
            for key,x in s['objects'].items():
                y=states[i-1]['objects'].get(key)
                if not y:continue
                step=np.linalg.norm(np.subtract(x['p'],y['p']))
                if step>.16*info['width']:rows[('object_jump',key,'px')].append((i,step))
    events=[]
    for (code,id,detail),values in rows.items():
        peak,v=max(values,key=lambda x:x[1])
        ids=sorted(set(x[0]for x in values))
        events.append(dict(code=code,id=id,detail=detail,first=ids[0],last=ids[-1],frame=peak,
                           seconds=round(peak/info['fps'],3),value=float(v),frames=len(ids)))
    events.sort(key=lambda e: (e['code']!='proxy_overlap',e['frames'],e['value']),reverse=True)
    return dict(frames=len(states),events=events,
                hands=max(len(s['hands']) for s in states),people=max(len(s['subjects']) for s in states))


def run():
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('mode',choices=['init','check','finish'])
    args=a.parse_args()
    cv2.setNumThreads(1)
    if args.mode=='init': return setup()
    if (HOME/'shot.json').is_file():
        obj=json.loads((HOME/'shot.json').read_text())
        if not isinstance(obj.get('objects'),list) or not obj['objects']:
            raise ValueError('shot.json requires objects')
        shutil.copyfile(HOME/'shot.json',ROOT/'src/shot.json')
        (ROOT/'src/main.ts').write_text("import {compose} from './composition';import spec from './shot.json';compose(spec)\n")
    if not (ROOT/'src/main.ts').exists(): raise FileNotFoundError('Create shot.json or scene/src/main.ts')
    data=json.loads((SHOT/'data.json').read_text())
    ref=Path(os.environ['WHITEBOX_REFERENCE_CLIP'])
    if args.mode=='check':
        result=browser_review(ref,HOME/'review',data)
        flag=HOME/'review/checked'
        flag.touch()
        return result
    flag=HOME/'review/checked'
    files=[HOME/'shot.json'] if (HOME/'shot.json').exists()else list((ROOT/'src').glob('*.ts'))
    if not flag.exists() or any(f.stat().st_mtime>flag.stat().st_mtime for f in files):
        browser_review(ref,HOME/'review',data)
        flag.touch()
    out=sp.run(['whitebox-render','--foreground','--width',str(data['width']),'--height',str(data['height'])],capture_output=True,text=True)
    print((out.stdout+'\n'+out.stderr)[-750:])
    if out.returncode:raise SystemExit(out.returncode)
    print('Rendered. The external quality evaluator will check the final MP4.')


if __name__=='__main__':
    try:run()
    except Exception as e:
        print(type(e).__name__,str(e)[:970],file=sys.stderr)
        sys.exit(1)
