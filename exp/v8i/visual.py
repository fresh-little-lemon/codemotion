"""External paired evaluator. Never execute scripts from an agent's workspace."""
from pathlib import Path
import argparse
import cv2
import numpy as np
from collections import Counter
from fractions import Fraction
import os
import json
import math
import subprocess as sp
import sys
import time
import torch
import torch.nn.functional as F
from cases import CASES, DEV, OUT, DATA, LEGACY, inputs, ROOT

cv2.setNumThreads(1)
torch.set_num_threads(int(os.environ.get('OMP_NUM_THREADS','6')))


def probe(video):
    v=json.loads(sp.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries',
        'stream=codec_name,width,height,nb_frames,avg_frame_rate,duration,time_base:frame=best_effort_timestamp',
        '-of','json',video]))
    s=v['streams'][0]
    pts=np.array([int(f['best_effort_timestamp']) for f in v['frames']],np.int64)
    fps=float(Fraction(s['avg_frame_rate']))
    if len(pts)<2 or not (0<fps<1000):raise ValueError('bad decoded timeline')
    dt=float(Fraction(s['time_base']))
    return {'size':[s['width'],s['height']],'frames':len(pts),'fps':s['avg_frame_rate'],
            'duration':float(s['duration']),'monotonic':bool(np.all(np.diff(pts)>0))},(pts-pts[0])*dt


def extract(video,ix):
    c=cv2.VideoCapture(str(video),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    frames=[];th=[];diff=[];prior=None
    while True:
        ok,frame=c.read()
        if not ok:break
        if len(th) in ix:frames.append(cv2.resize(frame,(350,210),interpolation=cv2.INTER_AREA))
        y=cv2.resize(frame,(128,80),interpolation=cv2.INTER_AREA)
        gray=cv2.GaussianBlur(cv2.cvtColor(y,cv2.COLOR_BGR2GRAY),(3,3),0)
        if prior is not None:
            diff.append(np.maximum(cv2.absdiff(prior,gray).astype('f')-2.,0.))
        prior=gray;th.append(y)
    c.release()
    return np.stack(th),np.stack(diff),np.stack(frames)


def model_setup():
    from transformers import AutoModel
    net=AutoModel.from_pretrained(str(ROOT.parents[1]/'public/models/dinov2-large'),local_files_only=True,
                                  dtype=torch.float32,attn_implementation='sdpa')
    return net.eval().requires_grad_(False)


@torch.inference_mode()
def embed(net,frames):
    x=torch.from_numpy(frames[:,:,:,::-1].copy()).permute(0,3,1,2).float()/255
    x=(x-x.new_tensor([.485,.456,.406])[None,:,None,None])/x.new_tensor([.229,.224,.225])[None,:,None,None]
    return F.normalize(torch.cat([net(pixel_values=a).last_hidden_state for a in x.split(5)]),dim=-1)


def correlation(a,b):
    a,b=a.flatten(),b.flatten()
    if np.std(a)<1e-5 or np.std(b)<1e-5:return None
    return float(np.corrcoef(a,b)[0,1])


def histogram_overlap(a,b):
    a,b=a.flatten(),b.flatten()
    x=a.sum();y=b.sum()
    if x<1e-7 or y<1e-7:return None
    return float(np.minimum(a/x,b/y).sum())


def edges(frame):
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    e=cv2.Canny(gray,30,76)>0
    return e,cv2.distanceTransform((~e).astype('uint8'),cv2.DIST_L2,3)


def pair_edges(a,b):
    ea,da=edges(a);eb,db=edges(b)
    rec=(db[ea]<2.5).sum()/max(1,ea.sum())
    pr=(da[eb]<2.5).sum()/max(1,eb.sum())
    return float(2*pr*rec/max(.00001,pr+rec)),float(eb.sum()/max(1,ea.sum()))


def review_frames(video,other,ix,folder):
    cs=[cv2.VideoCapture(str(x),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1]) for x in (video,other)]
    rows=[]
    for i in range(max(ix)+1):
        if i not in ix:
            for c in cs:c.grab()
            continue
        frames=[]
        for c in cs:
            ok,f=c.read()
            if not ok:raise ValueError('contact sheet ended early')
            scale=min(490/f.shape[1],284/f.shape[0])
            g=cv2.resize(f,(round(scale*f.shape[1]),round(scale*f.shape[0])),interpolation=cv2.INTER_AREA)
            border=np.full((305,494,3),26,dtype=np.uint8)
            x=(494-g.shape[1])//2
            border[19:19+g.shape[0],x:x+g.shape[1]]=g
            cv2.putText(border,f"{'Source' if not frames else 'Render'} {i/c.get(5):.2f}s #{i}",
                        (8,14),0,.47,(246,246,246),1,cv2.LINE_AA)
            frames.append(border)
        rows.append(np.hstack(frames))
    for c in cs:c.release()
    for i in range(0,len(rows),4):
        cv2.imwrite(str(folder/('pair-%02d.jpg'%(i//4))),np.vstack(rows[i:i+4]),[cv2.IMWRITE_JPEG_QUALITY,89])


def metrics(source,candidate,folder,net,cache):
    a=cache.get(source)
    if not a:
        spec,pts=probe(source)
        ix=np.unique(np.linspace(0,spec['frames']-1,16).round().astype(int)).tolist()
        mini,delta,frames=extract(source,ix)
        if len(mini)!=spec['frames']:raise ValueError('unreadable source frames')
        a=(spec,pts,ix,mini,delta,frames,embed(net,frames))
        cache[source]=a
    meta,pts,ix,th,dt,frames,visual=a
    spec,times=probe(candidate)
    fps=float(Fraction(meta['fps']))
    flags=[]
    measures={'source':meta,'result':spec}
    for field in ('frames','size','monotonic'):
        if meta[field]!=spec[field] or field=='monotonic' and not spec[field]:flags.append(field)
    if meta['fps']!=spec['fps']: flags.append('rate_metadata')
    if abs(meta['duration']-spec['duration'])>.5/fps:flags.append('duration')
    if len(pts)==len(times):
        measures['max_pts_ms']=round(float(np.max(np.abs(pts-times)))*1000,4)
        if measures['max_pts_ms']*fps>500: flags.append('pts')
    measures['format_flags']=flags
    if 'frames' in flags:
        measures['decision']='reject';return measures
    mini,delta,pred=extract(candidate,ix)
    if len(mini)!=spec['frames']:raise ValueError('unreadable result frames')
    y=embed(net,pred)
    sim=(y*visual).sum(-1)
    conf=sim[:,0].numpy();patch=sim[:,1:].mean(1).numpy()
    contour=[pair_edges(a,b) for a,b in zip(th,mini)]
    edge,rich=map(np.array,zip(*contour))
    orig=dt.mean((1,2));dst=delta.mean((1,2))
    if not np.isfinite(conf).all():raise ValueError('non-finite embeddings')
    block=max(1,int(round(fps*.25)))
    def pool(x):
        return np.stack([cv2.resize(x[i:i+block].mean(0),(8,5),interpolation=cv2.INTER_AREA)
                         for i in range(0,len(x),block)])
    t1,t2=pool(dt),pool(delta)
    movement=histogram_overlap(t1,t2)
    timing=histogram_overlap(t1.sum((1,2)),t2.sum((1,2)))
    motion_ratio=dst.mean()/max(.001,orig.mean())
    peaks=np.argsort(-np.abs(orig/(orig.mean()+.01)-dst/(dst.mean()+.01)))
    picks=set([0,int(len(mini)-1),int(np.argmin(edge)),int(ix[int(np.argmin(conf))])])
    for k in [*np.linspace(0,len(mini)-1,5).astype(int),*peaks,*range(len(mini))]:
        if len(picks)>=8:break
        if all(abs(k-x)>.32*fps for x in picks):picks.add(int(k))
    candidates=list(sorted(picks))
    review_frames(source,candidate,candidates,folder)
    defects=[]
    def flag(code,idx,v):
        defects.append(dict(code=code,frame=int(idx),seconds=round(float(pts[idx]),3),value=round(float(v),4)))
    if orig.mean()>.32 and motion_ratio<.08:flag('motion_missing',orig.argmax()+1,motion_ratio)
    if dst.max()>max(5*orig.max(),15):flag('abrupt_change',dst.argmax()+1,dst.max())
    if np.median(rich)<.38:flag('few_contours',rich.argmin(),np.median(rich))
    if np.median(edge)<.28:flag('layout_diff',edge.argmin(),np.median(edge))
    if movement is not None and movement<.21 and orig.mean()>.32:flag('motion_mismatch',peaks[0]+1,movement)
    if float(patch.min())<.18:flag('weak_match',ix[int(patch.argmin())],patch.min())
    if min(img.std((0,1)).mean() for img in mini)<1.5:flag('blank_frame',np.argmin(mini.std((1,2,3))),0)
    measures.update(semantic=float(conf.mean()),semantic_min=float(conf.min()),spatial=float(patch.mean()),
                    contour_f1=float(edge.mean()),contour_ratio=float(np.median(rich)),
                    motion=movement,timing=timing,source_motion=float(orig.mean()),result_motion=float(dst.mean()),
                    change_correlation=correlation(orig,dst),flags=defects,review_frames=candidates,
                    semantic_frames=ix,per_frame_semantic=conf.tolist(),per_frame_spatial=patch.tolist())
    bad=any(x in flags for x in ('duration','pts','monotonic','frames')) or any(x['code']=='blank_frame'for x in defects)
    measures['decision']='reject' if bad else 'review'
    return measures


def candidates(labels,only):
    lookup=inputs()
    for group in labels:
        if group in ('v8h','v8h-pre-rsi'):
            b=DATA/group/'h4'/LEGACY
            rec={value:key for key,value in CASES.items()}
        else:
            b=OUT/group/LEGACY
            rec={r['id']:r['case'] for r in map(json.loads,(OUT/group/'items.jsonl').open())}
        for name,case in rec.items():
            if only and case not in only:continue
            video=b/'whitebox'/(name+'.mp4')
            if not video.is_file():continue
            yield group,name,case,Path(lookup[case]['video']),video


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('groups',nargs='+')
    ap.add_argument('--cases',nargs='+')
    a=ap.parse_args()
    cache={}
    jobs=list(candidates(a.groups,a.cases))
    jobs=[j for j in jobs if not (OUT/'metrics'/j[0]/j[1]/'visual.json').is_file()]
    if not jobs:sys.exit(0)
    net=model_setup()
    for label,name,case,source,video in jobs:
        folder=OUT/'metrics'/label/name
        folder.mkdir(parents=True,exist_ok=True)
        start=time.monotonic()
        try:
            v=metrics(source,video,folder,net,cache)
            v.update(case=case,id=name,stage=label,source_file=str(source),video=str(video),
                     timestamp=time.time(),seconds_elapsed=time.monotonic()-start)
            f=folder/'visual.json'
            tmp=f.with_suffix('.tmp')
            tmp.write_text(json.dumps(v,indent=2,allow_nan=False));tmp.replace(f)
            print(name,label,v['decision'],v['format_flags'],round(v.get('semantic',0),4),
                  round(v.get('spatial',0),4),round(time.monotonic()-start,1),flush=True)
        except Exception as err:
            print(label,name,'ERROR',type(err).__name__,str(err)[:290],flush=True)
