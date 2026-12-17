"""One deterministic real clip per distinct shard on H4. Never overwrite a manifest."""

import json
import os
from pathlib import Path
import random
import socket
import subprocess

root = Path(__file__).resolve().parents[2]
data = root / "data/deepseek-v41-flash-1214"
dataset = Path(
    "/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800/selected"
)
out = data / "v8g/h4"
manifest = out / "items.jsonl"
model = Path("claude_code/deepseek-v4.1-flash")
image = "codemotion:v8c-fps"


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def prior():
    # v8c checks use v8b IDs. v8e used the two v8d lists in their entirety.
    previous = records(data / "v8a" / model / "meta/manifest.jsonl")
    for batch in ("v8b", "v8d", "v8e"):
        for host in ("h4", "h5"):
            previous.extend(records(data / batch / host / "items.jsonl"))
    previous.extend(records(data / "v8f/h4/items.jsonl"))
    return {x["lwm_clip_id"] for x in previous}


def validate(rows, *, cycle=False):
    count = len(rows)
    if not 0 < count <= 1500 or (not cycle and count != 1500):
        raise ValueError("expected a complete trial list")
    if count != len({r["id"] for r in rows}) or count != len({r["lwm_clip_id"] for r in rows}):
        raise ValueError("duplicate input clip")
    if not cycle and len({Path(r["video"]).parent for r in rows}) != count:
        raise ValueError("initial batch must use distinct shards")
    assert prior().isdisjoint(r["lwm_clip_id"] for r in rows)
    assert all(
        r["id"] == "v8g_" + r["lwm_clip_id"][:20]
        and Path(r["video"]).parent.parent == dataset
        and Path(r["video"]).stem == r["lwm_clip_id"]
        and Path(r["video"]).is_file()
        and Path(r["video"]).stat().st_size == r["bytes"] > 0
        and r["frames"] > 0
        and r["clip_start"] == 0
        and r["clip_seconds"] == r["duration_s"] > 0
        for r in rows
    )
    print(
        len(rows),
        "new clips",
        round(sum(x["clip_seconds"] for x in rows), 3),
        "seconds",
        sum(x["frames"] for x in rows),
        "frames",
        flush=True,
    )


def prepare():
    os.umask(0o077)
    assert socket.gethostname().lower() == "gpu05-h05-3u-1a"
    if manifest.exists():
        validate(records(manifest))
        return
    out.mkdir(parents=True, exist_ok=True)
    seen = prior()
    rng = random.Random(20261218)
    dirs = sorted(dataset.glob("shard-*"))
    rng.shuffle(dirs)
    files = []
    for d in dirs:
        pool = [f for f in sorted(d.glob("*.mp4")) if f.stem not in seen]
        if pool:
            f = rng.choice(pool)
            files.append(f)
            seen.add(f.stem)
        if len(files) == 1500:
            break
    assert len(files) == 1500
    write_manifest(files, manifest)


def write_manifest(files, manifest, *, cycle=False):
    probe = """import json,sys,subprocess,concurrent.futures
def get(p):
 return json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=duration,nb_frames,avg_frame_rate','-of','json',p]))['streams'][0]
with concurrent.futures.ThreadPoolExecutor(8) as pool:print(json.dumps(list(pool.map(get,json.load(sys.stdin)))))
"""
    meta = json.loads(
        subprocess.check_output(
            [
                "docker",
                "run",
                "--rm",
                "-i",
                "--pull=never",
                "--runtime=runc",
                "--network",
                "none",
                "-e",
                "OPENBLAS_NUM_THREADS=1",
                "-v",
                str(dataset) + ":/in:ro",
                "--entrypoint",
                "python3",
                image,
                "-c",
                probe,
            ],
            input=json.dumps(["/in/" + str(p.relative_to(dataset)) for p in files]),
            text=True,
        )
    )
    rows = []
    for p, m in zip(files, meta, strict=True):
        duration = float(m["duration"])
        rows.append(
            dict(
                id="v8g_" + p.stem[:20],
                video=str(p),
                duration_s=duration,
                clip_start=0,
                clip_seconds=duration,
                frames=int(m["nb_frames"]),
                fps=m["avg_frame_rate"],
                body_instruction=" If the torso, shoulders or head are visible, add createLabBody and pass body.shoulder(side) as each hand's shoulder.",
                lwm_clip_id=p.stem,
                bytes=p.stat().st_size,
            )
        )
    validate(rows, cycle=cycle)
    # Publish a complete file or leave the first writer's manifest intact.
    tmp = manifest.with_name(f".items-{os.getpid()}.tmp")
    with tmp.open("x") as f:
        f.writelines(json.dumps(x) + "\n" for x in rows)
    os.link(tmp, manifest)
    tmp.unlink()


if __name__ == "__main__":
    prepare()
