"""Wait for v8f completion, retire only its generated artifacts, then run v8g once."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import time

import retire_v8f as old
from prepare import manifest, model, out, records, validate

HERE = Path(__file__).resolve().parent
NEW = out / model
ROOT = out.parent
OWNER = old.LAYOUT / "batch_manager.lock"
CLAIM = ROOT / "handoff.lock"
STARTED = ROOT / "handoff-started.json"
RUNLOG = ROOT / "h4-run.log"


def emit(event, **fields):
    print(
        json.dumps(
            dict(utc=datetime.now(timezone.utc).isoformat(timespec="seconds"), event=event, **fields)
        ),
        flush=True,
    )


def lock_owner(path):
    """Read H4's Linux kernel FLOCK owner without taking or creating a lock."""
    if not path.exists():
        return []
    st = path.stat()
    owners = []
    for line in Path("/proc/locks").read_text().splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[1] != "FLOCK":
            continue
        major, minor, ino = fields[5].split(":")
        if (int(major, 16), int(minor, 16), int(ino)) == (
            os.major(st.st_dev),
            os.minor(st.st_dev),
            st.st_ino,
        ):
            owners.append(int(fields[4]))
    return owners


def started():
    return (
        STARTED.exists()
        or (NEW / "batch_state.sqlite3").exists()
        or bool(lock_owner(NEW / "batch_manager.lock"))
        or bool(lock_owner(NEW / ".wire.lock"))
    )


def status(names):
    tasks, protected = old.tasks(old.LAYOUT, names)
    active = old.containers(old.LAYOUT)
    owners = lock_owner(OWNER)
    wire = lock_owner(old.LOCK)
    watchers = list(old.watcher())
    result = dict(
        **tasks,
        protected=len(protected),
        containers=len(active),
        manager=owners,
        wire=wire,
        watchers=watchers,
        already_started=started(),
        handoff_owner=lock_owner(CLAIM),
    )
    if result["already_started"]:
        result["phase"] = "already_started"
    elif not tasks["complete"]:
        result["phase"] = "waiting_tasks"
    elif active:
        result["phase"] = "waiting_containers"
    elif owners:
        result["phase"] = "waiting_manager"
    elif old.containers(NEW):
        result["phase"] = "waiting_existing_v8g"
    elif (wire or watchers) and (len(wire) != 1 or wire != watchers):
        result["phase"] = "waiting_wire_lock"
    else:
        try:
            result["eligible"] = len(old.targets(old.LAYOUT, names - protected))
        except RuntimeError as err:
            if "nested mount " not in str(err):
                raise
            result["phase"] = "waiting_mount"
        else:
            result["phase"] = "ready"
    return result


def drained():
    """Check for a final append before retiring the legacy always-on sample watcher."""
    for path in (old.LAYOUT / "wire-store").glob("*.sqlite"):
        log = old.LAYOUT / "trace" / path.stem / (path.stem + ".jsonl")
        if not log.is_file():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            offset = db.execute("select pos from cursor").fetchone()[0]
        if offset < log.stat().st_size:
            return False
    return True


def checked(command):
    return subprocess.run(
        [sys.executable, "-Bu", *command], cwd=HERE, stdin=subprocess.DEVNULL, check=True
    )


def handover(names):
    """Called only after the wait condition is met, under the cross-launch lock."""
    if started() or old.containers(NEW):
        return "already_started"
    checked(["start.py", "check"])
    with OWNER.open("r") as manager:
        fcntl.flock(manager, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state, protected = old.tasks(old.LAYOUT, names)
        if not state["complete"] or old.containers(old.LAYOUT):
            return "waiting_tasks"
        if started() or old.containers(NEW):
            return "already_started"
        old.targets(old.LAYOUT, names - protected)
        watchers = list(old.watcher())
        if watchers:
            if watchers != lock_owner(old.LOCK):
                return "waiting_wire_lock"
            if not drained():
                return "waiting_wire_drain"
            old.stop_watcher()
        with old.LOCK.open("r") as wire:
            fcntl.flock(wire, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if started():
        return "already_started"
    emit("retire_v8f")
    checked(["retire_v8f.py", "--apply"])
    after = status(names)
    if after["already_started"]:
        return "already_started"
    if after["phase"] != "ready" or after.get("eligible") or after["watchers"] or after["wire"]:
        return "verify_retirement"
    return "launch"


def launch():
    """Replace this process so that a single launch PID owns the new manager."""
    if started() or old.containers(NEW):
        emit("already_started")
        return
    with RUNLOG.open("a") as output:
        with STARTED.open("x") as receipt:
            print(
                json.dumps(
                    dict(
                        utc=datetime.now(timezone.utc).isoformat(),
                        pid=os.getpid(),
                        run="v8g",
                        log=str(RUNLOG),
                    )
                ),
                file=receipt,
            )
        emit("launch_v8g", pid=os.getpid(), log=str(RUNLOG))
        os.dup2(output.fileno(), 1)
        os.dup2(output.fileno(), 2)
    os.execv(sys.executable, [sys.executable, "-Bu", str(HERE / "start.py"), "run"])


def coordinate(names, interval):
    last = None
    while True:
        try:
            state = status(names)
            phase = state["phase"]
            if state != last:
                emit("check", **state)
                last = state
            if phase == "ready":
                phase = handover(names)
                if phase == "launch":
                    return launch()
                emit(phase)
            if phase == "already_started":
                return
        except (BlockingIOError, sqlite3.OperationalError, subprocess.CalledProcessError) as err:
            emit("retry", reason=type(err).__name__)
        time.sleep(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="wait, retire the completed v8f test and run v8g once"
    )
    parser.add_argument("--interval", type=int, default=30, help="seconds between checks in apply mode")
    args = parser.parse_args()
    os.umask(0o077)
    if (
        socket.gethostname().lower() != "gpu05-h05-3u-1a"
        or old.LAYOUT.resolve() != Path(old.EXPECTED)
        or ROOT.resolve() != ROOT
        or out.resolve() != out
        or NEW.resolve() != NEW
    ):
        raise SystemExit("requires real H4 CodeMotion batch paths")
    if args.interval < 1:
        parser.error("interval must be positive")
    prior = records(old.BATCH / "h4/items.jsonl")
    names = {r["id"] for r in prior}
    if (
        len(prior) != 1500
        or len(names) != 1500
        or not all(re.fullmatch(r"v8f_[0-9a-f]{20}", k) for k in names)
    ):
        raise SystemExit("unexpected v8f manifest")
    validate(records(manifest))
    if not args.apply:
        emit("check", **status(names))
        return
    with CLAIM.open("a") as claim:
        try:
            fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            emit("already_waiting")
            return
        emit("waiting", pid=os.getpid(), interval=args.interval)
        coordinate(names, args.interval)


if __name__ == "__main__":
    main()
