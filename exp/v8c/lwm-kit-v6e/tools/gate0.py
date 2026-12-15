#!/usr/bin/env python3
"""Gate 0 (engineering) for one whitebox workspace. Runs inside the scaffold image (docker), no network.

Checks, in order (a failure is recorded, later checks still run where possible):
  rerender   copy project/scene to a clean dir (node_modules -> /opt/npmdeps), whitebox-render it again at the same fps
             and size, compare with the delivered whitebox.mp4 frame by frame (PSNR). The scene must reproduce.
  timing     delivered video duration vs the reference clip (|diff| <= 0.25 s)
  motion     not static: mean abs frame difference over the clip; not empty: foreground fraction of frames
  hands      check_hands.py (hands built from primitives / robots)
  text       no 2D text in scene code (TextGeometry, CanvasTexture fillText, HTML overlays, Sprite text)
  kit        the scene exposes window.__LWM_STATE__ (lwm-kit installed) -- reported, required from goal v3 on

Usage (in container): python3 gate0.py --ws /ws --ref /ref.mp4 --out /out/<id>.json [--no-rerender]
"""
import argparse, json, os, re, shutil, subprocess, sys, tempfile, time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
TEXT_PAT = re.compile(r"\b(TextGeometry|TextBufferGeometry|FontLoader|CSS2DRenderer|CSS3DRenderer|CSS2DObject|troika|fillText|strokeText)\b")


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                          "stream=width,height,nb_read_frames,r_frame_rate:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True)
    j = json.loads(out.stdout or "{}")
    s = (j.get("streams") or [{}])[0]
    num, den = (s.get("r_frame_rate") or "0/1").split("/")
    return {"w": s.get("width"), "h": s.get("height"), "frames": int(s.get("nb_read_frames") or 0),
            "fps": float(num) / float(den or 1), "dur": float((j.get("format") or {}).get("duration") or 0)}


def frames(path, w=320, h=180, step=1):
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vf", f"scale={w}:{h}", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, np.uint8)
    n = a.size // (w * h)
    return a[: n * w * h].reshape(n, h, w)[::step].astype(np.float32)


def psnr(a, b):
    mse = float(np.mean((a - b) ** 2))
    return 99.0 if mse < 1e-6 else 10 * np.log10(255.0 ** 2 / mse)


def rerender(scene: Path, ref: Path, delivered: Path, info: dict, tmp: Path) -> dict:
    work = tmp / "scene"
    shutil.copytree(scene, work, ignore=shutil.ignore_patterns("node_modules", "dist", ".vite"))
    (work / "node_modules").symlink_to("/opt/npmdeps/node_modules")
    out = tmp / "rerender.mp4"
    t0 = time.time()
    r = subprocess.run(["whitebox-render", "run", "--scene", str(work), "--reference", str(ref), "--out", str(out),
                        "--fps", f"{info['fps']:.6g}", "--width", str(info["w"]), "--height", str(info["h"]),
                        "--workers", os.environ.get("GATE0_WORKERS", "4")],
                       capture_output=True, text=True, timeout=3600)
    res = {"seconds": round(time.time() - t0, 1), "exit": r.returncode}
    if r.returncode != 0 or not out.exists():
        res.update(ok=False, error=(r.stderr or r.stdout)[-600:])
        return res
    a, b = frames(delivered), frames(out)
    n = min(len(a), len(b))
    res["frames"] = [len(a), len(b)]
    if n == 0 or abs(len(a) - len(b)) > 1:
        res.update(ok=False, error="frame count differs")
        return res
    p = [psnr(a[i], b[i]) for i in range(n)]
    res.update(psnr_min=round(float(min(p)), 2), psnr_mean=round(float(np.mean(p)), 2), ok=bool(min(p) >= 35.0))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ws", required=True, help="item workspace (contains project/)")
    ap.add_argument("--ref", required=True, help="reference clip")
    ap.add_argument("--whitebox", help="delivered whitebox.mp4 (default: published copy next to workspace)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-rerender", action="store_true")
    a = ap.parse_args()
    ws = Path(a.ws)
    scene = ws / "project" / "scene"
    wb = Path(a.whitebox)
    res = {"ws": str(ws), "checks": {}}
    C = res["checks"]

    info = probe(wb)
    ref = probe(Path(a.ref))
    C["timing"] = {"wb_dur": round(info["dur"], 3), "ref_dur": round(ref["dur"], 3),
                   "ok": abs(info["dur"] - ref["dur"]) <= 0.25 and info["frames"] > 0}

    f = frames(wb, 160, 90)
    if len(f):
        diff = float(np.mean(np.abs(np.diff(f, axis=0)))) if len(f) > 1 else 0.0
        bg = np.median(f, axis=0)
        span = float(np.mean(np.abs(f[-1] - f[0])))
        std = float(np.mean(f.std(axis=(1, 2))))
        C["motion"] = {"mean_abs_diff": round(diff, 3), "first_last_diff": round(span, 2), "frame_std": round(std, 2),
                       "ok": bool((diff > 0.05 or span > 1.0) and std > 4.0)}
    else:
        C["motion"] = {"ok": False, "error": "no frames"}

    src = scene / "src"
    hc = subprocess.run([sys.executable, str(HERE / "check_hands.py"), str(src)], capture_output=True, text=True)
    try:
        C["hands"] = json.loads(hc.stdout.strip().splitlines()[-1])
    except Exception:
        C["hands"] = {"ok": False, "error": hc.stderr[-300:]}

    hits = []
    for p in sorted(src.rglob("*.ts")) + sorted(src.rglob("*.js")):
        if "node_modules" in p.parts:
            continue
        t = p.read_text(errors="ignore")
        for m in TEXT_PAT.finditer(t):
            hits.append(f"{p.relative_to(src)}:{t.count(chr(10), 0, m.start()) + 1}:{m.group(0)}")
    C["text"] = {"hits": hits[:20], "ok": not hits}

    kit_src = " ".join(p.read_text(errors="ignore") for p in src.rglob("*.ts") if "node_modules" not in p.parts)
    C["kit"] = {"installLwmState": "installLwmState(" in kit_src, "registerEntity_calls": kit_src.count("registerEntity(")}

    if not a.no_rerender:
        with tempfile.TemporaryDirectory() as tmp:
            try:
                C["rerender"] = rerender(scene, Path(a.ref), wb, info, Path(tmp))
            except Exception as e:  # noqa: BLE001
                C["rerender"] = {"ok": False, "error": repr(e)[:300]}

    required = ["timing", "motion", "hands", "text"] + ([] if a.no_rerender else ["rerender"])
    res["ok"] = bool(all(C[k].get("ok") for k in required))
    res["failed"] = [k for k in required if not C[k].get("ok")]
    Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps({"ok": res["ok"], "failed": res["failed"]}))


if __name__ == "__main__":
    main()
