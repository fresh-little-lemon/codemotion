"""The render pipeline: build a snapshot, check the scene, render chunks, concatenate, validate, publish atomically."""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .. import deliverable_validation, environment, media
from .scene_checks import check_scene
from .status import RenderFailure, write_status

STALL_TIMEOUT_S = 300          # no frame progress from any worker for this long: the render is killed
POLL_INTERVAL_S = 2
SERVER_START_DELAY_S = 1.0


@dataclass(frozen=True)
class RenderRequest:
    scene_dir: Path
    reference: Path
    output: Path
    fps: float
    workers: int
    width: int = 0          # 0: derive from the reference (aspect ratio kept, at most 1280x720)
    height: int = 0


def plan_chunks(total_frames: int, workers: int) -> list[tuple[int, int]]:
    """Split ``total_frames`` into at most ``workers`` contiguous ``(first_frame, count)`` ranges, sizes differing by <= 1."""
    workers = max(1, min(workers, total_frames))
    base, extra = divmod(total_frames, workers)
    chunks, first = [], 0
    for index in range(workers):
        count = base + (1 if index < extra else 0)
        chunks.append((first, count))
        first += count
    return chunks


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _build_snapshot(scene_dir: Path, dist: Path) -> None:
    """An immutable build of the scene: later edits of the source cannot reach a render that is already running."""
    result = subprocess.run(["npx", "vite", "build", "--outDir", str(dist), "--emptyOutDir"], cwd=scene_dir,
                            capture_output=True, text=True)
    if result.returncode != 0 or not (dist / "index.html").is_file():
        raise RenderFailure("build", "vite build failed: " + (result.stdout + result.stderr)[-600:])


@contextlib.contextmanager
def _serve_static(directory: Path):
    port = _free_port()
    server = subprocess.Popen([sys.executable, "-m", "http.server", str(port), "--bind", "127.0.0.1",
                               "--directory", str(directory)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(SERVER_START_DELAY_S)
        yield f"http://127.0.0.1:{port}/?capture=1"
    finally:
        server.terminate()


async def _check_scene(url: str, width: int, height: int, reference_s: float, tolerance_s: float) -> float:
    from playwright.async_api import async_playwright
    async with async_playwright() as playwright:
        return await check_scene(playwright, url, width, height, reference_s, tolerance_s)


def _render_chunks(url: str, work: Path, chunks: list[tuple[int, int]], request: RenderRequest,
                   size: tuple[int, int], total: int) -> None:
    processes = []
    for index, (first, count) in enumerate(chunks):
        part = work / f"part_{index:02d}.mp4"
        command = [sys.executable, "-m", "whitebox_runtime.render", "worker", "--url", url, "--part", str(part),
                   "--start", str(first), "--count", str(count), "--fps", str(request.fps),
                   "--width", str(size[0]), "--height", str(size[1])]
        processes.append(subprocess.Popen(command, stdout=open(work / f"worker_{index:02d}.log", "w"),
                                          stderr=subprocess.STDOUT))

    def worker_log(index: int) -> str:
        return (work / f"worker_{index:02d}.log").read_text()[-500:]

    started, last_done, last_progress = time.time(), 0, time.time()
    while any(p.poll() is None for p in processes):
        time.sleep(POLL_INTERVAL_S)
        done = 0
        for index in range(len(chunks)):
            try:
                done += int((work / f"part_{index:02d}.progress").read_text())
            except (OSError, ValueError):
                pass
        if done > last_done:
            last_done, last_progress = done, time.time()
        rate = done / max(1e-6, time.time() - started)
        write_status(frames_done=done, fps_render=round(rate, 2), eta_s=round((total - done) / rate) if rate else None)
        for index, process in enumerate(processes):
            if process.poll() not in (None, 0):
                for other in processes:
                    other.kill()
                raise RenderFailure("render", f"worker {index} crashed (exit {process.returncode}): {worker_log(index)}")
        if time.time() - last_progress > STALL_TIMEOUT_S:
            for process in processes:
                process.kill()
            raise RenderFailure("render", f"no frame progress for {STALL_TIMEOUT_S} s ({done}/{total} frames); "
                                          "render killed")
    for index, process in enumerate(processes):
        if process.returncode != 0:
            raise RenderFailure("render", f"worker {index} failed (exit {process.returncode}): {worker_log(index)}")


def _publish(work: Path, parts: int, request: RenderRequest, reference_s: float) -> dict:
    """Concatenate the parts losslessly to a temp file, validate it, and only then replace the target atomically."""
    listing = work / "parts.txt"
    listing.write_text("".join(f"file '{work / f'part_{index:02d}.mp4'}'\n" for index in range(parts)))
    request.output.parent.mkdir(parents=True, exist_ok=True)
    temp = request.output.with_name(request.output.name + ".tmp.mp4")
    result = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(listing),
                             "-c", "copy", "-movflags", "+faststart", str(temp)], capture_output=True, text=True)
    if result.returncode != 0:
        raise RenderFailure("finalize", "concat failed: " + result.stderr[-400:])
    outcome = deliverable_validation.validate(temp, reference_s, environment.duration_tolerance_s())
    if not outcome.ok:
        temp.unlink(missing_ok=True)
        raise RenderFailure("validate", "; ".join(outcome.problems))
    os.replace(temp, request.output)
    return outcome.info


def run_render(request: RenderRequest) -> dict:
    """Render ``request``; returns the validation info of the published video. Raises :class:`RenderFailure`."""
    reference = media.video_info(request.reference)
    if reference is None:
        raise RenderFailure("reference", f"cannot read the reference clip {request.reference}")
    size = (request.width, request.height) if request.width else media.fit_size(reference.width, reference.height)
    total = max(1, round(reference.duration_s * request.fps))
    # Container duration can include trailing audio. Match the actual video stream.
    from fractions import Fraction
    meta, _ = media.probe(request.reference)
    video = next((s for s in (meta or {}).get("streams", []) if s.get("codec_type") == "video"), {})
    if video.get("nb_frames", "").isdigit() and int(video["nb_frames"]) > 0:
        if video.get("avg_frame_rate") not in (None, "0/0", "N/A") and abs(float(Fraction(video["avg_frame_rate"])) - request.fps) < 1e-6:
            total = int(video["nb_frames"])
    tolerance_s = environment.duration_tolerance_s()
    work = environment.state_dir() / "work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    write_status(state="running", stage="build", frames_done=0, frames_total=total, reference_s=round(reference.duration_s, 3),
                 fps=request.fps, size=list(size), out=str(request.output), pid=os.getpid(), started_at=time.time(),
                 error=None, finished_at=None)

    dist = work / "dist"
    _build_snapshot(request.scene_dir, dist)
    with _serve_static(dist) as url:
        write_status(stage="check")
        scene_s = asyncio.run(_check_scene(url, size[0], size[1], reference.duration_s, tolerance_s))
        chunks = plan_chunks(total, request.workers)
        write_status(stage="render", workers=len(chunks), scene_s=round(scene_s, 3))
        _render_chunks(url, work, chunks, request, size, total)

    write_status(stage="finalize", frames_done=total)
    info = _publish(work, len(chunks), request, reference.duration_s)
    shutil.rmtree(work / "dist", ignore_errors=True)
    for part in work.glob("part_*.mp4"):
        part.unlink()
    return info
