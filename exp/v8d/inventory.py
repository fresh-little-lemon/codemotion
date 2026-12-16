"""Export an immutable input-to-delivery inventory after the preceding run stops."""

from pathlib import Path
from collections import Counter
import argparse
import json
import os
import tempfile


def inventory(root, *, allow_pending=False):
    success, other = [], []
    ids = set()
    seen = set()
    for host in ("h4", "h5"):
        base = root / host / "claude_code/deepseek-v4.1-flash"
        records = {
            record["id"]: record
            for record in map(json.loads, (base / "batch_log.jsonl").read_text().splitlines())
        }
        with (base / "meta/manifest.jsonl").open() as f:
            for src in map(json.loads, f):
                key = src["id"]
                assert key not in ids and src["lwm_clip_id"] not in seen
                seen.add(src["lwm_clip_id"])
                ids.add(key)
                record = records.pop(key)
                assert record["state"] == src["state"] and record["status"] == src["status"]
                if src["state"] == "running" or (src["state"] == "pending" and not allow_pending):
                    raise ValueError(f"{key} still active")
                row = {
                    k: src[k]
                    for k in (
                        "id",
                        "lwm_clip_id",
                        "video",
                        "clip_start",
                        "clip_seconds",
                        "frames",
                        "fps",
                        "state",
                        "status",
                    )
                }
                row["host"] = host
                if src["state"] != "succeeded" or src["status"] != "success":
                    other.append(row)
                    continue
                (generated,) = [x for x in src["outputs"] if x["kind"] == "generated_video"]
                assert generated["path"] == "whitebox/" + key + ".mp4"
                path = base / generated["path"]
                assert path.stat().st_size == generated["bytes"] and Path(src["video"]).is_file()
                assert path.stat().st_size > 0
                paths = {
                    "whitebox": path,
                    "scene": base / "workspace" / key / "project/scene",
                    "transcript": Path(record["session_path"]) if record.get("session_path") else None,
                    "trace": base / "trace" / key / (key + ".jsonl"),
                    "capture": base / "wire-store" / (key + ".sqlite"),
                }
                row.update(
                    {
                        k: str(p.relative_to(root)) if p is not None and p.exists() else None
                        for k, p in paths.items()
                    }
                )
                row.update(
                    {
                        k: record.get(k)
                        for k in (
                            "whitebox_frames",
                            "whitebox_s",
                            "whitebox_fps",
                            "frame_count_match",
                            "session_id",
                            "finished_at",
                        )
                    }
                )
                row["bytes"] = generated["bytes"]
                success.append(row)
        assert not records
    return success, other


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("batch_dir", type=Path)
    ap.add_argument(
        "--stopped",
        action="store_true",
        help="Index completed items in a stopped batch and exclude undispatched items",
    )
    a = ap.parse_args()
    root = a.batch_dir.resolve(strict=True)
    if (root / "training-index").exists():
        ap.error("training-index exists, preserve the previous snapshot")
    success, other = inventory(root, allow_pending=a.stopped)
    summary = {
        "completed": len(success),
        "excluded": len(other),
        "host": dict(Counter(x["host"] for x in success)),
        "excluded_reasons": dict(Counter(x["status"] for x in other)),
        "whitebox_bytes": sum(x["bytes"] for x in success),
        "matched_frames": sum(x["frame_count_match"] is True for x in success),
        "present": {
            k: sum(bool(x[k]) for x in success) for k in ("scene", "transcript", "trace", "capture")
        },
    }
    tmp = Path(tempfile.mkdtemp(dir=root, prefix=".training-index-"))
    for key, rows in (("completed", success), ("excluded", other)):
        with (tmp / (key + ".jsonl")).open("w") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    (tmp / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    os.rename(tmp, root / "training-index")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
