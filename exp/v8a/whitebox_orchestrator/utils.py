"""Small, dependency-free helpers shared by the orchestrator modules."""
from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit


def utc_stamp(at: float | None = None) -> str:
    """Filesystem-safe UTC timestamp, e.g. ``20261026T101530Z``."""
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if at is None else at))


def command_output(command: list[str], timeout: float = 30) -> str | None:
    """stdout of ``command`` stripped, or None if it failed or could not run."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def read_text(path: Path) -> str:
    """File contents, or an empty string if the file is missing or unreadable."""
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def directory_size_bytes(path: Path) -> int:
    """Total size of the regular files below ``path`` (symlinks are not followed)."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def wait_for_endpoint(url: str, timeout_s: float = 30) -> bool:
    """True once a TCP connection to the host:port of ``url`` succeeds (``host.docker.internal`` means this host)."""
    endpoint = urlsplit(url)
    host, port = endpoint.hostname, endpoint.port or (443 if endpoint.scheme == "https" else 80)
    host = "127.0.0.1" if host in {"host.docker.internal", "localhost"} else host
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            socket.create_connection((host, port), timeout=3).close()
            return True
        except OSError:
            time.sleep(1)
    return False
