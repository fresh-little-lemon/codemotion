#!/usr/bin/env python3
"""Deterministic hard-cut detector for short clips (single-shot check, gate 0/selection).

For consecutive frames (downscaled to 160x90) computes
  h = 1 - correlation of HSV histograms (H 16 x S 8 bins)
  e = mean abs gray difference / 255
A frame is a cut when h > H_T and e > E_T and h is > 4x the median h of its +-12 frame neighbourhood (so steady fast
motion does not trigger). Prints JSONL {"id","cuts":[seconds...],"n_frames"} per input.

Usage: cutdet.py <out.jsonl> id=path [id=path ...]   or   cutdet.py <out.jsonl> --list file_with_id<TAB>path
"""
import json, sys
import cv2
import numpy as np

H_T, E_T = 0.35, 0.08


def cuts(path):
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    hs, es, prev_h, prev_g = [], [], None, None
    while True:
        ok, f = cap.read()
        if not ok:
            break
        f = cv2.resize(f, (160, 90), interpolation=cv2.INTER_AREA)
        hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
        hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if prev_h is not None:
            hs.append(1 - cv2.compareHist(prev_h, hist, cv2.HISTCMP_CORREL))
            es.append(float(np.mean(np.abs(g - prev_g))) / 255)
        prev_h, prev_g = hist, g
    cap.release()
    hs, es = np.array(hs), np.array(es)
    out = []
    for i in range(len(hs)):
        lo, hi = max(0, i - 12), min(len(hs), i + 13)
        nb = np.delete(hs[lo:hi], i - lo)
        med = float(np.median(nb)) if nb.size else 0.0
        if hs[i] > H_T and es[i] > E_T and hs[i] > 4 * max(med, 0.01):
            out.append(round((i + 1) / fps, 3))
    return out, len(hs) + 1


def main():
    outp = sys.argv[1]
    pairs = []
    if sys.argv[2] == "--list":
        for l in open(sys.argv[3]):
            if l.strip():
                i, p = l.rstrip("\n").split("\t"); pairs.append((i, p))
    else:
        pairs = [a.split("=", 1) for a in sys.argv[2:]]
    done = set()
    try:
        done = {json.loads(l)["id"] for l in open(outp)}
    except FileNotFoundError:
        pass
    with open(outp, "a") as f:
        for i, p in pairs:
            if i in done:
                continue
            try:
                c, n = cuts(p)
                f.write(json.dumps({"id": i, "cuts": c, "n_frames": n}) + "\n")
            except Exception as e:  # noqa: BLE001
                f.write(json.dumps({"id": i, "error": repr(e)[:200]}) + "\n")
            f.flush()


if __name__ == "__main__":
    main()
