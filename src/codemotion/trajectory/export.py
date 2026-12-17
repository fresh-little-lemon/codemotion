"""Export full answered windows before each compact and the session tail."""

import argparse
import collections
import json
import multiprocessing as mp
import os
import time
import traceback
from pathlib import Path

from .capture import Capture, loads
from .swift import Renderer, dump
from .transcript import blocks, lineage, streams, windows, workflow_parents


def same_assistant(a, b):
    if a == b:
        return True

    def sig(parts):
        return [
            (t.get("type"), t.get("id"), t.get("name"), t.get("text"), t.get("thinking")) for t in parts
        ]

    return sig(a) == sig(b) and any(x.get("id") or x.get("text") or x.get("thinking") for x in a)


def assemble(cap, chain, stats):
    last = chain[-1]
    info = last.captured or cap.exchange(last.rid)
    if not info or info[0] in cap.gaps:
        raise ValueError("missing_final_request")
    eid = info[0]
    req = cap.request(eid)
    history = req.pop("messages")
    if len(history) != last.offset:
        raise ValueError("history_length")
    answer = cap.response(eid)
    if answer["id"] != last.mid:
        raise ValueError("last_response_id")
    history.append(dict(role="assistant", content=answer["content"]))
    targets = {}
    for c in chain:
        i = c.offset
        if i >= len(history) or history[i]["role"] != "assistant":
            raise ValueError("assistant_position")
        parts = blocks(history[i]["content"])
        ex = c.captured or cap.exchange(c.rid)
        if not same_assistant(c.parts(), parts):
            if not ex or ex[0] in cap.gaps:
                raise ValueError("assistant_mismatch")
            raw = cap.response(ex[0])
            if raw["id"] != c.mid:
                raise ValueError("different_response")
            if not same_assistant(raw["content"], parts):
                raise ValueError("assistant_rewrite")
            stats["wire_verified"] += 1
        if c.stop not in ("tool_use", "end_turn", "stop_sequence"):
            stats["masked_stop"] += 1
            continue
        if not ex or ex[0] in cap.gaps:
            stats["restored_history"] += 1
        targets[i] = dict(
            ref=c.ref, message=c.mid, exchange=ex[0] if ex else None, lines=c.lines, stop=c.stop
        )
    return req, history, targets, eid


def segment(cap, chain, stats, assets, issues):
    # A truncated tool JSON is not a supervision target. Its input still
    # carries the complete prior turns. Avoid recursively bisecting inside
    # an older prefix whose wire bodies were already rotated.
    while chain and chain[-1].stop == "max_tokens":
        stats["masked_stop"] += 1
        chain = chain[:-1]
    if not chain:
        return
    try:
        req, hist, tgt, eid = assemble(cap, chain, stats)
        renderer = Renderer(assets)
        row = renderer.render(req, hist, tgt)
        if row:
            yield row, renderer.targets, eid, chain[0].role
        else:
            stats["no_target"] += 1
    except (KeyError, ValueError, TypeError, IndexError) as e:
        reason = str(e)[:55] if type(e) is ValueError else type(e).__name__
        if len(chain) > 1 and reason not in {
            "missing_final_request",
            "no_message_stop",
            "JSONDecodeError",
        }:
            n = len(chain) // 2
            yield from segment(cap, chain[:n], stats, assets, issues)
            yield from segment(cap, chain[n:], stats, assets, issues)
        elif len(chain) > 1:
            yield from segment(cap, chain[:-1], stats, assets, issues)
            issues.append(dict(ref=chain[-1].ref, reason=reason))
        else:
            issues.append(dict(ref=chain[0].ref, reason=reason))


def atomic(path, buf):
    path.parent.mkdir(parents=True, exist_ok=True)
    t = path.with_suffix(".tmp-" + str(os.getpid()))
    t.write_text(buf, encoding="utf-8")
    os.replace(t, path)


def export_job(item):
    batch, rec, force = item
    stats = collections.Counter()
    key = rec["id"]
    out = batch / "ms-swift-sft"
    raw = out / "raw"
    dest = out / ".build" / "receipts" / (key + ".json")
    if dest.is_file() and not force:
        saved = loads(dest.read_bytes())
        if not saved.get("issues") and saved.get("rows"):
            return key, saved["stats"], []
    cap = Capture(batch, rec)
    results = []
    issues = []
    seen = set()
    try:
        main = batch / rec["transcript"]
        parents = None
        for path, actor in streams(main):
            if path.parent.parent.name == "workflows" and parents is None:
                parents = workflow_parents(main)
            delegation = lineage(path, parents) if actor != "main" else {}
            counter = {}
            for window, chain, counter in windows(path, actor, cap, issues):
                for row, tgt, eid, branch in segment(
                    cap, chain, stats, out / "training/assets/image", issues
                ):
                    refs = {(branch, t["ref"]) for t in tgt}
                    if refs & seen or len(refs) != len(tgt):
                        raise ValueError("duplicate_supervision")
                    seen.update(refs)
                    rid = f"{key}-w{window:03d}-{len(results):04d}"
                    prov = dict(
                        id=rid,
                        item=key,
                        source=rec["source_key"],
                        clip=rec["lwm_clip_id"],
                        video=rec["video"],
                        origins=rec["origins"],
                        split=rec["split"],
                        session=rec["session_id"],
                        transcript=str(path.relative_to(batch)),
                        agent=branch,
                        compact_index=window,
                        request_exchange=eid,
                        targets=tgt,
                        **delegation,
                    )
                    # Keep the inspectable form of tools in raw, serialize for the Swift loader.
                    data = {**row, "tools": json.loads(row["tools"]), "provenance": prov}
                    atomic(raw / (rid + ".json"), json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                    results.append(
                        dict(
                            id=rid,
                            window=window,
                            agent=branch,
                            targets=len(tgt),
                            images=len(row["images"]),
                        )
                    )
                    stats["images"] += len(row["images"])
                    stats["windows"] += 1
                    stats["targets"] += len(tgt)
                    stats["subagent_rows"] += branch != "main"
            stats.update(counter)
        if not results:
            issues.append(dict(reason="no_outputs"))
        stats["issues"] = len(issues)
        receipt = dict(id=key, split=rec["split"], rows=results, issues=issues, stats=dict(stats))
        atomic(dest, dump(receipt) + "\n")
        return key, dict(stats), issues
    finally:
        cap.close()


def run(item):
    try:
        return export_job(item)
    except Exception as exc:
        return (
            item[1]["id"],
            {"exception": 1},
            [
                dict(
                    reason=type(exc).__name__,
                    location=[
                        (Path(q.filename).name, q.lineno)
                        for q in traceback.extract_tb(exc.__traceback__)[-3:]
                    ],
                )
            ],
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("batch", type=Path)
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--sample", type=int, help="for parser or template smoke checks only")
    ap.add_argument("--only", type=Path, help="explicit list of jobs to repair")
    a = ap.parse_args()
    os.umask(0o077)
    batch = a.batch.resolve()
    items = list(map(loads, (batch / "ms-swift-sft/.build/sources.jsonl").read_bytes().splitlines()))
    if a.only:
        ids = set(a.only.read_text().splitlines())
        items = [r for r in items if r["id"] in ids]
    if a.sample:
        items = items[: a.sample]
    t0 = time.monotonic()
    counts = collections.Counter()
    errors = 0
    with mp.get_context("fork").Pool(a.workers, maxtasksperchild=40) as workers:
        for n, (key, stats, issues) in enumerate(
            workers.imap_unordered(run, ((batch, r, a.force) for r in items)), 1
        ):
            counts.update(stats)
            if issues:
                errors += 1
                print("issue", key, len(issues), issues[:2], flush=True)
            if n % 50 == 0 or n == len(items):
                print(
                    "exported",
                    n,
                    "of",
                    len(items),
                    "seconds",
                    round(time.monotonic() - t0, 1),
                    dict(counts),
                    flush=True,
                )

    if errors:
        raise SystemExit(f"{errors} sessions require review before publishing")


if __name__ == "__main__":
    main()
