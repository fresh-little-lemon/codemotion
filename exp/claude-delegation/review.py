"""Use the v8b image in a networkless workspace to compare implicit and explicit delegation."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HARNESS = HERE.parent / "harnesses"
sys.path[:0] = [str(HARNESS), str(HERE.parent / "v8a")]
from archive import recording
from capture import PATHS, capture
from whitebox_orchestrator.container_environment import claude_env, docker_env_args

DATA = ROOT / "data/deepseek-v41-flash-1214"
MODEL = "deepseek-v4.1-flash"
PATHS["claude_code"] = {"/v1/messages", "/v1/messages/count_tokens"}
REQUEST = """Review this completed media2threejs reconstruction. The original is input/source.mp4 and its corresponding render is input/render.mp4. Both are read-only. Compare framing and object layout, then independently check movement and event timing. Use actual frames of both videos to support the two checks. Give a concise final review with one concrete finding per check and its timestamp. Do not change the videos or create a new scene. Keep all scratch work inside the project."""
EXPLICIT = """ Use the native Agent tool to delegate the two checks to two separate subagents in parallel. Give them different scratch directories. Wait for both findings and synthesize them."""
HINT = """ You may use the native Agent tool to delegate independent parts of this task to subagents in parallel when helpful."""


def main(opts):
    item = opts.item
    batch = DATA / "v8b"
    config = json.loads((HERE.parent / "v8b/h4.json").read_bytes())
    rec = next(
        it
        for it in map(json.loads, (batch / "ms-swift-sft/.build/sources.jsonl").open())
        if it["id"] == item
    )
    prompt = REQUEST + {"auto": "", "hint": HINT, "explicit": EXPLICIT}[opts.mode]
    prefix = "/goal " if opts.route == "goal" else ""
    if opts.version == "2.1.310":
        image = config["image"]
        if not image.startswith("sha256:4980b80908d8"):
            raise ValueError("v8b image changed")
    else:
        ref = json.loads((ROOT / "env/claude-code" / opts.version / "image.json").read_bytes())
        image = ref["id"]
        current = subprocess.check_output(
            ["docker", "inspect", "--type", "image", ref["tag"], "--format", "{{.Id}}"], text=True
        ).strip()
        if current != image or ref["version"] != opts.version:
            raise ValueError("client tag changed")
    task = "-".join(["review", item[-8:], opts.mode, opts.route, opts.version, opts.run])
    work = DATA / "harnesses/delegation" / task
    trace = work / "trace" / task
    log = trace / "log"
    home = work / "home"
    project = home / "project"
    os.umask(0o077)
    work.mkdir(parents=True, exist_ok=False)
    for path in [log, project / "input", home / ".claude"]:
        path.mkdir(parents=True, exist_ok=False)
    (home / ".claude/skills").symlink_to("/opt/skills")
    (work / "goal.txt").write_text(prompt)
    env = claude_env(
        SimpleNamespace(model_name=MODEL, context_window=262144, api_key="EMPTY"),
        {
            "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32000",
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "230144",
            "HOME": "/home/node",
            "OPENBLAS_NUM_THREADS": "1",
            "OMP_NUM_THREADS": "1",
        },
    )
    cid = str(uuid.uuid4())
    cli = [
        "claude",
        "--dangerously-skip-permissions",
        "--effort",
        "ultracode",
        "--output-format",
        "stream-json",
        "--verbose",
        "--session-id",
        cid,
        "-p",
        prefix + prompt,
    ]
    if opts.route == "stop":
        # Use a plain prompt so the CLI supplies its own dynamic-workflow context.
        # This hook asks only about the original goal. It never requests delegation.
        stop = dict(
            type="prompt",
            timeout=900,
            prompt="Allow stopping only if this review is complete. Give a specific missing check if further work is needed. Goal: "
            + prompt
            + "\n$ARGUMENTS",
        )
        cli[-2:-2] = ["--settings", json.dumps({"hooks": {"Stop": [{"hooks": [stop]}]}})]
        env["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"] = "0"
    (work / "session.json").write_text(
        json.dumps(
            dict(
                session=cid,
                route=opts.route,
                mode=opts.mode,
                client=cli,
                image=image,
                version=opts.version,
                item=item,
                model=MODEL,
            ),
            indent=2,
        )
    )
    host = "http://127.0.0.1:18105"
    with recording(trace, True), capture("claude_code", trace / (task + ".jsonl"), host, 32000) as sock:
        cmd = [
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
            "wb-" + task,
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-w",
            "/home/node/project",
            "-v",
            f"{home}:/home/node",
            "-v",
            f"{HARNESS / 'relay.py'}:/relay.py:ro",
            "-v",
            f"{sock}:/run/whitebox.sock:ro",
            "-v",
            f"{rec['video']}:/home/node/project/input/source.mp4:ro",
            "-v",
            f"{batch / rec['whitebox']}:/home/node/project/input/render.mp4:ro",
            *docker_env_args(env),
            "--entrypoint",
            "python3",
            image,
            "-B",
            "/relay.py",
            *cli,
        ]
        t = time.time()
        print(task, "started", cid, flush=True)
        with (log / "claude.jsonl").open("xb") as out, (log / "stderr.log").open("xb") as err:
            result = subprocess.run(cmd, stdout=out, stderr=err)
    tasks = list((home / ".claude/projects").glob("*/*/subagents/**/agent-*.jsonl"))
    events = [json.loads(line) for line in (log / "claude.jsonl").open() if line.startswith("{")]
    tools = [
        c["name"]
        for e in events
        if e.get("type") == "assistant"
        for c in e["message"]["content"]
        if c.get("type") == "tool_use"
    ]
    stats = dict(
        task=task,
        session=cid,
        route=opts.route,
        mode=opts.mode,
        image=image,
        version=opts.version,
        returncode=result.returncode,
        seconds=round(time.time() - t, 1),
        agent_calls=tools.count("Agent"),
        workflows=tools.count("Workflow"),
        subagents=len(tasks),
        result=[e.get("subtype") for e in events if e.get("type") == "result"],
    )
    (work / "summary.json").write_text(json.dumps(stats, indent=2))
    print(stats, flush=True)
    result.check_returncode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("auto", "hint", "explicit"))
    parser.add_argument("--item", default="v8b_b7e1329886c0cabd4477")
    parser.add_argument("--route", choices=("plain", "goal", "stop"), default="goal")
    parser.add_argument("--version", choices=("2.1.310", "2.1.351"), required=True)
    parser.add_argument("--run", default="01", type=lambda s: str(int(s)))
    main(parser.parse_args())
