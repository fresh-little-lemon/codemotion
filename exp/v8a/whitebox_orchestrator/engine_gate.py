"""Bash fragments for an optional engine-health gate, wired into ``entry_script`` only when ``RunSettings.
engine_state_file`` is set (default: not wired in at all, so a container's script is unaffected).

A host-side watcher (``release/inference-engine/ops/stall_probe.py --state-file ... --history-file ...``, a
separate component, not this one) writes an engine status file and a companion history file:

* ``<state_file>``: ``{"schema":1,"state":"healthy|starting|stalled|down","since_epoch":...,"updated_epoch":...,
  "reason":...,"incident":...}``, refreshed at least every 10s.
* ``<history_file>``: one JSON line per state change, ``{"t":epoch,"state":...,"reason":...}``.

Both files are read read-only from inside the container (mounted by ``containers.py``). Everything here fails
open: a missing, unreadable, stale (``updated_epoch`` more than ``STALE_AFTER_S`` old), or corrupt file reads as
healthy, so a watcher outage or a wiring mistake never wedges a container -- the worst case is identical to
today's behavior (no gate, no forgiveness).

**History file naming convention**, since ``RunSettings`` only carries one path (``engine_state_file``): the
history file is the state file's path with a trailing ``.json`` replaced by ``.history.jsonl``, or
``.history.jsonl`` appended otherwise. Whoever points ``engine_state_file`` at a real ``stall_probe.py``
deployment must pass ``--history-file`` matching that same convention -- this is a cross-component wiring detail,
not enforced in code here.

**Timing knobs** are the module constants below, each overridable by an environment variable of the orchestrator
*host* process (``WHITEBOX_ENGINE_GATE_<NAME>``, read at script-build time, not inside the container) -- tests set
these to shrink waits/delays from minutes to fractions of a second without touching the defaults a real deployment
gets. ``limit()`` is how every other function in this module (and ``entry_script.py``) reads a current value;
nothing here reads the bare module constant directly, so an env override always takes effect.
"""
from __future__ import annotations

import os

STALE_AFTER_S = 120
POLL_INTERVAL_S = 5
MAX_WAIT_S = 2_700                  # 45 minutes; after this the gate gives up waiting and proceeds anyway
FORGIVE_WINDOW_AFTER_S = 30         # an attempt counts as engine-caused if the engine was non-healthy at any
                                    # point from the attempt's start through this long after it ended
FORGIVE_RETRY_DELAY_S = 15
MAX_FORGIVEN = 8

_DEFAULTS = {"STALE_AFTER_S": STALE_AFTER_S, "POLL_INTERVAL_S": POLL_INTERVAL_S, "MAX_WAIT_S": MAX_WAIT_S,
             "FORGIVE_WINDOW_AFTER_S": FORGIVE_WINDOW_AFTER_S, "FORGIVE_RETRY_DELAY_S": FORGIVE_RETRY_DELAY_S,
             "MAX_FORGIVEN": MAX_FORGIVEN}


def limit(name: str) -> float:
    """The current value of timing knob ``name`` (one of ``_DEFAULTS``' keys): its
    ``WHITEBOX_ENGINE_GATE_<NAME>`` environment variable if set, else its module-level default."""
    default = _DEFAULTS[name]
    raw = os.environ.get(f"WHITEBOX_ENGINE_GATE_{name}")
    return type(default)(raw) if raw is not None else default


def history_path(state_file: str) -> str:
    base = state_file[:-5] if state_file.endswith(".json") else state_file
    return f"{base}.history.jsonl"


def _gate_script(state_file: str) -> str:
    """Python, read from stdin: wait while the engine is non-healthy, then exit 0. Always exits 0 -- this gate
    advises a wait, it never fails the attempt."""
    stale_after, poll_interval, max_wait = limit("STALE_AFTER_S"), limit("POLL_INTERVAL_S"), limit("MAX_WAIT_S")
    return f"""import json, os, sys, time
def state():
    try:
        with open({state_file!r}) as f:
            d = json.load(f)
        if time.time() - float(d.get("updated_epoch", 0)) > {stale_after}:
            return "healthy"           # stale: the watcher may be down, do not trust it either way
        return d.get("state", "healthy")
    except Exception:
        return "healthy"               # missing / unreadable / corrupt: fail open
st = state()
if st == "healthy":
    sys.exit(0)
print(f"{{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}} wait_start state={{st}}", file=sys.stderr)
deadline = time.time() + {max_wait}
while time.time() < deadline:
    time.sleep({poll_interval})
    st = state()
    if st == "healthy":
        print(f"{{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}} wait_end state=healthy", file=sys.stderr)
        sys.exit(0)
print(f"{{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}} gate_timeout state={{st}} "
      f"waited={max_wait}s, proceeding anyway", file=sys.stderr)
"""


def _forgivable_script(history_file: str) -> str:
    """Python, read from stdin: exit 0 (forgivable) iff the engine was non-healthy at any point from ``t0``
    (argv[1], unix seconds -- the attempt's own start) through ``now + FORGIVE_WINDOW_AFTER_S``.

    History is a log of point-in-time transitions (``{"t": epoch, "state": str}``), not ready-made intervals, so
    "was it non-healthy during [t0, until]" is reconstructed from them: (a) whatever state was already in effect
    AT t0 -- the most recent transition at or before t0, defaulting to healthy if the history starts later than
    t0 -- and (b) any transition strictly after t0 landing at or before ``until``. Catches both "the engine was
    already down when this attempt started" (the common case: the gate already waited, then let the attempt
    start right as recovery looked complete, and it wasn't) and "it went down partway through this attempt".
    Missing/unreadable history has nothing to forgive against, so it does not forgive (exits 1).
    """
    window = limit("FORGIVE_WINDOW_AFTER_S")
    return f"""import json, sys, time
t0 = float(sys.argv[1])
until = time.time() + {window}
try:
    with open({history_file!r}) as f:
        lines = f.readlines()
except Exception:
    sys.exit(1)
records = []
for line in lines:
    try:
        rec = json.loads(line)
        records.append((float(rec["t"]), rec.get("state", "healthy")))
    except Exception:
        continue
records.sort()
state_at_t0 = "healthy"
for t, state in records:
    if t <= t0:
        state_at_t0 = state
    else:
        break
if state_at_t0 != "healthy":
    sys.exit(0)
for t, state in records:
    if t0 < t <= until and state != "healthy":
        sys.exit(0)
sys.exit(1)
"""


def gate_wait_fragment(state_file: str, gate_log: str) -> str:
    """Bash: block (bounded) while the engine is non-healthy, appending ``wait_start``/``wait_end``/
    ``gate_timeout`` events to ``gate_log``.

    This command's own stderr is what carries those events (the Python body below prints to ``sys.stderr``); the
    ``2>>`` here is what actually captures them. Nothing upstream of this does it: the attempt's own stream log
    only ever receives ``claude``'s own stdout/stderr (``>> {stream} 2>&1`` in ``entry_script.py``, on the
    ``claude`` invocations specifically), and the container's own stdout/stderr -- where this would otherwise
    land -- is not reliably captured at all (no ``docker run -d`` output redirection, and the one place that
    reads container logs, ``item_runner.py``'s ``docker logs --tail 20`` before ``docker rm -f``, only fires on
    one specific path and keeps at most the last 20 lines). An earlier version of this function claimed the
    caller already redirected attempt stderr into the stream log; that was never true and was caught by a
    scrutinized direct code read, not by any test -- hence writing to an explicit, dedicated file instead of
    trusting a redirect that exists somewhere else in the pipeline.
    """
    return f"python3 - <<'ENGINE_GATE_EOF' 2>> {gate_log}\n{_gate_script(state_file)}ENGINE_GATE_EOF\n"


def forgivable_check(history_file: str, t0_var: str) -> str:
    """A bash command, true (exit 0) iff the attempt starting at ``$t0_var`` should be forgiven. Use directly as
    an ``if``/``&&`` condition, followed by ``then`` with NO ``;`` before it (see the note below).

    The heredoc terminator MUST be the last thing on its own line (a shell requirement, not a style choice): the
    trailing ``\\n`` here is load-bearing. The terminator line itself already acts as a statement separator
    (like a newline), so the caller must write ``{{forgivable}}then`` (bare, no ``;``) -- an explicit ``;``
    right after the terminator is itself a syntax error (an empty command before ``;``). Both mistakes --
    missing trailing ``\\n`` here, or a stray ``;`` in the caller -- only show up when the generated script
    actually runs, never when it's merely built, which is why both were initially wrong and only caught by a
    real bash run on h1 rather than by the Python-level unit tests.
    """
    return f"python3 - {t0_var} <<'ENGINE_FORGIVE_EOF'\n{_forgivable_script(history_file)}ENGINE_FORGIVE_EOF\n"
