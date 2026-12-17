"""Publish Swift progress, device data and filtered terminal events from read-only mounts."""

import json
import math
import os
import re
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
    "eval_iters",
    "save_total_limit",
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


def timings(source):
    """Rank zero covers all eight tensor-parallel ranks. Count each physical token once."""
    values = {}
    if not source.is_file():
        return values
    cumulative = labels_seen = 0
    with source.open() as stream:
        for line in stream:
            if not line.endswith("\n"):
                break
            row = json.loads(line)
            step = row["step"]
            if step in values or not row.get("complete_microbatches"):
                continue
            wall = float(row["wall_s"])
            if not math.isfinite(wall) or wall <= 0:
                continue
            total = row["total"]
            tokens, labels = total["tokens"], total["labels"]
            cumulative += tokens
            labels_seen += labels
            metrics = {
                "throughput/tokens_per_second": tokens / wall,
                "throughput/supervised_tokens_per_second": labels / wall,
                "throughput/step_seconds": wall,
                "data/input_tokens": tokens,
                "data/supervised_tokens": labels,
                "data/supervised_fraction": labels / tokens,
                "data/visual_tokens": total["image_tokens"],
                "data/images": total["images"],
                "data/packed_rows": sum(len(batch["lengths"]) for batch in row["batches"]),
                "data/tokens_read": cumulative,
                "data/supervised_tokens_read": labels_seen,
                "train/optimizer_updated": int(row["updated"]),
            }
            for op in ("forward", "backward", "optimizer", "vision_embed", "finish_grads", "get_batch"):
                times = row["stream_s"].get(op)
                if times:
                    metrics["timing/" + op + "_seconds"] = sum(times)
            values[step] = metrics
    return values


def milestones(log, cursor):
    """Expose genuine progress events, never raw examples, tool text, credentials or command lines."""
    if not log.is_file():
        return cursor
    with log.open("rb") as f:
        f.seek(cursor)
        for line in f:
            if not line.endswith(b"\n"):
                break
            cursor += len(line)
            for part in line.decode("utf-8", errors="replace").split("\r"):
                part = part.strip()
                if re.fullmatch(r"packing checked train \d+ \d+ (True|False)", part):
                    print(part, flush=True)
                elif re.fullmatch(
                    r"\[INFO:swift\] rank: \d+, local_rank: \d+, world_size: \d+, local_world_size: \d+",
                    part,
                ):
                    print(part, flush=True)
                elif re.fullmatch(
                    r"Train:\s*\d+%\|[^|]{1,30}\|\s*\d+/\d+\s*\[[\d?:<, ./a-zA-Z]+\]", part
                ):
                    print(part, flush=True)
                elif "NCCL communicator warm-up done" in part and re.search(
                    r"warm-up done \(\d+ groups\)", part
                ):
                    print("NCCL communicator warm-up done", flush=True)
                elif "CUDA out of memory" in part:
                    print("CUDA out of memory", flush=True)
                elif "Saving model checkpoint to" in part or "Saving checkpoint at iteration" in part:
                    print("Saving model checkpoint", flush=True)
    return cursor


def log_step(step, values):
    allowed = (
        "train/loss",
        "train/grad_norm",
        "train/learning_rate",
        "system/memory_gib",
        "throughput/step_seconds",
        "throughput/tokens_per_second",
        "data/input_tokens",
        "data/supervised_tokens",
        "train/optimizer_updated",
    )
    summary = [f"{key.split('/')[-1]}={values[key]:.7g}" for key in allowed if key in values]
    if summary:
        print(f"Step {step}  " + "  ".join(summary), flush=True)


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
    config.update(
        model="Qwen4-35B-A3B", dataset=os.environ.get("Q4_TAG", "v8b-v2"), accelerators="8xH800"
    )
    settings = swanlab.Settings(
        terminal={"proxy_type": "stdout"},
        probe=dict(
            hardware=True,
            monitor=True,
            monitor_interval=15,
            runtime=False,
            requirements=False,
            conda=False,
            git=False,
            swanlab=False,
        ),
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
    print("Qwen4-35B-A3B", config["dataset"], "on 8 H800 GPUs", flush=True)
    print("Swift training settings", json.dumps(config, ensure_ascii=False), flush=True)
    cursor_file = STATE / "console-offset"
    cursor = int(cursor_file.read_text()) if cursor_file.exists() else 0
    seen_checkpoints = set()
    watermark = STATE / "sent.json"
    sent = json.loads(watermark.read_text()) if watermark.exists() else {}
    while True:
        done = Path("/job", sys.argv[2] + ".exit")
        position = milestones(Path("/train.log"), cursor)
        if position != cursor:
            cursor_file.write_text(str(position))
            cursor = position
        for path in ROOT.glob("checkpoint-*/model.safetensors.index.json"):
            if path.parent.name not in seen_checkpoints and re.fullmatch(
                "checkpoint-[0-9]+", path.parent.name
            ):
                print("Weights index written", path.parent.name, flush=True)
                seen_checkpoints.add(path.parent.name)
        batch = records(ROOT / "logging.jsonl")
        for i, detail in timings(ROOT / "timing-rank0.jsonl").items():
            if i in batch:
                batch[i].update(detail)
        for i, v in batch.items():
            prefix = str(i)
            diff = {k: x for k, x in v.items() if k not in sent.get(prefix, {})}
            if diff:
                run.log(diff, step=i)
                sent.setdefault(prefix, {}).update(diff)
                tmp = watermark.with_suffix(".tmp")
                tmp.write_text(json.dumps(sent))
                os.replace(tmp, watermark)
                log_step(i, diff)
        if done.is_file() and done.read_text().strip():
            code = int(done.read_text().strip())
            print("training exit", code, flush=True)
            run.finish(state="crashed" if code else "success")
            break
        time.sleep(15)


if __name__ == "__main__":
    main()
