"""Private benchmark dashboard. The trainer never receives the reporting token."""
import json
import os
from pathlib import Path
import sys
import time

import metrics
import re

job, dest = Path("/job"), Path("/state")
settings = metrics.CONFIG + ("optimizer", "optimizer_cpu_offload", "muon_fp32_matmul_prec",
                              "muon_tp_mode", "calculate_per_token_loss")
metrics.CONFIG = settings
base_timings = metrics.timings
original_records = metrics.records


def actual_metrics(source):
    data = original_records(source)
    if not data:
        return data
    with (job / "train.log").open(errors="replace") as lines:
        coeff = next((float(m[1]) for line in lines
                      if (m := re.search(r"\bmoe_aux_loss_coeff=([0-9.eE+-]+)[,)]", line))), None)
    for record in data.values():
        if coeff is not None:
            record["moe/balance_coefficient"] = coeff
            record["moe/balance_enabled"] = int(coeff > 0)
        value = record.pop("train/moe_loss", None)
        if coeff and value is not None:
            record["moe/load_balancing_loss"] = value
    return data


def read_rows(path):
    if path.exists():
        with path.open() as f:
            for line in f:
                if line.endswith("\n"):
                    yield json.loads(line)


def enhanced(source):
    out = base_timings(source)
    ranks = {}
    for rank in range(8):
        for row in read_rows(job / f"profile-{rank}.jsonl"):
            if row["event"] == "update":
                ranks.setdefault(row["step"], []).append(row)
    stats = {}
    valid_updates = 0
    total = seconds = 0
    for item in read_rows(source):
        step = item["step"]
        if step not in out:
            continue
        s = out[step]
        valid_updates += s["train/optimizer_updated"]
        s["train/completed_updates"] = valid_updates
        s["train/skipped_updates"] = step - valid_updates
        for name in ("score","sort","mask","sparse_fwd","sparse_bwd","park","restore","grad_finalize",
                     "_q4_experts_part","_q4_attn_part","gdn","route","shared_experts_compute",
                     "routed_experts_compute","token_dispatch","token_combine","dispatch_preprocess",
                     "dispatch_postprocess","combine_preprocess","combine_postprocess"):
            phase = item["stream_s"].get(name, [])
            if phase and None not in phase:
                s[f"phases/{name}_s"] = sum(phase)
                s[f"calls/{name}"] = len(phase)
        if step > 2:
            seconds += item["wall_s"]
            total += item["total"]["tokens"]
            s["steady/tokens_per_second"] = total/seconds
            s["steady/seconds_per_step"] = seconds/(step-2)
        rows = ranks.get(step, [])
        if len(rows) == 8:
            for field in ("peak_alloc", "peak_reserved"):
                s["memory/" + field + "_gib"] = max(r[field] for r in rows)/(1<<30)
            s["memory/min_free_at_step_end_gib"] = min(r["free"] for r in rows)/(1<<30)
        stats[step] = s
    return stats


if __name__ == "__main__":
    metrics.records = actual_metrics
    metrics.timings = enhanced
    metrics.main()
