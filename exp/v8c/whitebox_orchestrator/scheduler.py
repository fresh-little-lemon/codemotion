"""The batch scheduler: keeps a target number of items running, scales live, and survives restarts.

* **Concurrency target** -- ``concurrency``, overridden live by the first number in ``concurrency_file`` (read every pass,
  so a batch scales up or down without a restart and without re-prefilling every agent's context).
* **Scale down** -- the most recently launched items over the target are stopped (least progress, cheapest context to
  rebuild) and requeued at the front; they continue in place, same workspace and Claude session, when a slot frees.
  Only stopping new launches would leave the load in place for hours.
* **Restart safety** -- containers are detached. SIGTERM stops dispatching and leaves them running, so a restarted
  orchestrator re-adopts them; SIGINT/SIGQUIT is the final stop and also stops every container gracefully.
* **Ordering** -- unfinished items first, the largest Claude session first: they are closest to delivery, and starting a
  fresh item ahead of them only delays every completion.
"""
from __future__ import annotations

import collections
import json
import logging
import signal
import threading
import time
from pathlib import Path
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from .context import BatchContext
from .item_runner import STATUS_RUNNER_ERROR, STATUS_SUCCESS, ItemRunner
from .settings import RunSettings
from .utils import read_text

log = logging.getLogger("whitebox.scheduler")

WAKE_INTERVAL_S = 30            # re-evaluate even if no item finished, so a changed target is acted on promptly
IDLE_POLL_S = 10                # target is 0: idle until it is raised
RESTOP_AFTER_S = 180            # a stop that has not taken effect by then is issued again
FINAL_STOP_SIGNALS = (signal.SIGINT, signal.SIGQUIT)


def target_concurrency(settings: RunSettings) -> int:
    """Items to keep running now. A missing or unreadable ``concurrency_file`` falls back to ``concurrency``."""
    if settings.concurrency_file:
        try:
            return max(0, int(read_text(Path(settings.concurrency_file)).split()[0]))
        except (ValueError, IndexError):
            pass
    return settings.concurrency


def completed_ids(batch_log) -> set[str]:
    """Items already delivered (status success) according to ``batch_log.jsonl``."""
    latest = {}
    for line in read_text(batch_log).splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:        # a line truncated by a full disk must not stop the batch from starting
            continue
        if record.get("id"):
            latest[record["id"]] = record
    return {item for item, record in latest.items() if record.get("status") == STATUS_SUCCESS}


class BatchScheduler:
    def __init__(self, context: BatchContext):
        self.ctx = context
        self.runner = ItemRunner(context)
        self._final_stop: threading.Thread | None = None
        self._runner_error: Exception | None = None

    # ---- signals --------------------------------------------------------------------------------------------
    def install_signal_handlers(self) -> None:
        for number in (signal.SIGTERM, signal.SIGUSR1, signal.SIGINT, signal.SIGQUIT):
            signal.signal(number, self._on_signal)

    def _on_signal(self, signum, _frame) -> None:
        """Two stop levels, because the two situations are different.

        SIGTERM (a plain ``kill``) keeps the detach contract: stop dispatching, leave the containers running so a
        restarted orchestrator re-adopts them instead of discarding in-flight work. SIGINT / SIGQUIT is final: stop
        dispatching AND stop every container gracefully (``docker stop``: each agent finishes its current tool call
        instead of being killed mid-write).
        """
        final = signum in FINAL_STOP_SIGNALS
        log.warning("signal %s: stop dispatching, %s", signum, "stopping every container (final stop)" if final
                    else "leaving containers running")
        self.ctx.stop.set()
        if final:
            # Not a daemon, and run() joins it. The main loop returns within a second of the stop flag being set; a daemon
            # thread is killed with the interpreter, so the first live final stop (2026-11-03) exited with all 64 containers
            # still running and nothing recorded.
            self._final_stop = threading.Thread(target=self.ctx.containers.stop, name="final-stop")
            self._final_stop.start()

    # ---- the loop -------------------------------------------------------------------------------------------
    def _reap_terminal_captures(self) -> None:
        """Reconcile sidecars left behind by a crashed or replaced manager."""
        try:
            terminal = self.ctx.state_store.terminal_items()
            removed = self.ctx.containers.reap_terminal_captures(terminal)
            if removed:
                log.info("removed %d terminal orphan capture container(s)", len(removed))
        except Exception as exc:  # noqa: BLE001 - cleanup must never stop scheduling
            log.warning("terminal capture reconciliation failed: %s", exc)

    def select_items(self, items: list[dict]) -> list[dict]:
        ctx = self.ctx
        states = {item["id"]: ctx.state_store.get(item["id"]) for item in items}
        items = [item for item in items if states[item["id"]]["state"] in ("pending", "resumable", "running")]
        if ctx.settings.resume_unfinished:
            items = sorted(items, key=lambda item: (
                states[item["id"]]["state"] == "pending", -states[item["id"]].get("session_bytes", 0)))
        return items

    def run(self, items: list[dict]) -> None:
        ctx = self.ctx
        by_id = {item["id"]: item for item in items}
        self._reap_terminal_captures()
        next_cleanup = time.monotonic() + 300
        adopted = {item_id: found for item_id, found in ctx.containers.find().items() if item_id in by_id}
        last_target = target_concurrency(ctx.settings)
        # Adopting excess detached work must not kill it merely to restart the
        # supervisor. Drain to the configured target; an explicit later decrease
        # still uses the existing scale-down behavior.
        adoption_ceiling = max(last_target, len(adopted))
        log.info("re-adopting %d container(s): %s", len(adopted), ", ".join(f"{i} ({c[1]})" for i, c in adopted.items()))
        with ThreadPoolExecutor(max(ctx.settings.max_concurrency, len(adopted))) as pool:
            pending: dict = {}               # future -> item id
            launched: list[str] = []         # running item ids, oldest first
            queue = collections.deque(item for item in items if item["id"] not in adopted)
            for item_id, (container, _state) in adopted.items():
                pending[pool.submit(self.runner.run, by_id[item_id], container)] = item_id
                launched.append(item_id)
            shown = None
            while True:
                if time.monotonic() >= next_cleanup:
                    self._reap_terminal_captures()
                    next_cleanup = time.monotonic() + 300
                target = target_concurrency(ctx.settings)
                if target < last_target:
                    adoption_ceiling = target
                adoption_ceiling = max(target, min(adoption_ceiling, len(launched)))
                last_target = target
                if target != shown:
                    log.info("concurrency target %d (running %d)", target, len(pending))
                    shown = target
                self._scale_down(launched, adoption_ceiling)
                self._scale_up(pool, pending, launched, queue, target)
                if ctx.stop.is_set():
                    break                    # item threads see the stop and return; containers stay up for the next run
                if not pending:
                    if not queue:
                        break
                    time.sleep(IDLE_POLL_S)
                    continue
                finished, _ = wait(pending, timeout=WAKE_INTERVAL_S, return_when=FIRST_COMPLETED)
                for future in finished:
                    self._collect(future, pending, launched, queue, by_id)
        # Executor shutdown has joined the item workers. A worker can set stop
        # before its exception reaches wait(), so inspect those final results
        # even when the loop exited through the detach path.
        for future in list(pending):
            self._collect(future, pending, launched, queue, by_id)
        if self._final_stop is not None:
            log.info("waiting for the containers to stop")
            self._final_stop.join()
        log.info("batch stopped before completion" if ctx.stop.is_set() else "batch complete")
        if self._runner_error is not None:
            # A supervisor failure is distinct from a requested, successful
            # detach. All item workers have finished supervising before exiting.
            raise RuntimeError("batch supervisor failed; existing containers remain available for adoption") from self._runner_error

    def _scale_down(self, launched: list[str], target: int) -> None:
        """Stop the most recently launched items above ``target``, and stop again any item whose stop has not taken effect.

        A ``docker stop`` can fail (a daemon under load, a descriptor shortage) without anyone noticing; an item that is
        marked as stopping but still running ``RESTOP_AFTER_S`` later would otherwise stay up forever, invisible to the
        target it is supposed to be counted against.
        """
        ctx = self.ctx
        now = time.time()
        with ctx.lock:
            active = [item_id for item_id in launched if item_id not in ctx.scaled_down]
            overdue = [item_id for item_id in launched if item_id in ctx.scaled_down
                       and now - ctx.stop_requested_at.get(item_id, now) >= RESTOP_AFTER_S]
        if ctx.stop.is_set():
            return
        stopping = active[target:] if len(active) > target else []
        if not stopping and not overdue:
            return
        with ctx.lock:
            ctx.scaled_down.update(stopping)
            ctx.stop_requested_at.update(dict.fromkeys(stopping + overdue, now))
        threading.Thread(target=ctx.containers.stop_items, args=(stopping + overdue,), daemon=True).start()
        if stopping:
            log.info("scaling down to %d: stopping %d item(s)", target, len(stopping))
        if overdue:
            log.warning("%d item(s) still running %d s after being told to stop; stopping them again", len(overdue), RESTOP_AFTER_S)

    def _scale_up(self, pool, pending: dict, launched: list[str], queue: collections.deque, target: int) -> None:
        """Top up to the target. A stop signal can arrive while items are still being launched (``launch_interval_s``
        apart, so minutes at high concurrency), and ``containers.stop`` only stops what exists at that moment, so the
        stop flag is checked per item."""
        ctx = self.ctx
        while len(pending) < target and queue and not ctx.stop.is_set():
            item = queue.popleft()
            pending[pool.submit(self.runner.run, item)] = item["id"]
            launched.append(item["id"])
            time.sleep(ctx.settings.launch_interval_s)

    def _collect(self, future, pending: dict, launched: list[str], queue: collections.deque, by_id: dict) -> None:
        ctx = self.ctx
        item_id = pending.pop(future)
        launched.remove(item_id)
        try:
            future.result()
        except Exception as exc:  # noqa: BLE001 - detach for reconciliation without killing agent work
            log.exception("[%s] runner error", item_id)
            if self._runner_error is None:
                self._runner_error = exc
            ctx.stop.set()  # The actual container may still be running; do not dispatch a replacement.
            # ItemRunner writes through its attempt token. This collector has no authority
            # to overwrite a newer attempt or append a second current-state record.
        with ctx.lock:
            requeue = item_id in ctx.scaled_down
            ctx.scaled_down.discard(item_id)
            ctx.stop_requested_at.pop(item_id, None)
        if requeue and not ctx.stop.is_set():
            queue.appendleft(by_id[item_id])
