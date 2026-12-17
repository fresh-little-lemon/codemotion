"""H4 v8g batch ownership, rotation and deterministic non-overlapping video draws."""

from __future__ import annotations

from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import sqlite3
import time
import uuid

import handoff as hand
import prepare
import retire_v8f as old
from dispatch import BASE, CONTROL

ACTIVE = prepare.out
HISTORY = BASE / "history"
MODEL = prepare.model
META = ACTIVE / "cycle.json"
STATE = CONTROL / "state.json"
CURRENT = CONTROL / "current.json"
EXPECTED = Path("/data/data1/lwm_workspace/gsy/codemotion/data/deepseek-v41-flash-1214/v8g")


def read(path):
    if path.is_symlink():
        raise RuntimeError("unexpected link " + str(path))
    return json.loads(path.read_bytes()) if path.exists() else None


def save(path, payload):
    if path.resolve() != path or not path.is_relative_to(BASE):
        raise ValueError("unexpected control path")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}-{uuid.uuid4().hex}.tmp")
    with tmp.open("x") as f:
        f.write(json.dumps(payload, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def manifest_identity(folder):
    path = folder / "items.jsonl"
    if path.resolve() != path:
        raise ValueError("unexpected manifest path")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ensure_owned(folder, rec):
    if folder.resolve() != folder or not folder.is_relative_to(BASE):
        raise RuntimeError("untrusted batch root")
    if read(folder / "cycle.json") != rec or not rec or rec["manifest"] != manifest_identity(folder):
        raise RuntimeError("batch ownership mismatch")
    rows = prepare.records(folder / "items.jsonl")
    ids = {r["id"] for r in rows}
    if (
        len(rows) != rec["count"]
        or len(ids) != len(rows)
        or not all(re.fullmatch(r"v8g_[0-9a-f]{20}", key) for key in ids)
    ):
        raise RuntimeError("id or count mismatch")
    return rows


def check_rec(rec):
    if (
        not re.fullmatch(r"batch-[0-9]{6,}", rec["batch"])
        or rec["batch"] != f"batch-{rec['sequence']:06d}"
    ):
        raise ValueError("unexpected generation")
    if not re.fullmatch(r"[0-9a-f]{32}", rec["id"]):
        raise ValueError("unexpected experiment ID")


def choose(paths, used, epoch, sequence, size=1500):
    """Drain every fresh clip before entering a new, explicitly marked epoch."""
    pool = {x.stem: x for x in paths}
    available = sorted(pool.keys() - used)
    if not available:
        if not pool:
            raise ValueError("no eligible selected videos")
        epoch += 1
        available = sorted(pool)
    seed = 20261218 + epoch * 1000003 + sequence
    rng = random.Random(seed)
    rng.shuffle(available)
    count = min(len(available), size)
    if size >= 512 and 0 < len(available) - count < 256:
        count = len(available) - 256
    return [pool[k] for k in available[:count]], epoch, seed


def previous():
    used = set()
    epoch = 0
    count = 0
    directories = sorted(HISTORY.glob("batch-*"))
    for directory in directories:
        record = read(directory / "done.json")
        if not record:
            raise RuntimeError("incomplete archive")
        check_rec(record)
        if directory.name != record["batch"] or record["sequence"] != count + 1:
            raise RuntimeError("discontinuous batch history")
        count += 1
        if record["epoch"] != epoch:
            if record["epoch"] != epoch + 1:
                raise RuntimeError("discontinuous epoch")
            used.clear()
            epoch = record["epoch"]
        for row in ensure_owned(directory / "h4", record):
            key = row["lwm_clip_id"]
            if key in used:
                raise RuntimeError("intra-epoch duplicate")
            used.add(key)
    return count, epoch, used


def provision():
    count, epoch, used = previous()
    seq = count + 1
    if not ACTIVE.exists():
        ACTIVE.mkdir(mode=0o700)
    if META.exists():
        rec = read(META)
        check_rec(rec)
        if rec["sequence"] != seq:
            raise ValueError("batch history mismatch")
        ensure_owned(ACTIVE, rec)
        if (ACTIVE / MODEL).exists():
            raise RuntimeError("unregistered batch directory")
        save(CURRENT, rec)
        return rec
    if ACTIVE.resolve() != ACTIVE or any(v.name != "items.jsonl" for v in ACTIVE.iterdir()):
        raise RuntimeError("foreign v8g artifacts present")
    seed = 20261218
    if seq == 1:
        if not prepare.manifest.is_file():
            raise RuntimeError("missing initial v8g list")
        if hand.RUNLOG.exists() or hand.STARTED.exists():
            raise RuntimeError("standalone v8g already started")
    else:
        blocked = prepare.prior()
        pool = [
            q for q in prepare.dataset.glob("shard-*/*.mp4") if q.stem not in blocked and q.is_file()
        ]
        selected, epoch, seed = choose(pool, used, epoch, seq)
        if not prepare.manifest.exists():
            prepare.write_manifest(selected, prepare.manifest, cycle=True)
        elif [z["lwm_clip_id"] for z in prepare.records(prepare.manifest)] != [q.stem for q in selected]:
            raise RuntimeError("unexpected new manifest")
    rows = prepare.records(prepare.manifest)
    prepare.validate(rows, cycle=seq > 1)
    rec = dict(
        id=uuid.uuid4().hex,
        batch=f"batch-{seq:06d}",
        sequence=seq,
        epoch=epoch,
        repeat=epoch > 0,
        seed=seed,
        count=len(rows),
        manifest=manifest_identity(ACTIVE),
        prepared_at=time.time(),
    )
    save(META, rec)
    save(CURRENT, rec)
    return rec


def protection(layout, rows):
    """Protect marked evidence, including prior attempts and source metadata."""
    keys = {r["id"]: r for r in rows}
    status, saved = old.tasks(layout, set(keys))
    if not status["complete"]:
        raise RuntimeError("unfinished batch")
    flags = ("incident_evidence", "preserve_evidence")
    with closing(
        sqlite3.connect((layout / "batch_state.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        for item, src in db.execute("select item,source_json from tasks"):
            source = json.loads(src)
            if source != keys[item]:
                raise RuntimeError("batch database disagrees with manifest")
            if any(source.get(k) for k in flags):
                saved.add(item)
        for item, record in db.execute("select item,record_json from attempts"):
            if any(json.loads(record).get(k) for k in flags):
                saved.add(item)
    return saved


def retire(rec):
    """Resume an interrupted, same-device rename without touching any other batch."""
    check_rec(rec)
    if read(CURRENT) != rec:
        raise RuntimeError("retirement requires matching active marker")
    if HISTORY.resolve() != HISTORY:
        raise RuntimeError("untrusted history directory")
    archive = HISTORY / rec["batch"]
    target = archive / "h4"
    if archive.resolve() != archive or target.resolve() != target:
        raise RuntimeError("unexpected archive link")
    if target.exists() and ACTIVE.exists():
        raise RuntimeError("both active and archived trees exist")
    archive.mkdir(parents=True, mode=0o700, exist_ok=True)
    source = target if target.exists() else ACTIVE
    rows = ensure_owned(source, rec)
    layout = source / MODEL
    if (
        layout.resolve() != layout
        or (layout / "batch_state.sqlite3").resolve() != layout / "batch_state.sqlite3"
    ):
        raise RuntimeError("unexpected database path")
    if old.containers(ACTIVE / MODEL) or old.containers(source / MODEL):
        return False
    if (archive / "done.json").exists():
        if source != target or read(archive / "done.json") != rec:
            raise RuntimeError("done record disagrees")
        return True
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("unsafe rmtree")
    if source == ACTIVE and archive.exists() and any(archive.iterdir()):
        raise RuntimeError("reserved archive path occupied")
    with (layout / "batch_manager.lock").open("r") as manager, (layout / ".wire.lock").open("r") as wire:
        for f in (manager, wire):
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        saved = protection(layout, rows)
        if old.containers(layout):
            return False
        old.targets(layout, {z["id"] for z in rows} - saved)
        if source == ACTIVE:
            os.rename(ACTIVE, target)
        layout = target / MODEL
        ensure_owned(target, rec)
        if old.containers(layout):
            return False
        if read(CURRENT) != rec:
            raise RuntimeError("ownership changed")
        objects = old.targets(layout, {z["id"] for z in rows} - saved)
        for q in objects:
            if q.is_dir():
                shutil.rmtree(q)
            else:
                q.unlink()
        if hand.RUNLOG.exists():
            if hand.RUNLOG.resolve() != hand.RUNLOG or (archive / "h4-run.log").exists():
                raise RuntimeError("foreign log")
            hand.RUNLOG.rename(archive / "h4-run.log")
        save(
            archive / "retired.json",
            dict(when=time.time(), protected=sorted(saved), artifacts=len(objects)),
        )
        save(archive / "done.json", rec)
    return True
