from pathlib import Path
import subprocess as sp, json, random, concurrent.futures

e = Path(__file__).resolve().parent
root = e.parents[1]
dataset = Path(
    "/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800/selected"
)
config = json.loads((e.parent / "v8c/h4.json").read_text())
dirs = sorted(dataset.glob("shard-*"))
rng = random.Random(121616)
previous = {
    json.loads(line)["lwm_clip_id"]
    for f in (root/"data/deepseek-v41-flash-1214/v8b").glob("h*/items.jsonl")
    for line in f.read_text().splitlines()
}
assert len(previous)==3000
files=[]
seen=set(previous)
rng.shuffle(dirs)
for d in dirs:
    pool=[f for f in sorted(d.glob("*.mp4")) if f.stem not in seen]
    if pool:
        f=rng.choice(pool)
        files.append(f)
        seen.add(f.stem)
    if len(files)==3000:
        break
assert len(files)==3000
probe = """import json,sys,subprocess,concurrent.futures
def get(p):
 a=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=duration,nb_frames,avg_frame_rate','-of','json',p]))['streams'][0]
 return a
with concurrent.futures.ThreadPoolExecutor(12) as pool:print(json.dumps(list(pool.map(get,json.load(sys.stdin)))))
"""
meta = json.loads(
    sp.check_output(
        [
            "docker",
            "run",
            "-i",
            "--rm",
            "--network",
            "none",
            "-e",
            "OPENBLAS_NUM_THREADS=1",
            "-v",
            str(dataset) + ":/in:ro",
            "--entrypoint",
            "python3",
            config["image"],
            "-c",
            probe,
        ],
        input=json.dumps(["/in/" + str(p.relative_to(dataset)) for p in files]),
        text=True,
    )
)
# Pair similar lengths and frame counts, randomize direction and pair order.
pairs=sorted(zip(files,meta),key=lambda pair:(float(pair[1]["duration"]),int(pair[1]["nb_frames"])))
groups=[pairs[i:i+2] for i in range(0,len(pairs),2)]
for pair in groups:
    rng.shuffle(pair)
rng.shuffle(groups)
for i, h in enumerate(["h4", "h5"]):
    out = root / "data/deepseek-v41-flash-1214/v8d" / h
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for p, m in (pair[i] for pair in groups):
        t = float(m["duration"])
        rows.append(
            dict(
                id="v8d_" + p.stem[:20],
                video=str(p),
                duration_s=t,
                clip_start=0,
                clip_seconds=t,
                frames=int(m["nb_frames"]),
                fps=m["avg_frame_rate"],
                body_instruction=" If the torso, shoulders or head are visible, add createLabBody and pass body.shoulder(side) as each hand's shoulder.",
                lwm_clip_id=p.stem,
                bytes=p.stat().st_size,
            )
        )
    target=out/"items.jsonl"
    with target.open("x") as f:
        f.writelines(json.dumps(x)+"\n" for x in rows)
    print(h,len(rows),sum(x["clip_seconds"] for x in rows),sum(x["frames"] for x in rows))
