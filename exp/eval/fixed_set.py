"""Run the H4 fixed set with the production Claude Code media2threejs harness."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DATA = ROOT.parents[1] / "public/dataset/lwm-test-cases/20261124"
V8C = ROOT / "exp/v8c"
LIBS = ROOT / "env/v8c/libs"
PORTS = {"qwen4-raw-mtp": 23141, "qwen4-v8b-mtp": 23142}
MODEL = "Qwen4-35B-A3B"
IMAGE = "codemotion:v8c-fps"
HOST = "172.17.0.1"
BODY = (" If the torso, shoulders or head are visible, add createLabBody and pass "
        "body.shoulder(side) as each hand's shoulder.")


def publish(path, body):
    if path.exists():
        if path.read_text() != body:
            raise ValueError(f"existing evaluation metadata differs: {path}")
    else:
        with path.open("x") as f:
            f.write(body)


def prepare():
    inputs = json.loads((DATA / "manifest.json").read_text())
    records = sorted(inputs["items"], key=lambda r: not r["priority"])
    paths = [Path(r["category"]) / Path(r["h800_1_path"]).name for r in records]
    if (len(set(paths)) != len(records) or len(records) != sum(inputs["counts"].values())
            or set(paths) != {x.relative_to(DATA) for x in DATA.glob("*/*.mp4")}):
        raise ValueError("fixed set differs from manifest")
    probe = """import concurrent.futures,json,subprocess,sys
def one(p):
    raw=subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries',
        'stream=duration,nb_frames,avg_frame_rate,width,height','-of','json',p])
    return json.loads(raw)['streams'][0]
with concurrent.futures.ThreadPoolExecutor(8) as pool:
    print(json.dumps(list(pool.map(one,json.load(sys.stdin)))))
"""
    info = json.loads(subprocess.check_output([
        "docker", "run", "--rm", "--pull=never", "--runtime=runc", "--network=none",
        "-i", "-v", f"{DATA}:/in:ro", "--entrypoint", "python3", IMAGE, "-c", probe],
        input=json.dumps(["/in/" + str(x) for x in paths]), text=True))
    items = []
    for rel, record, m in zip(paths, records, info, strict=True):
        duration = float(m["duration"])
        video = DATA / rel
        if not (video.stat().st_size == record["bytes"] and duration > 0 and int(m["nb_frames"]) > 0):
            raise ValueError(f"unexpected input {rel}")
        items.append(dict(id=rel.parent.name + "-" + rel.stem, video=str(video),
                          duration_s=duration, clip_start=0, clip_seconds=duration,
                          frames=int(m["nb_frames"]), fps=m["avg_frame_rate"],
                          width=m["width"], height=m["height"], bytes=record["bytes"],
                          body_instruction=BODY, priority=record["priority"]))
    publish(HERE / "_control/items.jsonl", "".join(json.dumps(i) + "\n" for i in items))
    print("cases", len(items), "frames", sum(i["frames"] for i in items),
          "seconds", round(sum(i["clip_seconds"] for i in items), 3))


def run(side, check=False):
    # v8g reuses v8c and v8d. Reuse its full wire compactor, without its
    # DeepInfer health probes, routing, rolling retention or batch controller.
    sys.path.insert(0, str(ROOT / "exp/v8g"))
    os.environ["PYTHONPATH"] = str(LIBS)
    os.environ.pop("CODEMOTION_STATE_DIR", None)
    from start import wire_watch, limits
    from whitebox_orchestrator import cli
    from whitebox_orchestrator.goal import render_goal
    from whitebox_orchestrator.layout import OutputLayout
    from whitebox_orchestrator.settings import RunSettings, ModelSettings

    class EvalLayout(OutputLayout):
        @property
        def root(self):
            return self.output_dir

    base = HERE / side
    base.mkdir(exist_ok=True)
    items = HERE / "_control/items.jsonl"
    rows = [json.loads(l) for l in items.read_text().splitlines()]
    names = [r["id"] for r in rows]
    assert len(names) == len(set(names)) == 35
    cfg = json.loads((V8C / "h4.json").read_text())
    assert cfg["image"] == IMAGE and cfg["scaffold"] == "claude_code" and cfg["effort"] == "ultracode"
    endpoint = f"http://{HOST}:{PORTS[side]}"
    model = dict(model_name=MODEL, anthropic_base_url=endpoint)
    limits(262144, 32000).apply(model, cfg)
    # The same video stays on one cache-owning DP rank across turns, on both sides.
    cfg["claude_env_by_item"] = {
        name: {"ANTHROPIC_CUSTOM_HEADERS": f"X-Data-Parallel-Rank: {i % 4}"}
        for i, name in enumerate(names)
    }
    cfg.update(items_file=str(items), goal_file=str(V8C / "goal.txt"),
               output_dir=str(base), model_file=str(base / "model.json"),
               concurrency=len(rows), max_concurrency=len(rows),
               completed_artifacts="keep", completed_keep_items=names)
    publish(base / "model.json", json.dumps(model, indent=2) + "\n")
    source = base / "config.json"
    publish(source, json.dumps(cfg, indent=2) + "\n")
    layout = EvalLayout(base, MODEL)
    template = (V8C / "goal.txt").read_text()
    goals = [render_goal(template, r, layout) for r in rows]
    settings = RunSettings.from_file(source)
    assert settings.concurrency == len(goals)
    assert ModelSettings.from_file(base / "model.json").endpoint() == endpoint
    print(side, len(names), endpoint, "goal chars", max(map(len, goals)), flush=True)
    if check:
        return
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with client.open(endpoint + "/v1/models", timeout=10) as res:
        models = json.load(res)["data"]
        assert any(r["id"] == MODEL and r["max_model_len"] == 262144 for r in models)
    name = (base / "server.name").read_text().strip()
    container = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]
    assert container["State"]["Running"] and container["Config"]["Labels"]["codemotion.eval"] == side
    args = container["Config"]["Cmd"]
    assert args[args.index("--model-path") + 1] == ("/model" if side == "qwen4-raw-mtp" else "/checkpoint")
    assert args[args.index("--speculative-algorithm") + 1] == "NEXTN"
    assert args[args.index("--speculative-draft-model-path") + 1] == "/model"
    assert "--enable-hierarchical-cache" in args
    for flag in ("--tp-size", "--attn-dp-size", "--ep-size"):
        assert args[args.index(flag) + 1] == "4"
    cli.OutputLayout = EvalLayout
    with wire_watch(base, names):
        raise SystemExit(cli.main(["--config", str(source)]))


if __name__ == "__main__":
    os.umask(0o077)
    if socket.gethostname().lower() != "gpu05-h05-3u-1a":
        raise SystemExit("requires the H4 image and fixed-set mount")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "check", "run"])
    parser.add_argument("side", choices=list(PORTS), nargs="?")
    args = parser.parse_args()
    (HERE / "_control").mkdir(exist_ok=True)
    if args.action == "prepare":
        prepare()
    elif args.action == "check":
        for side in PORTS:
            run(side, check=True)
    elif args.side:
        run(args.side)
    else:
        parser.error("run requires a side")
