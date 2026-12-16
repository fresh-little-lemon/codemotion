"""Read a Swift run and compare labelled steps with actual optimizer updates."""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path


def docker_state(name):
    cmd = [
        "docker",
        "inspect",
        "--format",
        "{{.Name}} {{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}",
        name,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode:
        return {"status": "unknown"}
    name, state, code, oom = result.stdout.strip().split()
    return {
        "name": name.lstrip("/"),
        "status": state,
        "exit_code": int(code) if state == "exited" else None,
        "oom_killed": oom == "true",
    }


def steps(path):
    result = {}
    invalid = []
    for line in path.open("rb"):
        if not line.endswith(b"\n"):
            break
        row = json.loads(line)
        if not row.get("iteration"):
            continue
        i, total = map(int, row["iteration"].split("/"))
        data = result.setdefault(i, {"total": total})
        for key in (
            "loss",
            "grad_norm",
            "learning_rate",
            "eval_loss",
            "train_speed(s/it)",
            "memory(GiB)",
        ):
            if key in row:
                value = row[key]
                if type(value) in (int, float) and math.isfinite(value):
                    data[key] = value
                else:
                    invalid.append([i, key])
    return result, invalid


def optimizer(path):
    # Read only lines emitted by the reference Megatron optimizer.
    updates = skipped = 0
    if path.is_file():
        with path.open("rb") as stream:
            for line in stream:
                if b"optimizer seconds" in line:
                    for updated in re.findall(rb"optimizer seconds [^ ]+ updated (True|False)", line):
                        if updated == b"True":
                            updates += 1
                        else:
                            skipped += 1
    return {"updated": updates, "skipped": skipped}


def checkpoint(path):
    files = list(path.glob("*.safetensors"))
    state = {
        "name": path.name,
        "shards": len(files),
        "GiB": round(sum(x.stat().st_size for x in files) / 2**30, 2),
    }
    index = path / "model.safetensors.index.json"
    state["index_matches"] = False
    if index.exists():
        try:
            names = set(json.loads(index.read_bytes())["weight_map"].values())
            state["index_matches"] = bool(names) and names == {
                x.name for x in files if x.stat().st_size
            }
        except (json.JSONDecodeError, KeyError):
            pass
    return state


def status(out, tag, cid=None):
    work = Path(__file__).resolve().parent / "runs" / tag
    cid = cid or (work / "full/latest.cid").read_text().strip()
    train = docker_state(cid)
    job = train.get("name", "")
    if not job.startswith("codemotion-q4-" + tag + "-full-"):
        raise ValueError("Cannot identify the full training container for this tag")
    linefile = out / "logging.jsonl"
    logs, invalid = steps(linefile) if linefile.exists() else ({}, [])
    last = max(logs, default=0)
    recent = logs.get(last, {})
    evaluation = max((i for i, r in logs.items() if "eval_loss" in r), default=None)
    report = {
        "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "trainer": train,
        "model": out.name,
        "step": last,
        "metrics": recent,
        "invalid": invalid,
        "optimizer": optimizer(work / "full" / (job + ".log")),
        "last_eval": (
            None if evaluation is None else {"step": evaluation, "loss": logs[evaluation]["eval_loss"]}
        ),
        "checkpoints": [checkpoint(f) for f in out.glob("checkpoint-*") if f.is_dir()],
        "free_GiB": round(shutil.disk_usage(out).free / 2**30, 1),
    }
    folder = work / ("swanlab-" + out.name)
    state = folder / "sent.json"
    if state.exists():
        report["swanlab"] = {
            "latest_local_step": max(map(int, json.loads(state.read_bytes())), default=0),
            "uploader": docker_state("cm-metrics-" + out.name),
        }
    return report


def signature(record):
    trainer = record["trainer"]
    uploads = record.get("swanlab", {})
    return (
        trainer["status"],
        trainer["exit_code"],
        record["step"],
        record["optimizer"]["updated"],
        record["optimizer"]["skipped"],
        record["last_eval"],
        record["checkpoints"],
        record["invalid"],
        uploads.get("latest_local_step"),
        uploads.get("uploader", {}).get("status"),
    )


def follow(out, tag):
    """Write compact, version-bound receipts, independently of the workstation or CLI."""
    import fcntl

    work = Path(__file__).resolve().parent / "runs" / tag
    cid = (work / "full/latest.cid").read_text().strip()
    path = work / (out.name + ".progress.jsonl")
    os.umask(0o077)
    previous = None
    with path.open("a", encoding="utf8") as log:
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                record = status(out, tag, cid)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                key = ("error", type(exc).__name__)
                if previous != key:
                    print(
                        json.dumps(
                            dict(utc=datetime.now(timezone.utc).isoformat(), observation_error=key[-1])
                        ),
                        file=log,
                        flush=True,
                    )
                    previous = key
                time.sleep(60)
                continue
            key = signature(record)
            if previous != key:
                print(json.dumps(record, allow_nan=False, separators=(",", ":")), file=log, flush=True)
                previous = key
            if record["trainer"]["status"] in ("exited", "dead"):
                return
            time.sleep(60)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("model", help="Swift version directory, e.g. v0-20261217-011055")
    ap.add_argument("--tag", default="v8b-final")
    ap.add_argument(
        "--follow", action="store_true", help="record state transitions until the trainer exits"
    )
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2] / "output/v8b")
    args = ap.parse_args()
    if not re.fullmatch(r"v\d+-\d+-\d+", args.model) or not re.fullmatch(
        r"[A-Za-z0-9][\w.-]*", args.tag
    ):
        ap.error("invalid model directory name or experiment tag")
    if args.follow:
        follow(args.root / args.model, args.tag)
    else:
        print(json.dumps(status(args.root / args.model, args.tag), indent=2, allow_nan=False))
