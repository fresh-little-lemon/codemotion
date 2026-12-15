from pathlib import Path
import time, os

base = Path(__file__).resolve().parents[2] / "data/deepseek-v41-flash-1214/v8b"
while True:
    for host in ("h4", "h5"):
        root = base / host / "claude_code/deepseek-v4.1-flash"
        for item in (root / "capture-stage").glob("v8b_*"):
            for d in (root / "trace" / item.name).glob("*.wire/*"):
                if not d.is_dir():
                    continue
                target = root / "capture-stage" / d.relative_to(root / "trace")
                target.mkdir(parents=True, exist_ok=True)
                for f in d.glob("*.bin"):
                    try:
                        os.link(f, target / f.name)
                    except (FileExistsError, FileNotFoundError):
                        pass
    time.sleep(3)
