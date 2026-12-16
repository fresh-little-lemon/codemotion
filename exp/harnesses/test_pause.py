"""Old-image Docker freezer fixture with only offline model replies and an independent watchdog."""
from __future__ import annotations

import argparse
import http.server
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import threading
import time

from run import DATA, MODEL, Job, capture, ident
from drivers import codex
from relay_boundary import boundary, log
from test_relay import Fake
from verify import check, rows

OLD = "sha256:33e4018d8e250e576f00401444309569c0ef75c923c27fc2858237d6305c1ab2"
CLOCK_TEST = """python3 - <<'PY'
import subprocess,sys,time,json
from pathlib import Path
start=time.monotonic()
proc=subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
Path("clock-start").write_text(str(start))
try:
    proc.wait(timeout=3)
    result="completed"
except subprocess.TimeoutExpired:
    result="timeout"
    proc.wait()
record={"tool_elapsed":time.monotonic()-start, "tool_result":result, "deadline_s":3, "child_rc":proc.returncode}
Path("clock.json").write_text(json.dumps(record))
print(json.dumps(record))
PY"""


def status(cid):
    return subprocess.check_output(["docker", "inspect", "--type=container", "--format",
                                    "{{.Id}} {{.Name}} {{.Image}} {{.HostConfig.NetworkMode}} {{.State.Paused}}",
                                    cid], text=True).strip().split()


def recover(cid, proof, reason):
    if status(cid)[-1] == "true":
        subprocess.run(["docker", "unpause", cid], check=True, stdout=subprocess.DEVNULL)
    log(proof, "resumed", reason=reason, paused=status(cid)[-1])


def guard(cid, proof, hold):
    read, write = os.pipe()
    ready, notify = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.setsid()
        os.close(write)
        os.close(ready)
        os.write(notify, b"1")
        os.close(notify)
        signaled = select.select([read], [], [], hold+8)[0]
        if not signaled or os.read(read, 1) != b"D":
            recover(cid, proof, "controller_exit" if signaled else "watchdog_timeout")
        os._exit(0)
    os.close(read)
    os.close(notify)
    assert os.read(ready, 1) == b"1"
    os.close(ready)
    return pid, write


def control(args):
    root = DATA / "harnesses" / args.run / "codex" / MODEL
    [trace] = (root / "trace").glob("*")
    meta = json.loads((trace / "log/run.json").read_text())
    if meta["mode"] != "container-pause-fixture" or meta["image_id"] != OLD:
        raise ValueError("offline old-image fixture only")
    cid = args.control
    identity = [cid, f"/cm-codex-{args.run}-{trace.name}", OLD, "none"]
    if status(cid) != [*identity, "false"]:
        raise ValueError("wrong container or already paused")
    proof = trace / "log/pause.jsonl"
    project = root / "workspace" / trace.name / "project"
    deadline = time.monotonic()+35
    while not (project / "clock-start").is_file() or boundary(trace) != 2:
        if (project / "clock.json").exists():
            raise RuntimeError("tool completed before full HTTP close")
        if time.monotonic() > deadline:
            raise RuntimeError("tool never opened the local test window")
        time.sleep(.01)
    watchdog, writer = guard(cid, proof, args.hold)
    try:
        subprocess.run(["docker", "pause", cid], check=True, stdout=subprocess.DEVNULL)
        started = time.monotonic()
        assert status(cid) == [*identity, "true"] and boundary(trace) == 2
        assert not (project / "clock.json").exists()
        log(proof, "paused", cid=cid, completed=2, watchdog=watchdog, active_tool=True)
        time.sleep(max(0,args.hold-(time.monotonic()-started)))
        assert boundary(trace) == 2
        if args.hold == 120:
            log(proof, "simulate_exit")
            os._exit(97)
    finally:
        recover(cid, proof, "controller")
        os.write(writer, b"D")
        os.close(writer)
        os.waitpid(watchdog, 0)


def pause_controller(job, cid, hold):
    return subprocess.Popen([sys.executable, "-Bu", __file__, "--run", job.run_id, "--hold", str(hold),
                             "--control", cid])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True, type=ident)
    parser.add_argument("--hold", required=True, type=int)
    parser.add_argument("--control", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.control:
        control(args)
        return
    args.cli, args.mode, args.context, args.image_id = "codex", "container-pause-fixture", 262144, OLD
    with (DATA / "v8d/h4/items.jsonl").open() as fp:
        job = Job(args, json.loads(next(fp)))
    job.prepare()
    cfg = job.ws / ".codex/config.toml"
    cfg.write_text("".join(s for s in cfg.read_text().splitlines(keepends=True) if not s.startswith("model_catalog_json")))
    job.objective = "Check the local viewer and the tool deadline, then complete this goal."
    job.goal_file.write_text(job.objective)
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake) as server:
        server.count, server.hold, server.job = 0, args.hold, job
        server.pause_controller, server.clock_test = pause_controller, CLOCK_TEST
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with capture(job.cli, job.trace_file, f"http://127.0.0.1:{server.server_port}", job.limits.output) as job.sock:
            codex(job, job.objective)
        server.shutdown()
        assert server.control.wait() == (97 if args.hold == 120 else 0)
    events = sorted(rows(job.trace_file), key=lambda r: r["n"])
    stream = list(rows(job.logs / "codex.stream.jsonl"))
    timing = json.loads((job.ws / "project/clock.json").read_text())
    state = check(job.trace)
    retries = sum(e.get("method") == "error" for e in stream)
    views = sum(e.get("method") == "item/completed" and e["params"]["item"]["type"] == "imageView" for e in stream)
    gap = events[2]["started_at"] - events[1]["timestamp"]
    report = dict(hold_s=args.hold, gap_s=round(gap,3), elapsed_tool=timing, image_tools=views, retry_events=retries,
                  post_hold_bytes=events[2]["request_body_bytes"], calls=len(events), interrupted=state["incomplete_responses"],
                  goal=state["native_goal_state"], native_session=job.session,
                  deadline_equivalent=timing["tool_result"]=="completed" and timing["tool_elapsed"] < timing["deadline_s"])
    job.note("fixture_result", **report)
    assert gap >= args.hold and views == 75 and len(events)==4 and not retries and report["interrupted"]==0
    assert report["goal"]=="complete" and report["post_hold_bytes"]>32*1024*1024


if __name__ == "__main__":
    main()
