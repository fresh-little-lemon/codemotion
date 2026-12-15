"""Stop hook: the agent may only finish once the deliverables are verifiably right.

Claude Code runs this when the agent tries to stop. It blocks with the concrete reason (and the render status) until
there is a runnable scene and a whitebox.mp4 that matches the reference: same duration, decodes cleanly, not blank.
A crashed or truncated render is therefore something the agent is told about, not something it never notices.
Comparison videos, README formatting and other audit packaging are post-processing and are not required.

Blocking is bounded (``WHITEBOX_MAX_STOP_BLOCKS``): a container that cannot satisfy the check still ends, and the
orchestrator then judges the attempt with the same validator (:mod:`whitebox_runtime.attempt_outcome`).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import deliverable_validation, environment
from .render import status as render_status

SOURCE_PATTERNS = ("*.ts", "*.js", "*.mjs")


def scene_has_source(scene: Path) -> bool:
    """True if the scene has its own source (not just dependency files, which node_modules would otherwise supply)."""
    return any("node_modules" not in path.parts for pattern in SOURCE_PATTERNS for path in scene.rglob(pattern))


def collect_problems() -> list[str]:
    problems: list[str] = []
    current = render_status.read_status() or {}
    if current.get("state") == render_status.STATE_RUNNING:
        problems.append(f"A render is still running ({current.get('frames_done', '?')}/{current.get('frames_total', '?')} "
                        "frames). Wait for it with `whitebox-render --wait`; do not edit the scene source meanwhile "
                        "and do not stop yet.")
    elif current.get("state") == render_status.STATE_FAILED:
        problems.append(f"The last render FAILED at stage '{current.get('stage', '?')}': {current.get('error', 'unknown error')}. "
                        "Fix the cause and run `whitebox-render` again; the previous whitebox.mp4 (if any) was left untouched.")
    problems += deliverable_validation.validate(environment.results_dir() / environment.WHITEBOX_FILENAME).problems
    if not scene_has_source(environment.scene_dir()):
        problems.append("scene source (*.ts/*.js/*.mjs) is missing under the scene directory.")
    return problems


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        event = {}
    problems = collect_problems()
    if not problems:
        return 0
    counter = Path("/tmp") / f"stop_blocks_{event.get('session_id', 'unknown')}"
    blocks = int(counter.read_text()) if counter.is_file() else 0
    if blocks >= environment.max_stop_blocks():
        return 0
    counter.write_text(str(blocks + 1))
    print(json.dumps({"decision": "block", "reason": (
        "The deliverables are not acceptable yet:\n- " + "\n- ".join(problems) + "\n"
        "Fix these, then finish again. Comparison video/JPEG/README are post-processing and are not required.")},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
