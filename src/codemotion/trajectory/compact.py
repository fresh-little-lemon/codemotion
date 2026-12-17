"""Recover the exact Messages call used by each Claude Code automatic summary."""

from __future__ import annotations

import argparse
import collections
import multiprocessing as mp
import os
from pathlib import Path
import re

from .capture import Capture, loads
from .export import atomic
from .swift import Renderer, dump
from .transcript import blocks, streams


def boundaries(path):
    events = []
    with path.open("rb") as src:
        for n, line in enumerate(src, 1):
            if b'"compact_boundary"' not in line and b'"isCompactSummary"' not in line:
                continue
            row = loads(line)
            if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                events.append(dict(line=n, time=row.get("timestamp"), summary="", uuid=row.get("uuid")))
            elif row.get("isCompactSummary") and events:
                current = events[-1]
                content = row["message"]["content"]
                current.update(
                    summary="\n".join(x.get("text", "") for x in blocks(content)),
                    summary_line=n,
                    summary_uuid=row.get("uuid"),
                )
    return events


def answer_text(response):
    return "\n".join(x.get("text", "") for x in blocks(response.get("content")) if x["type"] == "text")


def summary_text(response):
    text = answer_text(response)
    # A model may quote the word <summary> in its analysis before writing the block.
    parts = re.split(r"<summary>", text, flags=re.I)
    return re.split(r"</summary>", parts[-1], flags=re.I)[0].strip() if len(parts) > 1 else text.strip()


def candidate_ids(cap, used):
    for eid, _, ok in sorted([*cap.reqs.values(), *cap.others], key=lambda v: v[1]):
        if eid in used or not ok or eid in cap.gaps:
            continue
        try:
            response = cap.response(eid)
        except (KeyError, ValueError):
            continue
        text = answer_text(response)
        if "<summary>" in text.lower() or response.get("stop_reason") == "end_turn" and text.strip():
            yield eid


def recover(rec, cap, source, candidates):
    """Match actual inserted summary by content. Never pair by arrival time."""
    result = []
    used = set()
    values = {eid: cap.response(eid) for eid in candidates}
    for path, agent in streams(source / rec["transcript"]):
        for window, event in enumerate(boundaries(path)):
            saved = event.pop("summary")
            matches = [
                eid
                for eid, resp in values.items()
                if eid not in used and summary_text(resp) and summary_text(resp) in saved
            ]
            status = "matched"
            if len(matches) != 1:
                status = "unmatched" if not matches else "ambiguous"
                result.append(dict(agent=agent, window=window, status=status, **event))
                continue
            (eid,) = matches
            used.add(eid)
            reply = values[eid]
            status = "matched" if reply.get("stop_reason") == "end_turn" else "incomplete"
            result.append(
                dict(
                    agent=agent,
                    window=window,
                    status=status,
                    exchange=eid,
                    response=reply["id"],
                    transcript=path.relative_to(source).as_posix(),
                    **event,
                )
            )
    return result


def compact_row(rec, cap, item, assets):
    eid = item["exchange"]
    req = cap.request(eid)
    ans = cap.response(eid)
    if ans.get("id") != item["response"] or ans.get("stop_reason") != "end_turn":
        raise ValueError("incomplete compact")
    history = req.pop("messages")
    n = len(history)
    history.append(dict(role="assistant", content=ans["content"]))
    tag = dict(
        ref="compact:" + eid,
        message=ans["id"],
        exchange=eid,
        lines=[item["line"], item["summary_line"]],
        stop="end_turn",
        kind="compact",
    )
    renderer = Renderer(assets)
    row = renderer.render(req, history, {n: tag})
    row["tools"] = loads(row["tools"])
    row["provenance"] = dict(
        item=rec["id"],
        source=rec["source_key"],
        clip=rec["lwm_clip_id"],
        video=rec["video"],
        origins=rec["origins"],
        split=rec["split"],
        session=rec["session_id"],
        transcript=item["transcript"],
        agent=item["agent"],
        compact_index=item["window"],
        request_exchange=eid,
        targets=renderer.targets,
        compact_call=item,
    )
    return row


def extract(args):
    original, dest, rec, ids, retry = args
    batch = original.parent
    key = rec["id"]
    work = dest / ".build" / "compact"
    report = work / (key + ".json")
    if report.exists() and not retry:
        return loads(report.read_bytes())
    receipt = loads((original / ".build" / "receipts" / (key + ".json")).read_bytes())
    if not receipt["stats"].get("compact"):
        data = dict(id=key, items=[])
        atomic(report, dump(data) + "\n")
        return data
    cap = Capture(batch, rec)
    try:
        if ids is None:
            used = {
                q["exchange"]
                for v in receipt["rows"]
                for q in loads((original / "raw" / (v["id"] + ".json")).read_bytes())["provenance"][
                    "targets"
                ]
            }
            ids = list(candidate_ids(cap, used))
        matches = recover(rec, cap, batch, ids)
        if len(matches) != receipt["stats"]["compact"]:
            raise ValueError("boundary count mismatch " + key)
        for i, item in enumerate(matches):
            if item["status"] != "matched":
                continue
            row = compact_row(rec, cap, item, dest / "training/assets/image")
            rid = f"{key}-w{item['window']:03d}-compact{i:04d}"
            row["provenance"]["id"] = rid
            atomic(work / "rows" / (rid + ".json"), dump(row) + "\n")
            item["id"] = rid
        data = dict(id=key, items=matches)
        atomic(report, dump(data) + "\n")
        return data
    finally:
        cap.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("original", type=Path)
    p.add_argument("dest", type=Path)
    p.add_argument("--candidates", type=Path, help="optional cached exchange IDs")
    p.add_argument("--retry", type=Path)
    p.add_argument("--workers", type=int, default=8)
    a = p.parse_args()
    os.umask(0o077)
    src = a.original.resolve()
    dest = a.dest.resolve()
    if src == dest:
        raise ValueError("select a new export directory")
    ids = (
        {r["id"]: [z[0] for z in r["items"]] for r in map(loads, a.candidates.open("rb"))}
        if a.candidates
        else {}
    )
    retry = set(a.retry.read_text().split()) if a.retry else set()
    jobs = [
        (src, dest, r, ids.get(r["id"]), bool(retry))
        for r in map(loads, (src / ".build/sources.jsonl").open("rb"))
        if not retry or r["id"] in retry
    ]
    totals = collections.Counter()
    with mp.get_context("fork").Pool(a.workers, maxtasksperchild=50) as pool:
        for n, r in enumerate(pool.imap_unordered(extract, jobs), 1):
            totals.update(x["status"] for x in r["items"])
            if n % 200 == 0 or n == len(jobs):
                print("matched", n, len(jobs), dict(totals), flush=True)


if __name__ == "__main__":
    main()
