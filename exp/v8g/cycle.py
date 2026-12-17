"""H4 only. Offer quiet windows between complete v8g batches and renew the load."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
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
import urllib.request

import batches
import dispatch
import handoff as hand
import prepare
import retire_v8f as old

BASE = dispatch.BASE
CONTROL = dispatch.CONTROL
STATE = batches.STATE
WINDOW = dispatch.WINDOW
PAUSE = dispatch.PAUSE
CURRENT = batches.CURRENT


@contextmanager
def protocol_lock():
    CONTROL.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = CONTROL / "window.lock"
    if lock.resolve() != lock:
        raise ValueError("unexpected window lock")
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def mark(phase, rec=None, **extra):
    state = dict(phase=phase, pid=os.getpid(), **extra)
    if rec:
        state.update({k: rec[k] for k in ("id", "batch", "epoch", "repeat", "count")})
    previous = batches.read(STATE) or {}
    if {k: v for k, v in previous.items() if k != "when"} != state:
        batches.save(STATE, dict(state, when=time.time()))
        hand.emit("state", **state)


def quiet():
    """Verify all four gateways and all eight serving ranks have drained."""
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for host in ("127.0.0.1:18105", "172.17.0.1:18114", "172.17.0.1:18115", "172.17.0.1:18116"):
        with direct.open(f"http://{host}/internal/gateway_metrics", timeout=4) as f:
            entries = [
                float(line.split()[-1])
                for line in f.read().decode().splitlines()
                if line.startswith("di_gateway_backend_inflight ")
            ]
        if entries != [0.0]:
            return False
    request = urllib.request.Request(
        "http://127.0.0.1:9010/deepinfer/metrics", headers={"Authorization": "Bearer EMPTY"}
    )
    with direct.open(request, timeout=4) as f:
        lines = f.read().decode().splitlines()
    for field in (
        "deepinfer:num_requests_running",
        "deepinfer_sched:running_reqs",
        "deepinfer_sched:waiting_reqs",
    ):
        counts = [float(r.split()[-1]) for r in lines if r.startswith(field + "{")]
        if len(counts) != 8 or any(counts):
            return False
    return True


def ack(action, ident):
    with protocol_lock():
        win = batches.read(WINDOW)
        if not ident or not win or win["id"] != ident or win["phase"] != "exclusive":
            raise ValueError("window ID is stale or absent")
        if win.get("released_at"):
            if action == "release":
                return
            raise ValueError("window already released")
        if action == "claim":
            if PAUSE.exists():
                raise ValueError("paused")
            win.setdefault("claimed_at", time.time())
        elif action == "release":
            win["released_at"] = time.time()
        else:
            raise ValueError("unexpected command")
        batches.save(WINDOW, win)
        hand.emit(action, id=ident)


def window(rec, seconds):
    """Only an unclaimed window may expire. A held window waits for explicit release."""
    with protocol_lock():
        win = batches.read(WINDOW)
        if win and win["id"] != rec["id"]:
            raise RuntimeError("previous window is still active")
        if win is None:
            if not quiet():
                return False
            win = {k: rec[k] for k in ("id", "batch", "epoch", "repeat", "count")}
            win.update(phase="exclusive", ready_at=time.time(), exclusive_seconds=seconds)
            batches.save(WINDOW, win)
            hand.emit("exclusive", **win)
        expiry = win["exclusive_seconds"]
        expired = bool(expiry and not win.get("claimed_at") and time.time() >= win["ready_at"] + expiry)
        if not win.get("released_at") and not expired:
            return False
        if PAUSE.exists() or not quiet():
            return False
        receipt = dict(
            win, closed_at=time.time(), reason="released" if win.get("released_at") else "expired"
        )
        batches.save(CONTROL / "windows" / (rec["id"] + ".json"), receipt)
        WINDOW.unlink()
        return True


def clean_v8f():
    marker = CONTROL / "v8f-retired.json"
    if marker.exists():
        return True
    if hand.STARTED.exists() or (hand.NEW / "batch_state.sqlite3").exists():
        raise RuntimeError("existing standalone v8g cannot be claimed by a cycle")
    rows = prepare.records(old.BATCH / "h4/items.jsonl")
    names = {r["id"] for r in rows}
    if (
        len(rows) != 1500
        or len(names) != 1500
        or not all(re.fullmatch("v8f_[a-f0-9]{20}", k) for k in names)
    ):
        raise ValueError("v8f manifest")
    current = hand.status(names)
    if current["phase"] != "ready":
        mark("wait_v8f", reason=current["phase"], counts=current["counts"])
        return False
    if hand.handover(names) != "launch":
        return False
    batches.save(marker, dict(completed_at=time.time(), succeeded=len(names)))
    return True


def launch(rec):
    if PAUSE.exists() or WINDOW.exists():
        return
    batches.ensure_owned(prepare.out, rec)
    if hand.lock_owner(hand.NEW / "batch_manager.lock") or hand.lock_owner(hand.NEW / ".wire.lock"):
        return
    if hand.RUNLOG.resolve() != hand.RUNLOG:
        raise RuntimeError("unexpected log path")
    mark("starting", rec)
    with hand.RUNLOG.open("a") as log:
        cmd = [sys.executable, "-Bu", "start.py", "run", "--cycle-owner", str(os.getpid())]
        child = subprocess.Popen(
            cmd, cwd=hand.HERE, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
        )
    hand.emit("manager", batch=rec["batch"], pid=child.pid)
    try:
        while child.poll() is None:
            health = dispatch.health()
            mark(
                "running" if health["reason"] is None else "draining",
                rec,
                manager=child.pid,
                reason=health["reason"],
            )
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                pass
    finally:
        if child.poll() is None:
            # Never launch a second manager while this child still owns dispatch.
            child.wait()
    hand.emit("manager_exit", batch=rec["batch"], code=child.returncode)


def step(seconds):
    health = dispatch.health()
    rec = batches.read(CURRENT)
    if rec:
        batches.check_rec(rec)
    if health["reason"]:
        mark("paused", rec, reason=health["reason"])
        return False
    if rec and (batches.HISTORY / rec["batch"] / "h4").exists():
        if batches.retire(rec):
            CURRENT.unlink()
            mark("archived", rec)
            return True
        return False
    if not clean_v8f():
        return False
    if rec is None:
        if old.containers(hand.NEW):
            return False
        rec = batches.provision()
    rows = batches.ensure_owned(prepare.out, rec)
    db = hand.NEW / "batch_state.sqlite3"
    if db.exists():
        if hand.lock_owner(hand.NEW / "batch_manager.lock") or hand.lock_owner(hand.NEW / ".wire.lock"):
            mark("manager_busy", rec)
            return False
        status, _ = old.tasks(hand.NEW, {r["id"] for r in rows})
        if status["complete"]:
            if batches.retire(rec):
                CURRENT.unlink()
                mark("archived", rec)
                return True
            mark("waiting_containers", rec)
            return False
        if status["counts"].get("blocked"):
            mark("blocked", rec, counts=status["counts"])
            return False
    receipt = CONTROL / "windows" / (rec["id"] + ".json")
    if not receipt.exists():
        if db.exists():
            raise RuntimeError("window receipt missing for active batch")
        if old.containers(hand.NEW):
            return False
        mark("exclusive" if WINDOW.exists() else "waiting_quiet", rec)
        if not window(rec, seconds):
            if WINDOW.exists():
                mark("exclusive", rec)
            return False
    saved = batches.read(receipt)
    if saved["id"] != rec["id"] or saved["batch"] != rec["batch"]:
        raise RuntimeError("wrong release")
    if WINDOW.exists():
        with protocol_lock():
            win = batches.read(WINDOW)
            if not win or win.get("id") != rec["id"] or not saved.get("closed_at"):
                raise RuntimeError("window changed during recovery")
            WINDOW.unlink()
    if dispatch.health()["reason"] or PAUSE.exists() or WINDOW.exists():
        return False
    launch(rec)
    return False


def run(args):
    if hand.CLAIM.resolve() != hand.CLAIM:
        raise ValueError("unexpected launch lock")
    with hand.CLAIM.open("a") as claim:
        try:
            fcntl.flock(claim, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("H4 dispatcher already active")
        CONTROL.mkdir(parents=True, mode=0o700, exist_ok=True)
        hand.emit(
            "controller",
            pid=os.getpid(),
            interval=args.interval,
            exclusive_seconds=args.exclusive_seconds,
        )
        while True:
            try:
                again = step(args.exclusive_seconds)
            except (sqlite3.OperationalError, BlockingIOError, subprocess.SubprocessError, OSError) as e:
                hand.emit("retry", reason=type(e).__name__)
                again = False
            if not again:
                time.sleep(args.interval)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "run", "claim", "release", "pause", "resume"],
    )
    p.add_argument("--apply", action="store_true")
    p.add_argument("--id")
    p.add_argument("--interval", type=int, default=10)
    p.add_argument("--exclusive-seconds", type=int, default=0)
    args = p.parse_args()
    if (
        socket.gethostname().lower() != "gpu05-h05-3u-1a"
        or BASE.resolve() != batches.EXPECTED
        or any(x.resolve() != x for x in (BASE, CONTROL, batches.HISTORY, prepare.out, hand.NEW))
        or args.interval < 1
        or args.exclusive_seconds < 0
    ):
        raise SystemExit("expected H4 v8g paths and valid settings")
    os.umask(0o077)
    if args.action == "status":
        try:
            idle = quiet()
        except (OSError, ValueError):
            idle = False
        hand.emit(
            "status",
            state=batches.read(STATE),
            window=batches.read(WINDOW),
            dispatcher=hand.lock_owner(hand.CLAIM),
            health=dispatch.health(),
            quiet=idle,
            manifest=prepare.manifest.exists(),
            paused=PAUSE.exists(),
        )
    elif args.action == "run":
        if not args.apply:
            raise SystemExit("run needs --apply")
        run(args)
    elif args.action in ("claim", "release"):
        ack(args.action, args.id)
    else:
        with protocol_lock():
            if args.action == "pause":
                batches.save(PAUSE, dict(at=time.time()))
            else:
                PAUSE.unlink(missing_ok=True)
        hand.emit(args.action)


if __name__ == "__main__":
    main()
