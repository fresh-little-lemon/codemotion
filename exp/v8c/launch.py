import os, sys, socket
from pathlib import Path
from whitebox_orchestrator.cli import main

p = Path(__file__).resolve().parent
h = {"gpu05-h05-3u-1a": "h4", "gpu06-h07-3u-1a": "h5"}[socket.gethostname().lower()]
if h == "h5":
    state = Path.home() / ".local/state/codemotion/v8b/h5"
    state.mkdir(parents=True, exist_ok=True)
    os.environ["CODEMOTION_STATE_DIR"] = str(state)
sys.exit(main(["--config", str(p / (h + ".json"))]))
