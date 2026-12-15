"""State shared by everything that runs inside one batch (replaces the module-level globals of the old script)."""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable

from .containers import BatchContainers
from .layout import OutputLayout
from .settings import ModelSettings, RunSettings
from .watchdog import Registry


@dataclass
class BatchContext:
    settings: RunSettings
    model: ModelSettings
    layout: OutputLayout
    goal_template: str
    containers: BatchContainers
    registry: Registry
    state_store: object | None = None
    # Set by a stop signal: item threads stop launching and return.
    stop: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Items being stopped to bring the batch down to a lower concurrency; they are requeued at the front.
    scaled_down: set[str] = field(default_factory=set)
    # When each of those was last told to stop (epoch seconds), so a stop that did not take effect can be repeated.
    stop_requested_at: dict[str, float] = field(default_factory=dict)
    # Called with (item id, batch_log record) after an item's record has been appended; see ItemRunner._notify_finished.
    on_item_finished: Callable[[str, dict], None] | None = None
