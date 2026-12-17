"""Cheap, drain-only backpressure for the H4 tuning scheduler."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request

from prepare import out

BASE = out.parent
CONTROL = BASE / "control"
PAUSE = CONTROL / "pause"
WINDOW = CONTROL / "exclusive.json"
SERVICES = (
    "deepinfer-1214-client",
    "deepinfer-1214-owner",
    "deepinfer-1214-engram",
    "deepinfer-1214-hicache",
)


def foreign_gpu():
    ids = set(
        subprocess.check_output(
            ["docker", "inspect", "-f", "{{.Id}}", *SERVICES], text=True, timeout=5
        ).splitlines()
    )
    if len(ids) != len(SERVICES):
        raise RuntimeError("missing H4 engine container")
    pids = set(
        subprocess.check_output(
            ["nvidia-smi", "--query-compute-apps=pid", "--format=csv,noheader,nounits"],
            text=True,
            timeout=5,
        ).splitlines()
    )
    if not pids:
        raise RuntimeError("no GPU processes")
    unknown = 0
    for pid in pids:
        if not pid.isdecimal():
            raise RuntimeError("unknown GPU process")
        group = (Path("/proc") / pid / "cgroup").read_text()
        if not any("docker-" + cid + ".scope" in group or ("/" + cid + "\n") in group for cid in ids):
            unknown += 1
    return unknown


def health():
    free = shutil.disk_usage(BASE).free // 2**30
    system = shutil.disk_usage("/var/lib/docker").free // 2**30
    result = dict(free_gib=free, system_free_gib=system, reason=None)
    if PAUSE.exists():
        return dict(result, reason="paused")
    if free < 1024 or system < 50:
        return dict(result, reason="disk")
    try:
        count = foreign_gpu()
        result["external_gpu_processes"] = count
        if count:
            return dict(result, reason="external_gpu")
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open("http://127.0.0.1:9010/health", timeout=3) as f:
            ready = json.load(f)
            result["ready_ranks"] = ready.get("ready_ranks")
            if ready.get("ready_ranks") != 8:
                return dict(result, reason="ranks")
        for port in (18115, 18116):
            with direct.open(f"http://172.17.0.1:{port}/docs", timeout=3) as f:
                f.read(1)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as err:
        result["reason"] = "check_failed_" + type(err).__name__
    return result


class Admission:
    def __init__(self, controller):
        self.controller = controller
        self.when = 0.0
        self.reason = "unknown"

    def allowed(self):
        if PAUSE.exists() or WINDOW.exists() or self.controller != os.getppid():
            return False
        if time.monotonic() >= self.when:
            stats = health()
            if stats["reason"] != self.reason:
                print("v8g dispatch", json.dumps(stats), flush=True)
            self.reason = stats["reason"]
            self.when = time.monotonic() + 8
        return self.reason is None


def install(controller):
    from whitebox_orchestrator import cli

    permit = Admission(controller)

    class Gated(cli.BatchScheduler):
        def _scale_up(self, pool, pending, launched, queue, target):
            if os.getppid() != controller:
                self.ctx.stop.set()
                return
            # The ordinary scale-down path would kill already running tasks.
            # Instead, admit at most one new item before the next check.
            while len(pending) < target and queue and not self.ctx.stop.is_set() and permit.allowed():
                super()._scale_up(pool, pending, launched, queue, len(pending) + 1)

    cli.BatchScheduler = Gated
