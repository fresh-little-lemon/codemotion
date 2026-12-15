"""The environment each agent container starts with: native agent settings, model auth, toolchain hints, and the
``WHITEBOX_*`` contract read by ``whitebox_runtime.environment``.

Values that look like secrets are masked whenever a configuration is written to disk (see :func:`mask_secrets`).
"""
from __future__ import annotations

from .layout import OutputLayout
from .settings import ModelSettings, RunSettings

# Claude Code defaults. CLAUDE_CODE_ATTRIBUTION_HEADER=0: the attribution/billing header is a per-request system
# block that the transcript does not store; with it off, every request's system prompt is reconstructible from the
# transcript. API_TIMEOUT_MS limits response-header wait, including the full generation wait for a non-streaming answer;
# it is not a total duration limit on a streaming response. Separate byte/event watchdogs govern streaming idle time.
# CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK=1 avoids the non-streaming fallback used by some stream failure paths.
# It does NOT make every failure retry as a stream: Claude Code 2.1.310 exits on api_error during unfinished thinking,
# but retries overloaded_error at that same boundary. See dev/engine-rewrite/claude-recovery-boundaries-20261107.md.
# These are retained deployment defaults, not requirements of Messages or DeepInfer.
# Different providers may use RunSettings.claude_env to change a value or remove
# it with null and restore Claude Code's own default. Overrides affect only newly
# created containers; adopting a live attempt never rewrites its process environment.
CLAUDE_DEFAULT_ENV = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_ATTRIBUTION_HEADER": "0",
    "CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK": "1",
    # Both timers need extending. With only BYTE=900000, production CLI 2.1.310 exits during unfinished thinking
    # after ~760s of 15s pings: only the first 30 pings reset its default 300s event watchdog. STREAM=900000
    # raises that independent event budget too. These remain finite idle budgets, not a total request deadline;
    # API_TIMEOUT_MS separately limits response-header wait. Explicit user overrides still take precedence.
    "CLAUDE_STREAM_IDLE_TIMEOUT_MS": "900000",
    "CLAUDE_BYTE_STREAM_IDLE_TIMEOUT_MS": "900000",
}
API_TIMEOUT_MS = "600000"
CAPTURE_PROXY_PORT = 9999       # the shared-network capture sidecar

_SECRET_KEY_PARTS = ("key", "token", "secret", "password")
MASKED = "***MASKED***"


def merge_env(base: dict, overrides: dict | None) -> dict:
    """``overrides`` on top of ``base``; a ``None`` value removes the key, booleans become 1/0, all values become str."""
    env = dict(base)
    for key, value in (overrides or {}).items():
        if value is None:
            env.pop(key, None)
        elif isinstance(value, bool):
            env[key] = "1" if value else "0"
        else:
            env[key] = str(value)
    return env


def docker_env_args(env: dict) -> list[str]:
    """``{"A": "1"}`` -> ``["-e", "A=1"]``."""
    args: list[str] = []
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    return args


def mask_secrets(obj):
    """Recursively replace string values whose key contains key/token/secret/password; "EMPTY" and "" are kept."""
    if isinstance(obj, dict):
        return {k: MASKED if (any(p in str(k).lower() for p in _SECRET_KEY_PARTS)
                              and isinstance(v, str) and v not in ("EMPTY", "")) else mask_secrets(v)
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_secrets(v) for v in obj]
    return obj


def claude_env(model: ModelSettings, overrides: dict | None) -> dict:
    """Environment of the Claude Code process itself; every model alias maps to the one served model."""
    env = {"ANTHROPIC_API_KEY": model.api_key,
           "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{CAPTURE_PROXY_PORT}",
           **{name: model.model_name for name in (
               "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
               "ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL")},
           "API_TIMEOUT_MS": API_TIMEOUT_MS, **CLAUDE_DEFAULT_ENV}
    # The model limit and the earlier auto-compact window are independent. Without
    # this, Claude Code caps an unknown custom model at its default 200k window.
    if model.context_window:
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(model.context_window)
    return merge_env(env, overrides)


def codex_env(model: ModelSettings, overrides: dict | None) -> dict:
    """Native Codex auth and persistent per-item home; provider routing lives in config.toml."""
    return merge_env({"CODEX_HOME": "/home/node/.codex", "OPENAI_API_KEY": model.api_key}, overrides)


def container_environment(settings: RunSettings, model: ModelSettings, item_id: str, layout: OutputLayout) -> dict:
    """The full ``-e`` environment of one item's container."""
    env = {"HOME": "/home/node", "TINI_KILL_PROCESS_GROUP": "1",
           "http_proxy": "", "https_proxy": "", "HTTP_PROXY": "", "HTTPS_PROXY": "", "all_proxy": "", "ALL_PROXY": "",
           "npm_config_registry": settings.npm_registry, "PIP_INDEX_URL": settings.pip_index}
    if settings.scaffold == "claude_code":
        window = settings.auto_compact_window or model.context_window
        if window:
            env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(window)
        if settings.auto_compact_pct is not None:
            env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = str(settings.auto_compact_pct)
    # The contract with whitebox_runtime (names defined in whitebox_runtime.environment). The reference clip is the
    # same path as the goal's {clip}: a read-only mount for whole videos, the cut clip otherwise. The renderer only
    # knows how to write a fixed filename into a directory (not a full output path), so this points at the per-item
    # pending directory (layout.whitebox_pending_dir); workspace.publish_whitebox() moves the finished file out to
    # its flat, published location (whitebox/<id>.mp4) once the container exits.
    env["WHITEBOX_RESULTS_DIR"] = layout.container_whitebox_pending
    env["WHITEBOX_SCENE_DIR"] = "/home/node/project/scene"
    env["WHITEBOX_REFERENCE_CLIP"] = layout.container_clip(item_id)
    env["WHITEBOX_DURATION_TOLERANCE_S"] = str(settings.duration_tolerance_s)
    # Thread pools (numeric libraries, ffmpeg) otherwise size themselves to the host's cores instead of the container's
    # cpu quota and thrash.
    env["WHITEBOX_CPUS"] = env["FFMPEG_THREADS"] = str(settings.cpus_per_item)
    if settings.scaffold == "codex":
        env.update(codex_env(model, settings.codex_env))
        return merge_env(env, settings.codex_env_by_item.get(item_id))
    env.update(claude_env(model, settings.claude_env))
    return merge_env(env, settings.claude_env_by_item.get(item_id))
