"""Use the actual v8b launch records and first Messages exchange to audit delegation."""

import collections
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "env/trajectory")]
from codemotion.trajectory.capture import Capture, loads


def first(batch, rec):
    log = (batch / rec["trace"]).parent / "log"
    entry = (log / f"{rec['id']}.entry.sh").read_text()
    match = re.search(r"--effort[ =]+(\w+)", entry)
    flags = match[1] if match else "unset"
    cmd = "/goal" in entry
    with (log / f"{rec['id']}.claude.stream.jsonl").open("rb") as events:
        init = loads(events.readline())
    capture = Capture(batch, rec)
    try:
        for eid, _, complete in sorted([*capture.reqs.values(), *capture.others], key=lambda e: e[1]):
            if not complete or eid in capture.gaps or eid not in capture.index:
                continue
            req = capture.request(eid)
            tools = {t["name"] for t in req.get("tools", [])}
            text = json.dumps([req.get("system"), req.get("messages")]).lower()
            return (
                flags,
                cmd,
                init.get("claude_code_version"),
                req.get("output_config", {}).get("effort"),
                req["model"],
                "Agent" in tools,
                "Workflow" in tools,
                "ultracode" in text,
            )
    finally:
        capture.close()
    return (flags, cmd, "no-complete-exchange")


def audit(batch):
    root = batch / "ms-swift-sft"
    sources = list(map(loads, (root / ".build/sources.jsonl").open("rb")))
    with ThreadPoolExecutor(6) as workers:
        groups = collections.Counter(workers.map(lambda rec: first(batch, rec), sources))
    print("cli,goal,version,api,model,agent,workflow,ultracode_in_prompt", flush=True)
    for key, count in groups.most_common():
        print(key, count, flush=True)
    count = collections.Counter()
    for tag in ("train", "held"):
        with (root / "training" / f"{tag}.jsonl").open("rb") as f:
            for line in f:
                row = loads(line)
                count["rows"] += 1
                tools = {t["function"]["name"] for t in loads(row["tools"])}
                count["agent_available"] += "Agent" in tools
                count["workflow_available"] += "Workflow" in tools
                for m in row["messages"]:
                    if m.get("loss"):
                        for t in m.get("tool_calls", []):
                            count["call." + t["function"]["name"]] += 1
                    elif m["role"] in ("system", "user"):
                        count["operating_instruction"] += "Ultracode is on: optimize" in m["content"]
                        count["guide"] += "# Workflow authoring reference" in m["content"]
    print(count, flush=True)


if __name__ == "__main__":
    audit(ROOT / "data/deepseek-v41-flash-1214/v8b")
