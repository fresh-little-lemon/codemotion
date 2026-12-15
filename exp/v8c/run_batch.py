"""Run an independent CodeMotion batch using the local renderer and agent."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from whitebox_orchestrator.cli import main as orchestrate
from whitebox_orchestrator.layout import OutputLayout
from whitebox_orchestrator.task_state import _local_database


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--items", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--endpoint", default="http://127.0.0.1:18105")
    parser.add_argument("--image", default="codemotion:v8c-fps")
    parser.add_argument("--concurrency", type=int, default=256)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--storage", choices=["compact", "raw", "external"], default="compact")
    parser.add_argument("--plan", action="store_true")
    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("concurrency must be positive")
    here = Path(__file__).resolve().parent
    output = args.output.resolve()
    items = args.items.resolve(strict=True)
    model = json.loads((here / "model.json").read_text())
    model["anthropic_base_url"] = args.endpoint
    cfg = json.loads((here / "h4.json").read_text())
    cfg.update(items_file=str(items), output_dir=str(output), image=args.image,
               goal_file=str(here / "goal.txt"), concurrency=args.concurrency,
               max_concurrency=args.concurrency)
    layout = OutputLayout(output, model["model_name"])
    if args.state_dir:
        key = hashlib.sha256(str(layout.root).encode()).hexdigest()[:20]
        os.environ["CODEMOTION_STATE_DIR"] = str(args.state_dir.resolve() / key)
    else:
        os.environ.pop("CODEMOTION_STATE_DIR", None)
    print(json.dumps(dict(output=str(layout.root), task_db=str(layout.state_db),
                          image=cfg["image"], storage=args.storage,
                          concurrency=cfg["concurrency"])), flush=True)
    if args.plan:
        return 0
    layout.root.mkdir(parents=True, exist_ok=True)
    layout.state_db.parent.mkdir(parents=True, exist_ok=True)
    _local_database(layout.state_db)
    subprocess.run(["docker", "image", "inspect", args.image], stdout=subprocess.DEVNULL, check=True)
    if args.storage == "compact":
        import wire
        _local_database(layout.root / "wire-store.sqlite")
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "run.json"
        cfg["model_file"] = str(Path(tmp) / "model.json")
        Path(cfg["model_file"]).write_text(json.dumps(model))
        config.write_text(json.dumps(cfg))
        if args.storage != "compact":
            return orchestrate(["--config", str(config)])
        worker = subprocess.Popen([sys.executable, "-Bu", str(here / "wire.py"),
                                   "watch", str(layout.root)])
        try:
            rc = orchestrate(["--config", str(config)])
            if worker.poll() is not None:
                raise RuntimeError("archive worker exited; raw files retained")
        finally:
            worker.terminate()
            worker.wait()
        # Catch up closed exchanges after normal completion or a clean detach.
        for log in (layout.root / "trace").glob("*/*.jsonl"):
            if log.name == log.parent.name + ".jsonl":
                wire.process(layout.root, log.parent.name, compact=True)
        return rc


if __name__ == "__main__":
    sys.exit(main())

