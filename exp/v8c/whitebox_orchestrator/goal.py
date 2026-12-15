"""The task text each native agent receives, rendered from a template and the item's fields."""
from __future__ import annotations

from .layout import OutputLayout

MAX_GOAL_CHARS = 4_000      # Claude Code's /goal accepts at most this many characters


def render_goal(template: str, item: dict, layout: OutputLayout) -> str:
    """Fill the item fields plus ``results``, ``clip`` and the native ``skills`` directory.

    Raises ``ValueError`` if the text exceeds the /goal limit, so an over-long template fails before any container
    starts instead of failing inside every one of them. Codex receives an ordinary
    prompt and does not share Claude's /goal character limit.
    """
    agent_dir = ".agents" if layout.scaffold == "codex" else ".claude"
    fields = {**item, "results": layout.container_whitebox_pending, "clip": layout.container_clip(item["id"]),
              "skills": f"/home/node/{agent_dir}/skills"}
    text = template.format(**fields)
    if layout.scaffold == "claude_code" and len(text) > MAX_GOAL_CHARS:
        raise ValueError(f"goal for {item['id']} is {len(text)} characters; /goal allows {MAX_GOAL_CHARS}")
    return text
