"""Check video, skill, tools, isolation and SwiftShader without contacting the model."""
from __future__ import annotations

import argparse
import json
import subprocess

from run import DATA, Job, add_client_selector, capture, ident, offline, select_client
from profiles import HOME, SKILL_HOME

CHECK = r"""
import json, os, socket, subprocess, sys
from pathlib import Path
from urllib.request import urlopen
from urllib.error import HTTPError
from playwright.sync_api import sync_playwright
from whitebox_runtime.render.browser import CHROMIUM_ARGS

clip = Path(os.environ["WHITEBOX_REFERENCE_CLIP"])
skill = Path(sys.argv[1]) / "media2threejs"
assert os.getuid() != 0 and not os.access(clip, os.W_OK)
assert not os.access(skill / "SKILL.md", os.W_OK)
assert (skill / "templates/vite-threejs/node_modules/three").is_dir()
assert not Path("/var/run/docker.sock").exists()
assert [name for _, name in socket.if_nameindex()] == ["lo"]
try:
    urlopen("http://127.0.0.1:9999/disallowed")
except HTTPError as e:
    assert e.code == 403
else:
    raise AssertionError("unexpected model relay route")
for cmd in (["whitebox-render", "--help"], ["python3", "/opt/lwm-kit/tools/precheck.py", "--help"]):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
video = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                   "-show_entries", "stream=width,height,nb_frames,avg_frame_rate", "-of", "json", str(clip)]))
with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=True, args=CHROMIUM_ARGS)
    page = browser.new_page()
    renderer = page.evaluate('''() => {
      const gl = document.createElement('canvas').getContext('webgl2');
      const ext = gl.getExtension('WEBGL_debug_renderer_info');
      return gl.getParameter(ext.UNMASKED_RENDERER_WEBGL);
    }''')
    browser.close()
print(json.dumps(dict(uid=os.getuid(), interfaces=["lo"], video=video["streams"][0],
                      webgl2=renderer, mount="read-only", unknown_route=403)))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_client_selector(parser)
    parser.add_argument("--run", required=True, type=ident)
    args = parser.parse_args()
    select_client(args, parser)
    args.mode = "environment"
    args.context = 262144
    with (DATA / "v8d/h4/items.jsonl").open() as f:
        job = Job(args, json.loads(next(f)))
    job.prepare()
    with offline() as endpoint, capture(job.cli, job.trace_file, endpoint, job.limits.output) as job.sock:
        skills = HOME + "/" + SKILL_HOME[job.cli] + "/skills"
        result = subprocess.check_output(job.command("python3", "-c", CHECK, skills), stdin=subprocess.DEVNULL)
        report = json.loads(result)
        assert int(report["video"]["nb_frames"]) == job.item["frames"]
        job.note("environment", **report)


if __name__ == "__main__":
    main()
