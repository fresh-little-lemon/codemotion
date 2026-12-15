"""Run configuration: the schema of ``orchestrator.json`` and ``model.json``, with defaults and strict validation.

Unknown keys are an error rather than silently ignored, so a misspelled setting cannot quietly fall back to its
default in the middle of a multi-day batch. Relative file names are resolved against the directory of the config file.
"""
from __future__ import annotations

import json
import re
from dataclasses import MISSING, dataclass, field, fields
from pathlib import Path
from typing import Any

WATCHDOG_MODES = ("shadow", "act")
SCAFFOLDS = ("claude_code", "codex")


class ConfigError(ValueError):
    """The configuration file is not usable."""


def load_checked(cls, raw: dict[str, Any], source: Path):
    """Instantiate dataclass ``cls`` from ``raw``: reject unknown and missing keys and wrongly typed values."""
    known = {f.name: f for f in fields(cls)}
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise ConfigError(f"{source}: unknown setting(s) {unknown}; valid settings are {sorted(known)}")
    missing = [n for n, f in known.items() if f.default is MISSING and f.default_factory is MISSING and n not in raw]
    if missing:
        raise ConfigError(f"{source}: missing required setting(s) {missing}")
    return cls(**raw)


@dataclass(frozen=True)
class ModelSettings:
    """Native provider endpoints. The original positional Anthropic arguments remain compatible."""
    model_name: str
    anthropic_base_url: str = ""
    api_key: str = "EMPTY"
    context_window: int | None = None
    # Messages does not define a health endpoint. Only deployments exposing an
    # independent health signal should opt in; no path is inferred from base_url.
    health_url: str | None = None
    openai_base_url: str = ""

    def endpoint(self, scaffold: str = "claude_code") -> str:
        """Provider API root for this scaffold; preserve any configured path prefix."""
        if scaffold not in SCAFFOLDS:
            raise ConfigError(f"scaffold must be one of {SCAFFOLDS}, got {scaffold!r}")
        endpoint = (self.openai_base_url or self.anthropic_base_url) if scaffold == "codex" else self.anthropic_base_url
        if not endpoint:
            name = "openai_base_url" if scaffold == "codex" else "anthropic_base_url"
            raise ConfigError(f"{name} is required for {scaffold}")
        return endpoint

    @classmethod
    def from_file(cls, path: Path) -> "ModelSettings":
        return load_checked(cls, json.loads(path.read_text(encoding="utf-8")), path)


@dataclass(frozen=True)
class RunSettings:
    """Everything that parameterises a batch. Paths in the ``*_file`` / ``*_dir`` settings may be relative to the config."""
    # What to run
    image: str
    model_file: str
    items_file: str
    goal_file: str
    output_dir: str
    # Concurrency: the number of containers kept running; ``concurrency_file`` (first number in it) overrides it live.
    concurrency: int = 4
    concurrency_file: str | None = None
    max_concurrency: int = 256
    launch_interval_s: float = 3.0
    # Per-item limits and supervision
    container_timeout_s: int = 86_400
    hang_timeout_min: int = 240
    watchdog_mode: str = "shadow"
    watchdog_floor_s: int = 600
    watchdog_cap_s: int = 3_600
    watchdog_model_floor_s: int = 7_200
    max_resumes: int = 5
    cpus_per_item: int = 6
    container_cpuset_cpus: str | None = None
    # Host path to an engine-health watcher's state file (see engine_gate.py); its history file is derived by
    # convention (see engine_gate.history_path). None (default): no gate, entry_script's output is unaffected.
    engine_state_file: str | None = None
    # The agent
    scaffold: str = "claude_code"
    effort: str | None = None
    auto_compact_window: int | None = None
    auto_compact_pct: int | None = None
    claude_env: dict[str, str | None] = field(default_factory=dict)
    # Exact item IDs only; applied after claude_env when a new container is created.
    # Existing adopted containers retain their original process environment.
    claude_env_by_item: dict[str, dict[str, str | None]] = field(default_factory=dict)
    # Native Codex config.toml values and argv. Config values override generated defaults recursively.
    codex_config: dict[str, Any] = field(default_factory=dict)
    codex_args: list[str] = field(default_factory=list)
    codex_env: dict[str, str | None] = field(default_factory=dict)
    codex_env_by_item: dict[str, dict[str, str | None]] = field(default_factory=dict)
    npm_registry: str = "https://registry.npmmirror.com"
    pip_index: str = "https://mirrors.aliyun.com/pypi/simple/"
    npm_cache_dir: str | None = None
    # Item handling
    resume_unfinished: bool = True
    skip_done: bool = True
    drop_node_modules: bool = True
    # Legacy config key. Use the independent wire.py reader for compressed captures.
    archive_file: str | None = None
    # Experiment batches may retain only delivered video after success. The
    # explicit UTC boundary protects artifacts produced before enabling it.
    completed_artifacts: str = "keep"
    completed_cleanup_since: str | None = None
    completed_keep_items: list[str] = field(default_factory=list)
    cleanup_period_days: int = 3_650
    duration_tolerance_s: float = 1.0
    # Preserve container identity when an existing batch moves to another output path.
    batch_id: str | None = None
    # Directory of the config file, for resolving relative paths (set by from_file, not part of the file's schema)
    base_dir: Path = field(default=Path("."), compare=False)

    def __post_init__(self) -> None:
        if self.batch_id is not None and (
                not isinstance(self.batch_id, str) or re.fullmatch(r"[0-9a-f]{10}", self.batch_id) is None):
            raise ConfigError("batch_id must be exactly 10 lowercase hexadecimal characters")
        if self.completed_artifacts not in ("keep", "whitebox-only"):
            raise ConfigError("completed_artifacts must be keep or whitebox-only")
        if (not isinstance(self.completed_keep_items, list)
                or any(not isinstance(item, str) or not item for item in self.completed_keep_items)):
            raise ConfigError("completed_keep_items must contain exact item IDs")
        if self.completed_artifacts == "whitebox-only":
            from datetime import datetime
            try:
                datetime.strptime(self.completed_cleanup_since or "", "%Y%m%dT%H%M%SZ")
            except (TypeError, ValueError) as error:
                raise ConfigError("whitebox-only requires completed_cleanup_since in UTC YYYYmmddTHHMMSSZ") from error
            if self.archive_file:
                raise ConfigError("whitebox-only completion cleanup requires archive_file=null")
        if self.scaffold not in SCAFFOLDS:
            raise ConfigError(f"scaffold must be one of {SCAFFOLDS}, got {self.scaffold!r}")
        if not isinstance(self.codex_config, dict):
            raise ConfigError("codex_config must be a dictionary of native config.toml values")
        if not isinstance(self.codex_args, list) or any(not isinstance(arg, str) for arg in self.codex_args):
            raise ConfigError("codex_args must be a list of native CLI argument strings")
        if self.scaffold == "codex" and any(arg.partition("=")[0] in ("--ephemeral", "--last")
                                            for arg in self.codex_args):
            raise ConfigError("codex_args cannot use --ephemeral or --last: the runtime resumes an explicit native session")
        for name in ("codex_env", "claude_env"):
            env = getattr(self, name)
            if not _valid_env(env):
                raise ConfigError(f"{name} must be an environment dictionary")
        if (not isinstance(self.codex_env_by_item, dict)
                or any(not isinstance(item, str) or not item or not _valid_env(env)
                       for item, env in self.codex_env_by_item.items())):
            raise ConfigError("codex_env_by_item must map exact item IDs to environment dictionaries")
        if self.scaffold == "codex":
            fixed_homes = {"HOME": "/home/node", "CODEX_HOME": "/home/node/.codex"}
            environments = [("codex_env", self.codex_env), *(
                (f"codex_env_by_item[{item!r}]", env) for item, env in self.codex_env_by_item.items())]
            for name, env in environments:
                for key, expected in fixed_homes.items():
                    if key in env and env[key] != expected:
                        raise ConfigError(f"{name}.{key} must be {expected!r}: native config and session storage use this runtime home")
        if (not isinstance(self.claude_env_by_item, dict)
                or any(not isinstance(item, str) or not item or not isinstance(env, dict)
                       or any(not isinstance(key, str) or not key or "=" in key or "\0" in key
                              or (value is not None and not isinstance(value, (str, bool, int, float)))
                              for key, value in env.items())
                       for item, env in self.claude_env_by_item.items())):
            raise ConfigError("claude_env_by_item must map exact item IDs to environment dictionaries")
        if self.watchdog_mode not in WATCHDOG_MODES:
            raise ConfigError(f"watchdog_mode must be one of {WATCHDOG_MODES}, got {self.watchdog_mode!r}")
        if not 0 <= self.concurrency <= self.max_concurrency:
            raise ConfigError(f"concurrency {self.concurrency} must be within 0..max_concurrency ({self.max_concurrency})")
        if self.cpus_per_item < 1 or self.max_resumes < 0 or self.duration_tolerance_s < 0:
            raise ConfigError("cpus_per_item must be >= 1, max_resumes >= 0 and duration_tolerance_s >= 0")
        if self.container_cpuset_cpus is not None:
            value = self.container_cpuset_cpus
            if (not isinstance(value,str) or not re.fullmatch(r"\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*",value)
                    or any(int(part.split('-')[0]) > int(part.split('-')[-1]) for part in value.split(','))):
                raise ConfigError("container_cpuset_cpus must be a nonempty Docker CPU list")
        if self.scaffold == "codex":
            if self.auto_compact_window is not None and self.auto_compact_window <= 0:
                raise ConfigError("auto_compact_window must be positive")
            if self.auto_compact_pct is not None and not 0 < self.auto_compact_pct <= 100:
                raise ConfigError("auto_compact_pct must be within 0..100 (exclusive of zero)")

    @classmethod
    def from_file(cls, path: Path) -> "RunSettings":
        path = Path(path).resolve()
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.pop("base_dir", None)
        settings = load_checked(cls, raw, path)
        object.__setattr__(settings, "base_dir", path.parent)
        return settings

    def resolve(self, name: str) -> Path:
        """``name`` as an absolute path, relative names being taken relative to the config file."""
        path = Path(name)
        return path if path.is_absolute() else self.base_dir / path


def _valid_env(env: Any) -> bool:
    return isinstance(env, dict) and all(
        isinstance(key, str) and key and "=" not in key and "\0" not in key
        and (value is None or isinstance(value, (str, bool, int, float)))
        for key, value in env.items())
