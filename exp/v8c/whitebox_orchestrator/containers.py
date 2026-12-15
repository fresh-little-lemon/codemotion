"""Everything that talks to ``docker`` about the agent containers of one batch.

Containers are always started detached under a name and label that are stable across orchestrator restarts, so a
restarted orchestrator re-adopts the ones still running instead of throwing away hours of agent work.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
from typing import Iterable

from .container_environment import CAPTURE_PROXY_PORT, container_environment, docker_env_args
from .engine_gate import history_path
from .entry_script import build_codex_entry_script, build_entry_script
from .layout import CONTAINER_HOME, OutputLayout
from .settings import ModelSettings, RunSettings

log = logging.getLogger("whitebox.containers")

LABEL_BATCH = "whitebox.batch"
LABEL_ITEM = "whitebox.item"
LABEL_CAPTURE = "whitebox.capture.container"
DOCKER_STOP_TIMEOUT_S = 30       # between SIGTERM and SIGKILL in `docker stop`
MAX_CONTAINER_NAME = 63
PARALLEL_STOPS = 20
CONTAINER_ENGINE_STATE_DIR = "/engine-state"    # fixed mount point; see engine_state_mount


def is_whole_video(item: dict) -> bool:
    """True if the item uses the entire source file, so it can be mounted read-only instead of cut."""
    return (float(item.get("clip_start", 0)) == 0.0
            and abs(float(item.get("clip_seconds", 0)) - float(item.get("duration_s", 0))) < 1.0)


def upstream_for_container(model: ModelSettings, scaffold: str = "claude_code") -> str:
    """The model endpoint as reachable from inside a container (host loopback -> host.docker.internal)."""
    endpoint = model.endpoint(scaffold)
    if scaffold == "codex":
        # The native provider retains its API path prefix in the local URL.
        # Capture forwards that complete path, so the upstream supplies its origin.
        from urllib.parse import urlsplit, urlunsplit
        parts = urlsplit(endpoint)
        endpoint = urlunsplit(parts._replace(path=""))
    return endpoint.replace("127.0.0.1", "host.docker.internal").replace("localhost", "host.docker.internal")


def engine_state_mount(state_file: str) -> tuple[list[str], str, str]:
    """``(-v args, container state path, container history path)`` for an engine-state file. Mounts its parent
    directory read-only at a fixed path, so the state and history files (siblings by convention, see
    ``engine_gate.history_path``) are both reachable without two separate mounts.

    Uses ``PurePosixPath``, not ``Path``: these are always Linux host paths (every deployment target is Linux),
    regardless of what platform runs the orchestrator/tests themselves -- ``Path`` would mangle them on Windows.
    """
    from pathlib import PurePosixPath
    host_dir = str(PurePosixPath(state_file).parent)
    name = PurePosixPath(state_file).name
    hist_name = PurePosixPath(history_path(state_file)).name
    mount = ["-v", f"{host_dir}:{CONTAINER_ENGINE_STATE_DIR}:ro"]
    return mount, f"{CONTAINER_ENGINE_STATE_DIR}/{name}", f"{CONTAINER_ENGINE_STATE_DIR}/{hist_name}"


class BatchContainers:
    """The docker side of one batch, identified by a stable ``batch_id``."""

    def __init__(self, batch_id: str):
        self.batch_id = batch_id

    @property
    def label(self) -> str:
        return f"{LABEL_BATCH}={self.batch_id}"

    def name(self, item_id: str) -> str:
        return f"wb-{self.batch_id}-{item_id}"[:MAX_CONTAINER_NAME]

    def find(self) -> dict[str, tuple[str, str]]:
        """Containers of this batch left by an earlier orchestrator: item id -> (name, state), running or exited."""
        result = subprocess.run(["docker", "ps", "-a", "--filter", f"label={self.label}", "--format",
                                 f'{{{{.Label "{LABEL_ITEM}"}}}} {{{{.Names}}}} {{{{.State}}}}'],
                                capture_output=True, text=True, timeout=120)
        result.check_returncode()  # A failed Docker listing is not an empty live inventory.
        found = {}
        for line in result.stdout.splitlines():
            item_id, name, state = (line.split() + ["", "", ""])[:3]
            if item_id and name and state in ("running", "exited"):
                found[item_id] = (name, state)
        return found

    @staticmethod
    def identity(name: str) -> dict:
        row = json.loads(subprocess.check_output(["docker", "inspect", name], text=True, timeout=30))[0]
        return dict(id=row["Id"], name=row["Name"].lstrip("/"), started_at=row["State"]["StartedAt"],
                    state=row["State"]["Status"], item=row["Config"]["Labels"][LABEL_ITEM],
                    attempt_id=row["Config"]["Labels"].get("whitebox.attempt"),
                    session_id=row["Config"]["Labels"].get("whitebox.session"),
                    capture_container=row["Config"]["Labels"].get(LABEL_CAPTURE))

    @staticmethod
    def _inspect(name: str) -> dict | None:
        result = subprocess.run(["docker", "inspect", "--type=container", name],
                                capture_output=True, text=True, timeout=30)
        if result.returncode and ("No such container:" in result.stderr or "No such object:" in result.stderr):
            return None
        result.check_returncode()
        return json.loads(result.stdout)[0]

    def capture_command(self, settings: RunSettings, model: ModelSettings, layout: OutputLayout,
                        item: dict, *, attempt_id: str) -> list[str]:
        """Pure command generation. Capture owns networking, never the agent's PID namespace or labels."""
        item_id = item["id"]
        env = container_environment(settings, model, item_id, layout)
        retention = env.pop("CAPTURE_RETAIN_EXCHANGES", None)
        # A native scaffold environment override explicitly opts this batch/item
        # into bounded capture. Evidence and explicit preservation stay full.
        if (retention is not None
                and item_id not in settings.completed_keep_items
                and not any(item.get(key) for key in
                            ("preserve_evidence", "analysis_sample", "incident_evidence"))):
            if int(retention) < 0:
                raise ValueError("CAPTURE_RETAIN_EXCHANGES must be non-negative")
            env["CAPTURE_RETAIN_EXCHANGES"] = str(int(retention))
        env.update(UPSTREAM=upstream_for_container(model, settings.scaffold), TRACE_FILE=f"{layout.container_trace}/{item_id}.jsonl")
        logs = shlex.quote(layout.container_trace_logs())
        log_file = shlex.quote(f"{layout.container_trace_logs()}/{item_id}.proxy.log")
        script = (f"umask 0000; mkdir -p {logs} && exec python3 -m whitebox_runtime.capture_proxy "
                  f"{CAPTURE_PROXY_PORT} > /tmp/proxy.log 2>>{log_file}")
        return ["docker", "create", "--init", "--name", "wbcap-" + attempt_id,
                "--label", "whitebox.capture.batch=" + self.batch_id,
                "--label", "whitebox.capture.item=" + item_id,
                "--label", "whitebox.capture.attempt=" + attempt_id,
                "--runtime=runc", "--network=bridge", "--add-host", "host.docker.internal:host-gateway",
                "--user", f"{os.getuid()}:{os.getgid()}", "--cpus", "1", "--memory", "1g",
                *(["--cpuset-cpus", settings.container_cpuset_cpus] if settings.container_cpuset_cpus else []),
                *docker_env_args(env), "-v", f"{layout.trace_dir(item_id)}:{layout.container_trace}",
                "--entrypoint", "bash", settings.image, "-c", script]

    @staticmethod
    def _remove_capture(cid: str) -> None:
        # This exact CID was created by launch or recovered from a validated agent label.
        # Final-stop and the item's normal finalizer can reach this together.
        for command, timeout in [(["docker", "stop", "-t", str(DOCKER_STOP_TIMEOUT_S), cid], DOCKER_STOP_TIMEOUT_S + 60),
                                 (["docker", "rm", cid], 30)]:
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
            if result.returncode and ("No such container:" in result.stderr or "No such object:" in result.stderr):
                return
            result.check_returncode()

    def launch(self, settings: RunSettings, model: ModelSettings, layout: OutputLayout, item: dict,
               continue_session: bool, *, session_id: str | None, attempt_id: str) -> dict:
        """Launch a detached pair. A later manager adopts the agent and its existing exact capture CID."""
        logs = layout.trace_logs(item["id"])
        logs.mkdir(parents=True, exist_ok=True)
        entry = logs / (item["id"] + ".entry.sh")
        entry.write_text(self.entry_script(settings, model, layout, item, continue_session, session_id=session_id))
        entry.chmod(0o644)
        capture = subprocess.check_output(self.capture_command(settings, model, layout, item, attempt_id=attempt_id),
                                          text=True, timeout=60).strip()
        try:
            try:
                subprocess.run(["docker", "start", capture], capture_output=True, text=True, timeout=60, check=True)
            except subprocess.TimeoutExpired:
                # The CLI deadline does not cancel the daemon's start operation.
                # Accept only this newly created attempt's confirmed running CID.
                row = self._inspect(capture)
                labels = row.get("Config", {}).get("Labels", {}) if row else {}
                if not (row and row.get("Id") == capture and row.get("State", {}).get("Running")
                        and labels.get("whitebox.capture.batch") == self.batch_id
                        and labels.get("whitebox.capture.item") == item["id"]
                        and labels.get("whitebox.capture.attempt") == attempt_id):
                    raise
                log.warning("[%s] capture start command timed out; exact container %s is running",
                            item["id"], capture[:12])
            command = self.run_command(settings, model, layout, item, continue_session,
                session_id=session_id, attempt_id=attempt_id, capture_container=capture)
            launched = subprocess.run(command, capture_output=True, text=True, timeout=300)
            if launched.returncode:
                raise RuntimeError("Docker launch failed: " + launched.stderr[-600:])
            return self.identity(self.name(item["id"]))
        except Exception:
            # A timed-out Docker client can still have started the agent. Retain that
            # pair for ItemRunner reconciliation; never kill its capture on uncertainty.
            agent = self._inspect(self.name(item["id"]))
            if agent and agent["Config"]["Labels"].get(LABEL_CAPTURE) == capture:
                if agent["State"]["Running"]:
                    raise
                subprocess.run(["docker", "rm", agent["Id"]], capture_output=True, text=True, timeout=30, check=True)
            self._remove_capture(capture)
            raise

    def cleanup_capture(self, agent: dict) -> None:
        """Close only a stopped agent's matching sidecar. Legacy containers have no sidecar label."""
        if agent["State"]["Running"]:
            return
        labels = agent["Config"]["Labels"]
        cid = labels.get(LABEL_CAPTURE)
        if not cid:
            return
        capture = self._inspect(cid)
        if capture is None:
            return  # A concurrent explicit stop already finished this exact sidecar.
        expected = {"whitebox.capture.batch": self.batch_id,
                    "whitebox.capture.item": labels[LABEL_ITEM],
                    "whitebox.capture.attempt": labels["whitebox.attempt"]}
        assert all(capture["Config"]["Labels"].get(k) == v for k, v in expected.items()), "capture ownership differs"
        assert agent["HostConfig"]["NetworkMode"] == "container:" + capture["Id"], "capture network owner differs"
        self._remove_capture(capture["Id"])

    def remove_finished(self, name: str) -> None:
        agent = self._inspect(name)
        if agent is None:
            return
        assert not agent["State"]["Running"], "agent is still running; preserve its capture"
        self.cleanup_capture(agent)
        subprocess.run(["docker", "rm", agent["Id"]], capture_output=True, text=True, timeout=30, check=True)

    def reap_terminal_captures(self, terminal_items: set[str]) -> list[str]:
        """Remove capture sidecars whose authoritative task is terminal.

        This repairs the crash gap between an agent exiting and
        ``ItemRunner._finalise`` removing its sidecar. It deliberately does
        not remove a sidecar for a pending/running task: a live agent may be
        adopting it after a manager restart. All ownership checks use the
        batch, item, and attempt labels before a container is stopped.
        """
        if not terminal_items:
            return []
        listed = subprocess.run(
            ["docker", "ps", "-a", "--filter", f"label=whitebox.capture.batch={self.batch_id}", "--format", '{{.ID}} {{.Label "whitebox.capture.item"}}' ],
            capture_output=True, text=True, timeout=120, check=True,
        )
        removed: list[str] = []
        for line in listed.stdout.splitlines():
            capture_id, _, item = line.partition(" ")
            if item not in terminal_items:
                continue
            capture = self._inspect(capture_id)
            if capture is None:
                continue
            labels = capture.get("Config", {}).get("Labels", {})
            item = labels.get("whitebox.capture.item")
            attempt = labels.get("whitebox.capture.attempt")
            if not item or item not in terminal_items or not attempt:
                continue
            agent = self._inspect(self.name(item))
            if agent is not None:
                agent_labels = agent.get("Config", {}).get("Labels", {})
                if (agent_labels.get(LABEL_CAPTURE) != capture["Id"]
                        or agent_labels.get("whitebox.attempt") != attempt
                        or agent.get("State", {}).get("Running")):
                    continue
                self.remove_finished(agent["Name"].lstrip("/"))
            else:
                # The exact agent has already been removed by an external
                # cleanup path. The task is terminal, so this sidecar is now
                # unambiguously orphaned.
                self._remove_capture(capture["Id"])
            removed.append(capture_id)
        return removed

    def _running_ids(self, *docker_filters: str) -> list[str]:
        filters = [arg for f in docker_filters for arg in ("--filter", f)]
        result = subprocess.run(["docker", "ps", "--filter", f"label={self.label}", *filters, "-q"],
                                capture_output=True, text=True, timeout=120)
        return result.stdout.split()

    def _stop_ids(self, ids: list[str]) -> None:
        """``docker stop`` these containers, at most ``PARALLEL_STOPS`` at a time *across the whole call*. A pipeline per
        container would multiply that bound by the number of containers: stopping 256 at once opened more file
        descriptors than the orchestrator may hold."""
        if not ids:
            return
        grace = DOCKER_STOP_TIMEOUT_S
        waves = -(-len(ids) // PARALLEL_STOPS)
        try:
            subprocess.run(["xargs", "-r", "-n1", f"-P{PARALLEL_STOPS}", "timeout", str(grace + 60), "docker", "stop", "-t", str(grace)],
                           input="\n".join(ids) + "\n", capture_output=True, text=True, timeout=waves * (grace + 60) + 120)
        except subprocess.TimeoutExpired:
            log.warning("docker stop did not return for %d container(s); one may be stuck in the daemon", len(ids))
        for cid in ids:
            agent = self._inspect(cid)
            if agent is not None:
                self.cleanup_capture(agent)

    def stop(self, *docker_filters: str) -> None:
        """Gracefully stop this batch's running containers (``docker stop``: the agent gets SIGTERM and finishes its
        current tool call). Filters narrow it, e.g. ``label=whitebox.item=<id>``."""
        self._stop_ids(self._running_ids(*docker_filters))

    def stop_item(self, item_id: str) -> None:
        self.stop(f"label={LABEL_ITEM}={item_id}")

    def stop_items(self, item_ids: Iterable[str]) -> None:
        """Stop several items' containers together: one listing, one bounded-parallel stop, however many there are."""
        wanted = set(item_ids)
        listing = subprocess.run(["docker", "ps", "--filter", f"label={self.label}", "--format",
                                  f'{{{{.ID}}}} {{{{.Label "{LABEL_ITEM}"}}}}'], capture_output=True, text=True, timeout=120)
        pairs = (line.partition(" ") for line in listing.stdout.splitlines())
        self._stop_ids([container for container, _, item in pairs if item.strip() in wanted])

    def run_command(self, settings: RunSettings, model: ModelSettings, layout: OutputLayout, item: dict,
                    continue_session: bool, *, capture_container: str,
                    session_id: str | None = None, attempt_id: str | None = None) -> list[str]:
        """The ``docker run`` command line of one item's container."""
        item_id = item["id"]
        whole = is_whole_video(item)
        gate_mount: list[str] = []
        if settings.engine_state_file:
            gate_mount, _, _ = engine_state_mount(settings.engine_state_file)
        env = container_environment(settings, model, item_id, layout)
        if settings.scaffold == "codex" and attempt_id:
            env["WHITEBOX_ATTEMPT_ID"] = attempt_id
        # The source video is mounted read-only (a writable per-item copy cost 14.5 MB and could be edited or deleted):
        # a whole video directly as the reference clip, a real clip as the source the container cuts it from.
        # The goal file is a single-file bind mount: it must already exist on the host before this runs (workspace.py's
        # prepare_workspace() writes it before run_command() is called) -- bind-mounting a file that does not yet exist
        # makes docker silently create it as an empty *directory* instead (the same trap this module already avoids
        # for the model weights path), which would make `cat` on it fail inside the container.
        mounts = ["-v", f"{layout.workspace(item_id)}:{CONTAINER_HOME}", "-w", CONTAINER_HOME,
                  "-v", f"{layout.trace_dir(item_id)}:{layout.container_trace}",
                  "-v", f"{layout.goal_file(item_id)}:{layout.container_goal_file}:ro",
                  "-v", f"{layout.whitebox_pending_dir(item_id)}:{layout.container_whitebox_pending}",
                  *gate_mount]
        if whole:
            mounts += ["-v", f"{item['video']}:{layout.container_clip(item_id)}:ro"]
        else:
            mounts += ["-v", f"{item['video']}:/data/input/source.mp4:ro"]
        if settings.npm_cache_dir:     # npm's content-addressed cache is safe to share between containers
            mounts += ["-v", f"{settings.npm_cache_dir}:{CONTAINER_HOME}/.npm"]
        identity_labels = (["--label", "whitebox.attempt=" + attempt_id] if attempt_id else [])
        identity_labels += (["--label", "whitebox.session=" + session_id] if session_id else [])
        identity_labels += ["--label", LABEL_CAPTURE + "=" + capture_container]
        return ["docker", "run", "-d", "--runtime=runc", *identity_labels, "--init", "--name", self.name(item_id),
                "--label", self.label, "--label", f"{LABEL_ITEM}={item_id}",
                "--network", "container:" + capture_container, "--user", f"{os.getuid()}:{os.getgid()}",
                "--shm-size", "2g", "--cpus", str(settings.cpus_per_item),
                *(["--cpuset-cpus", settings.container_cpuset_cpus] if settings.container_cpuset_cpus else []),
                *docker_env_args(env), *mounts, settings.image, "bash",
                f"{layout.container_trace_logs()}/{item_id}.entry.sh"]

    @staticmethod
    def entry_script(settings: RunSettings, model: ModelSettings, layout: OutputLayout, item: dict,
                     continue_session: bool, *, session_id: str | None = None) -> str:
        flags = f"--effort {settings.effort} " if settings.effort else ""
        gate_state = gate_history = None
        if settings.engine_state_file:
            _, gate_state, gate_history = engine_state_mount(settings.engine_state_file)
        if settings.scaffold == "codex":
            return build_codex_entry_script(layout, item, codex_args=settings.codex_args,
                max_resumes=settings.max_resumes, continue_session=continue_session, session_id=session_id,
                cpus=settings.cpus_per_item, whole_video=is_whole_video(item),
                engine_gate_state_file=gate_state, engine_gate_history_file=gate_history)
        return build_entry_script(layout, item, upstream_for_container(model), claude_flags=flags,
            max_resumes=settings.max_resumes, continue_session=continue_session, session_id=session_id,
            cpus=settings.cpus_per_item, whole_video=is_whole_video(item),
            engine_gate_state_file=gate_state, engine_gate_history_file=gate_history)
