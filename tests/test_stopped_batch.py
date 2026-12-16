"""A stopped run keeps unsubmitted and resumable work separate from training."""

import importlib.util
import json
from pathlib import Path

import pytest

path = Path(__file__).parents[1] / "exp/v8d/inventory.py"
spec = importlib.util.spec_from_file_location("inventory", path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def make(root, second):
    for host, mode in (("h4", "pending"), ("h5", second)):
        folder = root / host / "claude_code/deepseek-v4.1-flash"
        (folder / "meta").mkdir(parents=True)
        record = dict(
            id=host,
            lwm_clip_id=host,
            video="video.mp4",
            clip_start=0,
            clip_seconds=1,
            frames=24,
            fps="24/1",
            state=mode,
            status="batch_stop" if mode == "resumable" else mode,
        )
        for name in ("meta/manifest.jsonl", "batch_log.jsonl"):
            (folder / name).write_text(json.dumps(record) + "\n")


def test_stopped_explicitly_excludes_pending_and_resumable(tmp_path):
    make(tmp_path, "resumable")
    with pytest.raises(ValueError):
        module.inventory(tmp_path)
    complete, excluded = module.inventory(tmp_path, allow_pending=True)
    assert not complete and [v["state"] for v in excluded] == ["pending", "resumable"]


def test_stopped_refuses_a_live_batch(tmp_path):
    make(tmp_path, "running")
    with pytest.raises(ValueError, match="h5 still active"):
        module.inventory(tmp_path, allow_pending=True)
