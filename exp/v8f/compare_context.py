"""Compare two cold starts on the same real videos using completed native events."""

import argparse
import json
import statistics
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

try:
    from orjson import loads
except ImportError:
    loads = json.loads


def instant(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def worker(args):
    project, stop = args
    calls = {}
    compacts = {}
    for file in project.glob("*/*.jsonl"):
        with file.open("rb") as f:
            for line in f:
                if b'"assistant"' not in line and b'"compact_boundary"' not in line:
                    continue
                row = loads(line)
                if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                    if row.get("timestamp") and instant(row["timestamp"]) <= stop:
                        meta = row["compactMetadata"]
                        compacts[row["uuid"]] = (
                            meta.get("durationMs", 0) / 1000,
                            meta.get("preTokens", 0),
                        )
                if row.get("type") == "assistant" and row.get("requestRef") and row.get("timestamp"):
                    if instant(row["timestamp"]) > stop:
                        continue
                    msg = row["message"]
                    u = msg.get("usage") or {}
                    calls[(file.name, msg["id"])] = (
                        u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0),
                        u.get("cache_read_input_tokens", 0),
                        u.get("output_tokens", 0),
                    )
    if not calls:
        raise ValueError("missing transcript or no completed agent requests in interval")
    return (
        len(calls),
        sum(t[0] for t in calls.values()),
        sum(t[1] for t in calls.values()),
        sum(t[2] for t in calls.values()),
        list(compacts.values()),
    )


def summarize(rows, seconds):
    compacts = [t for r in rows for t in r[-1]]
    count = sum(r[0] for r in rows)
    totals = [sum(r[k] for r in rows) for k in (1, 2, 3)]
    return dict(
        videos=len(rows),
        requests=count,
        completed_compactions=len(compacts),
        sessions_with_compaction=sum(bool(r[-1]) for r in rows),
        median_pre_tokens=statistics.median(t[1] for t in compacts) if compacts else None,
        compact_seconds=round(sum(t[0] for t in compacts), 1),
        compact_share=round(sum(t[0] for t in compacts) / len(rows) / seconds, 4),
        client_output_tokens=totals[2],
        cache_hit_fraction=round(totals[1] / sum(totals[:2]), 4),
        fresh_input_per_call=round(totals[0] / count),
        output_per_call=round(totals[2] / count),
    )


def read(root, run, host, seconds, pool):
    folder = root / run / host
    jobs = folder / "claude_code/deepseek-v4.1-flash"
    header = json.loads(sorted((jobs / "run").glob("*.json"))[0].read_text())
    start = (
        datetime.strptime(header["created_at"], "%Y%m%dT%H%M%SZ")
        .replace(tzinfo=timezone.utc)
        .timestamp()
    )
    rows = [loads(line) for line in (folder / "items.jsonl").open("rb")][
        : header["settings"]["concurrency"]
    ]
    clips = [r["lwm_clip_id"] for r in rows]
    args = [(jobs / "workspace" / r["id"] / ".claude/projects", start + seconds) for r in rows]
    values = list(pool.map(worker, args, chunksize=2))
    return clips, values, header


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=int, default=3600)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "data/deepseek-v41-flash-1214",
    )
    args = ap.parse_args()
    if not 0 < args.seconds <= 3600:
        ap.error("Both v8d and v8e were under load for the first hour only")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for host in ("h4", "h5"):
            old, x, h1 = read(args.root, "v8d", host, args.seconds, pool)
            new, y, h2 = read(args.root, "v8e", host, args.seconds, pool)
            if (
                old != new
                or len(set(old)) != len(old)
                or any(h1[k] != h2[k] for k in ("agent_version", "image_id", "skill_sha256"))
            ):
                raise ValueError("mismatched jobs, client or skills")
            print(
                json.dumps(
                    dict(
                        host=host,
                        seconds=args.seconds,
                        v8d=summarize(x, args.seconds),
                        v8e=summarize(y, args.seconds),
                        fewer_outputs=sum(b[3] < a[3] for a, b in zip(x, y)),
                        more_compactions=sum(len(b[-1]) > len(a[-1]) for a, b in zip(x, y)),
                    )
                ),
                flush=True,
            )


if __name__ == "__main__":
    main()
