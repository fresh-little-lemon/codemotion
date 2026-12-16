"""Ask the served model to review its earlier proposals via native Claude Code subagents."""

import argparse
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HARNESS = HERE.parent / "harnesses"
sys.path[:0] = [str(HARNESS), str(HERE.parent / "v8c")]

from archive import recording
from capture import PATHS, capture
from run import ident, offline
from whitebox_orchestrator.container_environment import claude_env, docker_env_args

MODEL = "deepseek-v4.1-flash"
PATHS["claude_code"] = {"/v1/messages", "/v1/messages/count_tokens"}
ROLES = {
    "throughput": "Check average decode and uncached prefill, including the two live control windows. Inspect conflicting measures. Vote for the best live test or keep the control.",
    "latency": "Check mean first-text and the proportion beyond 30 seconds. Reject starvation and early rollbacks. Vote for the best live test or keep the control.",
    "experiment": "Assess confounding from host load and time-varying demand, and the evidence for more completed agents. Vote for the best live test or keep the control.",
}
RULES = """You are auditing a real 8-H800 DeepSeek V4.1 Flash 1214 deployment serving your own requests and 256 video coding sessions. An earlier group proposed and reviewed scheduler policies. Each four-digit code means prefill rank quorum after four decode steps, later quorum, forced attempt steps/4, queued pressure threshold/4 (0 disables it). 4120 is the v8d baseline. Measurements are from different real videos, and the synthetic model does not include GPU KV saturation. Simulated numbers are ratios to baseline. Live throughput is tokens/s. Do not deploy anything, change tools, access a machine, or generate code. Treat all figures as evidence to interpret. Favor delivering jobs over small gains in decode. 7750, 8730 and 4237 have failed live tests. 5336 is for evaluation only after mixed results. You can keep 4120 or recommend ONE new already peer-reviewed code to test. Keep the reply concise."""
LEADER = """Use the Agent tool now to consult throughput, latency and experiment once each in parallel. The subagents have the full report in their own instructions. Wait for their findings and make a single decision. A vote to hold is valid. Respond with only JSON with keys decision (hold or trial), code (integer), and evidence (one brief sentence). A hold must use 4120."""


def arguments(evidence):
    report = RULES + "\n" + json.dumps(evidence, allow_nan=False, separators=(",", ":"))
    agents = {
        k: dict(
            description=v,
            prompt=report
            + "\n"
            + v
            + " Reply with a code and one supporting sentence. Do not delegate.",
            tools=[],
            model="inherit",
        )
        for k, v in ROLES.items()
    }
    return [
        "claude",
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--model",
        MODEL,
        "--disable-slash-commands",
        "--strict-mcp-config",
        "--permission-mode",
        "bypassPermissions",
        "--tools",
        "Agent",
        "--agents",
        json.dumps(agents),
        "--system-prompt",
        report,
        "--",
        LEADER,
    ]


def run(work, evidence, fake, fixture=None):
    uid = os.getuid()
    item = work.name
    trace = work / "trace" / item
    history = work / "home"
    for path in (trace / "log", history / "project"):
        path.mkdir(parents=True, exist_ok=False)
    (work / "measurements.json").write_text(json.dumps(evidence, indent=2))
    env = claude_env(
        SimpleNamespace(model_name=MODEL, context_window=262144, api_key="EMPTY"),
        {
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "230144",
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32000",
            "HOME": "/home/node",
            "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        },
    )
    upstream = fixture or (offline() if fake else contextlib.nullcontext("http://127.0.0.1:18105"))
    with recording(trace, True), upstream as url, capture(
        "claude_code", trace / (item + ".jsonl"), url, 32000
    ) as sock:
        args = [
            "docker",
            "run",
            "--init",
            "--rm",
            "--pull",
            "never",
            "--runtime=runc",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--name",
            "wb-review-" + item,
            "--user",
            f"{uid}:{os.getgid()}",
            "-w",
            "/home/node/project",
            "-v",
            str(history) + ":/home/node",
            "-v",
            str(HARNESS / "relay.py") + ":/relay.py:ro",
            "-v",
            str(sock) + ":/run/whitebox.sock:ro",
            *docker_env_args(env),
            "--entrypoint",
            "python3",
            "codemotion:v8c-fps",
            "-B",
            "/relay.py",
            *arguments(evidence),
        ]
        start = time.time()
        with (trace / "log/claude.jsonl").open("xb") as out, (trace / "log/stderr.log").open(
            "xb"
        ) as err:
            result = subprocess.run(args, stdout=out, stderr=err)
    print(
        json.dumps(
            dict(
                returncode=result.returncode,
                seconds=time.time() - start,
                offline=fake or fixture is not None,
            )
        ),
        flush=True,
    )
    if not fake and result.returncode:
        raise SystemExit(result.returncode)
    if not fake:
        report = decision(trace / "log/claude.jsonl", evidence)
        (work / "decision.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report), flush=True)


def decision(events, evidence):
    specialists = {}
    last = None
    for item in map(json.loads, events.open("rb")):
        tool = item.get("tool_use_result")
        if (
            isinstance(tool, dict)
            and tool.get("agentType") in ROLES
            and tool.get("status") == "completed"
        ):
            if tool.get("resolvedModel") != MODEL or tool.get("totalToolUseCount", 0):
                raise ValueError("unexpected specialist model or tool")
            specialists[tool["agentType"]] = tool["agentId"]
        if item.get("type") == "result" and not item.get("is_error"):
            last = item["result"].strip()
    if specialists.keys() != ROLES.keys() or len(set(specialists.values())) != len(ROLES):
        raise ValueError("incomplete native specialist coverage")
    if not last:
        raise ValueError("missing lead result")
    if last.startswith("```json") and last.endswith("```"):
        last = last[7:-3].strip()
    choice = json.loads(last)
    if set(choice) != {"decision", "code", "evidence"} or type(choice["code"]) != int:
        raise ValueError("unexpected lead response")
    allowed = {v["code"] for v in evidence["synthetic"] if v["reviewed"] > 0}
    allowed -= {v["code"] for v in evidence["real_windows"]} | {4120, 7750, 8730, 4237, 5336}
    if not (
        (choice["decision"] == "hold" and choice["code"] == 4120)
        or (choice["decision"] == "trial" and choice["code"] in allowed)
    ):
        raise ValueError("decision outside eligible set")
    # Human-readable model text stays in the private trace. The decision cannot
    # run a shell or touch the serving policy. The controller owns live trials.
    return {"roles": sorted(specialists), "decision": choice["decision"], "code": choice["code"]}


if __name__ == "__main__":
    os.umask(0o077)
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", type=ident, required=True)
    ap.add_argument("--live", action="store_true")
    opt = ap.parse_args()
    target = ROOT / "data/deepseek-v41-flash-1214/v8f/review" / opt.run
    run(target, json.load(sys.stdin), not opt.live)
