"""Pack, independently restore and compare a finished H4 run. No agent or model calls."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import time

from run import CLIENT_NAMES, DATA, MODEL, ident, recording_client
from verify import check, rows
from archive import pack
import wire

BASE = DATA / "harnesses"


def tree(base, cli):
    """Path, type, mode, size and hard-link groups, without traversing symlinks."""
    entries, first = {}, {}
    for path in sorted([base / cli, base / (cli + ".log"), *(base / cli).rglob("*")]):
        if not path.exists() and not path.is_symlink():
            continue
        name = path.relative_to(base).as_posix()
        st = path.lstat()
        mode = stat.S_IMODE(st.st_mode)
        if stat.S_ISLNK(st.st_mode):
            entries[name] = ("link", mode, os.readlink(path))
        elif stat.S_ISDIR(st.st_mode):
            entries[name] = ("directory", mode, None)
        elif stat.S_ISREG(st.st_mode):
            origin = first.setdefault((st.st_dev, st.st_ino), name)
            entries[name] = ("file", mode, st.st_size) if origin == name else ("alias", mode, origin)
        else:
            raise ValueError(f"non-archivable path or still-active socket {name}")
    return entries


def compare(source, restored, cli, originals):
    actual = tree(restored, cli)
    if originals != actual:
        first = next(name for name in sorted(set(originals) | set(actual))
                     if originals.get(name) != actual.get(name))
        raise ValueError(f"tree mismatch {first}: {originals.get(first)} != {actual.get(first)}")
    files = links = aliases = raw = workspace = 0
    for name, (kind, _, size) in originals.items():
        if kind == "link":
            links += 1
        elif kind == "alias":
            aliases += 1
        elif kind == "file":
            files += 1
            raw += size
            if "/workspace/" in name:
                workspace += size
            with (source / name).open("rb") as a, (restored / name).open("rb") as b:
                while block := a.read(1024 * 1024):
                    if b.read(len(block)) != block:
                        raise ValueError(f"byte mismatch {name}")
                if b.read(1):
                    raise ValueError(f"restored file has extra bytes {name}")
    return dict(tree_entries=len(originals), files_compared=files, symlinks=links,
                additional_hardlinks=aliases, raw_unique_bytes=raw, workspace_unique_bytes=workspace,
                same_paths_and_modes=True, identical_bytes=True)


def db_summary(db_path):
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
        count, raw = db.execute("SELECT count(*),coalesce(sum(size),0) FROM files").fetchone()
        gaps = db.execute("SELECT count(*) FROM gaps").fetchone()[0]
        if gaps:
            raise ValueError(f"{db_path} has {gaps} gaps")
        return dict(files=count, raw_bytes=raw, database_bytes=db_path.stat().st_size, gaps=gaps)


def stage(source, cli, temporary):
    root = source / cli / MODEL
    traces = sorted((root / "trace").iterdir())
    for trace in traces:
        state = list(rows(trace / "log/status.jsonl"))[-1]
        if state["event"] not in {"delivered", "failed", "expected_rejection", "fixture_ok"}:
            raise ValueError(f"unfinished task {trace.name}")
    output = temporary / "payload"
    output.mkdir()
    paths = [source / cli]
    if (source / (cli + ".log")).is_file():
        paths.append(source / (cli + ".log"))
    subprocess.run(["cp", "-a", "--reflink=auto", *paths, output], check=True)
    work = output / cli / MODEL
    # If the live scheduler already packed the bodies, preserve that original
    # database verbatim. Otherwise include a temporary database for expansion.
    raw = not (root / "wire-store").exists()
    index = dict(cli=cli, raw=raw, modes={})
    stats = {}
    if raw:
        for trace in traces:
            work_trace = work / "trace" / trace.name
            index["modes"][trace.name] = {
                f.relative_to(work_trace).as_posix(): stat.S_IMODE(f.stat().st_mode)
                for f in work_trace.rglob("*.bin") if f.is_file() and not f.is_symlink()}
            pack(work_trace)
    for db_path in (work / "wire-store").glob("*.sqlite"):
        stats[db_path.stem] = db_summary(db_path)
    if raw:
        (work / "wire-store").rename(temporary / "bodies")
    (temporary / "index.json").write_text(json.dumps(index) + "\n")
    return stats


@contextmanager
def expand(package: Path, cli: str, scratch: Path):
    """Expand a bundle created by this utility into its original on-disk layout."""
    with tempfile.TemporaryDirectory(dir=scratch, prefix=".read-") as directory:
        temp = Path(directory)
        subprocess.run(["tar", "--zstd", "--no-same-owner", "-xpf", package, "-C", temp], check=True)
        payload = temp / "payload"
        index = json.loads((temp / "index.json").read_text())
        if cli != index["cli"]:
            raise ValueError("unexpected client in bundle")
        if index["raw"]:
            for path in sorted((temp / "bodies").glob("*.sqlite")):
                trace = payload / cli / MODEL / "trace" / path.stem
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    for (name,) in db.execute("SELECT path FROM files"):
                        target = trace / name
                        if target.resolve() != target or not target.is_relative_to(trace):
                            raise ValueError(name)
                        with target.open("xb") as fp:
                            fp.write(wire.read(db, name))
                        target.chmod(index["modes"][path.stem][name])
        yield payload


def create(run, cli, output):
    source = BASE / run
    package = output / (cli + ".tar.zst")
    if package.exists():
        raise FileExistsError(package)
    original = tree(source, cli)
    started = time.time()
    print(f"{cli} staging {len(original)} paths", flush=True)
    with tempfile.TemporaryDirectory(dir=output, prefix=".write-") as directory:
        temporary = Path(directory)
        stats = stage(source, cli, temporary)
        partial = output / f"{cli}.partial.tar.zst"
        subprocess.run(["tar", "--zstd", "--sort=name", "--numeric-owner",
                        "-cf", partial, "-C", temporary, "."], check=True)
    print(f"{cli} restoring {partial.stat().st_size} bytes and comparing", flush=True)
    with expand(partial, cli, output) as restored:
        result = compare(source, restored, cli, original)
        jobs = [check(t) for t in sorted((restored / cli / MODEL / "trace").iterdir())]
    result.update(cli=cli, run=run, jobs=jobs, wire=stats, started=started, finished=time.time(),
                  archive_bytes=partial.stat().st_size)
    result["full_ratio"] = round(result["raw_unique_bytes"] / result["archive_bytes"], 3)
    result["wire_ratio"] = round(sum(s["raw_bytes"] for s in stats.values()) /
                                 sum(s["database_bytes"] for s in stats.values()), 3)
    partial.rename(package)
    (output / (cli + ".json")).write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "restore"])
    parser.add_argument("run", type=ident, help="source run for create, archive directory for restore")
    parser.add_argument("output", type=ident, help="new directory under data/.../harnesses")
    parser.add_argument("--scaffold", required=True, choices=CLIENT_NAMES)
    args = parser.parse_args()
    cli = recording_client(BASE / args.run, args.scaffold, package=args.action == "restore")
    dest = BASE / args.output
    dest.mkdir(exist_ok=True)
    if args.action == "create":
        create(args.run, cli, dest)
    else:
        if (dest / cli).exists() or (dest / (cli + ".log")).exists():
            parser.error("restore destination already exists")
        with expand(BASE / args.run / (cli + ".tar.zst"), cli, dest) as restored:
            for member in restored.iterdir():
                member.rename(dest / member.name)


if __name__ == "__main__":
    main()
