"""Generate native Codex config.toml without translating its CLI or API protocol."""
from __future__ import annotations

import copy
import json
import re
from typing import Any
from urllib.parse import urlsplit

from ..settings import ConfigError, ModelSettings, RunSettings


def _overlay(base: dict, values: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in values.items():
        result[key] = (_overlay(result[key], value)
                       if isinstance(value, dict) and isinstance(result.get(key), dict) else copy.deepcopy(value))
    return result


def build_codex_config(settings: RunSettings, model: ModelSettings) -> dict:
    """Generated defaults followed by a recursive overlay of the user's native TOML settings."""
    api_path = urlsplit(model.endpoint("codex")).path.rstrip("/")
    config: dict[str, Any] = {
        "model": model.model_name,
        "model_provider": "whitebox",
        "model_providers": {"whitebox": {
            "name": "whitebox",
            "base_url": "http://127.0.0.1:9999" + api_path,
            "wire_api": "responses",
            "env_key": "OPENAI_API_KEY",
            "requires_openai_auth": False,
            "supports_websockets": False,
            "stream_idle_timeout_ms": 900_000,
        }},
    }
    if settings.effort is not None:
        config["model_reasoning_effort"] = settings.effort
    if model.context_window is not None:
        config["model_context_window"] = model.context_window
    if settings.auto_compact_window is not None or settings.auto_compact_pct is not None:
        window = settings.auto_compact_window or model.context_window
        if window is None:
            raise ConfigError("Codex auto_compact_pct requires auto_compact_window or model.context_window; "
                              "alternatively set native model_auto_compact_token_limit in codex_config")
        config["model_auto_compact_token_limit"] = int(window * (settings.auto_compact_pct or 100) / 100)
    return _overlay(config, settings.codex_config)


def _key(value: str) -> str:
    if not isinstance(value, str):
        raise ConfigError("codex_config table keys must be strings")
    return value if re.fullmatch(r"[A-Za-z0-9_-]+", value) else json.dumps(value, ensure_ascii=False)


def _value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value).lower()
    if isinstance(value, list):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_key(k)} = {_value(v)}" for k, v in value.items()) + " }"
    raise ConfigError(f"codex_config value {value!r} has no TOML representation")


def render_toml(config: dict) -> str:
    """Serialize JSON-compatible native config values using stdlib only (host Python 3.10+)."""
    lines: list[str] = []

    def table(values: dict, path: tuple[str, ...]) -> None:
        if path:
            lines.extend(("", "[" + ".".join(_key(key) for key in path) + "]"))
        for key, value in values.items():
            if not isinstance(value, dict):
                lines.append(f"{_key(key)} = {_value(value)}")
        for key, value in values.items():
            if isinstance(value, dict):
                table(value, (*path, key))

    table(config, ())
    return "\n".join(lines) + "\n"
