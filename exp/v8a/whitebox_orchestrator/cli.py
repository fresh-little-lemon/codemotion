"""Command line: ``python3 -m whitebox_orchestrator --config orchestrator.json``.

Run as a non-root user (Claude Code refuses root). SIGTERM stops dispatching and leaves the containers running for the
next start to re-adopt; SIGINT is the final stop. See ``scheduler`` for the details.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path

from .containers import BatchContainers
from .context import BatchContext
from .layout import OutputLayout
from .manifest import write_manifest
from .scheduler import BatchScheduler
from .settings import ModelSettings, RunSettings
from .utils import wait_for_endpoint
from .watchdog import Registry
from .state_bootstrap import initialize_state

log = logging.getLogger("whitebox.cli")

EXIT_OK, EXIT_MODEL_UNREACHABLE, EXIT_OUTPUT_UNWRITABLE = 0, 2, 3
BATCH_ID_LENGTH = 10
FD_LIMIT_WHEN_UNBOUNDED = 1_048_576


def output_dir_problem(root: Path) -> str | None:
    """Create ``root`` when missing; return why it cannot be used for output, or None when it can."""
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return f"cannot create {root}: {error.strerror or error}"
    if not os.access(root, os.W_OK | os.X_OK):
        return f"{root} is not writable"
    return None


def _ensure_shared_dir(path: Path) -> None:
    """Create ``path`` world-writable; a directory another user already made (and left writable) is fine as it is."""
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o777)
    except PermissionError:
        if not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            raise


def raise_fd_limit() -> None:
    """Allow as many open files as the hard limit permits. Each running item costs the orchestrator several descriptors
    (docker client pipes, log files), and the usual soft limit of 1024 ran out when 256 containers were stopped at once."""
    try:
        import resource
    except ImportError:                                  # not a POSIX host
        return
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = FD_LIMIT_WHEN_UNBOUNDED if hard == resource.RLIM_INFINITY else hard
    if soft != resource.RLIM_INFINITY and soft < wanted:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
        except (ValueError, OSError) as error:
            log.warning("could not raise the open-file limit from %d to %d: %s", soft, wanted, error)


def start_archiver(settings: RunSettings, layout: OutputLayout, context: BatchContext):
    """Choose explicit completion retention, or optional archival, for this batch."""
    if settings.completed_artifacts == "whitebox-only":
        from .completion_cleanup import CompletionCleaner

        def container_exited(item_id, record):
            names = {context.containers.name(item_id)}
            capture = (record.get("container") or {}).get("capture_container")
            if capture:
                names.add(capture)
            for name in names:
                row = context.containers._inspect(name)
                if row is not None and row["State"]["Status"] not in ("exited", "dead"):
                    return False
            return True

        cleaner = CompletionCleaner(context.state_store, layout, enabled=True,
            cutover_at=settings.completed_cleanup_since,
            preserve_items=settings.completed_keep_items, container_exited=container_exited)
        context.on_item_finished = cleaner.item_finished
        cleaner.resume_pending()
        log.info("completion retention: whitebox-only, since=%s, preserved_items=%d",
                 settings.completed_cleanup_since, len(settings.completed_keep_items))
        return cleaner
    if not settings.archive_file:
        return None
    from whitebox_archive.inline import InlineArchiver
    archiver = InlineArchiver.from_file(settings.resolve(settings.archive_file), layout)
    context.on_item_finished = archiver.item_finished
    archiver.submit_backlog()
    return archiver


def load_items(path: Path, limit: int | None) -> list[dict]:
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return items[:limit] if limit else items


@contextmanager
def manager_lock(layout):
    # The supervisor owns claims and reconciliation. Two supervisors must not
    # repeatedly adopt each other's live attempts.
    import fcntl
    with (layout.root / "batch_manager.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="whitebox_orchestrator", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True, help="orchestrator.json")
    parser.add_argument("--limit", type=int, help="only the first N items")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    raise_fd_limit()

    settings = RunSettings.from_file(Path(args.config))
    model = ModelSettings.from_file(settings.resolve(settings.model_file))
    layout = OutputLayout(Path(settings.output_dir), model.model_name, settings.scaffold)
    problem = output_dir_problem(layout.root)
    if problem:
        log.error("%s (running as uid %d: create the directory and make it writable for that user)", problem, os.getuid())
        return EXIT_OUTPUT_UNWRITABLE
    if settings.npm_cache_dir:
        _ensure_shared_dir(Path(settings.npm_cache_dir))
    endpoint = model.endpoint(settings.scaffold)
    if not wait_for_endpoint(endpoint):
        log.error("model server %s not reachable", endpoint)
        return EXIT_MODEL_UNREACHABLE

    batch_id = settings.batch_id or hashlib.sha1(str(layout.root.resolve()).encode()).hexdigest()[:BATCH_ID_LENGTH]
    context = BatchContext(
        settings=settings, model=model, layout=layout,
        goal_template=settings.resolve(settings.goal_file).read_text(encoding="utf-8"),
        containers=BatchContainers(batch_id),
        registry=Registry(model.health_url))
    with manager_lock(layout):
        return run_batch(context, args.limit)


def run_batch(context, limit=None):
    settings=context.settings
    layout=context.layout
    scheduler = BatchScheduler(context)
    source_items = load_items(settings.resolve(settings.items_file), limit)
    initialize_state(context, source_items)
    items = scheduler.select_items(source_items)
    scheduler.install_signal_handlers()
    write_manifest(context, len(items))
    log.info("%d items, concurrency=%d, image=%s, out=%s", len(items), settings.concurrency, settings.image, layout.root)
    archiver = start_archiver(settings, context.layout, context)
    try:
        scheduler.run(items)
    finally:
        if archiver is not None:
            # A stopped batch cancels queued archives; active ones still finish before Python exits.
            # The ledger resumes cancelled work next start.
            archiver.close(drain=not context.stop.is_set())
    return EXIT_OK
