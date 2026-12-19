"""Run the H4 trial with Claude Code, explicit DeepSeek non-thinking and full capture."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import urllib.request

from sample import COUNT, ITEMS, OUT, ROOT

sys.path.insert(0, str(ROOT / "exp/v8g"))
from start import PORTS, gateway_map, limits, route_captures, wire_watch
from whitebox_orchestrator import cli
from whitebox_orchestrator.goal import render_goal
from whitebox_orchestrator.layout import OutputLayout
from whitebox_orchestrator.settings import RunSettings

RUNNER = ROOT / "exp/v8c"
DISABLED = {"MAX_THINKING_TOKENS": "0", "CLAUDE_CODE_EXTRA_BODY": '{"thinking":{"type":"disabled"}}'}


def configure(rows, folder=OUT):
    cfg = json.loads((RUNNER / "h4.json").read_text())
    model = json.loads((RUNNER / "model.json").read_text())
    model["anthropic_base_url"] = f"http://172.17.0.1:{PORTS[0]}"
    limits(262144, 32000).apply(model, cfg)
    cfg["claude_env"].update(DISABLED, CAPTURE_RETAIN_EXCHANGES="0")
    cfg.update(items_file=str(folder / "items.jsonl"), goal_file=str(RUNNER / "goal.txt"), output_dir=str(folder),
               model_file=str(folder / "model.json"), completed_artifacts="keep",
               concurrency=256, max_concurrency=256)
    layout = OutputLayout(folder, model["model_name"])
    template = Path(cfg["goal_file"]).read_text()
    for row in rows:
        render_goal(template, row, layout)
        if Path(row["video"]).stat().st_size != row["bytes"]:
            raise ValueError(row["id"])
    for filename, doc in (("model.json", model), ("config.json", cfg), ("routes.json", gateway_map(rows))):
        path = folder / filename
        if path.exists() and json.loads(path.read_text()) != doc:
            raise ValueError(f"refusing to change existing {path}")
        if not path.exists():
            path.write_text(json.dumps(doc, indent=2) + "\n")
    RunSettings.from_file(folder / "config.json")
    layout.root.mkdir(parents=True, exist_ok=True)
    return layout.root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "run"])
    parser.add_argument("--arm", choices=["base", "pre-rsi"], default="base")
    args = parser.parse_args()
    if socket.gethostname().lower() != "gpu05-h05-3u-1a":
        raise SystemExit("Run on H4")
    os.umask(0o077)
    os.environ["PYTHONPATH"] = str(ROOT / "env/v8c/libs")
    os.environ.pop("CODEMOTION_STATE_DIR", None)
    rows = [json.loads(line) for line in ITEMS.read_text().splitlines()]
    ids = [row["id"] for row in rows]
    if len(rows) != COUNT or len(set(ids)) != COUNT:
        raise ValueError("unexpected sample size")
    folder = OUT
    if args.arm == "pre-rsi":
        folder = OUT.parents[1] / "v8h-pre-rsi/h4"
        folder.mkdir(parents=True, exist_ok=True)
        for filename in ("items.jsonl", "split.json", "held-out.jsonl"):
            target = folder / filename
            if target.exists():
                if target.read_bytes() != (OUT / filename).read_bytes():
                    raise RuntimeError(f"changed sample: {filename}")
            else:
                with target.open("xb") as stream:
                    stream.write((OUT / filename).read_bytes())
    root = configure(rows, folder)
    service = json.loads(subprocess.check_output(["docker","inspect","deepinfer-1214-client"]))[0]
    expected = "1278a0b82734" if args.arm == "pre-rsi" else "e6f409ae7716"
    if not service["Image"].startswith("sha256:" + expected):
        raise RuntimeError("unexpected engine image for comparison")
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open("http://127.0.0.1:9010/health", timeout=5) as f:
        health = json.load(f)
    if health["ready_ranks"] != 8:
        raise RuntimeError(health)
    for port in PORTS:
        with direct.open(f"http://172.17.0.1:{port}/docs", timeout=5) as f:
            f.read(1)
    image = subprocess.check_output(["docker", "image", "inspect", "-f", "{{.Id}}",
                                     "codemotion:v8c-fps"], text=True).strip()
    if not image.startswith("sha256:b21319a21a9b"):
        raise ValueError("Claude Code image changed, recheck the Messages request first")
    print(json.dumps(dict(health=health, image=image, batch=len(rows), ports=PORTS,
                          root=str(root), thinking=DISABLED)), flush=True)
    if args.action == "run":
        route_captures(gateway_map(rows))
        with wire_watch(root, ids):
            return cli.main(["--config", str(folder / "config.json")])


if __name__ == "__main__":
    raise SystemExit(main())
