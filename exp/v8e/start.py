"""Independent 131072-token production run on the same paired clips as v8d."""

import argparse, json, os, subprocess, sys, time, urllib.request
from pathlib import Path

root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(root / "exp/v8d"))
from launch import run_host, runner, host, data, model_path

out = data / "v8e"
os.environ["PYTHONPATH"] = str(root / "env/v8c/libs")


def prepare():
    seen = set()
    for h in ["h4", "h5"]:
        target = out / h / "items.jsonl"
        target.parent.mkdir(exist_ok=True, parents=True)
        rows = []
        for line in (data / "v8d" / h / "items.jsonl").read_text().splitlines():
            r = json.loads(line)
            assert r["id"].startswith("v8d_") and r["lwm_clip_id"] not in seen
            seen.add(r["lwm_clip_id"])
            r["id"] = "v8e_" + r["id"][4:]
            rows.append(json.dumps(r) + "\n")
        assert len(rows) == 1500
        if target.exists():
            assert target.read_text() == "".join(rows)
        else:
            with target.open("x") as f:
                f.writelines(rows)
    print(len(seen), "distinct clips", flush=True)


def wait_ready():
    while True:
        try:
            with urllib.request.urlopen("http://127.0.0.1:9010/health", timeout=4) as f:
                if json.load(f)["ready_ranks"] != 8:
                    raise ValueError("loading")
            with urllib.request.urlopen("http://127.0.0.1:18105/docs", timeout=4) as f:
                if f.status == 200:
                    break
        except (OSError, KeyError, ValueError):
            time.sleep(4)
    name = "deepinfer-1214" + ("-h5" if host == "h5" else "") + "-client"
    args = json.loads(
        subprocess.check_output(["docker", "inspect", "--format", "{{json .Config.Cmd}}", name])
    )
    assert args[args.index("--max-model-len") + 1] == "131072"
    assert args[args.index("--hicache-size-gb") + 1] == "128"


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=("prepare", "watch", "plan", "run"))
    a = p.parse_args()
    if a.action == "prepare":
        prepare()
    elif a.action == "watch":
        assert host == "h4"
        dirs = [out / h / model_path for h in ("h4", "h5")]
        for d in dirs:
            d.mkdir(parents=True, exist_ok=True)
        os.execv(
            sys.executable, [sys.executable, "-Bu", str(runner / "wire.py"), "watch", *map(str, dirs)]
        )
    else:
        if a.action == "run":
            wait_ready()
        run_host(out, 131072, 32000, a.action == "plan")
