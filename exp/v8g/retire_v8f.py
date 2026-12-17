"""Inspect or retire generated artifacts from H4's v8f throughput batch, after completion."""

from __future__ import annotations

import argparse
import collections
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import sqlite3
import subprocess

from prepare import data, model, records, root

BATCH = data / "v8f"
LAYOUT = BATCH / "h4" / model
LOCK = LAYOUT / ".wire.lock"
SCRIPT = root / "exp/v8f"
EXPECTED = "/data/data1/lwm_workspace/gsy/codemotion/data/deepseek-v41-flash-1214/v8f/h4/claude_code/deepseek-v4.1-flash"
NAMES = {
    "goal": ".txt",
    "whitebox": ".mp4",
    "wire-store": ".sqlite",
    "attempts": "",
    "workspace": "",
    "trace": "",
    "whitebox/.pending": "",
    "capture-stage": "",
}


def tasks(layout, names):
    with closing(
        sqlite3.connect((layout / "batch_state.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        rows = db.execute("select item,state,status,active_attempt,record_json from tasks").fetchall()
        active = db.execute("select count(*) from attempts where ended_at is null").fetchone()[0]
    if {r[0] for r in rows} != names:
        raise RuntimeError("v8f task IDs differ from its manifest")
    result = collections.Counter(r[1] for r in rows)
    evidence = set()
    complete = not active and all(r[1:4] == ("succeeded", "success", None) for r in rows)
    for key, _, _, _, raw in rows:
        record = json.loads(raw)
        if any(record.get(flag) for flag in ("incident_evidence", "preserve_evidence")):
            evidence.add(key)
    return dict(counts=dict(result), active_attempts=active, complete=complete), evidence


def containers(layout):
    batch = hashlib.sha1(str(layout).encode()).hexdigest()[:10]
    ids = subprocess.check_output(
        [
            "docker",
            "ps",
            "--no-trunc",
            "--format",
            '{{.ID}} {{.Label "whitebox.batch"}} {{.Label "whitebox.capture.batch"}}',
        ],
        text=True,
    )
    bound = [r.split()[0] for r in ids.splitlines() if batch in r.split()[1:]]
    if not bound:
        # A separate experiment could have mounted a finished artifact by path.
        active = [row.split()[0] for row in ids.splitlines() if row.split()]
        for n in range(0, len(active), 64):
            mounts = subprocess.check_output(
                ["docker", "inspect", "--format", "{{.Id}} {{json .Mounts}}", *active[n : n + 64]],
                text=True,
            )
            for line in mounts.splitlines():
                cid, payload = line.split(" ", 1)
                if any(
                    Path(q.get("Source", "")).is_relative_to(layout) for q in (json.loads(payload) or [])
                ):
                    bound.append(cid)
    return bound


def targets(layout, names):
    planned = []
    if layout.resolve() != layout:
        raise RuntimeError("unexpected v8f root")
    for folder, suffix in NAMES.items():
        parent = layout / folder
        if parent.resolve() != parent:
            raise RuntimeError("unexpected parent link")
        if not parent.is_dir():
            continue
        for obj in sorted(parent.iterdir()):
            if folder == "whitebox" and obj.name == ".pending":
                continue
            key = obj.name.removesuffix(suffix) if suffix else obj.name
            if key not in names or obj.name != key + suffix:
                continue
            if (
                obj.is_symlink()
                or obj.is_mount()
                or obj.is_file() != bool(suffix)
                or obj.is_dir() == bool(suffix)
            ):
                raise RuntimeError("unsafe artifact " + str(obj))
            planned.append(obj)
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = Path(row.split()[4].replace("\\040", " "))
        if mount.is_relative_to(layout):
            raise RuntimeError("nested mount " + str(mount))
    return planned


def watcher():
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid() or (proc / "cwd").resolve() != SCRIPT:
                continue
            if (proc / "cmdline").read_bytes().split(b"\0") != [
                b"python3",
                b"-Bu",
                b"start.py",
                b"watch",
                b"",
            ]:
                continue
            if (proc / "fd/1").resolve() != BATCH / "h4-watch.log":
                continue
            if not any(x.resolve() == LOCK for x in (proc / "fd").iterdir()):
                continue
            yield int(proc.name)
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue


def stop_watcher():
    pids = list(watcher())
    if len(pids) > 1:
        raise RuntimeError("ambiguous watcher")
    if not pids:
        return
    (pid,) = pids
    fd = os.pidfd_open(pid)
    try:
        if list(watcher()) != [pid]:
            raise RuntimeError("watcher changed")
        waiter = select.poll()
        waiter.register(fd, select.POLLIN)
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        if not waiter.poll(10000):
            raise RuntimeError("v8f wire watcher still running")
    finally:
        os.close(fd)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--apply", action="store_true")
    arg = cli.parse_args()
    if (
        socket.gethostname().lower() != "gpu05-h05-3u-1a"
        or str(LAYOUT) != EXPECTED
        or LAYOUT.resolve() != LAYOUT
    ):
        raise SystemExit("H4 v8f only")
    rows = records(BATCH / "h4/items.jsonl")
    names = {r["id"] for r in rows}
    if (
        len(names) != 1500
        or len(rows) != 1500
        or not all(re.fullmatch(r"v8f_[0-9a-f]{20}", x) for x in names)
    ):
        raise SystemExit("unexpected source list")
    status, protected = tasks(LAYOUT, names)
    live = containers(LAYOUT)
    print(
        json.dumps(
            dict(**status, containers=len(live), protected=len(protected), watchers=list(watcher()))
        ),
        flush=True,
    )
    if not status["complete"] or live:
        if arg.apply:
            raise SystemExit("v8f has not ended cleanly")
        return
    with (LAYOUT / "batch_manager.lock").open("r") as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status, protected = tasks(LAYOUT, names)
        if not status["complete"] or containers(LAYOUT):
            raise SystemExit("manager or task state changed")
        objects = targets(LAYOUT, names - protected)
        print(
            "eligible",
            dict(collections.Counter(str(x.parent.relative_to(LAYOUT)) for x in objects)),
            flush=True,
        )
        if not arg.apply or not objects:
            return
        if not shutil.rmtree.avoids_symlink_attacks:
            raise SystemExit("requires Linux fd-relative rmtree")
        stop_watcher()
        with LOCK.open("r") as wire:
            fcntl.flock(wire, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for path in objects:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        print("retired", len(objects), "v8f generated artifacts", flush=True)


if __name__ == "__main__":
    main()
