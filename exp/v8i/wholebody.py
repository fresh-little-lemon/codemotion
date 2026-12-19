"""OCclusion fallback on CPU: RTMW + human detector, per-frame COCO WholeBody keypoints."""
import os
os.environ.setdefault('OMP_NUM_THREADS', '1')
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import argparse
import json
from pathlib import Path
import time
from threading import Lock

import numpy as np
import onnxruntime as ort
import cv2
from rtmlib import Wholebody

MODELS = Path('/data/data1/lwm_workspace/public/models/rtmw')
_session_lock = Lock()


def new_model(path, threads=3):
    # rtmlib 0.0.16 does not expose ONNX thread pools. Set the pool only while
    # constructing this worker's two CPU sessions, never for other applications.
    init = ort.InferenceSession
    def cpu_session(*args, **kwargs):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry('session.intra_op.allow_spinning','0')
        return init(*args,sess_options=opts,**kwargs)
    with _session_lock:
        init=ort.InferenceSession
        ort.InferenceSession=cpu_session
        try:
            return Wholebody(det=str(path/'det.onnx'),pose=str(path/'rtmw.onnx'),
                             det_input_size=(640,640), pose_input_size=(288,384),
                             backend='onnxruntime',device='cpu',mode='performance')
        finally:
            ort.InferenceSession=init


def extract(net, source, target):
    c=cv2.VideoCapture(str(source),cv2.CAP_FFMPEG,[cv2.CAP_PROP_N_THREADS,1])
    w,h,fps=[c.get(i) for i in (3,4,5)]
    frames=[]
    start=time.monotonic()
    while True:
        ok, frame=c.read()
        if not ok:
            break
        boxes=net.det_model(frame)
        row=[]
        if len(boxes):
            xy,conf=net.pose_model(frame,bboxes=boxes)
            for bb,q,prob in zip(boxes,xy,conf):
                row.append({'box':np.rint(bb[:4]).astype(int).tolist(),
                    'joints':np.column_stack((q,prob)).astype(float).round(3).tolist()})
        frames.append(row)
    if len(frames)!=round(c.get(7)) or not frames:
        raise ValueError('decoder count mismatch')
    c.release()
    target.parent.mkdir(exist_ok=True,parents=True)
    tmp=target.with_suffix('.partial')
    tmp.write_text(json.dumps(dict(width=w,height=h,fps=fps,frames=frames),separators=(',',':')))
    tmp.replace(target)
    print(source.name,len(frames),np.bincount(list(map(len,frames))).tolist(),round(time.monotonic()-start,1),flush=True)


if __name__=='__main__':
    cv2.setNumThreads(1)
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('sources',type=Path,nargs='+')
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--models',type=Path,default=MODELS)
    ap.add_argument('--threads',type=int,default=3)
    a=ap.parse_args()
    net=new_model(a.models,a.threads)
    for src in a.sources:
        extract(net,src,a.out/(src.stem+'.json'))
