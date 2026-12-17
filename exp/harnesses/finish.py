"""Wait for one existing worker to exit, verify its video, publish comparisons, and check archives."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time
import traceback

from run import DATA, HERE, MODEL
import bundle
import compare
from lineage import root_session
from verify import check, inspect_video, rows

ROOT = DATA / "harnesses"
ITEMS = {"scene01": "v8d_9b18ac5c02991f5575fd", "scene02": "v8d_5df07784548d40a638e7"}


def put(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)


def wait_original(run, trace, note):
    history = trace / "log/status.jsonl"
    if list(rows(history))[-1]["event"] in {"delivered", "failed"}:
        return
    journal = trace / (trace.name + ".jsonl.journal.jsonl")
    start = next(event for event in rows(journal) if event["event"] == "proxy_start")
    pid = int(start["pid"])
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        if list(rows(history))[-1]["event"] in {"delivered", "failed"}:
            return
        raise
    try:
        proc = Path(f"/proc/{pid}")
        args = (proc / "cmdline").read_bytes().decode().split("\0")
        if (proc / "cwd").resolve() != HERE or args[2:6] != ["run.py", "codex", "--run", run]:
            raise RuntimeError(f"{pid} no longer owns {run}")
        note("waiting", worker=pid, proxy=start["proxy_run_id"])
        # The kernel wakes this process only on the exit of this particular
        # process object. No PID polling, model requests or deadline.
        select.select([fd], [], [])
        note("worker_exited", worker=pid)
    finally:
        os.close(fd)


def comparison(run, item, flags):
    command = [sys.executable, "-B", str(HERE / "compare.py"), run, item, *flags]
    plan = json.loads(subprocess.check_output([*command, "--plan"]))
    dest = Path(plan["video"])
    if not dest.exists():
        return json.loads(subprocess.check_output(command))
    # An earlier finalization may have already published this exact layout.
    source = json.loads((ROOT / run / "codex" / MODEL / "trace" / item / "log/run.json").read_text())["item"]
    stream = compare.probe("grid", dest)
    compare.sync({"grid": stream}, source)
    return dict(video=str(dest), labels=plan["labels"], output=stream, bytes=dest.stat().st_size)


def archive(run, cli):
    dest = ROOT / ("archive-" + run)
    dest.mkdir(exist_ok=True)
    package = dest / (cli + ".tar.zst")
    if not package.exists():
        bundle.create(run, cli, dest)
    report = json.loads((dest / (cli + ".json")).read_text())
    if (not report["identical_bytes"] or not report["same_paths_and_modes"]
            or report["archive_bytes"] != package.stat().st_size):
        raise ValueError("archive verification did not pass")
    if run == "scene02":
        db = ROOT / run / cli / MODEL / "wire-store" / (ITEMS[run] + ".sqlite")
        check_cmd = [sys.executable, "-B", str(HERE.parent / "v8c/wire.py"), "check", str(db)]
        env = dict(os.environ, PYTHONPATH=str(HERE.parents[1] / "env/v8c/libs"))
        report["wire_check"] = subprocess.check_output(check_cmd, text=True, env=env).strip()
    return report


def finish(run, folder):
    item = ITEMS[run]
    trace = ROOT / run / "codex" / MODEL / "trace" / item
    sid = root_session(trace)
    summary = dict(run=run, item=item, session=sid, pid=os.getpid(), checks={}, errors=[])

    def note(event, **fields):
        row = dict(time=time.time(), event=event, pid=os.getpid(), **fields)
        with (folder / "events.jsonl").open("a") as fp:
            print(json.dumps(row), file=fp)
        print(json.dumps(row), flush=True)
        summary.update(updated=row["time"], event=event)
        put(folder / "summary.json", summary)

    def step(name, fn, *args):
        note("started", step=name)
        try:
            value = fn(*args)
            summary["checks"][name] = value
            note("passed", step=name)
            return value
        except Exception as exc:
            traceback.print_exc()
            summary["errors"].append(dict(step=name, message=str(exc)))
            note("failed_step", step=name)

    wait_original(run, trace, note)
    terminal = list(rows(trace / "log/status.jsonl"))[-1]
    summary["terminal"] = terminal
    if terminal["session"] != sid:
        raise ValueError("worker session changed")
    report = step("trajectory", check, trace)
    if terminal["event"] == "delivered":
        if report and report["native_goal_state"] != "complete":
            summary["errors"].append(dict(step="goal", message="goal not complete"))
        if step("media", inspect_video, trace):
            step("pair", comparison, run, item, ["--codex-pair"])
            if run == "scene02":
                step("grid", comparison, run, item, [])
                step("with_claude", comparison, run, item, ["--claude-run", "v8d", "--host", "h4"])
    else:
        summary["errors"].append(dict(step="delivery", message=terminal["event"]))
    # Preserve all earlier raw evidence from scene01, including the existing
    # historical 1.x recording. This does not run a legacy client.
    for cli in (["codex", "dsh", "opencode"] if run == "scene01" else ["codex"]):
        step("archive_" + cli, archive, run, cli)
    note("failed" if summary["errors"] else "verified")
    return int(bool(summary["errors"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run", choices=ITEMS)
    args = ap.parse_args()
    folder = ROOT / "completion" / args.run
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        summary = folder / "summary.json"
        if summary.exists() and json.loads(summary.read_text())["event"] == "verified":
            print("Already verified", summary)
            return 0
        return finish(args.run, folder)


if __name__ == "__main__":
    raise SystemExit(main())
