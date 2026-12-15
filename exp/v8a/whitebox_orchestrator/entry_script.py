"""The agent's bash program: wait for its capture sidecar, prepare input, then run Claude Code attempts.

Attempt 1 starts the session with the /goal; later attempts resume the same session (``--continue``) and set the goal
again. After every attempt ``whitebox_runtime.attempt_outcome`` decides ``success`` / ``fail_fatal`` / ``fail_stalled`` /
``resume``; clean productive completions continue immediately, while failures wait with exponential backoff
(60 s, 120 s, ... capped at 15 min). Both consume the existing ``max_resumes`` allowance.
The final decision is written to ``<id>.exit``, the per-attempt records to ``<id>.outcomes.jsonl``.
"""
from __future__ import annotations

import shlex
import uuid

from . import engine_gate
from .container_environment import CAPTURE_PROXY_PORT
from .layout import OutputLayout

PROXY_READY_TIMEOUT_S = 60       # raised from 15 s: bursts of container launches delayed the proxy past it
PROXY_NOT_READY_EXIT = 97
PROXY_NOT_READY_MARKER = "[whitebox] PROXY_NOT_READY"
RETRY_DELAY_START_S = 60
RETRY_DELAY_CAP_S = 900


def proxy_wait_fragment(layout: OutputLayout, item_id: str) -> str:
    """Wait for the shared-network sidecar; never start a recorder in the agent PID namespace."""
    proxy_log = f"{layout.container_trace_logs()}/{item_id}.proxy.log"
    tries = max(1, int(PROXY_READY_TIMEOUT_S * 4))
    wait_for_port = (f"import socket,sys,time; ok=any(socket.socket().connect_ex(('127.0.0.1',{CAPTURE_PROXY_PORT}))==0 "
                     f"or time.sleep(0.25) for _ in range({tries})); sys.exit(0 if ok else 1)")
    marker = (f"{PROXY_NOT_READY_MARKER} port={CAPTURE_PROXY_PORT} after {PROXY_READY_TIMEOUT_S}s; "
              "refusing to run agent uncaptured")
    return (
        f"mkdir -p {layout.container_trace_logs()} && "
        f"python3 -c \"{wait_for_port}\" || "
        f"{{ echo \"{marker}\" >> {proxy_log} ; echo \"{marker}\" >&2 ; exit {PROXY_NOT_READY_EXIT} ; }} ; "
    )


def input_preparation(layout: OutputLayout, item: dict, cpus: int, whole_video: bool) -> str:
    """Bash: make the whitebox-pending directory and, for a real clip (not a whole video), cut it into the
    container's /tmp.

    A whole video arrives as a read-only mount, so there is nothing to cut or copy. A clip needs cutting and the output
    goes to /tmp inside the container rather than the NFS workspace. ffmpeg's thread pool is pinned with -threads
    because it would otherwise size itself to the host's cores.
    """
    item_id = item["id"]
    pending = layout.container_whitebox_pending
    if whole_video:
        return f"mkdir -p {pending} && "
    return (f"mkdir -p {pending} /tmp/input && "
            f"ffmpeg -nostdin -loglevel error -y -ss {float(item.get('clip_start', 0))} "
            f"-t {float(item['clip_seconds'])} -i /data/input/source.mp4 -an "
            f"-c:v libx264 -preset veryfast -threads {cpus} -crf 20 -pix_fmt yuv420p /tmp/input/{item_id}.mp4 && ")


def _attempt_loop(stream: str, results: str, outcomes: str, exit_file: str, claude: str, goal: str,
                  max_resumes: int, continue_session: bool, *, gate_state_file: str | None,
                  gate_history_file: str | None, gate_log: str | None, session_id: str | None = None,
                  first_command: str | None = None, resume_command: str | None = None,
                  outcome_flags: str = "") -> str:
    """Run attempts and judge them. Both paths skip failure backoff after clean productive turns.

    With no gate configured, no engine-health wait or forgiveness is added; the gated path separately handles
    those operations. The attempt allowance and deliverable checks still apply in both paths.
    """
    if session_id is not None:
        session_id = str(uuid.UUID(session_id))
    first = claude + (" --session-id " + shlex.quote(session_id) if session_id else "")
    resumed = claude + (" --resume " + shlex.quote(session_id) if session_id else " --continue")
    first = first_command if first_command is not None else first + " -p " + goal
    resumed = resume_command if resume_command is not None else resumed + " -p " + goal
    judge_flags = " --shell-policy" + (" " + outcome_flags if outcome_flags else "")
    start_attempt = 1 if continue_session else 0
    if gate_state_file is None:
        return (
            f"attempt={start_attempt}; delay={RETRY_DELAY_START_S}; decision=resume; retry_mode=backoff; "
            f"while [ \"$decision\" = resume ] && [ $attempt -le {max_resumes} ]; do "
            f"attempt=$((attempt+1)); start=$(stat -c %s {stream} 2>/dev/null || echo 0); "
            f"if [ $attempt -eq 1 ]; then {first} >> {stream} 2>&1; "
            f"elif [ \"$retry_mode\" = continue ]; then delay={RETRY_DELAY_START_S}; "
            f"{resumed} >> {stream} 2>&1; "
            f"else sleep $delay; delay=$((delay*2 > {RETRY_DELAY_CAP_S} ? {RETRY_DELAY_CAP_S} : delay*2)); "
            f"{resumed} >> {stream} 2>&1; fi; rc=$?; "
            f"read -r decision retry_mode < <(python3 -m whitebox_runtime.attempt_outcome {stream} $start {results} "
            f"{outcomes} $attempt $rc{judge_flags}); "
            f"[ -n \"$decision\" ] || decision=gave_up; "
            f"done; [ \"$decision\" = resume ] && decision=gave_up; "
            f"echo \"$decision\" > {exit_file}"
        )
    assert gate_history_file is not None and gate_log is not None
    forgivable = engine_gate.forgivable_check(gate_history_file, "$t0")
    max_forgiven = int(engine_gate.limit("MAX_FORGIVEN"))
    forgive_retry_delay_s = int(engine_gate.limit("FORGIVE_RETRY_DELAY_S"))
    return (
        f"attempt={start_attempt}; budget={start_attempt}; delay={RETRY_DELAY_START_S}; forgiven=0; "
        f"just_forgiven=0; decision=resume; retry_mode=backoff; "
        f"while [ \"$decision\" = resume ] && [ $budget -le {max_resumes} ]; do "
        + engine_gate.gate_wait_fragment(gate_state_file, gate_log)
        + f"attempt=$((attempt+1)); start=$(stat -c %s {stream} 2>/dev/null || echo 0); t0=$(date +%s); "
        # Three ways into this attempt, each with its own already-waited-enough accounting:
        # 1st ever (no wait needed), right after a forgiven attempt (the gate wait + the short forgiveness sleep
        # below already delayed this one -- an extra exponential-backoff sleep on top would double-delay it), or
        # a normal retry (the only case that still pays the exponential backoff).
        f"if [ $attempt -eq 1 ]; then {first} >> {stream} 2>&1; "
        f"elif [ $just_forgiven -eq 1 ]; then just_forgiven=0; "
        f"{resumed} >> {stream} 2>&1; "
        f"elif [ \"$retry_mode\" = continue ]; then delay={RETRY_DELAY_START_S}; "
        f"{resumed} >> {stream} 2>&1; "
        f"else sleep $delay; delay=$((delay*2 > {RETRY_DELAY_CAP_S} ? {RETRY_DELAY_CAP_S} : delay*2)); "
        f"{resumed} >> {stream} 2>&1; fi; rc=$?; "
        f"read -r decision retry_mode < <(python3 -m whitebox_runtime.attempt_outcome {stream} $start {results} "
        f"{outcomes} $attempt $rc{judge_flags}); "
        f"[ -n \"$decision\" ] || decision=gave_up; "
        f"if [ \"$decision\" = resume ] && [ \"$retry_mode\" != continue ] && [ $forgiven -lt {max_forgiven} ] && {forgivable}then "
        f"forgiven=$((forgiven+1)); just_forgiven=1; delay={RETRY_DELAY_START_S}; "
        f"echo \"$(date -u +%Y-%m-%dT%H:%M:%SZ) forgiven attempt=$attempt budget=$budget reason=engine-non-healthy\" >> {gate_log}; "
        f"sleep {forgive_retry_delay_s}; "
        f"else budget=$((budget+1)); fi; "
        f"done; [ \"$decision\" = resume ] && decision=gave_up; "
        f"echo \"$decision\" > {exit_file}"
    )


def build_entry_script(layout: OutputLayout, item: dict, upstream: str, *, claude_flags: str, max_resumes: int,
                       continue_session: bool, cpus: int, whole_video: bool,
                       engine_gate_state_file: str | None = None,
                       engine_gate_history_file: str | None = None,
                       session_id: str | None = None) -> str:
    """The complete ``bash -c`` program of one item's container.

    ``engine_gate_state_file``/``engine_gate_history_file`` are container-side paths to a host-side engine-health
    watcher's state/history files (see ``engine_gate``). Both ``None`` (the default) is the only way to get the
    gate-disabled behavior, without health waits or forgiveness; setting either without the other is a programming error, not
    a configuration ``containers.py`` should let through.
    """
    if (engine_gate_state_file is None) != (engine_gate_history_file is None):
        raise ValueError("engine_gate_state_file and engine_gate_history_file must both be set or both be None")
    item_id = item["id"]
    logs = layout.container_trace_logs()
    stream = f"{logs}/{item_id}.claude.stream.jsonl"
    claude = f"claude --dangerously-skip-permissions {claude_flags}--output-format stream-json --verbose"
    goal = f"\"/goal $(cat {layout.container_goal_file})\""
    gate_log = f"{logs}/{item_id}.engine_gate.log" if engine_gate_state_file is not None else None
    return (
        "umask 0000 && "
        + proxy_wait_fragment(layout, item_id)
        + input_preparation(layout, item, cpus, whole_video)
        + "cd /home/node/project && "
        + _attempt_loop(stream, layout.container_whitebox_pending, f"{logs}/{item_id}.outcomes.jsonl",
                        f"{logs}/{item_id}.exit", claude, goal, max_resumes, continue_session,
                        gate_state_file=engine_gate_state_file, gate_history_file=engine_gate_history_file,
                        gate_log=gate_log, session_id=session_id)
    )


def build_codex_entry_script(layout: OutputLayout, item: dict, *, codex_args: list[str],
                             max_resumes: int, continue_session: bool, cpus: int, whole_video: bool,
                             session_id: str | None = None,
                             engine_gate_state_file: str | None = None,
                             engine_gate_history_file: str | None = None) -> str:
    """Native exec/resume, using the same attempt policy and delivery contract."""
    if (engine_gate_state_file is None) != (engine_gate_history_file is None):
        raise ValueError("engine gate state and history must both be configured")
    item_id = item["id"]
    logs = layout.container_trace_logs()
    stream = f"{logs}/{item_id}.codex.stream.jsonl"
    receipt = shlex.quote(f"{logs}/{item_id}.codex.session.json")
    runner = (f'python3 -m whitebox_runtime.codex_runner --receipt {receipt} '
              '--attempt-id "$WHITEBOX_ATTEMPT_ID"')
    args = " -- " + shlex.join(codex_args) if codex_args else ""
    prompt = " < " + shlex.quote(layout.container_goal_file)
    first = runner + args + prompt
    resumed = runner + " --resume"
    if session_id:
        resumed += " --session-id " + shlex.quote(str(uuid.UUID(session_id)))
    resumed += args + prompt
    gate_log = f"{logs}/{item_id}.engine_gate.log" if engine_gate_state_file is not None else None
    return (
        "umask 0000 && "
        + proxy_wait_fragment(layout, item_id)
        + input_preparation(layout, item, cpus, whole_video)
        + "cd /home/node/project && "
        + _attempt_loop(stream, layout.container_whitebox_pending, f"{logs}/{item_id}.outcomes.jsonl",
                        f"{logs}/{item_id}.exit", "", "", max_resumes, continue_session,
                        gate_state_file=engine_gate_state_file, gate_history_file=engine_gate_history_file,
                        gate_log=gate_log, first_command=first, resume_command=resumed,
                        outcome_flags="--scaffold=codex")
    )
