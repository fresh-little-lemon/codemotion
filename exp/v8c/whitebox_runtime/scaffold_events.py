"""Interpret native CLI events without changing the captured event stream."""
from __future__ import annotations

import re


CODEX_TOOLS = frozenset({
    "command_execution", "file_change", "mcp_tool_call", "web_search",
    "collab_tool_call", "image_view", "dynamic_tool_call",
})


def codex_attempt(events: list[dict], exit_code: int) -> tuple[int, dict]:
    """Reduce one ``codex exec --json`` invocation to the common attempt policy.

    Reconnecting errors can precede a successful terminal event. The final turn
    determines the outcome; a transport warning alone is not a failed turn.
    """
    tools: set[str] = set()
    final_text = ""
    terminal = None
    error = ""
    for event in events:
        typ = event.get("type")
        item = event.get("item") or {}
        if typ in ("item.started", "item.updated", "item.completed"):
            if item.get("type") in CODEX_TOOLS and item.get("id"):
                tools.add(str(item["id"]))
            if typ == "item.completed" and item.get("type") == "agent_message":
                final_text = str(item.get("text") or "")
        elif typ in ("turn.completed", "turn.failed"):
            terminal = event
        elif typ == "error":
            error = str(event.get("message") or "")
    completed = terminal is not None and terminal.get("type") == "turn.completed"
    failed = exit_code != 0 or not completed
    if terminal and terminal.get("type") == "turn.failed":
        detail = terminal.get("error") or {}
        error = str(detail.get("message") if isinstance(detail, dict) else detail)
    result = {
        "is_error": failed,
        "terminal_reason": "completed" if not failed else "api_error" if error else "interrupted",
        "result": error if failed else final_text,
        "usage": (terminal or {}).get("usage"),
    }
    if failed:
        status = re.search(r"(?:http(?:\s+error)?|status(?:\s+code)?)\s*[:=]?\s*(\d{3})\b", error, re.I)
        if status:
            result["api_error_status"] = int(status.group(1))
    return len(tools), result
