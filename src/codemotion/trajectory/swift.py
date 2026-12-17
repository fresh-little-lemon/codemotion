"""Render Messages blocks as Swift conversations, preserving tool order and visual positions."""

from __future__ import annotations

import base64
import hashlib
import json
import os

from .transcript import blocks

EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif"}


def dump(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"))


def training_row(raw):
    """Project the review file onto Swift's schema without mutating either view."""
    if set(raw) != {"messages", "tools", "images", "provenance"} or not isinstance(raw["tools"], list):
        raise ValueError("invalid raw trajectory fields")
    return dict(messages=raw["messages"], tools=dump(raw["tools"]), images=raw["images"])


def literal(s):
    # Prevent XML examples in ordinary text from consuming real visual inputs.
    return (
        s.replace("<image>", "<image >").replace("<video>", "<video >").replace("<audio>", "<audio >")
    )


def tools_schema(tools):
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema") or {"type": "object", "properties": {}},
            },
        }
        for t in tools
        if t.get("name")
    ]


class Renderer:
    def __init__(self, assets):
        self.assets = assets
        self.images = []
        self.messages = []
        self.targets = []
        self.pending = []
        self.notes = []

    def image(self, b):
        source = b["source"]
        if source["type"] != "base64":
            raise ValueError("nonlocal_image")
        raw = base64.b64decode(source["data"], validate=True)
        if not raw:
            raise ValueError("empty_image")
        ext = EXT[source["media_type"]]
        key = hashlib.sha256(raw).hexdigest()
        dest = self.assets / key[:2] / (key + "." + ext)
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, dest)
        self.images.append(str(dest))
        return "<image>"

    def text(self, value):
        parts = []
        for b in blocks(value):
            k = b["type"]
            if k == "text":
                parts.append(literal(b["text"]))
            elif k == "image":
                parts.append(self.image(b))
            elif k == "tool_reference":
                parts.append("[Tool reference: " + b["tool_name"] + "]")
            else:
                raise ValueError("unsupported_" + k)
        return "\n\n".join(parts)

    def assistant(self, value, target):
        calls = []
        text = []
        thought = []
        for b in blocks(value):
            t = b["type"]
            if t == "thinking":
                thought.append(literal(b.get("thinking", "")))
            elif t == "tool_use":
                calls.append(
                    dict(
                        id=b["id"],
                        type="function",
                        function={"name": b["name"], "arguments": dump(b.get("input", {}))},
                    )
                )
            elif t == "text":
                text.append(literal(b["text"]))
            elif t == "redacted_thinking":
                self.notes.append("redacted_thinking")
            else:
                raise ValueError("unknown_assistant_block_" + t)
        visible = "\n\n".join(text)
        thinking = "\n".join(thought).strip()
        if not visible.strip() and not calls:
            target = None
        data = dict(
            role="assistant",
            content=("<think>" + thinking + "</think>" if thinking else "") + visible,
            loss=bool(target),
        )
        if target:
            self.targets.append(dict(position=len(self.messages), **target))
        if calls:
            data["tool_calls"] = calls
            self.pending = [c["id"] for c in calls]
        self.messages.append(data)

    def other(self, m):
        role = m["role"]
        parts = blocks(m["content"])
        tools = [b for b in parts if b["type"] == "tool_result"]
        results = {b["tool_use_id"]: b for b in tools}
        if results:
            if len(tools) != len(results) or set(results) != set(self.pending):
                raise ValueError("tool_pairing")
            for tid in self.pending:
                b = results[tid]
                content = self.text(b.get("content"))
                if b.get("is_error"):
                    content = "[Tool error]\n" + content
                self.messages.append(dict(role="tool", tool_call_id=tid, content=content))
            self.pending = []
        remaining = [b for b in parts if b["type"] != "tool_result"]
        if remaining:
            self.messages.append(dict(role=role, content=self.text(remaining)))

    def render(self, request, history, targets):
        if request.get("system"):
            self.messages.append(dict(role="system", content=self.text(request["system"])))
        for i, m in enumerate(history):
            if m["role"] == "assistant":
                if self.pending:
                    raise ValueError("unfinished_tool_call")
                self.assistant(m["content"], targets.get(i))
            elif m["role"] in ("system", "user"):
                self.other(m)
            else:
                raise ValueError("unknown_role")
        if not self.targets:
            return None
        end = self.targets[-1]["position"] + 1
        ms = self.messages[:end]
        count = sum(m["content"].count("<image>") for m in ms)
        if count > len(self.images):
            raise ValueError("media_alignment")
        return dict(
            messages=ms, tools=dump(tools_schema(request.get("tools", []))), images=self.images[:count]
        )
