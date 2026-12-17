"""Resolve native descendants by exact IDs, without reading large message bodies."""
from collections import defaultdict, deque
from contextlib import closing
import io
import json
import sqlite3


def root_session(trace):
    with (trace / "log/status.jsonl").open() as fp:
        ids = {event["session"] for event in map(json.loads, fp) if event.get("session")}
    if len(ids) != 1:
        raise ValueError("expected one bound root session")
    return ids.pop()


def opencode_tables(db):
    # The pilot v2 recordings used the same directory name as v1. Resolve
    # the on-disk schema instead of assuming it from the deployment label.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_v2'").fetchone():
        return "session_v2", "session_message", "session_part"
    return "session", "message", "part"


def session_tree(cli, home, root):
    paths, parents = {}, {}

    def bind(child, parent, path=None):
        if child in parents and parents[child] != parent:
            raise ValueError(f"conflicting parents for {child}")
        parents[child] = parent
        if path:
            if child in paths and paths[child] != path:
                raise ValueError(f"conflicting transcripts for {child}")
            paths[child] = path

    if cli == "codex":
        for base in ("sessions", "archived_sessions"):
            for path in (home / ".codex" / base).rglob("rollout-*.jsonl"):
                with path.open() as fp:
                    meta = json.loads(fp.readline())["payload"]
                source = meta.get("source")
                spawn = source.get("subagent", {}) if isinstance(source, dict) else {}
                spawn = spawn.get("thread_spawn", {}) if isinstance(spawn, dict) else {}
                bind(meta["id"], spawn.get("parent_thread_id"), path)
        state = home / ".codex/state_5.sqlite"
        if state.exists():
            with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
                for parent, child in db.execute("SELECT parent_thread_id,child_thread_id FROM thread_spawn_edges"):
                    bind(child, parent)
    elif cli == "dsh":
        import zstandard
        for path in (home / ".dsh/sessions").rglob("session.v4.jsonl.zstd"):
            with path.open("rb") as fp, zstandard.ZstdDecompressor().stream_reader(fp) as reader:
                header = json.loads(io.TextIOWrapper(reader).readline())
            bind(header["id"], header.get("parentSession"), path)
    elif cli in {"opencode", "opencode-v2"}:
        path = home / ".local/share/opencode/opencode.db"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            session, _, _ = opencode_tables(db)
            for sid, parent in db.execute(f"SELECT id,parent_id FROM {session}"):
                bind(sid, parent, path)
    else:
        raise ValueError(cli)

    children = defaultdict(list)
    for sid, parent in parents.items():
        children[parent].append(sid)
    queue, seen = deque([(root, 0)]), set()
    while queue:
        sid, depth = queue.popleft()
        if sid in seen:
            raise ValueError(f"cyclic session graph at {sid}")
        if sid not in paths:
            raise FileNotFoundError(f"missing {cli} transcript for {sid}")
        seen.add(sid)
        yield dict(id=sid, parent=parents[sid], depth=depth, path=paths[sid].relative_to(home).as_posix())
        queue.extend((child, depth+1) for child in sorted(children[sid]))
