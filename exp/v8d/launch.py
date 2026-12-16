"""Start a fresh v8d host, or the shared capture compressor on H4."""
import argparse
from pathlib import Path
import json
import os
import socket
import sqlite3
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
data = root / "data" / "deepseek-v41-flash-1214"
runner = root / "exp/v8c"
out = data / "v8d"
host = {"gpu05-h05-3u-1a": "h4", "gpu06-h07-3u-1a": "h5"}[socket.gethostname().lower()]
model_path = Path("claude_code/deepseek-v4.1-flash")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["plan", "watch", "run", "drained"])
    a = p.parse_args()
    os.environ["PYTHONPATH"] = str(root / "env/v8c/libs")
    state = Path.home() / ".local/state/codemotion"
    db = (state / "v8b/h5" if host=="h5" else data / "v8b/h4" / model_path) / "batch_state.sqlite3"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as c:
        groups = dict(c.execute("SELECT state,count(*) FROM tasks GROUP BY state"))
    print(host, "previous", groups, flush=True)
    if a.action != "plan":
        if sum(groups.values())!=1500 or sum(groups.get(k,0) for k in ("succeeded","resumable","failed"))!=1500:
            raise SystemExit("v8b is still running")
        if subprocess.check_output(["docker","ps","-q","--filter","name=v8b_"]).strip():
            raise SystemExit("live v8b containers remain")
    if a.action=="drained":
        return
    if a.action=="watch":
        if host != "h4":
            raise SystemExit("run the shared compressor on the local filesystem of H4")
        paths = [out/h/model_path for h in ("h4","h5")]
        for directory in paths:
            directory.mkdir(exist_ok=True, parents=True)
        os.execv(sys.executable, [sys.executable, "-Bu", str(runner/"wire.py"), "watch", *map(str,paths)])

    ids = set()
    for batch in ["v8b","v8d"]:
        clips = set()
        for h in ["h4","h5"]:
            items = (data / batch / h / "items.jsonl").read_text().splitlines()
            assert len(items) == 1500
            for row in map(json.loads, items):
                assert row["id"] not in ids and row["id"].startswith(batch + "_")
                ids.add(row["id"])
                clips.add(row["lwm_clip_id"])
        assert len(clips)==3000
        if batch=="v8b":
            old=clips
        else:
            assert clips.isdisjoint(old)

    args = [sys.executable, "-Bu", str(runner/"run_batch.py"),
            "--items", str(out/host/"items.jsonl"), "--output", str(out/host),
            "--storage", "external", "--concurrency", "256", "--image", "codemotion:v8c-fps"]
    if host == "h5":
        args.extend(["--state-dir", str(state/"v8d")])
    if a.action=="plan":
        args.append("--plan")
    os.execv(sys.executable, args)

if __name__ == "__main__":
    main()
