"""Group successful pairs by frame count and retain wire coverage for later conversion."""

from pathlib import Path
from collections import Counter
import json, sqlite3, subprocess, sys

root = Path(sys.argv[1]).resolve(strict=True)
index = root / "training-index"
rows = list(map(json.loads, (index / "completed.jsonl").read_text().splitlines()))
missing = [e["whitebox"] for e in rows if not (e.get("whitebox_frames") and e.get("whitebox_fps"))]
probe = """import json,subprocess,sys
for name in json.load(sys.stdin):
 s=subprocess.check_output(["ffprobe","-v","error","-select_streams","v:0","-show_entries","stream=avg_frame_rate,nb_frames","-of","json","/in/"+name])
 print(json.dumps([name,json.loads(s)["streams"][0]]))
"""
fixes = {}
if missing:
    raw = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--network=none",
            "-v",
            str(root) + ":/in:ro",
            "--entrypoint",
            "python3",
            "codemotion:v8c-fps",
            "-c",
            probe,
        ],
        input=json.dumps(missing),
        text=True,
    )
    fixes = dict(map(json.loads, raw.splitlines()))
groups = {"same-frame-count": [], "align-by-time": []}
for row in rows:
    if row["whitebox"] in fixes:
        info = fixes[row["whitebox"]]
        row.update(
            whitebox_frames=int(info["nb_frames"]),
            whitebox_fps=info["avg_frame_rate"],
            metadata_source="ffprobe",
        )
    row["frame_count_match"] = row["whitebox_frames"] == row["frames"]
    if row.get("capture") and row.get("trace"):
        with sqlite3.connect((root / row["capture"]).as_uri() + "?mode=ro", uri=True) as c:
            row["known_capture_gaps"] = c.execute("select count(*) from gaps").fetchone()[0]
            row["indexed_trace_bytes"] = c.execute("select pos from cursor").fetchone()[0]
        c.close()
        row["index_caught_up"] = row["indexed_trace_bytes"] == (root / row["trace"]).stat().st_size
    groups["same-frame-count" if row["frame_count_match"] else "align-by-time"].append(row)

summary = {
    "completed": len(rows),
    "probed": len(fixes),
    "max_duration_error_s": round(max(abs(e["whitebox_s"] - e["clip_seconds"]) for e in rows), 6),
    "capture_gaps": dict(
        Counter(
            (
                "gaps"
                if e.get("known_capture_gaps")
                else "unindexed" if not e.get("index_caught_up") else "indexed"
            )
            for e in rows
        )
    ),
}
for name, items in groups.items():
    with (index / (name + ".jsonl")).open("x") as f:
        f.writelines(json.dumps(item, ensure_ascii=False) + "\n" for item in items)
    summary[name] = len(items)
(index / "pair-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print(json.dumps(summary))
