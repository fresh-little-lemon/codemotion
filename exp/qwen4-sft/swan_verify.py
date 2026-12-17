"""Read-only cloud verification for the private CodeMotion SwanLab project.

Run from exp/qwen4-sft on H5. No training/output mounts, experiment creation or GPU needed.

docker run --rm --pull never --network host --read-only --user "$(id -u):$(id -g)" \
  --tmpfs /tmp:rw,mode=1777 -e HOME=/tmp -e OMP_NUM_THREADS=1 \
  -v "$HOME/.config/codemotion/swanlab.token:/run/secrets/swanlab:ro" \
  -v "$PWD/swan_verify.py:/verify.py:ro" --entrypoint python \
  lwm-swift:qwen4-validated-deps-261208 -Bu /verify.py

Optional: also mount the uploader's run.json at /run.json:ro and pass --state /run.json
--require-latest. Exit 0 means the requested checks passed, 1 indicates missing evidence,
2 indicates a query failure. No console text, raw values, experiment or user IDs are printed.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

PROJECT = "3d-code-gen-cogevol/codemotion"
TOKEN_FILE = Path("/run/secrets/swanlab")
GROUPS = ("train", "system", "eval", "data", "timing", "throughput", "health")
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
# Only these public schema names can become output keys. Other cloud keys are counted.
KNOWN = (
    "train/progress", "train/loss", "train/grad_norm", "train/learning_rate", "train/moe_loss",
    "train/epoch", "train/optimizer_updated", "system/memory_gib", "system/seconds_per_step",
    "system/tokens_per_second", "throughput/tokens_per_second", "throughput/step_seconds",
    "data/input_tokens", "data/supervised_tokens", "timing/forward_seconds", "timing/backward_seconds",
)
SAMPLE = 1500


def select(api, requested=None):
    if str(api.project(PROJECT).visibility).upper() != "PRIVATE":
        raise ValueError("unexpected project visibility")
    runs = list(api.runs_get(PROJECT, all=True))
    latest = max(runs, key=lambda r: (r.created_at_ts, r.created_at))
    if requested is not None:
        if not isinstance(requested, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", requested):
            raise ValueError("invalid experiment id")
        chosen = api.run(PROJECT + "/" + requested)
        # swanlab.init().id is a short run slug, whereas Api.run().run_id
        # is the cloud's internal CUID. The public URL uses the slug.
        ref = urlsplit(chosen.url).path.partition("/runs/")[2].split("/", 1)[0]
        if requested not in (ref, chosen.run_id) or chosen.project_id != latest.project_id:
            raise ValueError("wrong experiment")
    else:
        chosen = latest
    return chosen, {"private": True, "experiments": len(runs), "latest": chosen.run_id == latest.run_id}


def metrics(run, category):
    keys = set(run.series(metric_type="SCALAR", metric_class=category).json()["keys"])
    points = dict.fromkeys(keys, 0)
    if not keys:
        return points
    records = run.metrics(keys=sorted(keys), sample=SAMPLE)["list"]
    for entry in records:
        if entry["key"] not in keys:
            raise ValueError("unexpected metric key")
        values = entry.get("metrics", [])
        points[entry["key"]] = sum(
            type(point.get("data")) in (float, int) and math.isfinite(point["data"]) for point in values
        )
    return points


def totals(points):
    return {
        "series": len(points),
        "nonempty": sum(n > 0 for n in points.values()),
        "sampled_points": sum(points.values()),
        "fewest_sampled_points": min(points.values(), default=0),
        "most_sampled_points": max(points.values(), default=0),
    }


def console_counts(run, level):
    """Count only records that carry the requested severity, even if the server returns mixed pages."""
    matched = seen = total = 0
    first_size = 0
    previous = None
    offset = 0
    while True:
        response = run.logs(offset=offset, level=level)
        page = response.get("logs") or []
        if offset == 0:
            first_size = len(page)
            total = response.get("count", first_size)
            if type(total) is not int or total < 0:
                raise ValueError("invalid log count")
        if not page or page == previous:
            break
        seen += len(page)
        matched += sum(
            isinstance(row, dict) and str(row.get("level", "")).upper() == level for row in page
        )
        if seen >= total:
            break
        previous = page
        offset += 1
    return dict(count=matched, first_page=first_size, returned=seen, server_count=total,
                fully_read=seen >= total, present=matched > 0)


def inspect_cloud(api, requested=None):
    run, report = select(api, requested)
    custom = metrics(run, "CUSTOM")
    system = metrics(run, "SYSTEM")
    report["custom"] = totals(custom)
    report["native_system"] = totals(system)
    report["groups"] = {
        group: totals({k: n for k, n in custom.items() if k.startswith(group + "/")})
        for group in GROUPS
    }
    report["known_sampled_points"] = {k: custom.get(k, 0) for k in KNOWN}
    report["sample_limit_per_series"] = SAMPLE
    # The SDK returns overlapping log levels. Never sum levels or emit the records.
    report["console"] = {level: console_counts(run, level) for level in LEVELS}
    return report


def arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument("--state", type=Path, help="read the expected project and id from uploader run.json")
    selector.add_argument("--run-id", help="target one experiment instead of the latest")
    parser.add_argument("--require-latest", action="store_true")
    parser.add_argument("--min-info", type=int, default=0, help="minimum cloud INFO records")
    parser.add_argument("--min-native-system", type=int, default=0)
    for group in GROUPS:
        parser.add_argument("--min-" + group, type=int, default=0, help="minimum nonempty numeric series")
    args = parser.parse_args(argv)
    if any(v < 0 for k, v in vars(args).items() if k.startswith("min_")):
        parser.error("minimum counts must be non-negative")
    return args


def verdict(report, args):
    checks = {}
    if args.require_latest:
        checks["latest"] = report["latest"]
    if args.min_info:
        info = report["console"]["INFO"]
        checks["info"] = info["count"] >= args.min_info and info["present"]
    if args.min_native_system:
        checks["native_system"] = report["native_system"]["nonempty"] >= args.min_native_system
    for name in GROUPS:
        threshold = getattr(args, "min_" + name)
        if threshold:
            checks[name] = report["groups"][name]["nonempty"] >= threshold
    report["checks"] = checks
    report["ok"] = all(checks.values())
    return 0 if report["ok"] else 1


def cloud(args):
    # The OpenAPI client does not initialize, update or resume a SwanLab experiment.
    import swanlab

    requested = args.run_id
    if args.state is not None:
        state = json.loads(args.state.read_bytes())
        if state["project"] != PROJECT or not state.get("id"):
            raise ValueError("unexpected project in uploader state")
        requested = state["id"]
    key = TOKEN_FILE.read_text().strip()
    if not key:
        raise ValueError("empty credential")
    return inspect_cloud(swanlab.Api(api_key=key), requested)


def main(argv=None):
    args = arguments(argv)
    # Silence SDK/native output before any credential read. Keep only our original
    # stdout descriptor, emitting an allowlisted object even if the SDK fails.
    output = os.dup(1)
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    try:
        report = cloud(args)
        code = verdict(report, args)
    except BaseException:
        report, code = {"ok": False, "query_failed": True}, 2
    with os.fdopen(output, "w") as stream:
        print(json.dumps(report, sort_keys=True), file=stream)
    return code


if __name__ == "__main__":
    sys.exit(main())
