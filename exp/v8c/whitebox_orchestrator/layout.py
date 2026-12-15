"""Where everything lives: the on-disk layout of a batch's output and the matching paths inside the container.

::

    <output_dir>/<scaffold>/<model>/
        batch_state.sqlite3   authoritative task/session/attempt state, transactionally updated
        batch_log.jsonl        one current record per item, including attempt history (no static item fields --
                                join against meta/manifest.jsonl by id for those)
        run/<ts>.json          what produced the batch: code revision, image, config, goal template
        trace/<id>/            capture-proxy records (<id>.jsonl, .wire/, .journal.jsonl) and log/ (stream, outcomes, ...)
        workspace/<id>/        the agent's /home/node: project/ plus native .claude/ or .codex/ session state
        goal/<id>.txt          the rendered task text, re-read on every attempt including retries
        whitebox/<id>.mp4      the deliverable video, flat (no per-id subfolder)
        meta/manifest.jsonl    one line per item: source fields plus generated outputs and archive locations
        attempts/<id>/<ts>/    earlier runs of an item that were set aside, never deleted

"run" and "manifest" name two different things on purpose (batch provenance vs. per-item input/output mapping) so neither
word is ambiguous between them. The scaffold component (``claude_code`` by default, or ``codex``) is part of the
layout contract used by backup and trajectory export consumers.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .settings import ConfigError, SCAFFOLDS

SCAFFOLD = "claude_code"
CONTAINER_HOME = "/home/node"
CONTAINER_PROJECT = f"{CONTAINER_HOME}/project"
CONTAINER_SKILLS = "/opt/skills"
CONTAINER_TRACE = "/trace"
CONTAINER_GOAL_FILE = "/goal.txt"
CONTAINER_WHITEBOX_PENDING = "/whitebox-pending"


@dataclass(frozen=True)
class OutputLayout:
    """Host-side paths of one batch, for one model."""
    output_dir: Path
    model_name: str
    scaffold: str = SCAFFOLD

    def __post_init__(self) -> None:
        if self.scaffold not in SCAFFOLDS:
            raise ConfigError(f"scaffold must be one of {SCAFFOLDS}, got {self.scaffold!r}")

    @property
    def root(self) -> Path:
        return self.output_dir / self.scaffold / self.model_name

    @property
    def batch_log(self) -> Path:
        return self.root / "batch_log.jsonl"

    @property
    def state_db(self) -> Path:
        import os
        return Path(os.environ.get("CODEMOTION_STATE_DIR", self.root)) / "batch_state.sqlite3"

    @property
    def run_dir(self) -> Path:
        """Batch-provenance snapshots (``<ts>.json``: code revision, image, config, goal template). Not the
        per-item manifest -- see ``manifest_file``."""
        return self.root / "run"

    @property
    def manifest_file(self) -> Path:
        """One exported row per item: source fields, lifecycle, generated outputs and archive receipts.
        Generated paths are relative to ``root``; source paths retain their input spelling. Join the
        human-readable status snapshot by ``id``. SQLite is the authority for both exported files."""
        return self.root / "meta" / "manifest.jsonl"

    def workspace(self, item_id: str) -> Path:
        return self.root / "workspace" / item_id

    def trace_dir(self, item_id: str) -> Path:
        return self.root / "trace" / item_id

    def trace_logs(self, item_id: str) -> Path:
        return self.trace_dir(item_id) / "log"

    def goal_file(self, item_id: str) -> Path:
        return self.root / "goal" / f"{item_id}.txt"

    def whitebox_video(self, item_id: str) -> Path:
        return self.root / "whitebox" / f"{item_id}.mp4"

    def whitebox_pending_dir(self, item_id: str) -> Path:
        """Per-item landing directory for the in-container renderer, which only knows how to write a fixed filename
        (``whitebox.mp4``) into a directory it is given (``WHITEBOX_RESULTS_DIR``), not a full output path. Hidden
        under ``whitebox/`` so it shares that part's disk; never part of the published layout -- ``_finalise`` moves
        the finished file out to ``whitebox_video()`` and removes this directory, leaving nothing behind on success
        or failure alike."""
        return self.root / "whitebox" / ".pending" / item_id

    def exit_file(self, item_id: str) -> Path:
        return self.trace_logs(item_id) / f"{item_id}.exit"

    def outcomes_file(self, item_id: str) -> Path:
        return self.trace_logs(item_id) / f"{item_id}.outcomes.jsonl"

    def proxy_log(self, item_id: str) -> Path:
        return self.trace_logs(item_id) / f"{item_id}.proxy.log"

    def claude_sessions(self, item_id: str) -> list[Path]:
        """Discover legacy transcript candidates for initial import; SQLite decides runtime continuation."""
        projects = self.workspace(item_id) / ".claude" / "projects"
        return list(projects.glob("*/*.jsonl")) if projects.is_dir() else []

    # ---- the same locations as the container sees them -------------------------------------------------
    @property
    def container_trace(self) -> str:
        return CONTAINER_TRACE

    def container_trace_logs(self) -> str:
        return f"{CONTAINER_TRACE}/log"

    @property
    def container_goal_file(self) -> str:
        """Read-only bind mount of this item's single rendered goal file -- not a directory, see ``containers.py``'s
        note on bind-mounting a file that must already exist on the host."""
        return CONTAINER_GOAL_FILE

    @property
    def container_whitebox_pending(self) -> str:
        """Mounted at ``WHITEBOX_RESULTS_DIR``; see ``whitebox_pending_dir``."""
        return CONTAINER_WHITEBOX_PENDING

    @staticmethod
    def container_clip(item_id: str) -> str:
        """The reference video inside the container (a read-only mount for whole videos)."""
        return f"{CONTAINER_PROJECT}/input/{item_id}.mp4"
