"""Run native Codex, retaining its JSONL and recording its generated session ID.

The receipt joins an orchestration attempt to an exact native session. It never
selects the most recent session and never adds fields to an API request.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import uuid


def session_transcript(codex_home: Path, session_id: str) -> Path | None:
    """Find only this UUID's rollout, validating the native session metadata."""
    session_id = str(uuid.UUID(session_id))
    matches = []
    for path in (codex_home / "sessions").glob(f"**/rollout-*-{session_id}.jsonl"):
        with path.open("rb") as handle:
            try:
                meta = json.loads(handle.readline())
            except (ValueError, OSError):
                continue
        if meta.get("type") == "session_meta" and (meta.get("payload") or {}).get("id") == session_id:
            matches.append(path)
    if len(matches) > 1:
        raise RuntimeError("multiple native transcripts for the same Codex session UUID")
    return matches[0] if matches else None


def write_receipt(path: Path, session_id: str, attempt_id: str, codex_home: Path) -> bool:
    transcript = session_transcript(codex_home, session_id)
    home = Path(os.environ.get("HOME", str(codex_home.parent)))
    receipt = dict(schema=1, scaffold="codex", session_id=session_id, attempt_id=attempt_id)
    if transcript is not None:
        receipt["session_path"] = transcript.relative_to(home).as_posix()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return transcript is not None


def run(receipt: Path, attempt_id: str, resume: bool, session_id: str | None,
        cli_args: list[str], binary: str = "codex") -> int:
    codex_home = Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))
    if resume:
        if session_id is None:
            if receipt.exists():
                previous = json.loads(receipt.read_text(encoding="utf-8"))
                if previous["attempt_id"] != attempt_id:
                    raise RuntimeError("native session receipt belongs to another orchestration attempt")
                session_id = previous["session_id"]
            else:
                # Startup can fail before Codex creates a conversation. There is
                # no native state to resume yet; retry initialization in place.
                resume = False
        if session_id is not None:
            session_id = str(uuid.UUID(session_id))
    elif session_id is not None:
        raise ValueError("Codex generates the first native session ID")
    command = [binary, "exec", *(["resume"] if resume else []),
               "--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox",
               *cli_args, *([session_id] if resume else []), "-"]
    child = subprocess.Popen(command, stdout=subprocess.PIPE)
    previous_handlers = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous_handlers[sig] = signal.signal(sig, lambda number, _frame: child.send_signal(number))
    try:
        assert child.stdout is not None
        transcript_bound = False
        for line in child.stdout:
            # Copy bytes before interpreting a side-channel receipt. Native JSONL
            # remains the source for debugging, including unknown future events.
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") == "thread.started":
                actual = str(uuid.UUID(event["thread_id"]))
                if session_id is not None and actual != session_id:
                    raise RuntimeError("Codex resumed a different native thread")
                session_id = actual
                transcript_bound = write_receipt(receipt, session_id, attempt_id, codex_home)
            elif session_id is not None and not transcript_bound:
                transcript_bound = write_receipt(receipt, session_id, attempt_id, codex_home)
        code = child.wait()
        if session_id is not None:
            # Rollout initialization can complete after thread.started. Refresh
            # the exact path once Codex has flushed and closed its native files.
            write_receipt(receipt, session_id, attempt_id, codex_home)
        return code
    finally:
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=30)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--session-id")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    cli_args = args.args[1:] if args.args[:1] == ["--"] else args.args
    return run(args.receipt, args.attempt_id, args.resume, args.session_id, cli_args)


if __name__ == "__main__":
    raise SystemExit(main())
