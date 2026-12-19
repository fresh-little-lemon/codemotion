"""Sample DeepInfer once and retain per-gateway counters separately for each arm."""
from contextlib import closing
import argparse
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from sample import ROOT, OUT

NATIVE = ROOT.parent / "deepseek-infra-opt/exp/agent-v8f-native"
sys.path.append(str(NATIVE))
import measure_windows as mw

SUBDIR = Path("claude_code/deepseek-v4.1-flash")
SECOND = OUT.parents[1] / "v8h-pre-rsi/h4"
ORIGINAL = "63a81f1f1e003c784b192b7a8ef26621bf2afa09"


def counts(folder):
    path = folder / SUBDIR / "batch_state.sqlite3"
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        return dict(db.execute("SELECT state, count(*) FROM tasks GROUP BY state"))


def snapshot(folder, live):
    if folder == SECOND:
        return dict(at=time.time(), client=live["client"], version=ORIGINAL, engine=mw.engine(),
                    gateways={port:mw.gateway(port) for port in mw.PORTS}, tasks=counts(folder))
    manager = mw.manager(live["instance"])
    return dict(at=time.time(), client=live["client"], version=manager["version"],
                generation=manager["generation"], active=manager["serving_pids"],
                native=mw.treatment(), groups=manager["group_slots"],
                switching=manager["switching"], engine=mw.engine(),
                gateways={port:mw.gateway(port) for port in mw.PORTS},
                tasks=counts(folder))


def observe(folder, expected):
    if folder == SECOND:
        import subprocess
        data = json.loads(subprocess.check_output(["docker","inspect","deepinfer-1214-client"]))[0]
        if not data["Image"].startswith("sha256:1278a0b82734"):
            raise RuntimeError("not the pre-RSI service")
        live = dict(client=data["Id"][:12])
    else:
        live = mw.client()
    with (folder / "performance.jsonl").open("a") as dest:
        fcntl.flock(dest, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                row = snapshot(folder,live)
                if row["version"] != expected:
                    print("version changed", row["version"], flush=True)
            except Exception as e:
                row = dict(at=time.time(), error=type(e).__name__ + ": " + str(e)[:160])
            print(json.dumps(row,separators=(",",":")),file=dest,flush=True)
            if (folder / "observation.done").exists():
                break
            pidfile = folder / "manager.pid"
            if pidfile.is_file() and not Path("/proc",pidfile.read_text().strip()).exists():
                break
            time.sleep(20)


if __name__ == "__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm",choices=["base","pre-rsi"])
    args=parser.parse_args()
    observe(OUT if args.arm=="base" else SECOND,"base" if args.arm=="base" else ORIGINAL)
