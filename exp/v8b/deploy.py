import json, sys, subprocess as sp, time, os
from pathlib import Path

host = sys.argv[1]
base = Path("/data/data1/lwm_workspace/public/env/deepinfer-runtime") / host
sys.path.insert(
    0, "/data/data1/lwm_workspace/gsy/deepseek-infra-opt/components/deepinfer-engine/src"
)
from deepinfer.control import service as s

cfg = s.load(base / "service.json")
state = Path(cfg["state_dir"])
old = s.cold.inspect(s.names(cfg)["client"])
assert old["Config"]["Labels"]["deepinfer.release.service"] == cfg["name"]
assert old["Config"]["Image"] == cfg["engine_image"]
nm = old["Name"][1:]
if old["State"]["Running"]:
    sp.run(["docker", "stop", "-t", "30", old["Id"]], check=True)
sp.run(["docker", "rename", old["Id"], nm + "_prior_" + old["Id"][:10]], check=True)
rec = json.load(open(state / "startup.json"))
body = s.payload(cfg, "client", rec["generation"], rec["containers"]["owner"])
body["Env"] = [
    e
    for e in body["Env"]
    if not e.startswith(("DEEPINFER_STALL_SECS=", "DEEPINFER_SELF_HEAL_STALL_TRIGGER_SECS="))
]
body["Env"] += ["DEEPINFER_STALL_SECS=120", "DEEPINFER_SELF_HEAL_STALL_TRIGGER_SECS=180"]
cid = s.cold.api("POST", "/containers/create?name=" + nm, body)["Id"]
s.cold.api("POST", "/containers/" + cid + "/start")
rec["containers"]["client"] = cid
rec["cgroups"]["client"] = str(s.cold.fence(s.cold.inspect(cid)))
s.cold.save(state / "startup.json", rec)
print(cid)
import requests

for i in range(300):
    try:
        if requests.get("http://127.0.0.1:9010/health", timeout=3).json().get("ready_ranks") == 8:
            break
    except requests.RequestException:
        pass
    time.sleep(3)
else:
    raise RuntimeError("not ready")
r = requests.post(
    "http://127.0.0.1:18105/v1/messages",
    headers={"x-api-key": "EMPTY", "anthropic-version": "2023-06-01"},
    json={
        "model": "deepseek-v4.1-flash",
        "messages": [{"role": "user", "content": "Please reply only OK"}],
        "max_tokens": 512,
    },
    timeout=300,
)
print(r.status_code, r.text[:400])
r.raise_for_status()
assert any(x.get("text") for x in r.json()["content"])
print("PASS")
