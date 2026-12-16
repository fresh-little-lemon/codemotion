"""Run the native v8c harness at full concurrency. Limit retention only for this batch."""
import argparse
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

from prepare import out, model, image, manifest, records, root, validate

if socket.gethostname().lower() != "gpu05-h05-3u-1a":
    raise SystemExit("v8f runs on H4 only")
os.umask(0o077)
runner = root / "exp/v8c"
sys.path[:0] = [str(root / "exp/v8d"), str(runner), str(root / "env/v8c/libs")]
os.environ["PYTHONPATH"] = str(root / "env/v8c/libs")
os.environ.pop("CODEMOTION_STATE_DIR", None)
from context_limits import limits


def ready():
    with urllib.request.urlopen("http://127.0.0.1:9010/health", timeout=5) as f:
        assert json.load(f)["ready_ranks"] == 8
    with urllib.request.urlopen("http://127.0.0.1:18105/docs", timeout=5) as f:
        assert f.status == 200
    cmd = json.loads(subprocess.check_output(
        ["docker", "inspect", "-f", "{{json .Config.Cmd}}", "deepinfer-1214-client"]))
    assert cmd[cmd.index("--max-model-len")+1] == "262144"
    assert cmd[cmd.index("--hicache-size-gb")+1] == "128"
    subprocess.run(["docker", "image", "inspect", image], check=True, stdout=subprocess.DEVNULL)


def watch(keep):
    # Never touch another batch's trace or race the rolling sidecar policy.
    import wire
    base = out / model
    base.mkdir(parents=True, exist_ok=True)
    seen = {}
    with (base / ".wire.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            count = 0
            for name in keep:
                p = base / "trace" / name / (name+".jsonl")
                if not p.is_file() or p.is_symlink() or p.stat().st_size == seen.get(name):
                    continue
                size = p.stat().st_size
                try:
                    count += wire.process(base, name, compact=True)
                    seen[name] = size
                except Exception as exc:
                    print("kept raw", name, type(exc).__name__, flush=True)
            if count:
                print(int(time.time()), "indexed", count, flush=True)
            time.sleep(5)


def gateway_routes(rows, plan, cached):
    """Route only new captures, preserving active containers and their endpoints."""
    from whitebox_orchestrator import cli
    from whitebox_orchestrator.containers import BatchContainers
    ports = (18116, 18115) if cached else (18114, 18115)
    assignment = {row["id"]:ports[i % len(ports)] for i,row in enumerate(rows)}
    if not plan:
        for port in ports:
            with urllib.request.urlopen(f"http://172.17.0.1:{port}/docs",timeout=5) as response:
                assert response.status == 200

    class Paired(BatchContainers):
        def launch(self, settings, model, layout, item, continue_session, **kwargs):
            port = assignment[item["id"]]
            endpoint = f"http://127.0.0.1:{port}"
            print("v8f route",item["id"],port,flush=True)
            return super().launch(settings,replace(model,anthropic_base_url=endpoint),
                                  layout,item,continue_session,**kwargs)

    cli.BatchContainers = Paired
    print("gateway ports for new v8f tasks",ports,flush=True)


def launch(keep, plan):
    from whitebox_orchestrator.cli import main
    from whitebox_orchestrator.container_environment import container_environment
    from whitebox_orchestrator.layout import OutputLayout
    from whitebox_orchestrator.settings import ModelSettings, RunSettings
    from whitebox_orchestrator.task_state import _local_database

    cfg = json.loads((runner / "h4.json").read_text())
    spec = json.loads((runner / "model.json").read_text())
    limits(262144, 32000).apply(spec, cfg)
    cfg.update(items_file=str(manifest), output_dir=str(out), goal_file=str(runner/"goal.txt"),
               concurrency=256, max_concurrency=256, completed_artifacts="whitebox-only",
               completed_cleanup_since="20261216T160000Z", completed_keep_items=keep)
    cfg["claude_env"]["CAPTURE_RETAIN_EXCHANGES"] = "3"
    assert cfg["image"] == image and cfg["scaffold"] == "claude_code" and cfg["effort"] == "ultracode"
    layout = OutputLayout(out, spec["model_name"])
    assert layout.root == out / model
    with tempfile.TemporaryDirectory() as tmp:
        mpath, source = Path(tmp)/"model.json", Path(tmp)/"run.json"
        cfg["model_file"] = str(mpath)
        mpath.write_text(json.dumps(spec))
        source.write_text(json.dumps(cfg))
        settings = RunSettings.from_file(source)
        env = container_environment(settings, ModelSettings.from_file(mpath), keep[0], layout)
        budget = [int(env["CLAUDE_CODE_"+k]) for k in
                  ("MAX_CONTEXT_TOKENS", "AUTO_COMPACT_WINDOW", "MAX_OUTPUT_TOKENS")]
        assert budget == [262144, 230144, 32000]
        print(json.dumps(dict(output=str(layout.root), task_db=str(layout.state_db),
                              image=image, effort=cfg["effort"], concurrency=cfg["concurrency"],
                              budget=budget, preserved=len(keep))), flush=True)
        if plan:
            return
        ready()
        layout.root.mkdir(parents=True, exist_ok=True)
        _local_database(layout.state_db)
        raise SystemExit(main(["--config", str(source)]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("plan", "run", "watch"))
    route = parser.add_mutually_exclusive_group()
    route.add_argument("--gateway-pair", action="store_true")
    route.add_argument("--gateway-cache", action="store_true")
    args = parser.parse_args()
    rows = records(manifest)
    validate(rows)
    keep = [r["id"] for r in rows[::32]]
    if args.action == "watch":
        watch(keep)
    else:
        if args.gateway_pair or args.gateway_cache:
            gateway_routes(rows,args.action == "plan",args.gateway_cache)
        launch(keep, args.action == "plan")
