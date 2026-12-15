"""The environment contract between the orchestrator and the code in the container.

Every variable name and default lives here, so the two sides cannot drift apart: the orchestrator imports nothing
from this package (it runs on the host) but writes exactly these names into ``docker run -e``; the in-container code
reads them only through the accessors below.
"""
from __future__ import annotations

import os
from pathlib import Path

ENV_RESULTS_DIR = "WHITEBOX_RESULTS_DIR"
ENV_SCENE_DIR = "WHITEBOX_SCENE_DIR"
ENV_REFERENCE_CLIP = "WHITEBOX_REFERENCE_CLIP"
ENV_DURATION_TOLERANCE_S = "WHITEBOX_DURATION_TOLERANCE_S"
ENV_STATE_DIR = "WHITEBOX_STATE_DIR"
ENV_MAX_STOP_BLOCKS = "WHITEBOX_MAX_STOP_BLOCKS"
ENV_RENDER_WORKERS = "WHITEBOX_RENDER_WORKERS"
ENV_CPUS = "WHITEBOX_CPUS"

INPUT_DIR = Path("/home/node/project/input")
DEFAULT_SCENE_DIR = "/home/node/project/scene"
DEFAULT_STATE_DIR = "/home/node/project/.whitebox"
DEFAULT_DURATION_TOLERANCE_S = 1.0
DEFAULT_MAX_STOP_BLOCKS = 12
DEFAULT_RENDER_WORKERS = 1
MIN_VIDEO_BYTES = 10_000
WHITEBOX_FILENAME = "whitebox.mp4"


def results_dir() -> Path:
    """Directory the deliverables are written to (empty path if unset, so callers fail on the missing file)."""
    return Path(os.environ.get(ENV_RESULTS_DIR, ""))


def scene_dir() -> Path:
    return Path(os.environ.get(ENV_SCENE_DIR, DEFAULT_SCENE_DIR))


def state_dir() -> Path:
    """Where the renderer keeps its status file, log and scratch space."""
    return Path(os.environ.get(ENV_STATE_DIR, DEFAULT_STATE_DIR))


def duration_tolerance_s() -> float:
    return float(os.environ.get(ENV_DURATION_TOLERANCE_S, DEFAULT_DURATION_TOLERANCE_S))


def max_stop_blocks() -> int:
    return int(os.environ.get(ENV_MAX_STOP_BLOCKS, DEFAULT_MAX_STOP_BLOCKS))


def render_workers() -> int:
    return int(os.environ.get(ENV_RENDER_WORKERS, DEFAULT_RENDER_WORKERS))


def reference_clip() -> Path | None:
    """The reference video: $WHITEBOX_REFERENCE_CLIP, else the only mp4 in the input directory, else None."""
    explicit = os.environ.get(ENV_REFERENCE_CLIP)
    if explicit:
        return Path(explicit)
    candidates = sorted(INPUT_DIR.glob("*.mp4"))
    return candidates[0] if len(candidates) == 1 else None
