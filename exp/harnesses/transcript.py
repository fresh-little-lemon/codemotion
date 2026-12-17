"""Stream one persisted native session as JSONL; read only, no model connection."""
import argparse
import json
import shutil
import sqlite3
import sys

from run import CLIENT_NAMES, DATA, MODEL, ident, recording_client
from lineage import opencode_tables, root_session, session_tree


def sqlite_transcript(path, sid, sink):
    def emit(kind, record):
        sink.write((json.dumps({"type": kind, **record}, ensure_ascii=False) + "\n").encode())

    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        sessions, messages_table, parts_table = opencode_tables(db)
        session = db.execute(f"SELECT * FROM {sessions} WHERE id=?", (sid,)).fetchone()
        emit("session", dict(session))
        order = "seq" if sessions == "session_v2" else "time_created, id"
        messages = db.execute(f"SELECT * FROM {messages_table} WHERE session_id=? ORDER BY {order}", (sid,))
        for row in messages:
            message = dict(row)
            message["data"] = json.loads(message["data"])
            message["parts"] = []
            order = "ordinal" if sessions == "session_v2" else "time_created, id"
            parts = db.execute(f"SELECT * FROM {parts_table} WHERE session_id=? AND message_id=? ORDER BY {order}",
                               (sid, message["id"]))
            for part in parts:
                message["parts"].append({**dict(part), "data": json.loads(part["data"])})
            emit("message", message)


def export(root, item, cli, sink, *, list_sessions=False, session=None):
    sid = root_session(root / "trace" / item)
    home = root / "workspace" / item
    tree = {node["id"]: node for node in session_tree(cli, home, sid)}
    if list_sessions:
        for node in tree.values():
            sink.write((json.dumps(node) + "\n").encode())
        return
    sid = session or sid
    if sid not in tree:
        raise ValueError("session is outside this root task")
    path = home / tree[sid]["path"]
    if cli in {"opencode", "opencode-v2"}:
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
    parser.add_argument("cli", choices=CLIENT_NAMES)
    parser.add_argument("item", type=ident)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sessions", action="store_true", help="list the root and all descendant sessions")
    mode.add_argument("--session", help="read the named native session within that tree")
    args = parser.parse_args()
    args.cli = recording_client(DATA / "harnesses" / args.run, args.cli)
    export(DATA / "harnesses" / args.run / args.cli / MODEL, args.item, args.cli, sys.stdout.buffer,
           list_sessions=args.sessions, session=args.session)
