"""Export only approved numeric Swift metrics from a read-only mount."""

import json
import math
import os
import sys
import time
from pathlib import Path

PROJECT = "3d-code-gen-cogevol/codemotion"
ROOT = Path("/metrics")
STATE = Path("/state")
CONFIG = (
    "model_type",
    "lr",
    "lr_warmup_fraction",
    "min_lr",
    "lr_decay_style",
    "weight_decay",
    "max_length",
    "packing_length",
    "global_batch_size",
    "micro_batch_size",
    "num_train_epochs",
    "tensor_model_parallel_size",
    "context_parallel_size",
    "expert_model_parallel_size",
    "save_steps",
    "eval_steps",
    "freeze_vit",
    "freeze_aligner",
    "freeze_llm",
    "mtp_num_layers",
    "tuner_type",
)
KEYS = {
    "loss": "train/loss",
    "grad_norm": "train/grad_norm",
    "learning_rate": "train/learning_rate",
    "load_balancing_loss": "train/moe_loss",
    "eval_loss": "eval/loss",
    "eval_load_balancing_loss": "eval/moe_loss",
    "memory(GiB)": "system/memory_gib",
    "train_speed(s/it)": "system/seconds_per_step",
    "epoch": "train/epoch",
    "tokens_per_second": "system/tokens_per_second",
}


def records(source):
    merged = {}
    if not source.is_file():
        return merged
    with source.open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            row = json.loads(line)
            if "iteration" not in row:
                continue
            current, total = map(int, str(row["iteration"]).split("/"))
            values = merged.setdefault(current, {"train/progress": current / total})
            for key, chart in KEYS.items():
                v = row.get(key)
                if type(v) in (int, float) and math.isfinite(v):
                    values[chart] = v
                elif key in row and key in ("loss", "grad_norm", "learning_rate", "eval_loss"):
                    values["health/nonfinite_" + key] = 1
    return merged


def main():
    import swanlab

    os.umask(0o077)
    key = Path("/run/secrets/swanlab").read_text().strip()
    project = swanlab.Api(api_key=key).project(PROJECT)
    if str(project.visibility).upper() != "PRIVATE":
        raise RuntimeError("expected a private project")
    config = json.loads((ROOT / "args.json").read_text())
    config = {k: config[k] for k in CONFIG if k in config}
    plan = json.loads(Path("/fit.json").read_text())["full"]
    for split in ("train", "held"):
        for k in ("rows", "packs", "steps", "labels", "tokens", "max_pack", "utilization"):
            config[split + "_" + k] = plan[split][k]
    config.update(model="Qwen4-35B-A3B", dataset="codemotion/v8b", accelerators="8xH800")
    settings = swanlab.Settings(
        terminal={"proxy_type": "none"},
        probe={
            k: False
            for k in ("hardware", "runtime", "requirements", "conda", "git", "swanlab", "monitor")
        },
    )
    swanlab.login(api_key=key, save=False, timeout=30)
    saved = STATE / "run.json"
    previous = json.loads(saved.read_text()) if saved.exists() else {}
    run = swanlab.init(
        project="codemotion",
        workspace="3d-code-gen-cogevol",
        public=False,
        mode="online",
        on_online_error="raise",
        name=sys.argv[1],
        id=previous.get("id"),
        resume="must" if previous else "never",
        settings=settings,
        log_dir=str(STATE / "events"),
        config=config,
    )
    saved.write_text(
        json.dumps({"id": run.id, "url": run.url, "project": PROJECT, "name": sys.argv[1]}, indent=2)
    )
    print("connected", run.url, flush=True)
    watermark = STATE / "sent.json"
    sent = json.loads(watermark.read_text()) if watermark.exists() else {}
    while True:
        done = Path("/job", sys.argv[2] + ".exit")
        for i, v in records(ROOT / "logging.jsonl").items():
            prefix = str(i)
            diff = {k: x for k, x in v.items() if k not in sent.get(prefix, {})}
            if diff:
                run.log(diff, step=i)
                sent.setdefault(prefix, {}).update(diff)
                tmp = watermark.with_suffix(".tmp")
                tmp.write_text(json.dumps(sent))
                os.replace(tmp, watermark)
                print("metrics", i, sorted(diff), flush=True)
        if done.is_file() and done.read_text().strip():
            code = int(done.read_text().strip())
            run.finish(state="crashed" if code else "success")
            print("training exit", code, flush=True)
            break
        time.sleep(15)


if __name__ == "__main__":
    main()
