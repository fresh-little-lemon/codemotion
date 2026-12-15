"""Command line of whitebox-render.

    whitebox-render [--fps RATE] [--width W --height H]   start a render in the background and return at once
    whitebox-render --wait [--timeout 540]               block up to N s: exit 0 = delivered, 1 = FAILED, 2 = still running
    whitebox-render --status                             print the status file

``run`` (foreground) and ``worker`` are internal: the first is what ``start`` detaches, the second renders one chunk.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

from .. import environment
from . import status
from .pipeline import RenderRequest, run_render
from .worker import ChunkJob, render_chunk

DEFAULT_FPS = None
DEFAULT_WAIT_TIMEOUT_S = 540.0
WAIT_POLL_S = 3.0
EXIT_OK, EXIT_FAILED, EXIT_RUNNING = 0, 1, 2


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="whitebox-render", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="start", choices=["start", "run", "worker"], help=argparse.SUPPRESS)
    parser.add_argument("--scene", default=str(environment.scene_dir()))
    parser.add_argument("--reference", default=None, help="reference clip (default: $WHITEBOX_REFERENCE_CLIP)")
    parser.add_argument("--out", default=None, help="output mp4 (default: $WHITEBOX_RESULTS_DIR/whitebox.mp4)")
    parser.add_argument("--fps", type=float, default=DEFAULT_FPS)
    parser.add_argument("--workers", type=int, default=environment.render_workers())
    parser.add_argument("--width", type=int, default=0)
    parser.add_argument("--height", type=int, default=0)
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--timeout", type=float, default=DEFAULT_WAIT_TIMEOUT_S)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--foreground", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--url", help=argparse.SUPPRESS)
    parser.add_argument("--part", help=argparse.SUPPRESS)
    parser.add_argument("--start", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--count", type=int, help=argparse.SUPPRESS)
    return parser


def _request(args) -> RenderRequest | None:
    reference = Path(args.reference) if args.reference else environment.reference_clip()
    output = Path(args.out) if args.out else (environment.results_dir() / environment.WHITEBOX_FILENAME
                                              if environment.results_dir().parts else None)
    if reference is None or output is None:
        print(f"missing: reference clip ({environment.ENV_REFERENCE_CLIP}) or output ({environment.ENV_RESULTS_DIR})",
              file=sys.stderr)
        return None
    if args.fps is None:
        from .. import media
        from fractions import Fraction
        meta, error = media.probe(reference)
        video = next((s for s in (meta or {}).get("streams", []) if s.get("codec_type") == "video"), {})
        try:
            args.fps = float(Fraction(video["avg_frame_rate"]))
            if args.fps <= 0:
                raise ValueError("invalid fps")
        except (KeyError, ValueError, ZeroDivisionError):
            print(f"Cannot determine reference fps: {error}. Supply --fps.", file=sys.stderr)
            return None
    return RenderRequest(Path(args.scene), reference, output, args.fps, args.workers, args.width, args.height)


def _run_foreground(request: RenderRequest) -> int:
    try:
        info = run_render(request)
    except status.RenderFailure as failure:
        status.write_status(state=status.STATE_FAILED, stage=failure.stage, error=str(failure), finished_at=time.time())
        print(f"RENDER_FAILED stage={failure.stage}: {failure}", flush=True)
        return EXIT_FAILED
    status.write_status(state=status.STATE_OK, stage="done", finished_at=time.time(), result=info)
    print(f"RENDER_OK duration={info.get('duration_s')}s reference={info.get('reference_s')}s out={request.output}", flush=True)
    return EXIT_OK


def _start_detached(request: RenderRequest) -> int:
    current = status.read_status() or {}
    if current.get("state") == status.STATE_RUNNING and status.process_alive(current.get("pid")):
        print(f"a render is already running ({current.get('frames_done')}/{current.get('frames_total')} frames); "
              "use `whitebox-render --wait`")
        return EXIT_RUNNING
    environment.state_dir().mkdir(parents=True, exist_ok=True)
    status.write_status(state=status.STATE_RUNNING, stage="starting", error=None, pid=None, frames_done=0)
    command = [sys.executable, "-m", "whitebox_runtime.render", "run", "--scene", str(request.scene_dir),
               "--reference", str(request.reference), "--out", str(request.output), "--fps", str(request.fps),
               "--workers", str(request.workers)]
    if request.width:
        command += ["--width", str(request.width), "--height", str(request.height)]
    process = subprocess.Popen(command, stdout=open(status.log_path(), "w"), stderr=subprocess.STDOUT,
                               start_new_session=True)
    status.write_status(pid=process.pid)
    print(f"render started in the background (pid {process.pid}). It renders a snapshot of the scene, so you may keep "
          "working, but changes to the scene source made now will NOT be in this render.\n"
          "Wait for it with:  whitebox-render --wait   (exit 0 = delivered, 1 = FAILED with the reason, 2 = still running)\n"
          f"Log: {status.log_path()}")
    return EXIT_OK


def _wait(timeout_s: float) -> int:
    deadline = time.time() + timeout_s
    while True:
        current = status.read_status() or {}
        state = current.get("state")
        if state == status.STATE_OK:
            print(f"RENDER_OK {json.dumps(current.get('result'))}")
            return EXIT_OK
        if state == status.STATE_FAILED:
            print(f"RENDER_FAILED stage={current.get('stage')}: {current.get('error')}")
            return EXIT_FAILED
        if state == status.STATE_RUNNING and not status.process_alive(current.get("pid")):
            print(f"RENDER_FAILED stage=crashed: the render process died without reporting (see {status.log_path()}); "
                  "start it again.")
            return EXIT_FAILED
        if state is None:
            print("no render has been started (run whitebox-render first)")
            return EXIT_FAILED
        if time.time() > deadline:
            print(f"RENDERING stage={current.get('stage')} {current.get('frames_done')}/{current.get('frames_total')} "
                  f"frames, eta ~{current.get('eta_s')} s -- call `whitebox-render --wait` again")
            return EXIT_RUNNING
        time.sleep(WAIT_POLL_S)


def _run_worker(args) -> int:
    from playwright.async_api import async_playwright
    job = ChunkJob(args.url, Path(args.part), args.start, args.count, args.fps, args.width, args.height)

    async def go():
        async with async_playwright() as playwright:
            await render_chunk(playwright, job)

    asyncio.run(go())
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "worker":
        return _run_worker(args)
    if args.status:
        print(json.dumps(status.read_status() or {"state": "none"}, indent=2))
        return EXIT_OK
    if args.wait:
        return _wait(args.timeout)
    request = _request(args)
    if request is None:
        return EXIT_FAILED
    if args.command == "run" or args.foreground:
        return _run_foreground(request)
    return _start_detached(request)
