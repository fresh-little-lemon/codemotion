"""Operate H4 v8g with the in-repo whitebox runtime and image-caching gateways."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

from prepare import image, manifest, model, out, records, root, validate

runner = root / "exp/v8c"
libs = root / "env/v8c/libs"
sys.path[:0] = [str(root / "exp/v8d"), str(runner), str(libs)]
from context_limits import limits

PORTS = (18116, 18115)


def gateway_map(rows):
    return {row["id"]: PORTS[n % len(PORTS)] for n, row in enumerate(rows)}


def ready():
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with direct.open("http://127.0.0.1:9010/health", timeout=5) as f:
        if json.load(f)["ready_ranks"] != 8:
            raise RuntimeError("H4 DeepInfer has not reached eight ready ranks")
    for host in ("127.0.0.1:18105", *(f"172.17.0.1:{port}" for port in PORTS)):
        with direct.open(f"http://{host}/docs", timeout=5) as f:
            f.read(1)
    cmd = json.loads(
        subprocess.check_output(
            ["docker", "inspect", "-f", "{{json .Config.Cmd}}", "deepinfer-1214-client"]
        )
    )
    if (
        int(cmd[cmd.index("--max-model-len") + 1]) < 262144
        or cmd[cmd.index("--hicache-size-gb") + 1] != "128"
    ):
        raise ValueError("Expected at least 262144 context tokens and 128 GiB HiCache per rank")
    tag = subprocess.check_output(["docker", "image", "inspect", "-f", "{{.Id}}", image], text=True)
    print("H4 eight ranks ready, gateway pair", PORTS, "agent image", tag.strip(), flush=True)


def route_captures(ports):
    """Route only newly launched pairs. Existing sessions keep their original proxy."""
    from whitebox_orchestrator import cli
    from whitebox_orchestrator.containers import BatchContainers

    class Cached(BatchContainers):
        def launch(self, settings, model, layout, item, continue_session, **kwargs):
            port = ports[item["id"]]
            print("v8g route", item["id"], port, flush=True)
            return super().launch(
                settings,
                replace(model, anthropic_base_url=f"http://127.0.0.1:{port}"),
                layout,
                item,
                continue_session,
                **kwargs,
            )

    cli.BatchContainers = Cached


def scan(base, keep, seen, process):
    indexed = 0
    for name in keep:
        path = base / "trace" / name / (name + ".jsonl")
        if not path.is_file() or path.is_symlink():
            continue
        size = path.stat().st_size
        if seen.get(name) == size:
            continue
        try:
            indexed += process(base, name, compact=True)
            seen[name] = size
        except Exception as exc:
            print("kept raw", name, type(exc).__name__, flush=True)
    if indexed:
        print(int(time.time()), "indexed", indexed, flush=True)


@contextmanager
def wire_watch(base, keep):
    """Start and drain the sample compactor with the manager. No detached watch process."""
    import wire

    finished = threading.Event()
    seen = {}

    def watch():
        while not finished.is_set():
            scan(base, keep, seen, wire.process)
            finished.wait(5)
        scan(base, keep, seen, wire.process)

    with (base / ".wire.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        thread = threading.Thread(target=watch, name="v8g-wire")
        thread.start()
        try:
            yield
        finally:
            finished.set()
            thread.join()


def run(action, controller=None):
    if socket.gethostname().lower() != "gpu05-h05-3u-1a":
        raise SystemExit("v8g runs on H4 only")
    os.umask(0o077)
    os.environ["PYTHONPATH"] = str(libs)
    os.environ.pop("CODEMOTION_STATE_DIR", None)
    from whitebox_orchestrator.cli import main
    from whitebox_orchestrator.container_environment import container_environment
    from whitebox_orchestrator.layout import OutputLayout
    from whitebox_orchestrator.settings import ModelSettings, RunSettings
    from whitebox_orchestrator.task_state import _local_database
    import wire  # confirm the compactor dependencies before dispatch

    if not callable(wire.process):
        raise RuntimeError("wire compactor unavailable")

    rows = records(manifest)
    validate(rows, cycle=controller is not None)
    keep = [r["id"] for r in rows[::32]]
    assignment = gateway_map(rows)
    cfg = json.loads((runner / "h4.json").read_text())
    spec = json.loads((runner / "model.json").read_text())
    limits(262144, 32000).apply(spec, cfg)
    cfg.update(
        items_file=str(manifest),
        output_dir=str(out),
        goal_file=str(runner / "goal.txt"),
        concurrency=256,
        max_concurrency=256,
        completed_artifacts="whitebox-only",
        completed_cleanup_since="20261216T160000Z",
        completed_keep_items=keep,
    )
    cfg["claude_env"]["CAPTURE_RETAIN_EXCHANGES"] = "3"
    assert cfg["image"] == image and cfg["scaffold"] == "claude_code" and cfg["effort"] == "ultracode"
    layout = OutputLayout(out, spec["model_name"])
    assert layout.root == out / model
    _local_database(layout.state_db)
    with tempfile.TemporaryDirectory() as tmp:
        mpath, source = Path(tmp) / "model.json", Path(tmp) / "run.json"
        cfg["model_file"] = str(mpath)
        mpath.write_text(json.dumps(spec))
        source.write_text(json.dumps(cfg))
        settings = RunSettings.from_file(source)
        env = container_environment(settings, ModelSettings.from_file(mpath), keep[0], layout)
        budget = [
            int(env["CLAUDE_CODE_" + k])
            for k in ("MAX_CONTEXT_TOKENS", "AUTO_COMPACT_WINDOW", "MAX_OUTPUT_TOKENS")
        ]
        assert budget == [262144, 230144, 32000]
        print(
            json.dumps(
                dict(
                    output=str(layout.root),
                    task_db=str(layout.state_db),
                    image=image,
                    effort=cfg["effort"],
                    concurrency=cfg["concurrency"],
                    budget=budget,
                    preserved=len(keep),
                    cached_routes={k: sum(v == k for v in assignment.values()) for k in PORTS},
                )
            ),
            flush=True,
        )
        if action == "plan":
            return
        ready()
        if action == "check":
            return
        import handoff

        owner = handoff.lock_owner(handoff.CLAIM)
        if controller is not None:
            if owner != [controller] or os.getppid() != controller:
                raise RuntimeError("unexpected cycle controller")
            import dispatch

            dispatch.install(controller)
        elif owner or (out.parent / "control/state.json").exists():
            raise RuntimeError("cycle owns v8g; resume through cycle.py")
        layout.root.mkdir(parents=True, exist_ok=True)
        route_captures(assignment)
        with wire_watch(layout.root, keep):
            raise SystemExit(main(["--config", str(source)]))


if __name__ == "__main__":
    parse = argparse.ArgumentParser(description=__doc__)
    parse.add_argument("action", choices=("plan", "check", "run"))
    parse.add_argument("--cycle-owner", type=int)
    args = parse.parse_args()
    run(args.action, args.cycle_owner)
