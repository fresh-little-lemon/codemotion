"""Compact closed proxy bodies on the storage host. JSONL and live streams stay raw."""

import argparse

import concurrent.futures
import fcntl
import shutil
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from contextlib import closing

import zstandard
from fastcdc import fastcdc

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks(key BLOB PRIMARY KEY, data BLOB NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER, sha TEXT);
CREATE TABLE IF NOT EXISTS spans(path TEXT, off INTEGER, key BLOB, PRIMARY KEY(path,off)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS exchanges(id TEXT PRIMARY KEY, run TEXT, n INTEGER, status INTEGER, request TEXT, response TEXT, transfer TEXT);
CREATE TABLE IF NOT EXISTS cursor(pos INTEGER);
INSERT INTO cursor SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM cursor);
CREATE TABLE IF NOT EXISTS gaps(id TEXT PRIMARY KEY,reason TEXT);
"""


def read(db, name, start=0, length=None):
    row = db.execute("SELECT size FROM files WHERE path=?", (name,)).fetchone()
    if not row:
        raise KeyError(name)
    if start < 0 or (length is not None and length < 0):
        raise ValueError("negative range")
    end = row[0] if length is None else min(row[0], start + length)
    if end <= start:
        return b""
    dec = zstandard.ZstdDecompressor()
    out = bytearray()
    for off, packed in db.execute(
        "SELECT off,data FROM spans JOIN chunks USING(key) WHERE path=? AND off>=? AND off<? ORDER BY off",
        (name, max(0, start - 65535), end),
    ):
        raw = dec.decompress(packed)
        out.extend(raw[max(0, start - off) : end - off])
    if len(out) != end - start:
        raise ValueError("truncated " + name)
    return bytes(out)


def store(db, name, raw, sha):
    existing = db.execute("SELECT sha FROM files WHERE path=?", (name,)).fetchone()
    if existing:
        if existing[0] != sha:
            raise ValueError("conflicting file")
        return
    db.execute("INSERT INTO files VALUES(?,?,?)", (name, len(raw), sha))
    codec = zstandard.ZstdCompressor(level=3, write_checksum=True)
    if raw:
        for c in fastcdc(raw, min_size=4096, avg_size=16384, max_size=65536):
            part = raw[c.offset : c.offset + c.length]
            key = hashlib.blake2b(part, digest_size=32).digest()
            if not db.execute("SELECT 1 FROM chunks WHERE key=?", (key,)).fetchone():
                db.execute("INSERT INTO chunks VALUES(?,?)", (key, codec.compress(part)))
            db.execute("INSERT INTO spans VALUES(?,?,?)", (name, c.offset, key))
    if read(db, name) != raw:
        raise ValueError("round trip failed")


def names(item, r):
    result = []
    for field in ("request_body", "response_body", "request_transfer_body"):
        name = Path(r[field + "_file"]).relative_to("/trace").as_posix()
        expected = f"{item}.jsonl.wire/{r['proxy_run_id']}/{r['n']:08d}."
        if (
            not re.fullmatch(r"[\w-]+", r["proxy_run_id"])
            or not name.startswith(expected)
            or not re.fullmatch(r"[\w.-]+\.bin", name[len(expected) :])
        ):
            raise ValueError("unsafe sidecar path")
        result.append((name, r[field + "_bytes"], r[field + "_sha256"]))
    return result


def process(root, item, *, compact=False):
    trace = root / "trace" / item
    log = trace / (item + ".jsonl")
    if not log.is_file():
        return 0
    if not re.fullmatch(r"[A-Za-z0-9_-]+", item):
        raise ValueError(item)
    stage = root / "capture-stage" / item
    dest = root / "wire-store"
    dest.mkdir(mode=0o700, exist_ok=True)
    path = dest / (item + ".sqlite")
    if trace.is_symlink() or log.is_symlink() or dest.is_symlink() or path.is_symlink():
        raise ValueError("symlink")
    done = 0
    with closing(sqlite3.connect(path, timeout=15)) as db, log.open("rb") as f:
        db.executescript(SCHEMA)
        offset = db.execute("SELECT pos FROM cursor").fetchone()[0]
        if offset > os.fstat(f.fileno()).st_size:
            raise ValueError("trace truncated or replaced")
        f.seek(offset)
        until = os.fstat(f.fileno()).st_size
        while f.tell() < until:
            line = f.readline()
            if not line.endswith(b"\n"):
                break
            r = json.loads(line)
            refs = names(item, r)
            paths = []
            missing = []
            with db:
                for name, size, sha in dict.fromkeys(refs):
                    if len(sha) != 64:
                        raise ValueError("missing digest")
                    candidates = [base / name for base in (stage, trace) if (base / name).is_file()]
                    if not candidates:
                        if r.get("capture_retention"):
                            missing.append(name)
                            continue
                        raise FileNotFoundError(name)
                    for p in candidates:
                        if p.resolve() != p or not p.is_relative_to(root):
                            raise ValueError("unexpected link")
                    raw = candidates[0].read_bytes()
                    if len(raw) != size or hashlib.sha256(raw).hexdigest() != sha:
                        raise ValueError("capture mismatch " + name)
                    store(db, name, raw, sha)
                    for p in candidates:
                        if p.is_relative_to(stage) or not r.get("capture_retention"):
                            paths.append((p, p.stat()))
                if missing:
                    db.execute(
                        "INSERT OR REPLACE INTO gaps VALUES(?,?)", (r["id"], json.dumps(missing))
                    )
                db.execute(
                    "INSERT OR REPLACE INTO exchanges VALUES(?,?,?,?,?,?,?)",
                    (
                        r["id"],
                        r["proxy_run_id"],
                        r["n"],
                        r["response_status"],
                        *(v[0] for v in refs),
                    ),
                )
                db.execute("UPDATE cursor SET pos=?", (f.tell(),))
            if compact:
                for p, st in paths:
                    try:
                        now = p.stat()
                        if (now.st_ino, now.st_size, now.st_mtime_ns) == (
                            st.st_ino,
                            st.st_size,
                            st.st_mtime_ns,
                        ):
                            p.unlink()
                    except FileNotFoundError:
                        pass
            done += 1
    return done


def restore(path, dest):
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for name, sha in db.execute("SELECT path,sha FROM files"):
            p = dest / name
            if not p.resolve().is_relative_to(dest.resolve()):
                raise ValueError(name)
            p.parent.mkdir(parents=True, exist_ok=True)
            raw = read(db, name)
            if hashlib.sha256(raw).hexdigest() != sha:
                raise ValueError(name)
            with p.open("xb") as f:
                f.write(raw)
        trace = path.parent.parent / "trace" / path.stem
        if trace.is_dir():
            for src in trace.rglob("*"):
                if src.is_file() and not src.is_symlink():
                    target = dest / src.relative_to(trace)
                    if not target.exists():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(src, target)
        gaps = db.execute("SELECT count(*) FROM gaps").fetchone()[0]
        print("missing exchanges", gaps)
        if gaps:
            raise SystemExit(2)


def watch(roots):
    locks = []
    for root in roots:
        lock = (root / ".wire.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locks.append(lock)
    seen = {}
    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        while True:
            jobs = {}
            for root in roots:
                for p in (root / "trace").glob("*"):
                    log = p / (p.name + ".jsonl")
                    if not log.is_file() or p.is_symlink():
                        continue
                    size = log.stat().st_size
                    if size == seen.get(log):
                        continue
                    jobs[pool.submit(process, root, p.name, compact=True)] = (log, size)
            count = 0
            for job in concurrent.futures.as_completed(jobs):
                log, size = jobs[job]
                try:
                    count += job.result()
                    seen[log] = size
                except Exception as err:
                    print("raw retained", log, type(err).__name__, str(err)[:160], flush=True)
            if count:
                print(int(time.time()), "indexed", count, flush=True)
            time.sleep(4)


if __name__ == "__main__":
    os.umask(0o077)
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["watch", "restore", "lookup", "read", "check"])
    ap.add_argument("path", type=Path)
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    path = a.path.resolve()
    if a.action == "watch":
        watch([path] + [Path(x).resolve() for x in a.args])
    elif a.action == "restore":
        restore(path, Path(a.args[0]))
    else:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if a.action == "lookup":
                print(db.execute("SELECT * FROM exchanges WHERE id=?", (a.args[0],)).fetchone())
            elif a.action == "read":
                sys.stdout.buffer.write(read(db, a.args[0], *map(int, a.args[1:])))
            else:
                for name, sha in db.execute("SELECT path,sha FROM files"):
                    if hashlib.sha256(read(db, name)).hexdigest() != sha:
                        raise ValueError(name)
                print(
                    "verified",
                    db.execute("SELECT count(*),sum(size) FROM files").fetchone(),
                    "gaps",
                    db.execute("SELECT count(*) FROM gaps").fetchone()[0],
                )
