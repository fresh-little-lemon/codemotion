"""Locate tool execution relative to a captured summary and its first subsequent request."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
from pathlib import Path
import multiprocessing as mp
import os

from .capture import Capture, loads
from .swift import dump
from .transcript import blocks


def epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def call_list(history):
    return {
        v["id"]: v
        for m in history
        if m["role"] == "assistant"
        for v in blocks(m["content"])
        if v.get("type") == "tool_use"
    }


def user_results(history):
    return {
        v["tool_use_id"]
        for m in history
        if m["role"] == "user"
        for v in blocks(m["content"])
        if v.get("type") == "tool_result"
    }


def boundary_info(path):
    out = {}
    calls = {}
    results = {}
    ids = {}
    seen = Counter()
    last_ref = None
    prev = None
    with path.open("rb") as f:
        for n, line in enumerate(f, 1):
            r = loads(line)
            typ = r.get("type")
            if typ not in ("assistant", "user", "system"):
                continue
            uid = r.get("uuid")
            if uid:
                ids[uid] = n
            if typ == "system" and r.get("subtype") == "compact_boundary":
                meta = r.get("compactMetadata", {})
                segment = meta.get("preservedSegment") or {}
                prev = out[n] = dict(
                    line=n,
                    at=epoch(r["timestamp"]),
                    trigger=meta.get("trigger"),
                    head=ids.get(segment.get("headUuid")),
                    tail=ids.get(segment.get("tailUuid")),
                    previous=last_ref,
                    after=None,
                )
            elif typ == "assistant":
                ref = r.get("requestRef") or r.get("requestId")
                if not ref:
                    continue
                last_ref = ref
                if prev and not prev["after"] and r.get("requestId"):
                    prev["after"] = r["requestId"]
                calls.setdefault(ref, [])
                for block in blocks(r.get("message", {}).get("content")):
                    if block["type"] == "tool_use":
                        seen[block["id"]] += 1
                        calls[ref].append(
                            dict(id=block["id"], name=block["name"], line=n, when=epoch(r["timestamp"]))
                        )
            elif typ == "user" and not r.get("isCompactSummary"):
                for block in blocks(r.get("message", {}).get("content")):
                    if block["type"] == "tool_result":
                        results[block["tool_use_id"]] = dict(
                            result_line=n,
                            result_time=epoch(r["timestamp"]),
                            error=bool(block.get("is_error")),
                        )
    for d in out.values():
        d["calls"] = [
            dict(c, **results.get(c["id"], {}), occurrences=seen[c["id"]])
            for c in calls.get(d["previous"], [])
        ]
    return out


def one(arg):
    src, work, rec = arg
    items = loads((work / "compact" / (rec["id"] + ".json")).read_bytes())["items"]
    if not items:
        return []
    cap = Capture(src, rec)
    by_id = {r[0]: r[1] for r in [*cap.reqs.values(), *cap.others]}
    try:
        streams = {}
        result = []
        for item in items:
            path = item["transcript"]
            if path not in streams:
                streams[path] = boundary_info(src / path)
            data = streams[path][item["line"]]
            data.update(
                item=rec["id"],
                window=item["window"],
                agent=item["agent"],
                exchange=item["exchange"],
                start=by_id[item["exchange"]],
                status=item["status"],
            )
            compact = cap.request(item["exchange"])["messages"]
            cmcalls = call_list(compact)
            cmresults = user_results(compact)
            after = cap.exchange(data["after"]) if data["after"] else None
            post = cap.request(after[0])["messages"] if after and after[0] not in cap.gaps else None
            carried = call_list(post or [])
            received = user_results(post or [])
            data["after_eid"] = after[0] if after else None
            data["after_time"] = after[1] if after else None
            data["post_captured"] = post is not None
            for q in data["calls"]:
                tid = q["id"]
                q.update(
                    in_compact=tid in cmcalls,
                    in_compact_results=tid in cmresults,
                    in_post=tid in carried,
                    result_in_post=tid in received,
                    preserved=bool(
                        data["head"] and data["tail"] and data["head"] <= q["line"] <= data["tail"]
                    ),
                )
            result.append(data)
        return result
    finally:
        cap.close()


def counts(r):
    calls = r["calls"]
    z = Counter(
        total=1, has_tool=int(bool(calls)), calls=len(calls), post_captured=int(r["post_captured"])
    )
    if calls:
        conditions = {
            "result_before": lambda c: c.get("result_time", float("inf")) <= r["start"],
            "call_before": lambda c: c["when"] <= r["start"],
            "before_boundary": lambda c: c.get("result_line", float("inf")) < r["line"],
            "in_compact": lambda c: c["in_compact"],
            "result_in_compact": lambda c: c["in_compact_results"],
            "in_next": lambda c: c["in_post"],
            "result_in_next": lambda c: c["result_in_post"],
            "preserved": lambda c: c["preserved"],
            "once": lambda c: c["occurrences"] == 1,
            "no_result": lambda c: "result_line" not in c,
            "both_next": lambda c: c["in_post"] and c["result_in_post"],
        }
        for name, fn in conditions.items():
            z[name] = int(all(fn(x) for x in calls))
            z[name + "_calls"] = sum(fn(x) for x in calls)
    return z


def main():
    p = argparse.ArgumentParser()
    p.add_argument("dest", type=Path)
    p.add_argument("--workers", type=int, default=8)
    a = p.parse_args()
    os.umask(0o077)
    dest = a.dest.resolve()
    work = dest / ".build"
    data = dest / "review/compact"
    data.mkdir(exist_ok=True, parents=True)
    jobs = [(dest.parent, work, r) for r in map(loads, (work / "sources.jsonl").open("rb"))]
    totals = Counter()
    with (data / "timing.jsonl").open("w") as out, mp.get_context("fork").Pool(
        a.workers, maxtasksperchild=80
    ) as pool:
        for n, items in enumerate(pool.imap_unordered(one, jobs), 1):
            for r in items:
                totals.update(counts(r))
                out.write(dump(r) + "\n")
            if n % 500 == 0:
                print(n, totals["total"], totals["result_before"], totals["both_next"], flush=True)
                out.flush()
    print("done", n, dict(totals))
    (data / "timing.stats.json").write_text(dump(totals) + "\n")


if __name__ == "__main__":
    main()
