"""The renderer's status file: where the agent and the Stop hook learn how a render went."""
from __future__ import annotations

import json
import os
import time

from .. import environment

STATE_RUNNING = "running"
STATE_OK = "ok"
STATE_FAILED = "failed"

STATUS_FILENAME = "render-status.json"
LOG_FILENAME = "render.log"


class RenderFailure(Exception):
    """A render could not be completed. ``stage`` names where, ``str(self)`` says why, for the agent to act on."""

    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


def status_path():
    return environment.state_dir() / STATUS_FILENAME


def log_path():
    return environment.state_dir() / LOG_FILENAME


def read_status() -> dict | None:
    try:
        return json.loads(status_path().read_text())
    except (OSError, ValueError):
        return None


def write_status(**fields) -> None:
    """Merge ``fields`` into the status file. The write is atomic, so a reader never sees a half-written file."""
    environment.state_dir().mkdir(parents=True, exist_ok=True)
    current = read_status() or {}
    current.update(fields)
    current["updated_at"] = time.time()
    temp = status_path().with_suffix(".tmp")
    temp.write_text(json.dumps(current, ensure_ascii=False))
    os.replace(temp, status_path())


def process_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False
