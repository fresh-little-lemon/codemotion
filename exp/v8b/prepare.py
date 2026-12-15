from pathlib import Path
import subprocess as sp, json, random, concurrent.futures

e = Path(__file__).resolve().parent
root = e.parents[1]
dataset = Path(
    "/data/data1/lwm_workspace/public/dataset/lwm-video-curated-20261215T180552+0800/selected"
)
config = json.loads((e.parent / "v8a/run.json").read_text())
dirs = sorted(dataset.glob("shard-*"))
rng = random.Random(121415)
files = [rng.choice(sorted(d.glob("*.mp4"))) for d in rng.sample(dirs, 512)]
assert len(set(p.stem for p in files)) == 512
unused = [d for d in dirs if d not in {p.parent for p in files}]
files.extend(rng.choice(sorted(d.glob("*.mp4"))) for d in rng.sample(unused, 2488))
assert len(set(p.stem for p in files)) == 3000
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
for i, h in enumerate(["h4", "h5"]):
    out = root / "data/deepseek-v41-flash-1214/v8b" / h
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    for p, m in list(zip(files, meta))[i::2]:
        t = float(m["duration"])
        rows.append(
            dict(
                id="v8b_" + p.stem[:20],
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
    assert not (out / "items.jsonl").exists() or rows[:256] == [
        json.loads(l) for l in (out / "items.jsonl").read_text().splitlines()[:256]
    ]
    (out / "items.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
    config.update(
        items_file=str(out / "items.jsonl"),
        output_dir=str(out),
        concurrency=256,
        max_concurrency=256,
        launch_interval_s=0.6,
        claude_env={
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "CAPTURE_RETAIN_EXCHANGES": "8",
        },
    )
    (e / (h + ".json")).write_text(json.dumps(config, indent=2))
    print(h, len(rows), sum(x["clip_seconds"] for x in rows))
