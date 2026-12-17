"""One H4 scheduler per run/scaffold. Workers retain their item lock across manager restarts."""
from __future__ import annotations

import argparse
from contextlib import closing
import fcntl
import json
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time

from run import CLIENT_NAMES, DATA, HERE, MODEL, TOLERANCE_S, canonical_client, ident, limits
from whitebox_orchestrator.entry_script import RETRY_DELAY_START_S, RETRY_DELAY_CAP_S
from whitebox_orchestrator.settings import RunSettings

SCHEMA = """
CREATE TABLE jobs (
    id TEXT PRIMARY KEY, row_num INTEGER NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
    session_id TEXT, updated REAL, next_try REAL DEFAULT 0
);
CREATE INDEX dispatch ON jobs(state,next_try,row_num);
"""


def manifest(path):
    seen = set()
    with path.open() as file:
        for line in file:
            item = json.loads(line)
            key = ident(item["id"])
            if key in seen:
                raise ValueError(f"duplicate item id {key}")
            seen.add(key)
            item["video"] = str(Path(item["video"]).resolve(strict=True))
            item.setdefault("body_instruction", "")
            item.setdefault("clip_start", 0)
            item.setdefault("clip_seconds", item["duration_s"])
            if float(item["clip_start"]) or abs(float(item["duration_s"]) - float(item["clip_seconds"])) >= 0.001:
                raise ValueError(f"{key}: batch expects whole source clips")
            yield item
    if not seen:
        raise ValueError("empty manifest")


def progress(db):
    counts = dict(db.execute("SELECT state,count(*) FROM jobs GROUP BY state"))
    print(json.dumps(counts), flush=True)
    return counts


class Manager:
    def __init__(self, root, db, cfg, concurrency):
        self.root, self.db, self.cfg, self.concurrency = root, db, cfg, concurrency
        self.active = {}
        self.stop = threading.Event()

    def record(self, item, state, *, session=None, next_try=0, **details):
        now = time.time()
        with self.db:
            self.db.execute("""UPDATE jobs SET state=?, updated=?, next_try=?,
                               session_id=coalesce(?,session_id), attempts=attempts+? WHERE id=?""",
                            (state, now, next_try, session, int(state == "running"), item))
        event = dict(time=now, item=item, state=state, session=session, next_try=next_try, **details)
        line = json.dumps(event, ensure_ascii=False)
        with (self.root / "batch_log.jsonl").open("a") as fp:
            fp.write(line + "\n")
        print(line, flush=True)

    def start(self, job):
        item, row = job["id"], job["row_num"]
        cfg = self.cfg
        with (self.root / "run/locks" / item).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cmd = [sys.executable, "-Bu", str(HERE / "run.py"), cfg["scaffold"],
                   "--run", cfg["run"], "--row", str(row), "--mode", cfg["mode"],
                   "--items", str(self.root / "meta/manifest.jsonl"), "--context", str(cfg["context"]),
                   "--image-id", cfg["image_id"], "--storage", cfg["storage"], "--lock-fd", str(lock.fileno())]
            if (self.root / "trace" / item / "log/run.json").exists():
                cmd.append("--resume")
            self.record(item, "running", attempt=job["attempts"] + 1, resume="--resume" in cmd)
            with (self.root / "run" / (item + ".log")).open("ab") as log:
                self.active[item] = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                                     pass_fds=(lock.fileno(),), start_new_session=True)

    def reap(self, job):
        item = job["id"]
        child = self.active.get(item)
        if child and child.poll() is None:
            return False
        with (self.root / "run/locks" / item).open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                # The previous scheduler detached. Its worker still owns this session.
                return False
            stream = self.root / "trace" / item / "log/status.jsonl"
            last = {}
            if stream.exists():
                lines = stream.read_text().splitlines()
                if lines:
                    last = json.loads(lines[-1])
            verdict = last.get("event")
            session = last.get("session")
            if verdict in {"delivered", "expected_rejection"} and last["time"] >= job["updated"]:
                self.record(item, verdict, session=session)
            else:
                more = job["attempts"] <= self.cfg["max_resumes"]
                delay = min(RETRY_DELAY_CAP_S, self.cfg["retry_delay"] * 2 ** (job["attempts"] - 1))
                self.record(item, "retry" if more else "failed", session=session,
                            next_try=time.time() + delay if more else 0, last_event=verdict,
                            rc=child.returncode if child else None, error=last.get("error"))
            self.active.pop(item, None)
            return True

    def run(self):
        signal.signal(signal.SIGINT, lambda *_: self.stop.set())
        signal.signal(signal.SIGTERM, lambda *_: self.stop.set())
        while not self.stop.is_set():
            live = sum(not self.reap(job) for job in self.db.execute("SELECT * FROM jobs WHERE state='running'").fetchall())
            free = max(0, self.concurrency - live)
            ready = self.db.execute("""SELECT * FROM jobs WHERE state IN ('pending','retry') AND next_try <= ?
                                       ORDER BY row_num LIMIT ?""", (time.time(), free)).fetchall()
            for job in ready:
                if self.stop.is_set():
                    break
                self.start(job)
            if not live and not ready:
                waiting = self.db.execute("SELECT 1 FROM jobs WHERE state='retry' LIMIT 1").fetchone()
                if waiting is None:
                    break
            self.stop.wait(1)
        counts = progress(self.db)
        return int(bool(counts.get("failed")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scaffold", choices=CLIENT_NAMES, type=canonical_client, required=True)
    parser.add_argument("--run", required=True, type=ident)
    parser.add_argument("--items", type=Path)
    parser.add_argument("--mode", choices=["whitebox", "probe", "offline"])
    parser.add_argument("--storage", choices=["raw", "compact"])
    parser.add_argument("--context", type=int)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--max-resumes", type=int)
    parser.add_argument("--retry-delay", type=int)
    parser.add_argument("--retry-failed", action="store_true", help="also retry terminal failures on --resume")
    action = parser.add_mutually_exclusive_group()
    for option in ("plan", "status", "resume"):
        action.add_argument("--" + option, action="store_true")
    args = parser.parse_args()
    if args.retry_failed and not args.resume:
        parser.error("--retry-failed requires --resume")
    root = DATA / "harnesses" / args.run / args.scaffold / MODEL
    state = root / "batch_state.sqlite3"
    if args.status:
        with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
            progress(db)
        return 0
    if args.concurrency < 1:
        parser.error("concurrency must be positive")
    if args.resume:
        if not (root / "run/config.json").is_file():
            parser.error("no resumable batch under the selected client")
        cfg = json.loads((root / "run/config.json").read_text())
        if cfg["scaffold"] != args.scaffold:
            parser.error("historical client configuration is read-only")
        for key in ("mode", "storage", "context", "max_resumes", "retry_delay"):
            value = getattr(args, key)
            if value is not None and value != cfg[key]:
                parser.error(f"resumed batch uses stored {key}={cfg[key]}")
        if args.items and list(manifest(args.items)) != list(manifest(root / "meta/manifest.jsonl")):
            parser.error("manifest differs from the recorded batch")
    else:
        if not args.items:
            parser.error("--items is required to start a batch")
        items = list(manifest(args.items))
        image = "codemotion:harness-" + args.scaffold
        image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"],
                                            text=True).strip()
        cfg = dict(run=args.run, scaffold=args.scaffold, mode=args.mode or "whitebox",
                   context=args.context if args.context is not None else 262144, storage=args.storage or "compact",
                   max_resumes=args.max_resumes if args.max_resumes is not None else RunSettings.max_resumes,
                   retry_delay=args.retry_delay if args.retry_delay is not None else RETRY_DELAY_START_S,
                   source=str(args.items.resolve()), count=len(items), image_id=image_id, model=MODEL,
                   duration_tolerance_s=TOLERANCE_S, exact_frame_count=True)
        if cfg["max_resumes"] < 0 or cfg["retry_delay"] < 0:
            parser.error("resume count and retry delay must be nonnegative")
        cfg["limits"] = vars(limits(cfg["context"]))
    if cfg["storage"] == "compact":
        import wire  # check the host dependencies before dispatch
    print(json.dumps(dict(**cfg, concurrency=args.concurrency), ensure_ascii=False), flush=True)
    if args.plan:
        return 0
    if not args.resume:
        root.mkdir(parents=True)
        (root / "meta").mkdir()
        (root / "run/locks").mkdir(parents=True)
        with (root / "meta/manifest.jsonl").open("x") as file:
            for item in items:
                file.write(json.dumps(item, ensure_ascii=False) + "\n")
        (root / "run/config.json").write_text(json.dumps(cfg, indent=2) + "\n")
    with (root / "run/manager.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(state)) as db:
            db.row_factory = sqlite3.Row
            if not args.resume:
                db.executescript(SCHEMA)
                with db:
                    db.executemany("INSERT INTO jobs(id,row_num) VALUES(?,?)",
                                   ((item["id"], i) for i, item in enumerate(items, 1)))
            elif args.retry_failed:
                with db:
                    db.execute("UPDATE jobs SET state='retry',next_try=0 WHERE state='failed'")
            return Manager(root, db, cfg, args.concurrency).run()


if __name__ == "__main__":
    raise SystemExit(main())
