"""Incremental v8c-compatible wire storage for host capture and CLI-side original bodies."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading

HERE = Path(__file__).resolve().parent
sys.path.extend([str(HERE.parent / "v8c"), str(HERE.parents[1] / "env/v8c/libs")])


def relative(path):
    # A v8c record uses /trace/<wire>/<proxy>/<file>. The host proxy records the
    # corresponding absolute host path. The final three components are identical.
    return Path(*Path(path).parts[-3:]).as_posix()


def native_refs(trace, key, upload=None):
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise ValueError("unexpected capture key")
    meta = json.loads((trace / "native" / (key + ".json")).read_text())
    for field in ("request_body_file", "request_transfer_body_file"):
        name = meta[field]
        if field == "request_transfer_body_file" and name == meta["request_body_file"]:
            continue
        if name not in {key + ".request.bin", key + ".transfer.bin"}:
            raise ValueError("unexpected native body")
        size = upload.get("request_body_bytes") if upload and field == "request_body_file" else None
        yield ("native/" + name, size, None)
    if upload:
        yield ("native/" + key + ".response.bin", upload["response_body_bytes"], None)


def pack(trace: Path) -> int:
    """Consume closed append-only records. Original files are released after durable verified commit."""
    import wire
    dest = trace.parents[1] / "wire-store"
    dest.mkdir(exist_ok=True)
    item = trace.name
    published = 0
    with closing(sqlite3.connect(dest / (item + ".sqlite"), timeout=30)) as db:
        db.executescript(wire.SCHEMA + """
            CREATE TABLE IF NOT EXISTS uploads(pos INTEGER);
            INSERT INTO uploads SELECT 0 WHERE NOT EXISTS(SELECT 1 FROM uploads);
        """)
        for cursor, path in (("cursor", trace / (item + ".jsonl")), ("uploads", trace / "native/files.jsonl")):
            if not path.is_file():
                continue
            offset = db.execute(f"SELECT pos FROM {cursor}").fetchone()[0]
            end = path.stat().st_size
            if offset > end:
                raise ValueError("truncated capture index")
            with path.open("rb") as log:
                log.seek(offset)
                while log.tell() < end:
                    line = log.readline()
                    if not line.endswith(b"\n"):
                        break
                    r = json.loads(line)
                    if cursor == "uploads":
                        refs = list(native_refs(trace, r["id"], r))
                    else:
                        mapped = {k: "/trace/" + relative(v) if k.endswith("_file") else v for k, v in r.items()}
                        refs = wire.names(item, mapped)
                        key = dict((k.lower(), v) for k, v in r["request_headers"]).get("x-codemotion-request")
                        if key:
                            refs.extend(native_refs(trace, key))
                    release = []
                    with db:
                        for name, size, digest in dict.fromkeys(refs):
                            src = trace / name
                            if src.resolve() != src or not src.is_relative_to(trace):
                                raise ValueError("unsafe sidecar path")
                            payload = src.read_bytes()
                            sha = hashlib.sha256(payload).hexdigest()
                            if (size is not None and size != len(payload)) or (digest and digest != sha):
                                raise ValueError("capture mismatch " + name)
                            wire.store(db, name, payload, sha)
                            release.append(src)
                        if cursor == "cursor":
                            db.execute("INSERT INTO exchanges VALUES(?,?,?,?,?,?,?)",
                                       (r["id"], r["proxy_run_id"], r["n"], r["response_status"],
                                        *(v[0] for v in refs[:3])))
                        db.execute(f"UPDATE {cursor} SET pos=?", (log.tell(),))
                    for src in release:
                        src.unlink(missing_ok=True)
                    published += 1
    return published


@contextmanager
def recording(trace, enabled):
    """Follow the per-item JSONL until capture is closed, then consume its tail."""
    if not enabled:
        yield
        return
    import wire  # Require the existing v8c compression dependencies before inference.
    stop = threading.Event()

    def archive_closed():
        try:
            count = pack(trace)
            if count:
                print(f"packed {count} closed requests for {trace.name}", flush=True)
        except Exception as error:
            # An archive failure must not lose bytes or cause an expensive goal to run twice.
            detail = f"raw retained: {error}"
            print(detail, file=sys.stderr, flush=True)
            with (trace / "log" / "storage-errors.log").open("a") as log:
                log.write(detail + "\n")

    def follow():
        while not stop.wait(4):
            archive_closed()

    worker = threading.Thread(target=follow, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join()
        archive_closed()


class Bodies:
    """Read a complete raw, compacted, or partially compacted trace in place."""
    def __init__(self, trace):
        self.trace = trace
        self.db = None

    def __enter__(self):
        path = self.trace.parents[1] / "wire-store" / (self.trace.name + ".sqlite")
        if path.exists():
            self.db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        return self

    def __exit__(self, *_):
        if self.db:
            self.db.close()

    def size(self, name):
        src = self.trace / name
        if src.is_file():
            return src.stat().st_size
        row = self.db and self.db.execute("SELECT size FROM files WHERE path=?", (name,)).fetchone()
        if not row:
            raise FileNotFoundError(src)
        return row[0]

    def read(self, name):
        src = self.trace / name
        if src.is_file():
            return src.read_bytes()
        if self.db:
            import wire
            return wire.read(self.db, name)
        raise FileNotFoundError(src)
