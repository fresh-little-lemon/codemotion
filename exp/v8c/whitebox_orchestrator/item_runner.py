"""Run one item: launch (or adopt) its container, supervise it, and turn what it left behind into a result record."""
from __future__ import annotations

import json
import logging
import os
import shutil
import hashlib
import re
from datetime import datetime
import uuid
import subprocess
import time
from pathlib import Path

from .containers import DOCKER_STOP_TIMEOUT_S
from .context import BatchContext
from .entry_script import PROXY_NOT_READY_MARKER
from .utils import directory_size_bytes, read_text, utc_stamp
from .watchdog import ItemWatchdog
from .workspace import MissingSessionTranscript, prepare_workspace, publish_whitebox
from .task_state import StateConflict
from .native_session import codex_session_receipt

log = logging.getLogger("whitebox.item")

WATCH_INTERVAL_S = 30
FFPROBE_TIMEOUT_S = 120

STATUS_SUCCESS = "success"
STATUS_RUNNING = "running"                    # a live marker, always superseded by a terminal status once the item ends
STATUS_VIDEO_MISMATCH = "video_mismatch"      # a video exists but its length does not match the reference
STATUS_NO_VIDEO = "no_video"
STATUS_SOURCE_CHANGED = "source_changed"      # the source file changed since the item list was made; not started
STATUS_RUNNER_ERROR = "runner_error"
STOPPED_BY_EXTERNAL = ("hung", "timeout", "batch_stop", "scaled_down")
ATTEMPT_FAILURES = ("fail_fatal", "fail_stalled", "gave_up")
# What a reader of batch_log.jsonl sees first on every line: which item, and how its run ended.
BATCH_LOG_LEADING_FIELDS = ("id", "status")


def container_started_epoch(value: str) -> float:
    """Parse Docker RFC3339Nano timestamps on the deployed Python 3.10 too."""
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})", value)
    if match is None:
        raise ValueError("invalid Docker StartedAt timestamp")
    date, fraction, zone = match.groups()
    normalized = date + ("." + fraction.ljust(6, "0")[:6] if fraction else "")
    return datetime.fromisoformat(normalized + ("+00:00" if zone == "Z" else zone)).timestamp()


def batch_log_line(record: dict) -> str:
    """One line of ``batch_log.jsonl``: ``id`` and ``status`` first, then the rest in the order the record was built.

    A record holds only runtime/outcome fields (status, timing, attempts, exit info, ...) -- an item's static
    descriptive fields (source_path, video, title, clips, ...) live only in ``meta/manifest.jsonl``, joined by
    ``id``, so they are never duplicated between the two files. This function only reorders keys; see
    ``layout.py``'s module docstring for the split.
    """
    leading = {key: record[key] for key in BATCH_LOG_LEADING_FIELDS if key in record}
    rest = {key: value for key, value in record.items() if key not in leading}
    return json.dumps({**leading, **rest}, ensure_ascii=False) + "\n"


def source_problem(item: dict) -> str | None:
    """None if the source video is still the file the item list was made from.

    The dataset is updated incrementally, so a file can be replaced between listing and launch; the agent would then
    rebuild a different video than the one ``clip_seconds`` (and the length check on the result) refer to.
    """
    try:
        size = os.stat(item["video"]).st_size
    except OSError as exc:
        return f"source video unreadable: {exc}"
    if item.get("bytes") is not None and size != item["bytes"]:
        return f"source video changed: {size} bytes on disk, {item['bytes']} in the item list"
    return None


def decide_status(whitebox_s: float | None, reference_s: float, tolerance_s: float, stopped_by: str,
                  attempt_decision: str) -> str:
    """The final status of an item run. Pure, so every branch can be tested.

    A readable video is stronger evidence than the container's own exit word (never written if the container was killed
    from outside after it had already produced a deliverable), but a readable file is not enough: a crashed render still
    leaves a valid-looking mp4 holding the frames it managed to write. Its length has to match the reference clip.
    """
    if whitebox_s:
        if not reference_s or abs(whitebox_s - reference_s) <= tolerance_s:
            return STATUS_SUCCESS
        return STATUS_VIDEO_MISMATCH
    if stopped_by in STOPPED_BY_EXTERNAL:
        return stopped_by
    if attempt_decision in ATTEMPT_FAILURES:
        return attempt_decision
    return STATUS_NO_VIDEO


class ItemRunner:
    def __init__(self, context: BatchContext):
        self.ctx = context

    # ---- public ---------------------------------------------------------------------------------------------
    def run(self, item: dict, adopt: str | None = None) -> dict:
        """Claim or adopt one database attempt, then update that same task row."""
        ctx, item_id = self.ctx, item["id"]
        if ctx.stop.is_set():
            return {"id": item_id, "status": "not_started"}
        store = ctx.state_store
        if store is None:
            raise RuntimeError("authoritative task state is required")
        token, identity, kind = None, None, "adopt" if adopt else None
        launch_confirmed = bool(adopt)
        try:
            prior = store.get(item_id)
            identity = ctx.containers.identity(adopt) if adopt else None
            kind = "adopt" if adopt else "fresh" if prior["state"] == "pending" else "resume"
            token, record = store.claim(item_id, kind, container=identity, expected_version=prior["row_version"])
            store.export_snapshot()
            if adopt:
                name, continue_session, launch_error = adopt, True, ""
                # claim(adopt) already commits this exact container and fences
                # the former manager. Start supervising without another full
                # batch export for an identical running record.
            else:
                problem = source_problem(item)
                if problem:
                    raise FileNotFoundError(problem)
                continue_session = kind == "resume"
                if not continue_session and ctx.settings.scaffold == "claude_code":
                    sid = record.get("session_id") or str(uuid.uuid4())
                    path = ctx.layout.workspace(item_id)/".claude"/"projects"/"-home-node-project"/(sid+".jsonl")
                    record = store.bind_session(token, sid, str(path), confirmed=False)
                sid = record.get("session_id")
                if not sid and (continue_session or ctx.settings.scaffold == "claude_code"):
                    raise RuntimeError("task has no recorded session identity")
                try:
                    prepare_workspace(ctx.settings, ctx.model, ctx.layout, item, ctx.goal_template,
                                      continue_session=continue_session, session_path=record.get("session_path"))
                except MissingSessionTranscript as error:
                    record = store.record_failure(token, dict(id=item_id, status="session_missing",
                        launch_started=False, finished_at=utc_stamp(), error=str(error)), state="blocked")
                    store.export_snapshot()
                    log.error("[%s] recorded transcript missing; item blocked", item_id)
                    return record
                name = ctx.containers.name(item_id)
                identity = ctx.containers.launch(ctx.settings, ctx.model, ctx.layout, item,
                                                 continue_session, session_id=sid, attempt_id=token.attempt_id)
                launch_confirmed = True
                store.record_running(token, identity)
                launch_error = ""
                record = store.get(item_id)
                store.export_snapshot()
            record.update(continued=continue_session, adopted=bool(adopt))
            log.info("[%s] %s", item_id, "adopt" if adopt else kind)
            started = container_started_epoch(identity["started_at"])
            waiter = subprocess.Popen(["docker", "wait", name], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            stopped_by = self._supervise(item_id, name, waiter, started, token=token)
            if stopped_by is None:
                return record  # Exact live attempt stays running for next manager adoption.
            return self._finalise(record, item, name, waiter, launch_error, stopped_by, started, token=token)
        except Exception as error:
            # The stop flag can make the scheduler leave its polling loop before
            # it collects this future. Preserve the original exception here,
            # before reconciliation can itself fail or replace the traceback.
            log.exception("[%s] supervisor failed; detaching batch for reconciliation", item_id)
            # A supervisor error is not a free container slot. Stop dispatching
            # before reporting it; detached agent work remains available to adopt.
            ctx.stop.set()
            if token is None:
                raise
            # Only this attempt owner may change the row; a stale manager cannot overwrite its successor.
            try:
                # Inspect a successful inventory before declaring any attempt
                # finished. A failed inspect alone does not prove absence.
                found = ctx.containers.find().get(item_id)
                if found:
                    possible = ctx.containers.identity(found[0])
                    if (possible.get("item") == item_id and
                            (possible.get("id") == (identity or {}).get("id") or
                             possible.get("attempt_id") == token.attempt_id)):
                        store.record_running(token, possible)
                        store.export_snapshot()
                    raise  # Preserve exact attempt ownership, even after a supervisor failure.
                failure_state = "blocked" if isinstance(error, FileNotFoundError) or kind == "resume" else "pending" if not launch_confirmed else None
                store.record_failure(token, dict(id=item_id, status="launch_error" if not launch_confirmed else STATUS_RUNNER_ERROR,
                    launch_started=launch_confirmed, finished_at=utc_stamp(), error=str(error)[-600:]), state=failure_state)
                store.export_snapshot()
            except StateConflict:
                log.warning("[%s] ignoring stale attempt result", item_id)
            raise

    # ---- supervision ----------------------------------------------------------------------------------------
    def _supervise(self, item_id: str, name: str, waiter: subprocess.Popen, started: float, *, token=None) -> str | None:
        """Wait for the container to exit. Returns why it ended (``exited`` / ``hung`` / ``timeout``), or None if the
        orchestrator was told to stop (then only the ``docker wait`` client is killed, never the container).

        There is no fixed working-time limit: a heartbeat watchdog follows what the agent is doing and how long its
        silences usually last. In ``shadow`` mode it only logs; the item is then stopped only after ``hang_timeout_min``
        without any progress, or at the ``container_timeout_s`` safety limit.
        """
        ctx, settings = self.ctx, self.ctx.settings
        watchdog = ItemWatchdog(item_id, name, ctx.layout.trace_dir(item_id), ctx.layout.workspace(item_id) / "project",
                                ctx.registry, mode=settings.watchdog_mode, floor_s=settings.watchdog_floor_s,
                                cap_s=settings.watchdog_cap_s, model_floor_s=settings.watchdog_model_floor_s,
                                scaffold=settings.scaffold)
        hang_s = settings.hang_timeout_min * 60
        try:
            while waiter.poll() is None:
                ctx.stop.wait(WATCH_INTERVAL_S)
                if ctx.stop.is_set():
                    waiter.kill()
                    return None
                if token is not None:
                    self._sync_attempts(token, item_id)
                if waiter.poll() is not None:
                    return "exited"
                try:
                    verdict = watchdog.poll(WATCH_INTERVAL_S)
                except Exception as exc:  # noqa: BLE001 - the watchdog must never take the item down
                    log.warning("[%s] watchdog error: %r", item_id, exc)
                    verdict = None
                idle = time.time() - watchdog.silence_start
                if verdict == "hung" or idle > hang_s or time.time() - started > settings.container_timeout_s:
                    reason = "hung" if verdict == "hung" or idle > hang_s else "timeout"
                    log.warning("[%s] %s: no progress for %.0f min, stopping", item_id, reason, idle / 60)
                    ctx.containers.stop_item(item_id)
                    return reason
        finally:
            watchdog.close()
        return "exited"

    def _sync_attempts(self, token, item_id):
        if self.ctx.settings.scaffold == "codex":
            session = codex_session_receipt(self.ctx.layout, item_id, token.attempt_id)
            if session:
                current = self.ctx.state_store.get(item_id)
                if (current.get("session_id"), current.get("session_path")) != (session["session_id"], session["session_path"]):
                    self.ctx.state_store.bind_session(token, **session)
                    self.ctx.state_store.export_snapshot()
        else:
            current = self.ctx.state_store.get(item_id)
            if current.get("session_confirmed") is False and current.get("session_path"):
                path = Path(current["session_path"])
                if path.is_file() and path.stat().st_size:
                    self.ctx.state_store.bind_session(token, current["session_id"], str(path),
                                                      session_bytes=path.stat().st_size)
                    self.ctx.state_store.export_snapshot()
        raw = read_text(self.ctx.layout.outcomes_file(item_id))
        rows = []
        for line in raw.splitlines(keepends=True):
            if not line.endswith("\n"): break
            if line.strip(): rows.append(json.loads(line))
        if self.ctx.state_store.record_attempts(token, rows) is not None:
            self.ctx.state_store.export_snapshot()

    # ---- result ---------------------------------------------------------------------------------------------
    def _finalise(self, record: dict, item: dict, name: str, waiter: subprocess.Popen, launch_error: str,
                  stopped_by: str, started: float, *, token=None) -> dict:
        ctx, layout, item_id = self.ctx, self.ctx.layout, item["id"]
        if token is not None:
            self._sync_attempts(token, item_id)
        exit_code, error_text = None, ""
        try:
            out, err = waiter.communicate(timeout=DOCKER_STOP_TIMEOUT_S + 90)
            exit_code = int(out.strip()) if out.strip().lstrip("-").isdigit() else None
            logs = subprocess.run(["docker", "logs", "--tail", "20", name], capture_output=True, text=True)
            error_text = launch_error or err or logs.stdout + logs.stderr
            ctx.containers.remove_finished(name)
        except subprocess.TimeoutExpired:
            error_text = "docker client did not exit after stop"
        if ctx.stop.is_set() and stopped_by == "exited":
            stopped_by = "batch_stop"
        with ctx.lock:
            if item_id in ctx.scaled_down and stopped_by == "exited":
                stopped_by = "scaled_down"      # stopped to lower the concurrency; requeued, continues in place later
        claude_exit = read_text(layout.exit_file(item_id)).strip() or None
        publish_whitebox(layout, item_id)   # idempotent: a no-op if this attempt's render never produced a file
        final_video = layout.whitebox_video(item_id)
        info = self._probe_video(final_video)
        whitebox_s = info.get("duration")
        record.update(whitebox_frames=info.get("frames"), whitebox_fps=info.get("fps"),
                      frame_count_match=(info.get("frames")==item["frames"] if item.get("frames") and info else None))
        reference_s = float(item.get("clip_seconds") or 0)
        record.update({
            "finished_at": utc_stamp(), "elapsed_s": round(time.time() - started, 1), "exit_code": exit_code,
            "stopped_by": stopped_by, "claude_exit": claude_exit,
            "proxy_not_ready": PROXY_NOT_READY_MARKER in read_text(layout.proxy_log(item_id)),
            "docker_stderr_tail": error_text[-600:],
            "deliverables": ["whitebox.mp4"] if final_video.is_file() else [],
            "whitebox_s": whitebox_s, "whitebox_ref_s": reference_s or None,
            "attempts": [json.loads(line) for line in read_text(layout.outcomes_file(item_id)).splitlines() if line.strip()],
        })
        if ctx.settings.scaffold == "codex":
            record["agent_exit"] = record.pop("claude_exit")
            record["scaffold"] = "codex"
        record["status"] = decide_status(whitebox_s, reference_s, ctx.settings.duration_tolerance_s, stopped_by,
                                         claude_exit or "")
        if (exit_code is not None and record["status"] != STATUS_SUCCESS
                and ctx.state_store.get(item_id).get("session_confirmed") is False):
            # The container has ended and _sync_attempts has checked its final
            # native receipt/transcript. A reserved UUID is not a conversation.
            record["native_session_not_started"] = True
        video_only = (record["status"] == STATUS_SUCCESS
                      and ctx.settings.completed_artifacts == "whitebox-only"
                      and record["finished_at"] >= ctx.settings.completed_cleanup_since
                      and item_id not in ctx.settings.completed_keep_items
                      and not any(record.get(key) for key in
                                  ("preserve_evidence", "analysis_sample", "incident_evidence")))
        if ctx.settings.drop_node_modules and record["status"] == STATUS_SUCCESS and not video_only:
            self._drop_node_modules(record, layout.workspace(item_id))
        record["workspace_mb"] = round(directory_size_bytes(layout.workspace(item_id)) / 2**20, 1)
        record["trace_mb"] = round(directory_size_bytes(layout.trace_dir(item_id)) / 2**20, 1)
        log.info("[%s] %s in %.0fs, attempts=%d, whitebox=%ss, ws=%sMB", item_id, record["status"], record["elapsed_s"],
                 len(record["attempts"]), whitebox_s, record["workspace_mb"])
        if record["status"] == STATUS_SUCCESS:
            record["outputs"] = self._artifacts(layout, item_id, include_scene=not video_only)
        else:
            record["outputs"] = []
        if token is None:
            raise RuntimeError("final result requires its claimed attempt token")
        record = ctx.state_store.finish(token, record)
        ctx.state_store.export_snapshot()
        self._notify_finished(item_id, record)
        return record

    def _notify_finished(self, item_id: str, record: dict) -> None:
        """Tell the optional archiver that an item's record is in batch_log. Its problems are its own: they are logged and
        never reach the item or the batch."""
        hook = self.ctx.on_item_finished
        if hook is None:
            return
        try:
            hook(item_id, dict(record))
        except Exception:  # noqa: BLE001
            log.exception("[%s] on_item_finished hook failed", item_id)

    def _probe_video(self, path: Path) -> dict:
        """Duration of ``path`` via ffprobe in the agent image (the hosts have no ffprobe), or None if unreadable."""
        if not path.is_file():
            return {}
        result = subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{path.parent}:/v:ro",
                                 "--entrypoint", "ffprobe", self.ctx.settings.image, "-v", "error", "-show_entries",
                                 "format=duration:stream=avg_frame_rate,nb_frames", "-select_streams", "v:0", "-of", "json", f"/v/{path.name}"],
                                capture_output=True, text=True, timeout=FFPROBE_TIMEOUT_S)
        try:
            row = json.loads(result.stdout)
            video = row["streams"][0]
            count = video.get("nb_frames", "")
            return dict(duration=float(row["format"]["duration"]), fps=video["avg_frame_rate"],
                        frames=int(count) if count.isdigit() else None)
        except (ValueError, KeyError, IndexError):
            return {}

    @staticmethod
    def _drop_node_modules(record: dict, workspace: Path) -> None:
        """node_modules is regenerable from package.json / the lockfile and costs 100+ MB per project."""
        for directory in workspace.glob("project/**/node_modules"):
            if directory.is_dir() and "node_modules" not in directory.parent.parts:
                shutil.rmtree(directory, ignore_errors=True)
                record.setdefault("dropped", []).append(str(directory.relative_to(workspace)))

    @staticmethod
    def _artifacts(layout: OutputLayout, item_id: str, *, include_scene=True) -> list[dict]:
        candidates = [(layout.whitebox_video(item_id), "generated_video")]
        scene = layout.workspace(item_id)/"project"/"scene"
        if include_scene and scene.is_dir():
            candidates.extend((p, "scene_source") for p in sorted(scene.rglob("*"))
                              if p.is_file() and not p.is_symlink()
                              and not {"node_modules", ".git", ".cache"}.intersection(p.relative_to(scene).parts))
        result = []
        for path, kind in candidates:
            if not path.is_file() or path.is_symlink():
                continue
            before = path.stat(); digest = hashlib.sha256()
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024*1024), b""): digest.update(block)
            after = path.stat()
            if (before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_ino,after.st_size,after.st_mtime_ns):
                raise RuntimeError("generated artifact changed during hashing")
            result.append(dict(path=path.relative_to(layout.root).as_posix(), kind=kind,
                               bytes=after.st_size, sha256=digest.hexdigest()))
        return result
