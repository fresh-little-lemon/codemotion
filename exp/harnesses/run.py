"""One isolated native session using a whole video from a CodeMotion manifest."""
from __future__ import annotations

import argparse
import contextlib
import http.server
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import traceback

HERE = Path(__file__).resolve().parent
V8C = HERE.parent / "v8c"
DATA = HERE.parents[1] / "data" / "deepseek-v41-flash-1214"
sys.path.extend([str(V8C), str(V8C.parent / "v8d")])

from context_limits import limits
from capture import capture
from drivers import DRIVERS, ProtocolError
from profiles import GOAL_MODE, HOME, MODEL, PROJECT, SKILL_HOME, configure

ENDPOINT = "http://127.0.0.1:18105"


@contextlib.contextmanager
def offline():
    """A terminal error from a disposable fixture, to inspect native requests before real inference."""
    class Fault(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            data = b'{"type":"error","error":{"type":"invalid_request_error","message":"codemotion-offline-probe"}}'
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fault) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port)
        finally:
            server.shutdown()
            thread.join()


def ident(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
        raise ValueError(f"invalid name: {value}")
    return value


class Job:
    def __init__(self, args, item):
        self.cli, self.mode = args.cli, args.mode
        self.limits = limits(args.context)
        self.session = None
        self.item = item
        self.id = ident(item["id"])
        self.root = DATA / "harnesses" / args.run / self.cli / MODEL
        self.ws = self.root / "workspace" / self.id
        self.trace = self.root / "trace" / self.id
        self.trace_file = self.trace / (self.id + ".jsonl")
        self.logs = self.trace / "log"
        self.goal_file = self.root / "goal" / (self.id + ".txt")
        self.video = Path(item["video"]).resolve(strict=True)
        if float(item["clip_start"]) or abs(float(item["duration_s"]) - float(item["clip_seconds"])) >= 0.001:
            raise ValueError("use a whole input clip (including all frames)")
        self.clip = PROJECT + "/input/" + self.id + ".mp4"
        self.image = "codemotion:harness-" + self.cli
        self.image_id = subprocess.check_output(["docker", "image", "inspect", self.image,
                                                "--format", "{{.Id}}"], text=True).strip()
        self.name = "cm-" + self.cli + "-" + args.run + "-" + self.id
        self.run_id = args.run
        self.resume = getattr(args, "resume", False)

    def note(self, event, **fields):
        record = dict(time=time.time(), event=event, cli=self.cli, item=self.id,
                      session=self.session, **fields)
        line = json.dumps(record, ensure_ascii=False)
        with (self.logs / "status.jsonl").open("a") as fp:
            fp.write(line + "\n")
        print(line, flush=True)

    def bind(self, session, path=None):
        if self.session and self.session != session:
            raise ProtocolError("native session changed on resume")
        self.session = session
        self.note("session", path=path)

    def prepare(self):
        self.results = self.ws / "project" / "results"
        if not self.resume:
            self.ws.mkdir(parents=True)
            (self.ws / "project" / "input").mkdir(parents=True)
            self.logs.mkdir(parents=True)
            self.goal_file.parent.mkdir(parents=True, exist_ok=True)
            self.results.mkdir()
        self.env = dict(HOME=HOME, TINI_KILL_PROCESS_GROUP="1", WHITEBOX_REFERENCE_CLIP=self.clip,
                        WHITEBOX_RESULTS_DIR=PROJECT + "/results", WHITEBOX_SCENE_DIR=PROJECT + "/scene",
                        WHITEBOX_DURATION_TOLERANCE_S="1", WHITEBOX_CPUS="6", FFMPEG_THREADS="6",
                        **configure(self.cli, self.ws, self.limits, resume=self.resume))
        for key in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            self.env[key] = self.env[key.upper()] = "127.0.0.1,localhost" if key == "no_proxy" else ""
        if self.resume:
            self.objective = self.goal_file.read_text()
            self.note("resume", mode=self.mode, image=self.image_id)
            return
        skill = HOME + "/" + SKILL_HOME[self.cli] + "/skills/media2threejs/SKILL.md"
        template = (V8C / "goal.txt").read_text().replace("/home/node/.claude/skills/media2threejs/SKILL.md", skill)
        self.objective = template.format(**self.item, results=self.env["WHITEBOX_RESULTS_DIR"], clip=self.clip)
        if self.mode == "probe":
            self.objective = (
                f"Load media2threejs from {skill} using your skill tool if available. "
                f"Use ffmpeg to extract the first frame of {self.clip} into frame.png, view it using your image tool, "
                "and write evidence.txt with the skill's video route filename, the clip's frame count from ffprobe "
                "and two visible objects. Do not build the scene. Mark the goal complete once you verify evidence.txt."
            )
        self.goal_file.write_text(self.objective)
        meta = dict(item=self.item, image=self.image, image_id=self.image_id, cli=self.cli, mode=self.mode,
                    model=MODEL, limits=vars(self.limits), goal_mode=GOAL_MODE[self.cli], skill=skill,
                    run=self.run_id, started=time.time())
        (self.logs / "run.json").write_text(json.dumps(meta, indent=2) + "\n")
        self.note("start", mode=self.mode, image=self.image_id, chars=len(self.objective))

    def restore(self):
        from verify import native_session
        meta = json.loads((self.logs / "run.json").read_text())
        if (meta["mode"], meta["item"], meta["limits"]) != (self.mode, self.item, vars(self.limits)):
            raise ValueError("use the original mode, item and limits for --resume")
        # The tag may have been upgraded while this session was running.
        self.image_id = meta["image_id"]
        subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", self.image_id],
                       check=True, stdout=subprocess.DEVNULL)
        last = json.loads((self.logs / "status.jsonl").read_text().splitlines()[-1])
        if not last["session"] or last["event"] not in {"failed", "expected_rejection"}:
            raise ValueError("--resume requires a stopped unsuccessful session")
        self.session = last["session"]
        native_session(self.cli, self.ws, self.session)

    def command(self, *args):
        mount = ["-v", f"{self.ws}:{HOME}", "-v", f"{self.video}:{self.clip}:ro",
                 "-v", f"{self.goal_file}:/goal.txt:ro", "-v", f"{HERE / 'relay.py'}:/relay.py:ro",
                 "-v", f"{self.sock}:/run/whitebox.sock:ro"]
        env = [s for k, v in self.env.items() for s in ("-e", f"{k}={v}")]
        return ["docker", "run", "--pull", "never", "--rm", "-i", "--init", "--runtime=runc",
                "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--name", self.name, "--label", "codemotion.harness=" + self.cli,
                "--user", f"{os.getuid()}:{os.getgid()}", "--shm-size", "2g", "--cpus", "6",
                "--workdir", PROJECT, *env, *mount, "--entrypoint", "python3", self.image_id,
                "-B", "/relay.py", *args]

    def validate(self):
        if self.mode == "probe":
            path = self.ws / "project" / "evidence.txt"
            ok = path.is_file() and str(self.item["frames"]) in path.read_text()
            return dict(ok=ok, problems=[] if ok else ["missing evidence.txt or incorrect frame count"])
        video = self.results / "whitebox.mp4"
        if not video.is_file() or video.is_symlink():
            return dict(ok=False, problems=["Deliver the rendered regular file results/whitebox.mp4."])
        run = subprocess.run(self.command("python3", "-m", "whitebox_runtime.deliverable_validation",
                                         PROJECT + "/results/whitebox.mp4"), capture_output=True, text=True)
        if run.returncode not in {0, 1} or not run.stdout.strip():
            raise RuntimeError("video validation failed: " + run.stderr[-1000:])
        result = json.loads(run.stdout)
        if result["ok"]:
            output = self.root / "whitebox" / (self.id + ".mp4")
            output.parent.mkdir(exist_ok=True)
            os.link(video, output)
        return result

    def run(self):
        self.prepare()
        with offline() if self.mode == "offline" else contextlib.nullcontext(ENDPOINT) as endpoint:
            with capture(self.cli, self.trace_file, endpoint, self.limits.output) as self.sock:
                objective = self.objective
                while True:
                    DRIVERS[self.cli](self, objective)
                    if self.mode == "offline":
                        raise RuntimeError("the offline upstream is expected to reject requests")
                    validation = self.validate()
                    self.note("validation", **validation)
                    if validation["ok"]:
                        return
                    objective = ("Continue the same goal from /goal.txt. Fix the failed delivery check and verify again. "
                                 + " ".join(validation["problems"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cli", choices=DRIVERS)
    parser.add_argument("--run", type=ident, required=True)
    parser.add_argument("--mode", choices=["offline", "probe", "whitebox"], default="whitebox")
    parser.add_argument("--items", type=Path, default=DATA / "v8d/h4/items.jsonl")
    parser.add_argument("--row", type=int, default=1, help="one-based row in the H4 manifest")
    parser.add_argument("--context", type=int, default=262144)
    parser.add_argument("--resume", action="store_true", help="adopt the exact failed native session")
    args = parser.parse_args()
    with args.items.open() as fp:
        item = json.loads(next(line for i, line in enumerate(fp, 1) if i == args.row))
    job = Job(args, item)
    if args.resume:
        job.restore()
    elif job.ws.exists() or job.logs.exists():
        parser.error("run already exists, choose a new --run to preserve its evidence")
    try:
        job.run()
    except BaseException as exc:
        if job.logs.is_dir():
            with (job.logs / "failure.log").open("a") as log:
                log.write(traceback.format_exc())
            if args.mode == "offline" and isinstance(exc, ProtocolError) and job.trace_file.is_file():
                from verify import check
                job.note("expected_rejection", error=str(exc)[:1000])
                report = check(job.trace)
                print(json.dumps(report), flush=True)
                return
            job.note("failed", error=str(exc)[:1000])
        raise
    job.note("delivered")


if __name__ == "__main__":
    main()
