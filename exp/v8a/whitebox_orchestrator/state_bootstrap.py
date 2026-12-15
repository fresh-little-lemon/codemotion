"""One-time legacy import and explicit session binding before state-driven scheduling."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
from .task_state import StateStore


def _records(raw):
    rows = []
    lines = raw.splitlines()
    for index, line in enumerate(lines):
        if not line.strip(): continue
        try: rows.append(json.loads(line))
        except ValueError:
            if index != len(lines)-1 or raw.endswith(b"\n"):
                raise ValueError("malformed committed legacy batch record")
            # Only an unfinished final write is omitted; raw bytes remain in migration audit.
    return rows


def _backup(path, raw):
    target = path.with_name(path.name+".legacy-"+hashlib.sha256(raw).hexdigest()[:16])
    if target.exists():
        if target.read_bytes() != raw: raise RuntimeError("legacy backup collision")
    else:
        with target.open("xb") as stream:
            stream.write(raw);stream.flush();os.fsync(stream.fileno())
        target.chmod(0o600)
    return target


def initialize_state(context, items):
    layout = context.layout
    exists = False
    if layout.state_db.exists():
        with sqlite3.connect(f"file:{layout.state_db}?mode=ro",uri=True) as db:
            table=db.execute("SELECT 1 FROM sqlite_master WHERE name='migration_audit'").fetchone()
            exists=bool(table and db.execute("SELECT 1 FROM migration_audit WHERE id=1").fetchone())
    legacy = layout.batch_log.read_bytes() if layout.batch_log.exists() and not exists else b""
    rows = _records(legacy)
    found = context.containers.find()
    live = {item:context.containers.identity(name) for item,(name,state) in found.items()}
    session_meta = {}
    all_items = {i["id"]:dict(i) for i in items}
    if not exists:
        static = layout.manifest_file.read_bytes() if layout.manifest_file.exists() else b""
        for row in _records(static):
            if row.get("id"): all_items.setdefault(row["id"],row)
        latest = {r["id"]:r for r in rows if r.get("id")}
        for item in all_items:
            record=latest.get(item,{})
            if record.get("status") == "success": continue
            if layout.scaffold == "codex":
                # Codex chooses its native thread ID and rollout location. Runtime
                # receipts bind that identity explicitly; directory scans cannot.
                if item in latest:
                    session_meta[item] = dict(reason="Codex continuation requires an explicit native session receipt")
                continue
            sessions = layout.claude_sessions(item)
            if len(sessions) == 1:
                path = sessions[0]
                try: sid = str(uuid.UUID(path.stem))
                except ValueError:
                    session_meta[item] = dict(reason="legacy session filename is not a UUID");continue
                session_meta[item] = dict(session_id=sid,session_path=str(path),session_bytes=path.stat().st_size)
            elif item in latest or sessions:
                session_meta[item] = dict(reason="legacy session missing" if not sessions else "multiple legacy sessions need explicit selection")
        if legacy: _backup(layout.batch_log,legacy)
        if static: _backup(layout.manifest_file,static)
    store = StateStore(layout.state_db,layout.batch_log,layout.manifest_file)
    migration = store.initialize(list(all_items.values()),rows,session_meta,live,legacy_raw_bytes=legacy)
    # A manager can exit after committing the migration but before receipt
    # backfill. The completion marker makes that bounded import resumable.
    with sqlite3.connect(layout.state_db) as db:
        complete=db.execute("SELECT value FROM metadata WHERE key='legacy_artifacts_complete'").fetchone()
    if not complete:
        _attach_legacy_artifacts(store,layout)
        with sqlite3.connect(layout.state_db) as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES('legacy_artifacts_complete','1')")
    store.export_snapshot()
    context.state_store = store
    return migration


def _attach_legacy_artifacts(store, layout):
    """Reuse already recorded hashes and exact archive manifests, without scanning removed workspaces."""
    ledger = layout.root/"archive"/"ledger.jsonl"
    events = _records(ledger.read_bytes()) if ledger.exists() else []
    manifests = {(e["item"],e.get("run")):e for e in events if e.get("event")=="manifest"}
    done = {(e["item"],e.get("run")) for e in events if e.get("event")=="item_done"}
    for (item,run),receipt in manifests.items():
        if (item,run) not in done: continue
        try: record = store.get(item)
        except KeyError: continue  # A historical archive can outlive its source list.
        if record["state"]!="succeeded" or record["started_at"]!=run: continue
        if record.get("archive") and record.get("outputs"): continue
        path=layout.root/"archive"/"packed"/item/"MANIFEST.json"
        if not path.is_file(): continue
        raw=path.read_bytes()
        if len(raw)!=receipt.get("bytes") or hashlib.sha256(raw).hexdigest()!=receipt.get("sha256"): continue
        manifest=json.loads(raw)
        if manifest.get("item")!=item or manifest.get("run")!=run: continue
        archive=dict(store=receipt.get("store"),manifest=f"{item}/MANIFEST.json",
                     manifest_sha256=receipt["sha256"],run=run,parts=manifest["parts"])
        store.update_archive(item,run,archive)
        # These video bytes/hashes came from a verified success archive, not a guessed filename.
        outputs=[dict(path=e["path"],kind="generated_video",bytes=e["bytes"],sha256=e["sha256"])
                 for e in manifest["parts"].get("whitebox",{}).get("files",[])]
        for entry in manifest["parts"].get("results",{}).get("files",[]):
            if Path(entry["path"]).name != "whitebox.mp4": continue
            local=layout.root/"whitebox"/(item+".mp4")
            if not local.is_file() or local.stat().st_size!=entry["bytes"]: continue
            digest=hashlib.sha256()
            with local.open("rb") as handle:
                for block in iter(lambda:handle.read(1024*1024),b""): digest.update(block)
            if digest.hexdigest()!=entry["sha256"]: continue
            outputs.append(dict(path=local.relative_to(layout.root).as_posix(),kind="generated_video",
                bytes=entry["bytes"],sha256=entry["sha256"],archived_path=entry["path"],remote=entry["remote"]))
        merged={entry["path"]:entry for entry in record.get("outputs",[])}
        for entry in outputs:
            previous=merged.get(entry["path"])
            if previous and any(previous.get(k)!=entry.get(k) for k in ("bytes","sha256")):
                raise RuntimeError("historical output mapping conflicts with verified archive bytes")
            merged[entry["path"]]={**(previous or {}),**entry}
        store.update_outputs(item,run,list(merged.values()))
