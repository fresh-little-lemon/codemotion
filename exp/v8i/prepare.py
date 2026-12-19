"""Produce motion hints and one contact sheet. No model access to final scores or other runs."""
import argparse
import json
from pathlib import Path
import os
import time
from collections import defaultdict

import cv2
import numpy as np
from scipy.ndimage import median_filter, gaussian_filter1d
from scipy.optimize import linear_sum_assignment

from cases import HERE,ROOT,OUT,inputs
from wholebody import new_model,extract as rtmw

cv2.setNumThreads(1)


def head():
    # MakeHuman HM08. Only use the head and eye geometry, no source textures or person ID.
    source=ROOT/'env/v8i/extern/base.obj'
    v=[]; faces=[]; group=None
    assert 'released as CC0' in source.read_text()[:512]
    for s in source.read_text().splitlines():
        if s.startswith('v '): v.append([float(x) for x in s.split()[1:]])
        elif s.startswith('g '):group=s[2:]
        elif s.startswith('f ') and group=='body':
            ids=[int(x.split('/')[0])-1 for x in s.split()[1:]]
            if all(v[i][1]>5.82 and abs(v[i][0])<1.07 for i in ids):
                for j in range(2,len(ids)): faces.extend((ids[0],ids[j-1],ids[j]))
    use=sorted(set(faces)); ix={n:i for i,n in enumerate(use)}
    verts=((np.array(v)[use]-[0,7.12,.61])/2.65).round(5)
    assert len(use)>2000 and len(faces)%3==0
    folder=OUT/'assets';folder.mkdir(exist_ok=True)
    (folder/'head.json').write_text(json.dumps({'v':verts.ravel().tolist(),'f':[ix[n] for n in faces]},separators=(',',':')))


def associate(candidates, n, radius, gap):
    """Match tracklets by motion and body scale, suppress duplicate detections of one limb."""
    tracks=[]; last=[]
    for t, group in enumerate(candidates):
        keep=[]
        for k in sorted(group,key=lambda x:-x[2]):
            if all(np.linalg.norm(k[0]-a[0])>max(9,min(k[1],a[1])*.48) for a in keep):
                keep.append(k)
        active=[j for j,k in enumerate(last) if t-k<=gap]
        used=set()
        if active and keep:
            cost=np.full((len(active),len(keep)),1e4)
            for r,j in enumerate(active):
                prev=tracks[j][last[j]]
                for i,k in enumerate(keep):
                    d=np.linalg.norm(prev[0]-k[0])
                    size=abs(np.log(max(1,k[1])/max(1,prev[1])))
                    if d<radius*(1+.22*(t-last[j]-1)) and size<1.2:
                        cost[r,i]=d/radius+.34*size
            rows,cols=linear_sum_assignment(cost)
            for r,i in zip(rows,cols):
                if cost[r,i]>=1e4:continue
                j=active[r];tracks[j][t]=keep[i];last[j]=t;used.add(i)
        for i,k in enumerate(keep):
            if i in used:continue
            tracks.append({t:k});last.append(t)
    return sorted([a for a in tracks if len(a)>=min(8,n*.25)],key=lambda x:-len(x)*np.median([s[1] for s in x.values()]))


def smooth(data, n, fps):
    t=np.asarray(list(data))
    v=np.stack(list(data.values()))
    out=np.column_stack([np.interp(np.arange(n),t,z) for z in v.T])
    # Median rejects single-frame spikes. Do not smooth across a long occlusion.
    for part in np.split(t,np.where(np.diff(t)>max(3,.3*fps))[0]+1):
        if len(part)<2:continue
        s=slice(part.min(),part.max()+1)
        block=out[s]
        typical=median_filter(block,size=(3,1),mode='nearest')
        out[s]=gaussian_filter1d(typical,max(.52,fps*.033),axis=0,mode='nearest')
    return out.round(2)


def compact(track,n,fps,names):
    first=min(track);last=max(track)
    valid=np.zeros(n,dtype=bool)
    for t in track:
        valid[t]=True
    keys=np.where(valid)[0]
    spans=[]
    for part in np.split(keys,np.where(np.diff(keys)>max(3,.29*fps))[0]+1):
        spans.append([int(part[0]),int(part[-1])])
    row=dict(span=spans,begin=first,end=last,count=len(track))
    for j,key in enumerate(names):
        data={t:x[3][j] for t,x in track.items() if x[3][j] is not None}
        if len(data)>=max(4,len(track)*.1):
            values=smooth(data,n,fps)
            row[key]=values[first:last+1].tolist()
    row['size']=round(float(np.median([z[1]for z in track.values()])),1)
    return row


def tracks(raw,det,w,h,fps):
    n=len(raw);hands=[];people=[]
    for m,poses in zip(raw,det):
        hs=[];ps=[]
        for hand in m['hands']:
            pts=np.array(hand['xy'])[:,:2]
            palm=pts[[0,5,9,13,17]].mean(0)
            size=np.linalg.norm(pts[0]-pts[9])
            if size<5:continue
            hs.append((palm,size,20+hand['prob'],[pts[0],palm,pts[9],(pts[4]+pts[8])/2,pts[8],pts[17]]))
        for body in poses:
            pts=np.array(body['joints'])
            def xy(i,conf=2.45):
                return pts[i,:2] if pts[i,2]>=conf else None
            if min(pts[5,2],pts[6,2])>=2.45 and (pts[0,2]>3 or min(pts[11,2],pts[12,2])>3.5):
                center=pts[5:7,:2].mean(0)
                width=np.linalg.norm(pts[5,:2]-pts[6,:2])
                if width>w*.035:
                    ps.append((center,width,pts[[0,5,6],2].mean(),[xy(k)for k in [0,5,6,7,8,9,10,11,12,13,14,15,16]]))
            for idx in (91,112):
                wrist=xy(idx,2.4);mcp=xy(idx+9,2.45)
                if wrist is None or mcp is None:continue
                size=np.linalg.norm(wrist-mcp)
                if size<5 or size>w*.45: continue
                center=(wrist+mcp)*.5
                if any(np.linalg.norm(a[0]-center)<max(16,size*.85,a[1]*.75) for a in hs):continue
                pinch=(pts[idx+4,:2]+pts[idx+8,:2])*.5 if min(pts[idx+4,2],pts[idx+8,2])>=2.7 else None
                hs.append((center,size,pts[idx,2],[wrist,center,mcp,pinch,xy(idx+8),xy(idx+17)]))
        hands.append(hs)
        people.append(ps)
    out={}
    for prefix,cand,keys,dist in [('h',hands,'wrist palm middle pinch index little',.13),
                                  ('p',people,'nose ls rs le re lw rw lh rh lk rk lf rf',.13)]:
        tracks=associate(cand,n,w*dist,max(5,int(.33*fps)))
        for obj in tracks:
            tr=compact(obj,n,fps,keys.split())
            if tr['count']<min(n*.15,max(12,fps)) or tr['size']<6:continue
            out[prefix+str(1+sum(k.startswith(prefix)for k in out))]=tr
    return out


def timeline(video,count=8):
    c=cv2.VideoCapture(str(video),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    times=[];prev=None;diff=[];thumbs=[]
    while True:
        ok,frame=c.read()
        if not ok:break
        f=cv2.resize(frame,(104,60),interpolation=cv2.INTER_AREA)
        diff.append(0 if prev is None else np.mean(cv2.absdiff(prev,f)))
        prev=f
        thumbs.append(f)
    c.release()
    n=len(diff);diff=np.asarray(diff)
    if n<2: raise ValueError('reference contains no motion interval')
    # Balance coverage with high-change intervals. Always include both endpoints.
    budget=np.cumsum(np.sqrt(diff)+max(.5,np.sqrt(diff).mean()))
    frames=np.searchsorted(budget,np.linspace(budget[0],budget[-1],count)).clip(0,n-1)
    return np.unique(frames).tolist(),n


def sheet(video,indices,fps,dest):
    c=cv2.VideoCapture(str(video),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    images=[]
    for k in range(max(indices)+1):
        if k not in indices:c.grab();continue
        ok,img=c.read()
        if not ok:raise ValueError(k)
        h,w=img.shape[:2]
        r=min(420/w,260/h)
        thumb=cv2.resize(img,(round(r*w),round(r*h)),interpolation=cv2.INTER_AREA)
        frame=np.full((286,424,3),26,np.uint8)
        a=(424-thumb.shape[1])//2
        frame[24:24+thumb.shape[0],a:a+thumb.shape[1]]=thumb
        cv2.putText(frame,f'{k/fps:g}s  #{k}',(6,17),cv2.FONT_HERSHEY_SIMPLEX,.49,(240,240,236),1,cv2.LINE_AA)
        images.append(frame)
    c.release()
    while len(images)%3:images.append(np.zeros_like(images[-1]))
    if not cv2.imwrite(str(dest),np.vstack([np.hstack(images[i:i+3]) for i in range(0,len(images),3)])):
        raise OSError(dest)


def prepare(name,r):
    video=Path(r['video'])
    f=OUT/'rt'/(video.stem+'.json')
    m=OUT/'tracks'/f.name
    target=OUT/'prepared'/name
    target.mkdir(exist_ok=True,parents=True)
    if not f.exists():
        rtmw(new_model(ROOT.parents[1]/'public/models/rtmw'),video,f)
    if not m.exists():
        from landmarks import extract
        extract(video,m)
    det=json.loads(f.read_text()); raw=json.loads(m.read_text())
    ids,n=timeline(video,9)
    if not n==len(raw['frames'])==len(det['frames'])==r['frames']:
        raise ValueError('source timeline mismatch')
    fps=det['fps']
    w,h=r['width'],r['height']
    tr=tracks(raw['frames'],det['frames'],w,h,fps)
    meta={'width':w,'height':h,'fps':fps,'frames':n,'duration':r['duration_s'],'indices':ids,'tracks':tr}
    (target/'data.json').write_text(json.dumps(meta,separators=(',',':')))
    sheet(video,ids,fps,target/'ref.jpg')
    hints=[f"Native {w}x{h} px, {n} frames at {fps:.6g} fps. Times in seconds; x,y from top left. Confirm visible subjects in ref.jpg. Detector hints only, may be missing or swapped."]
    for key,t in tr.items():
        field='palm'if key[0]=='h'else 'nose'
        if field not in t:field='ls'
        if field not in t:continue
        at=[int(t['begin']+a*(t['end']-t['begin'])) for a in (.05,.5,.95)]
        samples=[tuple(map(round,t[field][i-t['begin']]))for i in at]
        hints.append(f"{key} {t['begin']/fps:.2f}-{t['end']/fps:.2f}s {field} {samples}; {'palm length'if key[0]=='h'else 'shoulder width'}~{t['size']:g}px; observed {t['count']}/{n}.")
    (target/'notes.txt').write_text('\n'.join(hints)+'\n')
    print(name,len(tr),'; '.join(hints[1:3]),flush=True)


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('cases',nargs='*')
    args=ap.parse_args()
    head()
    for name,r in inputs().items():
        if not args.cases or name in args.cases:
            prepare(name,r)
