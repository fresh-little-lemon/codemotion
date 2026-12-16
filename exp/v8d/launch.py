"""Start a fresh v8d host, or the shared capture compressor on H4."""

import argparse
from pathlib import Path
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
from context_limits import limits

root = Path(__file__).resolve().parents[2]
data = root / "data" / "deepseek-v41-flash-1214"
runner = root / "exp/v8c"
out = data / "v8d"
host = {"gpu05-h05-3u-1a": "h4", "gpu06-h07-3u-1a": "h5"}[socket.gethostname().lower()]
model_path = Path("claude_code/deepseek-v4.1-flash")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["plan", "watch", "run", "drained"])
    p.add_argument("--context-window", type=int, default=262144)
    p.add_argument(
        "--medium-output",
        type=int,
        choices=(32000, 64000),
        default=32000,
        help="Output budget for 131072 < context <= 1000000",
    )
    a = p.parse_args()
    os.environ["PYTHONPATH"] = str(root / "env/v8c/libs")
    state = Path.home() / ".local/state/codemotion"
    db = (state / "v8b/h5" if host == "h5" else data / "v8b/h4" / model_path) / "batch_state.sqlite3"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as c:
        groups = dict(c.execute("SELECT state,count(*) FROM tasks GROUP BY state"))
    print(host, "previous", groups, flush=True)
    if a.action != "plan":
        if (
            sum(groups.values()) != 1500
            or sum(groups.get(k, 0) for k in ("succeeded", "resumable", "failed")) != 1500
        ):
            raise SystemExit("v8b is still running")
        if subprocess.check_output(["docker", "ps", "-q", "--filter", "name=v8b_"]).strip():
            raise SystemExit("live v8b containers remain")
    if a.action == "drained":
        return
    if a.action == "watch":
        if host != "h4":
            raise SystemExit("run the shared compressor on the local filesystem of H4")
        paths = [out / h / model_path for h in ("h4", "h5")]
        for directory in paths:
            directory.mkdir(exist_ok=True, parents=True)
        os.execv(
            sys.executable, [sys.executable, "-Bu", str(runner / "wire.py"), "watch", *map(str, paths)]
        )

    ids = set()
    for batch in ["v8b", "v8d"]:
        clips = set()
        for h in ["h4", "h5"]:
            items = (data / batch / h / "items.jsonl").read_text().splitlines()
            assert len(items) == 1500
            for row in map(json.loads, items):
                assert row["id"] not in ids and row["id"].startswith(batch + "_")
                ids.add(row["id"])
                clips.add(row["lwm_clip_id"])
        assert len(clips) == 3000
        if batch == "v8b":
            old = clips
        else:
            assert clips.isdisjoint(old)

    run_host(out, a.context_window, a.medium_output, a.action == "plan")


def run_host(out, context_window, medium_output, plan):
    state = Path.home() / ".local/state/codemotion"
    sys.path[:0] = [str(runner), os.environ["PYTHONPATH"]]
    from whitebox_orchestrator.cli import main as orchestrate
    from whitebox_orchestrator.container_environment import container_environment
    from whitebox_orchestrator.layout import OutputLayout
    from whitebox_orchestrator.settings import ModelSettings, RunSettings
    from whitebox_orchestrator.task_state import _local_database

    budget = limits(context_window, medium_output)
    cfg = json.loads((runner / (host + ".json")).read_text())
    model = json.loads((runner / "model.json").read_text())
    budget.apply(model, cfg)
    cfg.update(
        items_file=str(out / host / "items.jsonl"),
        output_dir=str(out / host),
        goal_file=str(runner / "goal.txt"),
        concurrency=256,
        max_concurrency=256,
    )
    if host == "h5":
        os.environ["CODEMOTION_STATE_DIR"] = str(state / out.name / "h5")
    else:
        os.environ.pop("CODEMOTION_STATE_DIR", None)
    layout = OutputLayout(out / host, model["model_name"])
    with tempfile.TemporaryDirectory() as tmp:
        mpath = Path(tmp) / "model.json"
        config = Path(tmp) / "run.json"
        cfg["model_file"] = str(mpath)
        mpath.write_text(json.dumps(model))
        config.write_text(json.dumps(cfg))
        settings = RunSettings.from_file(config)
        env = container_environment(settings, ModelSettings.from_file(mpath), "v8d_check", layout)
        effective = [
            int(env["CLAUDE_CODE_" + k])
            for k in ("MAX_CONTEXT_TOKENS", "AUTO_COMPACT_WINDOW", "MAX_OUTPUT_TOKENS")
        ]
        assert effective == [budget.context, budget.compact, budget.output]
        print(
            json.dumps(
                dict(
                    output=str(layout.root),
                    task_db=str(layout.state_db),
                    image=cfg["image"],
                    concurrency=cfg["concurrency"],
                    budget=vars(budget),
                )
            ),
            flush=True,
        )
        if plan:
            return
        layout.root.mkdir(parents=True, exist_ok=True)
        layout.state_db.parent.mkdir(parents=True, exist_ok=True)
        _local_database(layout.state_db)
        subprocess.run(
            ["docker", "image", "inspect", cfg["image"]], stdout=subprocess.DEVNULL, check=True
        )
        raise SystemExit(orchestrate(["--config", str(config)]))


if __name__ == "__main__":
    main()
