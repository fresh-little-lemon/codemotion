"""Bridge only already-running rolling capture containers during the v8c cutover."""
from pathlib import Path
from contextlib import closing
import hashlib
import sqlite3
import time
import os

base = Path(__file__).resolve().parents[2] / "data/deepseek-v41-flash-1214/v8b"
while True:
    active = 0
    for host in ("h4", "h5"):
        root = base / host / "claude_code/deepseek-v4.1-flash"
        for item in (root / "capture-stage").glob("v8b_*"):
            trace = root / "trace" / item.name
            if not (trace/"log"/(item.name+".exit")).exists():
                active += 1
            for d in trace.glob("*.wire/*"):
                if not d.is_dir() or d.is_symlink():
                    continue
                target = root / "capture-stage" / d.relative_to(root / "trace")
                target.mkdir(parents=True, exist_ok=True)
                for f in d.glob("*.bin"):
                    try:
                        if not f.is_symlink():
                            os.link(f, target / f.name)
                    except (FileExistsError, FileNotFoundError):
                        pass
            db = root / "wire-store" / (item.name+".sqlite")
            if not db.is_file():
                continue
            try:
                with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True,timeout=1)) as con:
                    for link in item.glob("*.wire/*/*.bin"):
                        if link.is_symlink() or link.stat().st_nlink > 1:
                            continue
                        row = con.execute("SELECT sha FROM files WHERE path=?", (str(link.relative_to(item)),)).fetchone()
                        if row and hashlib.sha256(link.read_bytes()).hexdigest() == row[0]:
                            link.unlink(missing_ok=True)
            except (FileNotFoundError, sqlite3.OperationalError):
                continue
    if not active:
        break
    time.sleep(4)
