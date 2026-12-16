"""Offline relay failure fixture. The tested stop/resume procedure loses uploads."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import time

from run import DATA, MODEL, ident


def log(path, event, **other):
    line = json.dumps(dict(epoch=time.time(), event=event, **other))
    with path.open("a") as fp:
        fp.write(line + "\n")
    print(line, flush=True)


def process(cid, job, image):
    result = subprocess.check_output(["docker", "inspect", "--format",
        '{{.Id}} {{.State.Status}} {{.Name}} {{.Image}} {{.HostConfig.NetworkMode}}', cid], text=True).split()
    if result != [cid, "running", "/" + job, image, "none"]:
        raise ValueError("wrong job or image")
    rows = subprocess.check_output(["docker", "top", cid, "-eo", "pid,ppid,comm"], text=True)
    processes = [(int(row[0]), int(row[1]), row[2]) for row in map(str.split, rows.splitlines()[1:])]
    [init] = [pid for pid, _, name in processes if name == "docker-init"]
    [relay] = [pid for pid, parent, name in processes if name == "python3" and parent == init]
    [codex] = [pid for pid, parent, name in processes if name == "codex" and parent == relay]
    fd = os.pidfd_open(relay)
    cmd = Path(f"/proc/{relay}/cmdline").read_bytes().split(b"\0")[:-1]
    if cmd != [b"python3", b"-B", b"/relay.py", b"codex", b"app-server"]:
        raise ValueError("unexpected container entrypoint")
    return fd, relay, codex


def state(pid):
    return next(line.split()[1] for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                if line.startswith("State:"))


def boundary(trace):
    completed = trace / (trace.name + ".jsonl")
    if not completed.is_file():
        return None
    try:
        with completed.open() as fp:
            rows = [json.loads(line) for line in fp]
        with Path(str(completed) + ".journal.jsonl").open() as fp:
            started = [r["id"] for r in map(json.loads, fp) if r["event"] == "exchange_start"]
    except json.JSONDecodeError:
        return None
    keys = {k.stem for k in (trace / "native").glob("*.json")}
    if not rows or len(keys) != len(rows) or len(rows) != len(started):
        return None
    if set(started) != {r["id"] for r in rows}:
        return None
    headers = {dict((k.lower(), v) for k, v in r["request_headers"])["x-codemotion-request"] for r in rows}
    if keys != headers:
        return None
    last = rows[-1]
    if last["response_status"] != 200 or not last["response_complete"] or last["error"]:
        return None
    response = Path(last["response_body_file"]).read_bytes()
    if b"event: response.completed" not in response:
        return None
    return len(rows)


def signal_relay(fd, signum):
    signal.pidfd_send_signal(fd, signum)


def arm(fd, maximum, proof):
    # A separate session holds the exact pidfd. It resumes the relay on deadline
    # or when this controller exits, including SIGKILL (control-pipe EOF).
    reader, writer = os.pipe()
    ready, ack = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(writer)
        os.close(ready)
        try:
            os.setsid()
            os.write(ack, b"1")
            os.close(ack)
            alive = select.select([reader], [], [], maximum)[0]
            if alive and os.read(reader, 1) == b"D":
                os._exit(0)
            signal_relay(fd, signal.SIGCONT)
            log(proof, "watchdog_resumed", cause="controller_exit" if alive else "deadline")
        finally:
            os._exit(0)
    os.close(reader)
    os.close(ack)
    if os.read(ready, 1) != b"1":
        raise RuntimeError("watchdog not available")
    os.close(ready)
    return pid, writer


def handoff(args):
    folder = DATA / "harnesses" / args.run
    trace = folder / "codex" / MODEL / "trace" / args.item
    meta = json.loads((trace / "log/run.json").read_text())
    if meta["mode"] != "relay-fixture":
        raise ValueError("partial-upload failure reproduction requires the isolated local fixture")
    fd, relay, codex = process(args.cid, f"cm-codex-{args.run}-{args.item}", meta["image_id"])
    if relay != args.relay_pid or state(relay) == "T":
        raise ValueError("relay ownership changed, or it was stopped already")
    control = folder / args.control
    control.mkdir()
    proof = control / "events.jsonl"
    log(proof, "wait", cid=args.cid, relay_pid=relay, codex_pid=codex, wait_from=args.after)
    done = trace / (trace.name + ".jsonl")
    seen = 0
    while not select.select([fd], [], [], .01)[0]:
        if (control / "release").exists():
            return
        if not done.exists() or done.stat().st_size == seen:
            continue
        seen = done.stat().st_size
        n = boundary(trace)
        if not n or n <= args.after:
            continue
        watcher, writer = arm(fd, args.maximum, proof)
        try:
            if boundary(trace) != n:
                continue
            signal_relay(fd, signal.SIGSTOP)
            start = time.monotonic()
            for _ in range(100):
                if state(relay) == "T":
                    break
                time.sleep(.002)
            if state(relay) != "T" or boundary(trace) != n:
                log(proof, "race", completed=n)
                continue
            time.sleep(.5)
            if boundary(trace) != n or state(codex) in {"T", "Z"}:
                log(proof, "race", completed=n)
                continue
            log(proof, "held", cid=args.cid, relay_pid=relay, codex_pid=codex, watchdog=watcher,
                completed=n, started=n, native=n, deadline_epoch=time.time() + args.maximum - 1)
            while time.monotonic() - start < args.maximum - 1:
                if args.simulate_exit and time.monotonic() - start >= args.simulate_exit:
                    log(proof, "simulating_exit")
                    os._exit(97)
                if (control / "release").exists():
                    break
                if state(relay) != "T" or boundary(trace) != n or state(codex) in {"T", "Z"}:
                    log(proof, "unexpected_change", completed=n)
                    break
                time.sleep(.25)
            return
        finally:
            signal_relay(fd, signal.SIGCONT)
            for _ in range(100):
                if state(relay) != "T":
                    break
                time.sleep(.005)
            if state(relay) == "T":
                raise RuntimeError("watchdog must resume the relay")
            try:
                os.write(writer, b"D")
            except BrokenPipeError:
                pass
            os.close(writer)
            os.waitpid(watcher, 0)
            log(proof, "running", relay_pid=relay, relay_state=state(relay), codex_state=state(codex))
    log(proof, "relay_finished")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", required=True, type=ident)
    ap.add_argument("--item", required=True, type=ident)
    ap.add_argument("--control", required=True, type=ident)
    ap.add_argument("--cid", required=True)
    ap.add_argument("--relay-pid", type=int, required=True)
    ap.add_argument("--after", type=int, required=True)
    ap.add_argument("--maximum", type=int, required=True)
    ap.add_argument("--simulate-exit", type=int, default=0)
    handoff(ap.parse_args())
