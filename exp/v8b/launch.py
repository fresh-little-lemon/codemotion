import subprocess as sp, os, json, sys
from pathlib import Path

p = Path("/data/data1/lwm_workspace/gsy/codemotion/exp/v8b")
h = sys.argv[1]
assert "PASS" in (p / (h + ".log")).read_text()
cfg = p / (h + ".json")
assert cfg.exists()
if h == "h5":
    local = Path.home() / ".local/state/codemotion/v8b/h5"
    local.mkdir(parents=True, exist_ok=True)
    os.environ["CODEMOTION_STATE_DIR"] = str(local)
with (p / (h + "-batch.log")).open("a") as l:
    proc = sp.Popen(
        ["python3", "-Bu", "-m", "whitebox_orchestrator", "--config", str(cfg)],
        cwd=p.parent / "v8a",
        stdin=sp.DEVNULL,
        stdout=l,
        stderr=l,
        start_new_session=True,
    )
    print(proc.pid)
