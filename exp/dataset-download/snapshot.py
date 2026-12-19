"""Fetch a pinned lab-video-curated snapshot, including unreferenced and historical files."""
from __future__ import annotations

import argparse
import concurrent.futures as cf
from contextlib import closing
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time

REPO = "Lab-World-Model/lab-video-curated"
ROOT = Path(__file__).resolve().parents[2]


def load(path):
    return json.loads(path.read_bytes())


def atomic(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def snapshot(api, rev, dest, work, workers):
    def listing(version):
        files = api.list_repo_files(REPO, "dataset", revision=version, recursive=True)
        return [dict(path=x.path, bytes=x.size, sha256=x.sha256)
                for x in files if x.type not in ("tree", "directory")]

    def local(rel):
        file = dest / rel
        if not file.resolve().is_relative_to(dest) or file.is_symlink():
            raise ValueError(rel)
        return file

    def fetch(rec, revision):
        rel = rec["path"]
        final = local(rel)
        size = rec["bytes"]
        if final.is_file() and final.stat().st_size == size:
            return size
        for attempt in range(6):
            try:
                # Stage on the same filesystem. A completed file is published only once.
                path = api.download_file(
                    repo_id=REPO, repo_type="dataset", revision=revision,
                    file_path=rel, local_dir=work / "source", file_size=size,
                    expected_sha256=rec["sha256"])
                if path.stat().st_size != size:
                    raise ValueError("size mismatch")
                final.parent.mkdir(exist_ok=True, parents=True)
                path.chmod(0o644)
                path.replace(final)
                return size
            except Exception as e:
                print("RETRY", rel, type(e).__name__, attempt + 1, flush=True)
                if attempt == 5:
                    raise RuntimeError(f"failed {rel}") from None
                time.sleep(2 ** attempt)

    manifest = work / "repo.json"
    if not manifest.exists() and any(dest.iterdir()):
        raise ValueError("choose a fresh timestamp for a new snapshot")
    if not manifest.exists():
        atomic(manifest, {"revision": rev, "rows": listing(rev)})
    tree = load(manifest)
    if tree["revision"] != rev:
        raise ValueError("snapshot revision changed")
    bypath = {r["path"]: r for r in tree["rows"]}
    if len(bypath) != len(tree["rows"]):
        raise ValueError("duplicate path in remote tree")
    total = sum(r["bytes"] for r in bypath.values())
    missing = sum(r["bytes"] for k, r in bypath.items() if not local(k).exists())
    if missing > shutil.disk_usage(dest).free:
        raise RuntimeError("insufficient space")
    print("INDEX", rev, len(bypath), total, flush=True)
    for k in ("README.md", "metadata/catalog.json", "metadata/manifest.json"):
        fetch(bypath[k], rev)
    catalog = load(dest / "metadata/catalog.json")
    media = catalog["media_revision"]
    proof = catalog["database"]
    if proof["repo"] != REPO:
        raise ValueError("unexpected media repository")
    index_path = proof["remote"]
    if bypath[index_path]["sha256"] != proof["sha256"]:
        raise ValueError("snapshot and catalog disagree")
    fetch(bypath[index_path], rev)
    idx = dest / "catalog.sqlite"
    if not idx.exists():
        tmp = work / "index.part"
        with tmp.open("wb") as f:
            subprocess.run(["zstd", "-qdc", str(local(index_path))], check=True, stdout=f)
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != proof["database_sha256"]:
            raise ValueError("catalog digest mismatch")
        tmp.replace(idx)
    with closing(sqlite3.connect(idx.as_uri() + "?mode=ro", uri=True)) as db:
        active = dict(db.execute("SELECT DISTINCT remote,pack_sha256 FROM videos"))
        counts = db.execute("SELECT variant,count(*),sum(bytes) FROM videos GROUP BY variant").fetchall()
    if not all(bypath[k]["sha256"] == digest for k, digest in active.items()):
        raise ValueError("referenced shards differ from the pinned tree")
    if active and media != rev:
        media_file = work / "media-files.json"
        if not media_file.exists():
            atomic(media_file, {r["path"]: [r["sha256"], r["bytes"]]
                                for r in listing(media) if r["path"].endswith(".tar")})
        m = load(media_file)
        if any(m.get(k) != [digest, bypath[k]["bytes"]] for k, digest in active.items()):
            raise ValueError("media revision does not match current catalog")
    print("CATALOG", catalog["version"], media, counts, flush=True)
    completed = 0
    done = 0
    errors = []
    began = time.time()
    worklist = sorted(bypath, key=lambda k: (
        k not in active, not k.startswith("selected/"), -bypath[k]["bytes"]))

    def record():
        state = dict(version=catalog["version"], revision=rev, media_revision=media,
                     files=len(bypath), total_bytes=total, completed=completed,
                     completed_bytes=done, started=began, updated=time.time(), errors=errors)
        atomic(work / "progress.json", state)
        print("PROGRESS", completed, len(bypath), done, total, len(errors), flush=True)

    record()
    with cf.ThreadPoolExecutor(workers) as pool:
        jobs = {pool.submit(fetch, bypath[k], media if k in active else rev): k for k in worklist}
        for job in cf.as_completed(jobs):
            try:
                done += job.result()
                completed += 1
            except Exception:
                errors.append(jobs[job])
            if (completed + len(errors)) % 10 == 0:
                record()
    record()
    if errors:
        raise RuntimeError("See progress.json for failed files. Rerun to resume")
    if done != total or any(local(k).stat().st_size != v["bytes"] for k, v in bypath.items()):
        raise RuntimeError("incomplete local snapshot")
    atomic(work / "complete.json", dict(
        version=catalog["version"], revision=rev, media_revision=media,
        files=completed, bytes=done, active_shards=len(active),
        media_records=sum(r[1] for r in counts), directory=str(dest),
    ))
    print("COMPLETE", completed, done, flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stamp", help="YYYYMMDDTHHMMSS+0800")
    ap.add_argument("revision", help="ModelScope commit containing the release catalog")
    ap.add_argument("--workers", type=int, default=12)
    args = ap.parse_args()
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}\+0800", args.stamp) or not re.fullmatch(
            r"[a-f0-9]{40}", args.revision):
        ap.error("invalid stamp or revision")
    logging.disable(logging.CRITICAL)
    os.environ["TQDM_DISABLE"] = "1"
    from modelscope_hub.api import HubApi

    work = Path(__file__).resolve().parent / "runs" / args.stamp
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = ROOT.parents[1] / "public/dataset" / ("lwm-video-curated-" + args.stamp)
    dest.mkdir(exist_ok=True)
    if dest.is_symlink() or dest.resolve() != dest:
        raise ValueError("expected a dedicated dataset directory")
    with (work / "fetch.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        api = HubApi(token=(ROOT / ".secrets/modelscope/token").read_text().strip())
        snapshot(api, args.revision, dest, work, args.workers)


if __name__ == "__main__":
    main()
