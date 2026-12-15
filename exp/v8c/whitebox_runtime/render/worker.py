"""One render worker: renders a contiguous range of frames and pipes them into its own encoder."""
from __future__ import annotations

import base64
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .. import media
from .browser import RENDER_FRAME_JS, open_scene_page

PROGRESS_EVERY_FRAMES = 25
ENCODER_THREADS = 2


@dataclass(frozen=True)
class ChunkJob:
    url: str
    part: Path
    first_frame: int
    frame_count: int
    fps: float
    width: int
    height: int

    @property
    def progress_file(self) -> Path:
        return self.part.with_suffix(".progress")


def encoder_command(fps: float, output: Path) -> list[str]:
    """ffmpeg reading MJPEG frames from stdin. Every chunk uses identical settings so the parts concatenate losslessly."""
    return ["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", str(fps),
            "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-threads", str(ENCODER_THREADS), "-r", str(fps), "-an", str(output)]


async def render_chunk(playwright, job: ChunkJob) -> None:
    """Render ``job.frame_count`` frames from ``job.first_frame``; raises SystemExit if the chunk is not complete."""
    browser, page, _errors = await open_scene_page(playwright, job.url, job.width, job.height)
    encoder = subprocess.Popen(encoder_command(job.fps, job.part), stdin=subprocess.PIPE)
    for index in range(job.frame_count):
        data_url = await page.evaluate(RENDER_FRAME_JS, (job.first_frame + index) / job.fps)
        encoder.stdin.write(base64.b64decode(data_url.split(",", 1)[1]))
        if index % PROGRESS_EVERY_FRAMES == PROGRESS_EVERY_FRAMES - 1:
            job.progress_file.write_text(str(index + 1))
    encoder.stdin.close()
    returncode = encoder.wait()
    job.progress_file.write_text(str(job.frame_count))
    await browser.close()
    if returncode != 0:
        raise SystemExit(f"encoder exited {returncode}")
    written = media.count_frames(job.part)
    if written != job.frame_count:
        raise SystemExit(f"part holds {written} frames, expected {job.frame_count}")
