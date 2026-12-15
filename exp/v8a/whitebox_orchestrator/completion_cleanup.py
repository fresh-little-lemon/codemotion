"""Opt-in cleanup of one completed run, keeping its video and state records.

The authoritative task row contains the recoverable cleanup receipt. Only a
single background worker removes files; neither a session-file scan nor an
unsuccessful container inspection grants permission to remove anything.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
import logging
from pathlib import Path, PurePosixPath
import shutil
import stat
import threading

from .task_state import StateConflict

log = logging.getLogger("whitebox.completion_cleanup")


def _timestamp(value):
    if not isinstance(value, str) or not value:
        raise ValueError("cleanup requires an explicit UTC completion cutover")
    if len(value) == 16 and value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("completion timestamps must include a timezone")
    return parsed.astimezone(timezone.utc)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _item_id(item):
    if (not isinstance(item, str) or not item or item in (".", "..")
            or any(character in item for character in ("/", "\\", "\0", ":"))):
        raise ValueError("cleanup item must be one exact path component")
    return item


def _link(info):
    # Windows junctions/reparse points and POSIX symlinks must not be traversed.
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


class CompletionCleaner:
    """The on_item_finished/close interface used by the optional archiver.

    container_exited(item_id, authoritative_record) must return the literal
    True only after proving both the exact agent and its capture have ended.
    An exception leaves a pending receipt for a later manager restart.
    """
    def __init__(self, store, layout, *, enabled=False, cutover_at=None,
                 preserve_items=(), container_exited=None):
        self.store, self.layout = store, layout
        self.enabled = enabled is True
        self.cutover = _timestamp(cutover_at) if self.enabled else None
        self.preserve_items = frozenset(_item_id(item) for item in preserve_items)
        if self.enabled and not callable(container_exited):
            raise ValueError("enabled cleanup requires an actual container-exit checker")
        self.container_exited = container_exited
        self.root = Path(layout.root).resolve()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._closed = False
        self._futures = {}
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="completion-cleanup") if self.enabled else None

    def _targets(self, item):
        _item_id(item)
        return (f"workspace/{item}", f"trace/{item}", f"goal/{item}.txt",
                f"whitebox/.pending/{item}", f"attempts/{item}")

    def _eligible(self, record, run, epoch=None):
        if (not self.enabled or record["id"] in self.preserve_items
                or record.get("preserve_evidence") or record.get("analysis_sample")
                or record.get("incident_evidence")):
            return False
        if (record.get("state") != "succeeded" or record.get("status") != "success"
                or record.get("active_attempt") is not None or not run
                or record.get("started_at") != run
                or (epoch is not None and record.get("owner_epoch") != epoch)):
            return False
        try:
            return _timestamp(record.get("finished_at")) >= self.cutover
        except (TypeError, ValueError):
            return False

    def _save(self, item, run, epoch, change):
        with self.store._transaction() as db:
            row = self.store._row(db, item)
            current = self.store._record(db, row)
            if not self._eligible(current, run, epoch):
                raise StateConflict("cleanup no longer owns the same succeeded run")
            record = json.loads(row["record_json"])
            receipt = record.get("completion_cleanup")
            if receipt is not None and (receipt.get("run") != run or receipt.get("owner_epoch") != epoch):
                raise StateConflict("cleanup receipt belongs to a different run")
            receipt = dict(receipt or dict(version=1, state="pending", run=run, owner_epoch=epoch,
                finished_at=current["finished_at"], queued_at=_now(), completed_paths=[], removed_paths=[], attempts=0))
            change(receipt)
            record["completion_cleanup"] = receipt
            outputs = json.loads(row["outputs_json"])
            for output in outputs:
                relative = output.get("path")
                if not isinstance(relative, str):
                    continue
                path = PurePosixPath(relative)
                if path.is_absolute() or ".." in path.parts:
                    continue
                if any(relative == target or relative.startswith(target + "/")
                       for target in receipt["completed_paths"]):
                    output.update(local_deleted=True, local_deleted_by="completion_cleanup", cleanup_run=run)
            self.store._update(db, row, record, outputs_json=json.dumps(outputs, ensure_ascii=False))
        return receipt

    def _parent_chain(self, relative):
        path = self.root
        info = path.lstat()
        if _link(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("cleanup root must be a real directory")
        for component in PurePosixPath(relative).parts[:-1]:
            path /= component
            try:
                info = path.lstat()
            except FileNotFoundError:
                return False
            if _link(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"cleanup refuses linked or non-directory parent: {path}")
        return True

    def _video_exists(self, item):
        relative = f"whitebox/{item}.mp4"
        if not self._parent_chain(relative):
            return False
        try:
            info = (self.root / relative).lstat()
        except FileNotFoundError:
            return False
        return not _link(info) and stat.S_ISREG(info.st_mode) and info.st_size > 0

    def _remove(self, relative):
        # Callers only pass the five generated paths, never a record's path.
        if not self._parent_chain(relative):
            return False
        target = self.root / relative
        try:
            info = target.lstat()
        except FileNotFoundError:
            return False
        if _link(info) or not stat.S_ISDIR(info.st_mode):
            target.unlink()
        else:
            # rmtree does not follow descendant symlinks. On production Linux
            # Python uses fd-based traversal, preventing symlink substitution.
            shutil.rmtree(target)
        return True

    def item_finished(self, item, record):
        """Persist pending intent, then queue one run without blocking dispatch."""
        if not self.enabled:
            return None
        _item_id(item)
        if record.get("id", item) != item:
            raise ValueError("cleanup callback item identity differs")
        run = record.get("started_at")
        current = self.store.get(item)
        if not self._eligible(current, run):
            return None
        if record.get("owner_epoch") is not None and record["owner_epoch"] != current["owner_epoch"]:
            return None
        receipt = current.get("completion_cleanup")
        if receipt and receipt.get("state") == "done":
            return None
        epoch = current["owner_epoch"]
        key = (item, run, epoch)
        with self._lock:
            if self._closed:
                return None
            existing = self._futures.get(key)
            if existing is not None and not existing.done():
                return existing
            self._save(item, run, epoch, lambda value: None)
            future = self._pool.submit(self._clean, item, run, epoch)
            self._futures[key] = future
            return future

    def _clean(self, item, run, epoch):
        try:
            current = self.store.get(item)
            if not self._eligible(current, run, epoch):
                return None
            if not self._video_exists(item):
                raise ValueError("published nonempty whitebox video is missing or linked")
            if self.container_exited(item, current) is not True:
                raise ValueError("agent/capture exit is not confirmed")
            receipt = self._save(item, run, epoch, lambda value: value.update(
                attempts=value["attempts"] + 1, last_error=None, last_started_at=_now()))
            targets = self._targets(item)
            if not set(receipt["completed_paths"]).issubset(targets):
                raise ValueError("cleanup receipt contains an unexpected target")
            for relative in targets:
                if self._stop.is_set():
                    return receipt
                if relative in receipt["completed_paths"]:
                    continue
                if not self._eligible(self.store.get(item), run, epoch) or not self._video_exists(item):
                    raise StateConflict("success or published video changed before cleanup")
                removed = self._remove(relative)
                def completed(value):
                    value["completed_paths"].append(relative)
                    if removed:
                        value["removed_paths"].append(relative)
                receipt = self._save(item, run, epoch, completed)
            receipt = self._save(item, run, epoch, lambda value: value.update(state="done", completed_at=_now()))
            self.store.export_snapshot()
            log.info("[%s] kept whitebox video; completion cleanup done", item)
            return receipt
        except Exception as error:
            log.warning("[%s] completion cleanup pending: %s", item, error)
            try:
                receipt = self._save(item, run, epoch, lambda value: value.update(
                    state="pending", last_error=f"{type(error).__name__}: {error}", last_error_at=_now()))
                self.store.export_snapshot()
                return receipt
            except StateConflict:
                return None

    def resume_pending(self):
        """Recover interrupted cleanup and finish→callback crash gaps."""
        if not self.enabled:
            return []
        with closing(self.store._connect()) as db:
            candidates = [(row["item"], row["started_at"], json.loads(row["record_json"]))
                          for row in db.execute("SELECT item,started_at,record_json FROM tasks "
                                                "WHERE state='succeeded' AND status='success' ORDER BY item")]
        futures = []
        for item, run, record in candidates:
            if record.get("completion_cleanup", {}).get("state") == "done":
                continue
            future = self.item_finished(item, dict(id=item, started_at=run))
            if future is not None:
                futures.append(future)
        return futures

    def close(self, drain=True):
        with self._lock:
            self._closed = True
            if not drain:
                self._stop.set()
        if self._pool is not None:
            self._pool.shutdown(wait=drain, cancel_futures=not drain)
