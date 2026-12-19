"""Inspect all catalogued MP4 video tracks in place without expanding the TARs."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from fractions import Fraction
import io
from itertools import groupby
import json
from pathlib import Path
import sqlite3
import tarfile

import av


def inspect_video(data, frames, training):
    with av.open(io.BytesIO(data), format="mp4", mode="r") as movie:
        video = movie.streams.video[0]
        rate = training["fps"]
        pts = sorted(pkt.pts for pkt in movie.demux(video) if pkt.pts is not None)
        unit = Fraction(video.time_base)
        expected = (training["width"], training["height"], rate, frames)
        actual = (video.width, video.height, video.average_rate, video.frames)
        if (actual != expected or frames not in training["frame_counts"]
                or video.duration is None or unit * video.duration * rate != frames):
            raise ValueError(f"unexpected video track: {actual}, duration ticks {video.duration}")
        if len(pts) != frames or any(
                (tick - pts[0]) * unit.numerator * rate != i * unit.denominator
                for i, tick in enumerate(pts)):
            raise ValueError("sample count or timestamps differ from catalog")
        return video.codec_context.name


def inspect_pack(job):
    root, remote, entries, training = job
    path = root / remote
    counts = Counter()
    failures = []
    with path.open("rb") as f:
        with tarfile.open(fileobj=f, mode="r:") as tar:
            members = {m.offset_data: m for m in tar if m.isfile()}
        for clip, offset, size, frames in entries:
            try:
                member = members[offset]
                if member.size != size:
                    raise ValueError("member length differs from catalog")
                if Path(member.name).stem != clip:
                    counts["renamed"] += 1
                f.seek(offset)
                data = f.read(size)
                if len(data) != size:
                    raise ValueError("incomplete member")
                codec = inspect_video(data, frames, training)
                counts[codec] += 1
                counts["checked"] += 1
            except Exception as exc:
                failures.append([clip, type(exc).__name__, str(exc)[:140]])
    return dict(remote=remote, active=len(entries), members=len(members),
                counts=counts, failures=failures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--prior", type=Path, help="Previous successful shard checks for this snapshot")
    args = parser.parse_args()
    root = args.snapshot.resolve()
    index = json.loads((root / "metadata/catalog.json").read_bytes())
    db_uri = (root / "catalog.sqlite").as_uri() + "?immutable=1"
    checked = {}
    if args.prior:
        with args.prior.open() as stream:
            for line in stream:
                if not line.endswith("\n"):
                    break
                r = json.loads(line)
                if r["version"] != index["version"]:
                    raise ValueError("wrong snapshot for the previous report")
                if not r["failures"]:
                    checked[r["remote"]] = r
    jobs = []
    pending = 0
    with closing(sqlite3.connect(db_uri, uri=True)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        query = "SELECT remote,clip_id,byte_offset,bytes,frames FROM videos ORDER BY remote,byte_offset"
        for remote, group in groupby(db.execute(query), key=lambda row: row[0]):
            path = root / remote
            if not path.resolve().is_relative_to(root):
                raise ValueError("invalid remote path")
            if not path.is_file():
                pending += 1
            elif remote in checked:
                print(json.dumps(checked[remote]), flush=True)
            else:
                jobs.append((root, remote, [row[1:] for row in group], index["training"]))
    problems = 0
    with ProcessPoolExecutor(args.workers) as pool:
        for result in pool.map(inspect_pack, jobs):
            result["version"] = index["version"]
            print(json.dumps(result), flush=True)
            problems += len(result["failures"])
    if problems:
        raise SystemExit(1)
    if pending:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
