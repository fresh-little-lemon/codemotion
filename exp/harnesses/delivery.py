"""Check a candidate in a clean offline copy of the same image before publishing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

TOLERANCE_S = 0.25

CHECK = r"""
import json, os, subprocess
from pathlib import Path
from whitebox_runtime.deliverable_validation import validate

def stream(path):
    command = ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
               "-show_entries", "stream=nb_read_frames,avg_frame_rate,width,height,duration",
               "-of", "json", path]
    output = json.loads(subprocess.check_output(command))
    video = output["streams"][0]
    video["frames"] = int(video.pop("nb_read_frames"))
    return video

result = validate(Path("/candidate.mp4"))
try:
    source, video = stream("/reference.mp4"), stream("/candidate.mp4")
    result.info.update(source=source, video=video)
    if video["frames"] != source["frames"]:
        result.problems.append(f"whitebox.mp4 has {video['frames']} decoded frames. Render all {source['frames']} reference frames.")
except (ValueError, IndexError, KeyError, subprocess.CalledProcessError) as error:
    result.problems.append(f"Cannot verify decoded frame count: {error}")
print(json.dumps(dict(ok=not result.problems, problems=result.problems, info=result.info)))
"""


def check_video(image_id: str, source: Path, candidate: Path) -> dict:
    if not candidate.is_file() or candidate.is_symlink():
        return dict(ok=False, problems=["Deliver the regular rendered file results/whitebox.mp4."])
    result = subprocess.run([
        "docker", "run", "--pull", "never", "--rm", "-i", "--network", "none",
        "--runtime=runc", "--user", f"{os.getuid()}:{os.getgid()}",
        "--cpus", "6", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "--mount", f"type=bind,src={source},dst=/reference.mp4,readonly",
        "--mount", f"type=bind,src={candidate},dst=/candidate.mp4,readonly",
        "-e", "WHITEBOX_REFERENCE_CLIP=/reference.mp4", "-e", f"WHITEBOX_DURATION_TOLERANCE_S={TOLERANCE_S}",
        "--entrypoint", "python3", image_id, "-B", "-",
    ], input=CHECK, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"isolated delivery check failed: {result.stderr[-700:]}")
    return json.loads(result.stdout)
