"""Check delegation, API-visible instructions, the actual user prompt and paired video renders."""

import argparse
from collections import Counter
from pathlib import Path
import subprocess
import json
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "env/trajectory")]
from codemotion.trajectory.capture import Capture, loads


def get_stats(folder):
    summary = loads((folder / "summary.json").read_bytes())
    trace = folder / "trace" / folder.name
    stream = trace / "log/claude.jsonl"
    with stream.open("rb") as f:
        init = loads(f.readline())
    version = init["claude_code_version"]
    if summary.get("version", version) != version:
        raise ValueError("CLI version changed")
    main = next(folder.glob("home/.claude/projects/*/*.jsonl"))
    if main.stem != summary["session"]:
        raise ValueError("wrong main transcript")
    main_calls = Counter()
    lead_requests = set()
    for r in map(loads, main.open("rb")):
        if r["type"] == "assistant":
            if r.get("requestId"):
                lead_requests.add(r["requestId"])
            main_calls.update(x["name"] for x in r["message"]["content"] if x.get("type") == "tool_use")
    agents = {}
    workflows = {}
    for r in map(loads, stream.open("rb")):
        if r.get("subtype") == "task_started" and r.get("task_type") == "local_agent":
            agents[r["task_id"]] = "started"
        if r.get("subtype") == "task_notification" and r.get("task_id") in agents:
            agents[r["task_id"]] = r["status"]
        if r.get("subtype") == "task_started" and r.get("task_type") == "local_workflow":
            workflows[r["task_id"]] = "started"
        if r.get("subtype") == "task_notification" and r.get("task_id") in workflows:
            workflows[r["task_id"]] = r["status"]
    children = list(main.with_suffix("").rglob("agent-*.jsonl"))
    journals = {}
    for journal in main.with_suffix("").glob("subagents/workflows/*/journal.jsonl"):
        journals[journal.parent.name] = dict(Counter(r["type"] for r in map(loads, journal.open("rb"))))
    rec = dict(
        trace=str((trace / (folder.name + ".jsonl")).relative_to(folder)),
        capture=f"wire-store/{folder.name}.sqlite",
    )
    cap = Capture(folder, rec)
    main_eids = {cap.reqs[r][0] for r in lead_requests if r in cap.reqs}
    first = None
    counts = Counter()
    try:
        for eid, _, complete in sorted([*cap.reqs.values(), *cap.others], key=lambda e: e[1]):
            if eid in cap.gaps or eid not in cap.index:
                counts["gaps"] += 1
                continue
            req = cap.request(eid)
            counts["calls"] += 1
            option = req.get("output_config", {})
            fields = option.get("format", {}).get("schema", {}).get("properties", {})
            if not req.get("tools") and {"ok", "reason"}.issubset(fields):
                counts["evaluations"] += 1
                if not complete:
                    counts["judge_incomplete"] += 1
                    continue
                ans = cap.response(eid)
                try:
                    result = loads(next(x["text"] for x in ans["content"] if x.get("type") == "text"))
                    counts["accepted" if result["ok"] else "rejected"] += 1
                except (ValueError, KeyError, TypeError, StopIteration):
                    counts["parse_errors"] += 1
                continue
            if not complete:
                counts["incomplete"] += 1
            if eid not in main_eids:
                counts["other_calls"] += 1
                continue
            counts["main"] += 1
            if first is None:
                first = req
            system = json.dumps([m for m in req["messages"] if m["role"] == "system"])
            user = json.dumps([m for m in req["messages"] if m["role"] == "user"])
            counts["ultra"] += int("Ultracode is on: optimize" in system)
            counts["reference"] += int("# Workflow authoring reference" in user)
            counts["goal"] += int("A session-scoped Stop hook is now active" in user)
            counts["xhigh"] += int(option.get("effort") == "xhigh")
    finally:
        cap.close()
    if not first:
        raise ValueError("no complete Messages request")
    result = dict(
        artifact=folder.name,
        client=version,
        session=main.stem,
        model=first["model"],
        image=summary["image"],
        effort=first.get("output_config", {}).get("effort"),
        counts=dict(counts),
        main_tools=dict(main_calls),
        children=len(children),
        agents=agents,
        workflows=workflows,
        journals=journals,
        seconds=summary["seconds"],
        exit_code=summary["returncode"],
        result=summary.get("result", []),
    )
    return result, first


def compare(first, second, frontend):
    data = []
    requests = []
    tasks = []
    for folder in (first, second):
        item, req = get_stats(folder)
        data.append(item)
        requests.append(req)
        tasks.append((folder / "goal.txt").read_text())
    if (
        tasks[0] != tasks[1]
        or data[0]["image"] != data[1]["image"]
        or data[0]["session"] == data[1]["session"]
    ):
        raise ValueError("unmatched task or client")
    a, b = requests
    changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    if set(changed) - {"messages", "metadata"}:
        raise ValueError(f"client configuration differs {changed}")
    for item, req in zip(data, requests):
        if item["effort"] != "xhigh" or not all(
            t in [k["name"] for k in req["tools"]] for t in ("Workflow", "Agent")
        ):
            raise ValueError("effort or tools differ")
        if not any(
            tasks[0] in b.get("text", "")
            for m in req["messages"]
            for b in m["content"]
            if isinstance(b, dict)
        ):
            raise ValueError("review text missing")
    if frontend:
        worker = Path(__file__).with_name("render_prompt.py")
        proc = subprocess.run(
            [
                "docker",
                "run",
                "-i",
                "--pull",
                "never",
                "--runtime",
                "runc",
                "--network",
                "none",
                "--rm",
                "--entrypoint",
                "/opt/venv/bin/python",
                frontend,
                "-B",
                "-c",
                worker.read_text(),
            ],
            text=True,
            input=json.dumps(requests),
            capture_output=True,
            check=True,
        )
        for item, rendered in zip(data, loads(proc.stdout), strict=True):
            item["rendered"] = rendered
    return dict(changed=changed, runs=data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plain", type=Path)
    parser.add_argument("goal", type=Path)
    parser.add_argument("--frontend", help="Local DeepInfer gateway image tag or ID")
    opts = parser.parse_args()
    print(json.dumps(compare(opts.plain, opts.goal, opts.frontend), indent=2))
