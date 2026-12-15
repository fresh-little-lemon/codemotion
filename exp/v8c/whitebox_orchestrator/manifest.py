"""What produced a batch: written once per start so every output can be traced to code, image, config and goal."""
from __future__ import annotations

import dataclasses
import json
import socket
import sys
from pathlib import Path

from .container_environment import mask_secrets
from .context import BatchContext
from .utils import command_output, utc_stamp

CODE_ROOT = Path(__file__).resolve().parent


def _label(image: str, label: str) -> str | None:
    return command_output(["docker", "image", "inspect", "--format", f'{{{{index .Config.Labels "{label}"}}}}', image])


def write_manifest(context: BatchContext, item_count: int) -> Path:
    """Write one batch-provenance snapshot to ``run/<ts>.json`` -- what produced this batch, not to be confused
    with ``meta/manifest.jsonl`` (the per-item input/output manifest; see layout.py's module docstring)."""
    settings = dataclasses.asdict(context.settings)
    settings["base_dir"] = str(settings["base_dir"])
    manifest = {
        "created_at": utc_stamp(), "argv": sys.argv, "host": socket.gethostname(),
        "code_commit": command_output(["git", "-C", str(CODE_ROOT), "rev-parse", "HEAD"]),
        "code_dirty": bool(command_output(["git", "-C", str(CODE_ROOT), "status", "--porcelain"])),
        "image": context.settings.image,
        "image_id": command_output(["docker", "image", "inspect", "--format", "{{.Id}}", context.settings.image]),
        "skill_sha256": _label(context.settings.image, "media2threejs.skill.sha256"),
        "scaffold": context.settings.scaffold,
        "settings": mask_secrets(settings), "model": mask_secrets(dataclasses.asdict(context.model)),
        "goal_template": context.goal_template, "items": item_count,
    }
    scaffold = context.settings.scaffold
    label = "whitebox.codex.version" if scaffold == "codex" else "whitebox.claude-code.version"
    version = _label(context.settings.image, label)
    manifest["agent_version"] = version
    manifest["codex_version" if scaffold == "codex" else "claude_code_version"] = version
    context.layout.run_dir.mkdir(parents=True, exist_ok=True)
    path = context.layout.run_dir / f"{utc_stamp()}.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
