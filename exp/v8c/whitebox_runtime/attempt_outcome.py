"""Judge one ``claude -p`` attempt: done, worth resuming, or a real failure.

Called by the container's attempt loop after every attempt::

    python3 -m whitebox_runtime.attempt_outcome STREAM START_OFFSET RESULTS_DIR OUTCOMES_FILE ATTEMPT EXIT_CODE

It reads the attempt's events from the stream-json log (from byte ``START_OFFSET``), checks the deliverables with
the same validator the Stop hook uses, appends a record to ``OUTCOMES_FILE`` and prints one word:

``success``       the whitebox verifiably matches the reference and the scene has source
``fail_fatal``    an error Claude Code cannot get past (authentication, 4xx request errors)
``fail_stalled``  this and the previous attempt ended without an error and made (almost) no tool calls
``resume``        anything else, e.g. the turn ended early or a transient API error: continue the same session
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import deliverable_validation, environment
from .stop_hook import scene_has_source
from .scaffold_events import codex_attempt

FATAL_HTTP_STATUSES = frozenset({400, 401, 403, 404, 413})
MIN_TOOL_CALLS = 3
FATAL_TEXT_MARKERS = ("authentication", "unrecoverable error")
RESULT_TEXT_CHARS = 400


def decide(deliverables_ok: bool, result: dict, tool_calls: int, previous: list[dict]) -> str:
    """The outcome word for one attempt. Pure: no I/O, so every branch can be tested directly."""
    if deliverables_ok:
        return "success"
    text = str(result.get("result") or "").lower()
    fatal_status = result.get("is_error") and result.get("api_error_status") in FATAL_HTTP_STATUSES
    if fatal_status or any(marker in text for marker in FATAL_TEXT_MARKERS):
        return "fail_fatal"
    last = previous[-1] if previous else None
    if (last is not None and tool_calls < MIN_TOOL_CALLS and not result.get("is_error")
            and last.get("tool_calls", 99) < MIN_TOOL_CALLS and not last.get("is_error")):
        # Stalled = attempts end cleanly without doing anything. Repeated API errors are not a stall: they are resumed
        # with backoff until the attempt limit (then the orchestrator records gave_up).
        return "fail_stalled"
    return "resume"


def retry_mode(decision: str, exit_code: int, result: dict, tool_calls: int) -> str:
    """A clean productive turn can continue without failure backoff."""
    if decision != "resume":
        return "stop"
    if (exit_code == 0 and result.get("is_error") is False
            and result.get("terminal_reason") == "completed" and tool_calls >= MIN_TOOL_CALLS):
        return "continue"
    return "backoff"


def read_events(stream: Path, start_offset: int) -> list[dict]:
    data = stream.read_bytes()[start_offset:] if stream.is_file() else b""
    events = []
    for line in data.splitlines():
        if line.startswith(b"{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    return events


def count_tool_calls(events: list[dict]) -> int:
    return sum(1 for event in events if event.get("type") == "assistant"
               for block in (event.get("message") or {}).get("content") or [] if block.get("type") == "tool_use")


def main(argv: list[str] | None = None) -> int:
    arguments = argv if argv is not None else sys.argv[1:]
    stream, start, results, outcomes, attempt, exit_code = arguments[:6]
    events = read_events(Path(stream), int(start))
    if "--scaffold=codex" in arguments[6:]:
        tool_calls, result = codex_attempt(events, int(exit_code))
    else:
        tool_calls = count_tool_calls(events)
        result = next((event for event in reversed(events) if event.get("type") == "result"), {})
    validation = deliverable_validation.validate(Path(results) / environment.WHITEBOX_FILENAME)
    deliverables_ok = validation.ok and scene_has_source(environment.scene_dir())
    outcomes_path = Path(outcomes)
    previous = [json.loads(line) for line in outcomes_path.read_text().splitlines()] if outcomes_path.is_file() else []
    decision = decide(deliverables_ok, result, tool_calls, previous)
    mode = retry_mode(decision, int(exit_code), result, tool_calls)
    record = {"attempt": int(attempt), "exit_code": int(exit_code), "decision": decision, "tool_calls": tool_calls,
              "is_error": result.get("is_error"), "terminal_reason": result.get("terminal_reason"),
              "api_error_status": result.get("api_error_status"), "result": str(result.get("result") or "")[:RESULT_TEXT_CHARS],
              "num_turns": result.get("num_turns"), "duration_ms": result.get("duration_ms"),
              "deliverables": deliverables_ok, "video_problems": validation.problems, "retry_mode": mode}
    with open(outcomes_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    # Old wrappers still receive the single decision word. New wrappers can
    # read both; an old runtime ignores this extra argument and safely leaves
    # their retry mode empty, retaining its existing failure backoff.
    print(f"{decision} {mode}" if "--shell-policy" in arguments[6:] else decision)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
