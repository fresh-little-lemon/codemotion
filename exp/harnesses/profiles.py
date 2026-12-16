"""Native model and skill settings. Imported by the Linux host only."""
from pathlib import Path
import json

from whitebox_orchestrator.scaffolds.codex import render_toml

HOME = "/home/node"
PROJECT = HOME + "/project"
MODEL = "deepseek-v4.1-flash"
BASE = "http://127.0.0.1:9999"
SKILL_HOME = {"codex": ".agents", "opencode": ".config/opencode", "dsh": ".dsh"}
GOAL_MODE = {"codex": "thread/goal/set", "opencode": "external-validation-and-session-resume",
             "dsh": "sdk session/query /goal"}


def configure(cli, workspace: Path, limits, *, resume=False):
    skills = workspace / SKILL_HOME[cli] / "skills"
    skills.parent.mkdir(parents=True, exist_ok=True)
    if not resume:
        skills.symlink_to("/opt/skills")
    if cli == "codex":
        cfg = {
            "model": MODEL,
            "model_provider": "whitebox",
            "model_context_window": limits.context,
            "model_auto_compact_token_limit": limits.compact,
            "approval_policy": "never",
            "sandbox_mode": "danger-full-access",
            "check_for_update_on_startup": False,
            "model_providers": {"whitebox": {
                "name": "whitebox", "base_url": BASE + "/v1", "wire_api": "responses",
                "env_key": "OPENAI_API_KEY", "requires_openai_auth": False,
                "supports_websockets": False, "stream_idle_timeout_ms": 900000,
            }},
            "projects": {PROJECT: {"trust_level": "trusted"}},
        }
        if (limits.context, limits.compact, limits.output) == (262144, 230144, 32000):
            cfg["model_catalog_json"] = "/opt/whitebox/codex-262144.json"
        target = workspace / ".codex" / "config.toml"
        if not resume:
            target.parent.mkdir()
            target.write_text(render_toml(cfg))
        return {"OPENAI_API_KEY": "EMPTY", "CODEX_HOME": HOME + "/.codex"}

    if cli == "opencode":
        native_model = "whitebox/" + MODEL
        cfg = {
            "model": native_model, "small_model": native_model,
            "enabled_providers": ["whitebox"], "autoupdate": False,
            "compaction": {"auto": True, "reserved": limits.output},
            "provider": {"whitebox": {
                "npm": "@ai-sdk/openai-compatible", "name": "whitebox",
                "options": {"baseURL": BASE + "/v1", "apiKey": "EMPTY", "timeout": 900000},
                "models": {MODEL: {
                    "name": MODEL, "attachment": True, "reasoning": True, "tool_call": True,
                    "modalities": {"input": ["text", "image"], "output": ["text"]},
                    "interleaved": {"field": "reasoning_content"},
                    "limit": {"context": limits.context, "input": limits.context, "output": limits.output},
                }}
            }},
        }
        if not resume:
            (skills.parent / "opencode.json").write_text(json.dumps(cfg, indent=2) + "\n")
        return {"OPENCODE_DISABLE_MODELS_FETCH": "1", "OPENCODE_DISABLE_AUTOUPDATE": "1"}

    cfg = [
        {"id": "llm-deepseek", "config": {
            "baseURL": BASE,
            # Keep room for the 128 MiB native Files allowance after base64 encoding.
            "maxInlineRequestImageBytes": 4 * (128 * 1024 * 1024 // 3 + 512),
            "defaultContextWindow": limits.context, "maxTokens": limits.output,
            "models": [{"id": MODEL, "inputModalities": ["text", "image"],
                        "contextWindow": limits.context, "maxTokens": limits.output}]
        }},
        {"id": "compaction-basic", "config": {
            "thresholdRatio": limits.compact / limits.context,
            "headroomTokens": 0, "maxTokens": limits.output
        }},
        {"id": "session-log-deepseek", "config": {"enabled": False}},
    ]
    # JSON is also a YAML document, and needs no YAML package on the host.
    if not resume:
        (skills.parent / "whitebox.patch.yml").write_text(json.dumps(cfg, indent=2) + "\n")
    return {"DEEPSEEK_API_KEY": "EMPTY", "DSH_HOME": HOME + "/.dsh", "DEEPSEEK_BASE_URL": BASE,
            "DSH_PERMISSION_MODE": "danger-full-access"}
