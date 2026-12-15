"""ffprobe / ffmpeg helpers shared by the deliverable validation and the renderer."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

PROBE_TIMEOUT_S = 60
DEFAULT_MAX_WIDTH = 1280
DEFAULT_MAX_HEIGHT = 720


@dataclass(frozen=True)
class VideoInfo:
    duration_s: float
    width: int
    height: int


def run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout)


def probe(path: Path) -> tuple[dict | None, str]:
    """ffprobe's full JSON for ``path``, or ``(None, error text)`` if the file cannot be read."""
    result = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                 PROBE_TIMEOUT_S)
    if result.returncode != 0:
        return None, result.stderr.decode("utf-8", "replace").strip()[:300]
    return json.loads(result.stdout or b"{}"), ""


def video_info(path: Path) -> VideoInfo | None:
    """Duration and frame size of the first video stream, or None if unreadable."""
    meta, _ = probe(path)
    if not meta:
        return None
    try:
        stream = next(s for s in meta.get("streams", []) if s.get("codec_type") == "video")
        return VideoInfo(float(meta["format"]["duration"]), int(stream.get("width", 0)), int(stream.get("height", 0)))
    except (StopIteration, KeyError, ValueError, TypeError):
        return None


def count_frames(path: Path) -> int:
    """Number of decodable video frames (-1 if ffprobe cannot tell)."""
    result = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                  "stream=nb_read_frames", "-of", "csv=p=0", str(path)], PROBE_TIMEOUT_S)
    try:
        return int(result.stdout.decode().strip())
    except ValueError:
        return -1


def fit_size(width: int, height: int, max_width: int = DEFAULT_MAX_WIDTH, max_height: int = DEFAULT_MAX_HEIGHT) -> tuple[int, int]:
    """Largest even-sized frame with the reference's aspect ratio that fits in ``max_width x max_height``.

    Never upscales. An unknown size falls back to the box itself.
    """
    if not width or not height:
        return max_width, max_height
    scale = min(max_width / width, max_height / height, 1.0)
    return max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2)
