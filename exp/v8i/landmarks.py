"""Extract all-frame MediaPipe skeleton and hand landmarks in native image space on CPU."""
import argparse
import json
import os
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import vision

DEFAULT = Path('/data/data1/lwm_workspace/public/models/mediapipe')


def points(row, w, h):
    def score(p):
        return min(x for x in [p.visibility, p.presence, 1.] if x is not None)
    return [[round(p.x*w, 2), round(p.y*h, 2), round(p.z*w, 3), round(score(p), 3)] for p in row]


def extract(video, dst, weights=DEFAULT, heavy=False):
    cap = cv2.VideoCapture(str(video), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 1])
    if not cap.isOpened():
        raise ValueError(video)
    fps = cap.get(cv2.CAP_PROP_FPS)
    w, h = (int(cap.get(i)) for i in (3,4))
    def options(model):
        return mp.tasks.BaseOptions(model_asset_path=str(weights / (model + '.task')),
                                    delegate=mp.tasks.BaseOptions.Delegate.CPU)
    pose_cfg = vision.PoseLandmarkerOptions(base_options=options('pose_landmarker_heavy' if heavy else 'pose_landmarker_full'),
        running_mode=vision.RunningMode.VIDEO, num_poses=4, min_pose_detection_confidence=.43,
        min_pose_presence_confidence=.45, min_tracking_confidence=.5)
    hc = vision.HandLandmarkerOptions(base_options=options('hand_landmarker'),
        running_mode=vision.RunningMode.VIDEO, num_hands=6, min_hand_detection_confidence=.36,
        min_hand_presence_confidence=.42, min_tracking_confidence=.46)
    frames = []
    with vision.HandLandmarker.create_from_options(hc) as hands, vision.PoseLandmarker.create_from_options(pose_cfg) as poses:
        while True:
            ok, img = cap.read()
            if not ok:
                break
            time = round(1000*len(frames)/fps)
            frame = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(img,cv2.COLOR_BGR2RGB))
            hs, ps = hands.detect_for_video(frame,time), poses.detect_for_video(frame,time)
            hand = []
            for xy, world, cat in zip(hs.hand_landmarks, hs.hand_world_landmarks, hs.handedness):
                # MediaPipe labels are for a mirror (selfie) stream; keep the score and let
                # body association or an explicit action override settle uncertain sides.
                hand.append(dict(xy=points(xy,w,h), xyz=points(world,1,1),
                                 label='right' if cat[0].category_name == 'Left' else 'left',
                                 prob=round(float(cat[0].score),4)))
            body = [dict(xy=points(xy,w,h), xyz=points(world,1,1)) for xy,world in zip(ps.pose_landmarks,ps.pose_world_landmarks)]
            frames.append(dict(hands=hand,bodies=body))
    if not frames or len(frames)!=round(cap.get(cv2.CAP_PROP_FRAME_COUNT)):
        raise ValueError(('incomplete decode',video,len(frames)))
    cap.release()
    data = dict(width=w,height=h,fps=fps,frames=frames)
    dst.parent.mkdir(exist_ok=True,parents=True)
    tmp=dst.with_suffix('.tmp')
    tmp.write_text(json.dumps(data,separators=(',',':')))
    tmp.replace(dst)
    print(video.name, len(frames), {k:np.bincount([len(f[k]) for f in frames]).tolist() for k in ('hands','bodies')},flush=True)


if __name__ == '__main__':
    cv2.setNumThreads(1)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video',type=Path,nargs='+')
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--models',type=Path,default=DEFAULT)
    parser.add_argument('--heavy',action='store_true')
    a=parser.parse_args()
    for path in a.video:
        extract(path,a.out/(path.stem+'.json'),a.models,a.heavy)
