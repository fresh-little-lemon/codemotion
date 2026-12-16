"""Select complete journals and recoverable HTTP bodies for paired conversion."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3, json, sys
from fractions import Fraction

root = Path(sys.argv[1]).resolve(strict=True)
index = root / "training-index"


def inspect(row):
    trace = root / row["trace"]
    journal = Path(str(trace) + ".journal.jsonl")
    reasons = []
    if not journal.exists():
        return ["no_journal"], 0, 0
    starts = []
    events = Counter()
    for line in journal.open():
        j = json.loads(line)
        events[j["event"]] += 1
        if j["event"] == "exchange_start":
            starts.append(j["id"])
    ids = set()
    incomplete = 0
    with sqlite3.connect((root / row["capture"]).as_uri() + "?mode=ro", uri=True) as db:
        exchanges = {
            eid: (a, b, c)
            for eid, a, b, c in db.execute("select id,request,response,transfer from exchanges")
        }
        sizes = dict(db.execute("select path,size from files"))
        # The compressor commits the index and its chunk references together.
        backed = {
            p: n
            for p, n in db.execute(
                "select path,count(*) from spans join chunks using(key) group by path"
            )
        }
        for line in trace.open():
            event = json.loads(line)
            if event.get("record_type") != "exchange":
                continue
            eid = event["id"]
            if eid in ids:
                reasons.append("duplicate")
            ids.add(eid)
            if not event.get("response_complete"):
                incomplete += 1
            if eid not in exchanges:
                reasons.append("unindexed")
                continue
            for k, name in zip(
                ("request_body", "response_body", "request_transfer_body"), exchanges[eid]
            ):
                ref = event.get(k + "_file")
                if not ref and not name:
                    continue
                if not ref or not name or not ref.endswith("/" + name):
                    reasons.append("wrong_path")
                elif name not in sizes or sizes[name] != event[k + "_bytes"]:
                    reasons.append("wrong_size")
                elif sizes[name] and not backed.get(name):
                    reasons.append("missing_chunks")
        if db.execute(
            "select count(*) from spans left join chunks using(key) where chunks.key is null"
        ).fetchone()[0]:
            reasons.append("missing_chunk")
    db.close()
    if not ids or ids != set(starts) or len(starts) != len(ids) or ids != set(exchanges):
        reasons.append("exchange_set")
    if not (root / row["transcript"]).stat().st_size:
        reasons.append("no_transcript")
    if events["proxy_start"] != events["proxy_stop"]:
        reasons.append("proxy_lifecycle")
    return sorted(set(reasons)), len(ids), incomplete


def main():
    candidates = [
        r
        for r in map(json.loads, (index / "same-frame-count.jsonl").read_text().splitlines())
        if r["index_caught_up"]
        and r["known_capture_gaps"] == 0
        and r["capture"]
        and r["trace"]
        and r["transcript"]
    ]
    passed, review = [], []
    with ThreadPoolExecutor(4) as pool:
        for row, (reasons, n, partial) in zip(candidates, pool.map(inspect, candidates)):
            row.update(
                exchange_count=n,
                incomplete_responses=partial,
                trace_review=reasons,
                same_fps=Fraction(row["fps"]) == Fraction(row["whitebox_fps"]),
            )
            (review if reasons else passed).append(row)
    for name, rows in (("aligned-complete", passed), ("aligned-review", review)):
        with (index / (name + ".jsonl")).open("x") as out:
            for row in rows:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
    stats = dict(
        candidates=len(candidates),
        passed=len(passed),
        review=len(review),
        reasons=dict(Counter(k for row in review for k in row["trace_review"])),
        hosts=dict(Counter(row["host"] for row in passed)),
        frames=sum(row["frames"] for row in passed),
        same_fps=sum(row["same_fps"] for row in passed),
        duration_s=round(sum(row["clip_seconds"] for row in passed), 3),
        http_exchanges=sum(row["exchange_count"] for row in passed),
        transport_incomplete_samples=sum(bool(row["incomplete_responses"]) for row in passed),
    )
    (index / "trace-summary.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
