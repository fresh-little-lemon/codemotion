"""Preparing an item's workspace on the host before its container starts, and settling what it leaves behind."""
from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path, PurePosixPath

try:
    import fcntl
except ImportError:                                  # pragma: no cover - the orchestrator runs on Linux hosts
    fcntl = None

from .goal import render_goal
from .layout import CONTAINER_HOME, CONTAINER_SKILLS, OutputLayout
from .settings import ModelSettings, RunSettings
from .scaffolds.codex import build_codex_config, render_toml
from .utils import utc_stamp

log = logging.getLogger("whitebox.workspace")

STOP_HOOK_COMMAND = "python3 -m whitebox_runtime.stop_hook"
WORLD_WRITABLE = 0o777        # the container runs as the invoking user, but NFS squashing makes 0o777 the safe choice
# Must match image/whitebox_runtime/environment.py's WHITEBOX_FILENAME exactly -- a shared-name contract, not a
# shared import: the orchestrator runs on the host and never imports the in-container package (see architecture.md).
WHITEBOX_FILENAME = "whitebox.mp4"


class MissingSessionTranscript(FileNotFoundError):
    """The recorded conversation cannot be resumed; isolate this item."""


def set_aside_previous_run(layout: OutputLayout, item_id: str, reason: str) -> Path | None:
    """Move an earlier run's workspace and trace into ``attempts/<id>/<timestamp>/``. Never deletes. The goal file
    and any pending/published whitebox video are not moved aside: goal.txt is about to be rewritten (it is pure
    output of item+template, nothing to preserve) and a published video belongs to whichever run most recently
    produced a valid one, not to this specific attempt's history."""
    workspace, trace_dir = layout.workspace(item_id), layout.trace_dir(item_id)
    if not workspace.exists() and not trace_dir.exists():
        return None
    destination = layout.root / "attempts" / item_id / utc_stamp()
    counter = 0
    while destination.exists():
        counter += 1
        destination = destination.with_name(f"{destination.name}-{counter}")
    destination.mkdir(parents=True, exist_ok=True)
    if workspace.exists():
        shutil.move(str(workspace), str(destination / "workspace"))
    if trace_dir.exists():
        shutil.move(str(trace_dir), str(destination / "trace"))
    try:
        (destination / "attempt_info.json").write_text(
            json.dumps({"item_id": item_id, "reason": reason, "moved_at": utc_stamp()}))
    except OSError:
        pass
    log.info("[%s] previous run moved to %s (%s)", item_id, destination, reason)
    return destination


def _make_directories(layout: OutputLayout, item_id: str) -> None:
    workspace, trace_dir, pending = layout.workspace(item_id), layout.trace_dir(item_id), layout.whitebox_pending_dir(item_id)
    agent_home = workspace / (".codex" if layout.scaffold == "codex" else ".claude")
    for directory in (agent_home, layout.trace_logs(item_id), pending, layout.goal_file(item_id).parent,
                      layout.whitebox_video(item_id).parent):
        directory.mkdir(parents=True, exist_ok=True)
    # The mount targets must exist and belong to the mapped user before docker creates them: docker would create a
    # missing target's parents as root, the agent could then not write project/, and (observed) renamed the whole of
    # project/ to work around it, which defeats the read-only mount of the input video.
    for directory in (workspace / "project", workspace / "project" / "input"):
        directory.mkdir(parents=True, exist_ok=True)
    for directory in (workspace, workspace / "project", workspace / "project" / "input", trace_dir, layout.trace_logs(item_id),
                      pending, layout.goal_file(item_id).parent, layout.whitebox_video(item_id).parent):
        os.chmod(directory, WORLD_WRITABLE)


def _link_skills(workspace: Path, scaffold: str = "claude_code") -> None:
    """Point the agent's skills directory at the copy baked into the image (/opt/skills, root-owned, so the agent cannot
    change it). The link target only exists inside the container, which is why it dangles on the host."""
    link = workspace / (".agents" if scaffold == "codex" else ".claude") / "skills"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.is_file():
        link.unlink()
    elif link.is_dir():                     # left by an older layout that mounted a host copy here
        shutil.rmtree(link)
    link.symlink_to(CONTAINER_SKILLS)


def _append_manifest_line(layout: OutputLayout, item: dict) -> None:
    """Append this item's static fields as one line of ``meta/manifest.jsonl``, keyed by ``id`` -- same append-only,
    latest-line-wins convention as ``batch_log.jsonl`` (a reader keeps only the newest line per id). Locked (where
    available) so concurrently-starting items never interleave two partial lines; a plain append cannot corrupt an
    *earlier* line even without a lock, only the ordering of whole lines from different items could race, which
    latest-line-wins already tolerates."""
    path = layout.manifest_file
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(item, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.write(line)
            handle.flush()
        finally:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_UN)


def prepare_workspace(settings: RunSettings, model: ModelSettings, layout: OutputLayout, item: dict,
                      goal_template: str, *, continue_session: bool, session_path: str | None = None,
                      state_managed: bool = True) -> bool:
    """Create everything the container needs. Returns True if an unfinished earlier run is continued in place
    (same workspace, same native session, traces appended), False if the item starts fresh."""
    item_id = item["id"]
    # State decides resume. A missing transcript is a data error, never a fresh run.
    if continue_session and (not session_path or not Path(session_path).is_file()):
        raise MissingSessionTranscript("recorded session transcript is missing; refusing a fresh conversation")
    if not continue_session:
        set_aside_previous_run(layout, item_id, reason="rerun")
    _make_directories(layout, item_id)
    _link_skills(layout.workspace(item_id), layout.scaffold)
    layout.goal_file(item_id).write_text(render_goal(goal_template, item, layout), encoding="utf-8")
    # cleanupPeriodDays: Claude Code deletes transcripts older than this at session start (default 30). Here a workspace
    # IS the research artifact, and a run resumed after a long pause must still find its own transcript. The Stop hook is
    # the deterministic completion check next to /goal's conversation-only evaluator.
    if layout.scaffold == "codex":
        (layout.workspace(item_id) / ".codex" / "config.toml").write_text(
            render_toml(build_codex_config(settings, model)), encoding="utf-8")
    else:
        claude_settings = {"cleanupPeriodDays": settings.cleanup_period_days,
                           "hooks": {"Stop": [{"hooks": [{"type": "command", "command": STOP_HOOK_COMMAND}]}]}}
        (layout.workspace(item_id) / ".claude" / "settings.json").write_text(json.dumps(claude_settings, indent=2))
    if not state_managed and not continue_session:
        # The item's static fields never change between runs, so a resumed/adopted item does not need another
        # line: the one written when it first started already describes it, and re-appending on every resume
        # would just accumulate identical duplicates across a long batch's orchestrator restarts.
        _append_manifest_line(layout, item)
    return continue_session


def publish_whitebox(layout: OutputLayout, item_id: str) -> Path | None:
    """Move the renderer's output (a fixed filename inside the per-item pending directory it was given via
    ``WHITEBOX_RESULTS_DIR``, since ``whitebox_runtime``'s renderer only knows how to write a fixed filename into a
    directory, not a full path -- see ``image/whitebox_runtime/render/cli.py``) to its flat, published location.
    Resolve a deliverable link using the container's mounts, and publish a regular
    file that remains usable after workspace archival. Unresolvable links stay in
    pending for a later resume; never discard their evidence as a missing render.
    Returns the published path, or None if there is no usable output."""
    pending = layout.whitebox_pending_dir(item_id) / WHITEBOX_FILENAME
    published = None
    if pending.is_symlink():
        target = PurePosixPath(os.readlink(pending))
        mounts = ((PurePosixPath(CONTAINER_HOME), layout.workspace(item_id)),
                  (PurePosixPath(layout.container_whitebox_pending), pending.parent))
        source = None
        if target.is_absolute():
            for container_root, host_root in mounts:
                if target.is_relative_to(container_root):
                    source = host_root.joinpath(*target.relative_to(container_root).parts)
                    break
        else:
            source = pending.parent.joinpath(*target.parts)
        try:
            source = source.resolve(strict=True) if source is not None else None
        except (OSError, RuntimeError):
            source = None
        if (source is None or not source.is_file() or
                not any(source.is_relative_to(root.resolve()) for _, root in mounts)):
            log.warning("[%s] keeping unresolved deliverable link: %s", item_id, target)
            return None
        destination = layout.whitebox_video(item_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_suffix(".publishing")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        published = destination
    elif pending.is_file():
        destination = layout.whitebox_video(item_id)
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(pending, destination)
        published = destination
    shutil.rmtree(layout.whitebox_pending_dir(item_id), ignore_errors=True)
    return published
