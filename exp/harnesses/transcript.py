"""Stream one persisted native session as JSONL; read only, no model connection."""
import argparse
import json
import shutil
import sqlite3
import sys

from run import DATA, DRIVERS, MODEL, ident
from verify import native_session, rows


def sqlite_transcript(path, sid, sink):
    def emit(kind, record):
        sink.write((json.dumps({"type": kind, **record}, ensure_ascii=False) + "\n").encode())

    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        session = db.execute("SELECT * FROM session WHERE id=?", (sid,)).fetchone()
        emit("session", dict(session))
        messages = db.execute("SELECT * FROM message WHERE session_id=? ORDER BY time_created, id", (sid,))
        for row in messages:
            message = dict(row)
            message["data"] = json.loads(message["data"])
            message["parts"] = []
            parts = db.execute("SELECT * FROM part WHERE session_id=? AND message_id=? ORDER BY time_created, id",
                               (sid, message["id"]))
            for part in parts:
                message["parts"].append({**dict(part), "data": json.loads(part["data"])})
            emit("message", message)


def export(root, item, cli, sink):
    logs = root / "trace" / item / "log"
    sessions = {r["session"] for r in rows(logs / "status.jsonl") if r.get("session")}
    if len(sessions) != 1:
        raise ValueError("expected a single native session")
    sid = sessions.pop()
    home = root / "workspace" / item
    path = home / native_session(cli, home, sid)["path"]
    if cli == "opencode":
        sqlite_transcript(path, sid, sink)
    elif cli == "dsh":
        import zstandard
        with path.open("rb") as fp, zstandard.ZstdDecompressor().stream_reader(fp) as reader:
            shutil.copyfileobj(reader, sink)
    else:
        with path.open("rb") as fp:
            shutil.copyfileobj(fp, sink)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=ident)
    parser.add_argument("cli", choices=DRIVERS)
    parser.add_argument("item", type=ident)
    args = parser.parse_args()
    export(DATA / "harnesses" / args.run / args.cli / MODEL, args.item, args.cli, sys.stdout.buffer)
