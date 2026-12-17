"""One snapshot of Codex work before/after precheck. Reads only events and the native rollout."""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import re
import time

from lineage import root_session
from run import DATA, MODEL, ident


def lines(path):
    # A live capture can grow during this pass. Read a bounded snapshot of closed lines.
    with path.open("rb") as fp:
        end = path.stat().st_size
        while fp.tell() < end:
            line = fp.readline()
            if line.endswith(b"\n"):
                yield json.loads(line)


def utc(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def inspect(run):
    root = DATA / "harnesses" / run / "codex" / MODEL
    [trace] = list((root / "trace").iterdir())
    sid = root_session(trace)
    home = root / "workspace" / trace.name
    [rollout] = list((home / ".codex/sessions").rglob(f"rollout-*-{sid}.jsonl"))
    start = json.loads((trace / "log/run.json").read_text())["started"]
    stamp = time.time()
    passed, commands, changes, public, turns, goals = [], [], [], [], [], []
    events = collections.Counter()
    for m in lines(trace / "log/codex.stream.jsonl"):
        method, p = m.get("method"), m.get("params", {})
        t = m.get("emittedAtMs", 0) / 1000
        if t > stamp:
            continue
        if method in ("turn/started", "turn/completed", "error"):
            turns.append(method)
        if method == "thread/goal/updated":
            goals.append(p["goal"]["status"])
        if method != "item/completed":
            continue
        item = p["item"]
        events[item["type"]] += 1
        if item["type"] == "commandExecution":
            cmd, out = item["command"], item.get("aggregatedOutput") or ""
            commands.append((t, cmd, item["exitCode"]))
            if "precheck.py" in cmd and re.search(r'"ok"\s*:\s*true', out) and '"entities"' in out:
                passed.append(t)
            if "apply_patch" in cmd and "*** Begin Patch" in cmd and "Success. Updated" in out:
                changes.append(t)
        elif item["type"] == "fileChange":
            changes.append(t)
        elif item["type"] == "agentMessage":
            public.append((t, item.get("text", "")))
    tools = collections.Counter()
    views = []
    requested = {}
    for record in lines(rollout):
        if record["type"] != "response_item":
            continue
        info = record["payload"]
        if info.get("type") == "function_call":
            name = info["name"]
            tools[name] += 1
            if name == "view_image":
                requested[info["call_id"]] = json.loads(info["arguments"])["path"]
        elif info.get("type") == "function_call_output" and info.get("call_id") in requested:
            output = info["output"]
            if isinstance(output, list):
                for part in output:
                    if part["type"] != "input_image":
                        continue
                    # Compare what the model actually saw, not overwritten files in the project.
                    digest = hashlib.blake2b(part["image_url"].encode(), digest_size=16).digest()
                    t = datetime.fromisoformat(record["timestamp"].replace("Z","+00:00")).timestamp()
                    if t <= stamp:
                        views.append((t, requested[info["call_id"]], digest))
    report = dict(run=run, item=trace.name, session=sid, measured=utc(stamp), started=utc(start),
                  turns=collections.Counter(turns), goal_states=collections.Counter(goals),
                  events=events, tools=tools, passed_prechecks=[utc(t) for t in passed],
                  delivered=(root / "whitebox" / (trace.name + ".mp4")).is_file())
    def activity(since):
        actions = [(cmd, code) for t, cmd, code in commands if t >= since]
        reviewed = [(path, digest) for t, path, digest in views if t >= since]
        files = collections.defaultdict(set)
        for path, digest in reviewed:
            files[path].add(digest)
        messages = [text.lower() for t, text in public if t >= since]
        topics = {topic: sum(bool(re.search(pattern, text)) for text in messages) for topic, pattern in {
            "hands": r"hand|grip|palm|finger|glove|wrist", "materials": r"light|material|shadow|color|shad",
            "motion": r"motion|timing|trajectory|keyframe", "camera": r"camera|fov|perspective",
            "equipment": r"tube|beaker|fixture|liquid|pellet|solid|pipette",
        }.items()}
        return dict(since=utc(since), shell_calls=len(actions), distinct_shell_commands=len(set(c for c,_ in actions)),
                    nonzero=sum(bool(rc) for _,rc in actions), successful_patch_or_file_events=sum(t>=since for t in changes),
                    images=len(reviewed), distinct_image_payloads=len({s for _,s in reviewed}),
                    paths=len(files), paths_with_changed_images=sum(len(values)>1 for values in files.values()),
                    public_progress_events=len(messages), topic_mentions=topics)
    report["entire_session"] = activity(start)
    report["last_hour"] = activity(max(start,stamp-3600))
    if passed:
        report["after_first_precheck"] = activity(passed[0])
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("run", type=ident)
    print(json.dumps(inspect(ap.parse_args().run), indent=2))
