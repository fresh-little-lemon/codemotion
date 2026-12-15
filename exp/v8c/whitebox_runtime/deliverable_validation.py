"""Is whitebox.mp4 an acceptable deliverable? One implementation, two callers.

* the Stop hook (:mod:`whitebox_runtime.stop_hook`) turns the problems into feedback the agent must act on;
* :mod:`whitebox_runtime.attempt_outcome` only counts an attempt as a success if this passes.

A file that merely exists is not a deliverable. A crashed render still leaves a valid-looking mp4 (the encoder
finalises whatever frames it had), so every check is made against the *reference*, not against the file itself:
the duration must match the reference clip, the stream must decode, and the picture must not be blank.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import environment, media

FULL_DECODE_MAX_S = 900.0        # decode the whole file up to this length; sample windows beyond it
SAMPLE_WINDOW_S = 5.0
SAMPLE_FRACTIONS = (0.0, 0.25, 0.5, 0.75, 0.97)
BLANK_CHECK_FRACTIONS = (0.05, 0.25, 0.5, 0.75, 0.95)
BLANK_LUMA_STD_MAX = 2.0         # a frame whose 64x36 luma spread is below this counts as flat
BLANK_FRAMES_FOR_FAILURE = 3     # this many flat frames out of BLANK_CHECK_FRACTIONS fails the video
THUMB_WIDTH, THUMB_HEIGHT = 64, 36


@dataclass
class ValidationResult:
    ok: bool
    problems: list[str] = field(default_factory=list)
    info: dict = field(default_factory=dict)


def _decode_errors(video: Path, start: float | None = None, length: float | None = None) -> str:
    cmd = ["ffmpeg", "-v", "error", "-nostdin"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}", "-t", f"{length:.3f}"]
    cmd += ["-i", str(video), "-f", "null", "-"]
    return media.run(cmd, 600).stderr.decode("utf-8", "replace").strip()[:300]


def _luma_spread(video: Path, at_s: float) -> float | None:
    """Standard deviation of a 64x36 grayscale thumbnail taken at ``at_s`` (None if no frame could be read)."""
    result = media.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{at_s:.3f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={THUMB_WIDTH}:{THUMB_HEIGHT},format=gray", "-f", "rawvideo", "-"], 60)
    pixels = result.stdout
    if len(pixels) < THUMB_WIDTH * THUMB_HEIGHT:
        return None
    mean = sum(pixels) / len(pixels)
    return (sum((p - mean) ** 2 for p in pixels) / len(pixels)) ** 0.5


def validate(video: Path, reference_s: float | None = None, tolerance_s: float | None = None) -> ValidationResult:
    """Check ``video`` against the reference length. ``problems`` are written for the agent that has to fix them."""
    video = Path(video)
    tolerance_s = environment.duration_tolerance_s() if tolerance_s is None else tolerance_s
    if not video.is_file() or video.stat().st_size < environment.MIN_VIDEO_BYTES:
        return ValidationResult(False, [f"{video} is missing or smaller than {environment.MIN_VIDEO_BYTES} bytes."])
    meta, error = media.probe(video)
    if not meta:
        return ValidationResult(False, [f"ffprobe cannot read {video} (not a complete mp4?): {error}"])
    if not any(s.get("codec_type") == "video" for s in meta.get("streams", [])):
        return ValidationResult(False, [f"{video} has no video stream."])
    try:
        duration = float(meta["format"]["duration"])
    except (KeyError, ValueError):
        return ValidationResult(False, [f"{video} has no readable duration."])

    problems: list[str] = []
    info: dict = {"duration_s": round(duration, 3)}

    if reference_s is None:
        clip = environment.reference_clip()
        reference_info = media.video_info(clip) if clip else None
        reference_s = reference_info.duration_s if reference_info else None
        info["reference_clip"] = str(clip) if clip else None
    info["reference_s"] = None if reference_s is None else round(reference_s, 3)
    if reference_s is None:
        problems.append(f"Cannot determine the reference clip duration (set {environment.ENV_REFERENCE_CLIP}); "
                        "the length was NOT verified.")
    elif abs(duration - reference_s) > tolerance_s:
        problems.append(
            f"whitebox.mp4 is {duration:.1f} s long but the reference clip is {reference_s:.1f} s "
            f"({duration / reference_s * 100:.0f}% of it; allowed difference is {tolerance_s:.1f} s). The whitebox "
            "must cover the complete reference. A video that is too short usually means the render stopped "
            "part-way: check the render log / status for an error, fix the cause, and render again from the start.")

    if duration <= FULL_DECODE_MAX_S:
        error = _decode_errors(video)
        if error:
            problems.append(f"whitebox.mp4 does not decode cleanly: {error}")
    else:
        for fraction in SAMPLE_FRACTIONS:
            start = max(0.0, min(duration - SAMPLE_WINDOW_S, duration * fraction))
            error = _decode_errors(video, start, SAMPLE_WINDOW_S)
            if error:
                problems.append(f"whitebox.mp4 does not decode cleanly near {duration * fraction:.0f} s: {error}")
                break

    flat = []
    for fraction in BLANK_CHECK_FRACTIONS:
        spread = _luma_spread(video, duration * fraction)
        if spread is None or spread < BLANK_LUMA_STD_MAX:
            flat.append(f"{duration * fraction:.0f}s")
    info["flat_frames"] = flat
    if len(flat) >= BLANK_FRAMES_FOR_FAILURE:
        problems.append(f"Most sampled frames are blank or a single flat colour (at {', '.join(flat)}): the scene is "
                        "not actually being drawn in the render. Check the capture/render path.")
    return ValidationResult(not problems, problems, info)


if __name__ == "__main__":
    import json
    import sys
    outcome = validate(Path(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else None)
    print(json.dumps({"ok": outcome.ok, "problems": outcome.problems, "info": outcome.info}, ensure_ascii=False, indent=2))
    raise SystemExit(0 if outcome.ok else 1)
