"""Bind native session receipts to the currently owned orchestration attempt."""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import uuid


def codex_session_receipt(layout, item_id: str, attempt_id: str) -> dict | None:
    receipt = layout.trace_logs(item_id) / f"{item_id}.codex.session.json"
    if not receipt.is_file():
        return None
    row = json.loads(receipt.read_text(encoding="utf-8"))
    if row.get("scaffold") != "codex" or row.get("attempt_id") != attempt_id:
        return None  # A previous invocation has not yet been replaced by this attempt.
    session_id = str(uuid.UUID(row["session_id"]))
    if not row.get("session_path"):
        return None  # Native rollout initialization has not completed yet.
    relative = PurePosixPath(row["session_path"])
    if relative.is_absolute() or ".." in relative.parts or relative.parts[:2] != (".codex", "sessions"):
        raise ValueError("native Codex transcript must be inside this workspace's .codex/sessions")
    path = layout.workspace(item_id).joinpath(*relative.parts)
    with path.open("rb") as handle:
        meta = json.loads(handle.readline())
    if meta.get("type") != "session_meta" or (meta.get("payload") or {}).get("id") != session_id:
        raise ValueError("native transcript does not match its recorded Codex session UUID")
    return dict(session_id=session_id, session_path=str(path), session_bytes=path.stat().st_size)
