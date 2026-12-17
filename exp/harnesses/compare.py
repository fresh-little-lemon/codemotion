"""Review aligned reconstructions together, optionally including the earlier Claude Code run."""

import argparse
import json
import os
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from run import DATA, MODEL, ident


def read_sources(folder, item, *, v2_run=None):
    streams = []
    origin = None
    sources = [(folder, cli) for cli in ("codex", "opencode", "dsh")]
    if v2_run:
        sources.append((folder.parent / v2_run, "opencode-v2"))
    for directory, cli in sources:
        root = directory / cli / MODEL
        logs = root / "trace" / item / "log"
        event = json.loads((logs / "status.jsonl").read_text().splitlines()[-1])
        if event["event"] != "delivered":
            raise ValueError(f"{cli}: wait for delivery")
        source = json.loads((logs / "run.json").read_bytes())["item"]
        if origin is None:
            origin = source
        if any(
            source[k] != origin[k] for k in ("id", "video", "frames", "fps", "clip_start", "duration_s")
        ):
            raise ValueError(f"{cli}: source mismatch")
        if source["id"] != item or source["clip_start"] != 0:
            raise ValueError("Expected a complete, matched source clip")
        streams.append((cli, root / "whitebox" / (item + ".mp4")))
    return [("original", Path(origin["video"])), *streams], origin


def add_claude(files, origin, run, host):
    root = DATA / run / host / "claude_code" / MODEL
    with (root / "meta/manifest.jsonl").open() as src:
        [row] = [r for r in map(json.loads, src) if r["id"] == origin["id"]]
    if row.get("state") != "succeeded" or row.get("status") != "success":
        raise ValueError("Claude Code run has not delivered this item")
    for field in ("video", "lwm_clip_id", "frames", "fps", "clip_start"):
        if origin[field] != row[field]:
            raise ValueError(f"Claude Code source mismatch: {field}")
    [movie] = [q for q in row["outputs"] if q["kind"] == "generated_video"]
    if movie["path"] != f"whitebox/{row['id']}.mp4":
        raise ValueError("Unexpected Claude Code video path")
    return [*files, ("claude", root / movie["path"])]


def docker(files, out, program):
    cmd = [
        "docker",
        "run",
        "--rm",
        "--runtime=runc",
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "--cpus",
        "4",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]
    for label, path in files:
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected regular {label} video")
        cmd.extend(["-v", f"{path}:/{label}.mp4:ro"])
    if out:
        cmd.extend(["-v", f"{out}:/out"])
    return [*cmd, "--entrypoint", program, "codemotion:v8c-fps"]


def probe(label, path):
    data = subprocess.check_output(
        [
            *docker([(label, path)], None, "ffprobe"),
            "-v",
            "error",
            "-count_frames",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=nb_read_frames,width,height,duration,avg_frame_rate",
            "-of",
            "json",
            f"/{label}.mp4",
        ]
    )
    return json.loads(data)["streams"][0]


def sync(streams, meta):
    expected_frames = int(meta["frames"])
    rate = Fraction(meta["fps"])
    duration = expected_frames / float(rate)
    for name, stream in streams.items():
        if (
            int(stream["nb_read_frames"]) != expected_frames
            or Fraction(stream["avg_frame_rate"]) != rate
            or abs(float(stream["duration"]) - duration) > 1 / float(rate)
        ):
            raise ValueError(f"{name} has different timing")


def video(files, source, folder):
    streams = {label: probe(label, path) for label, path in files}
    sync(streams, source)
    width, height = streams["original"]["width"], streams["original"]["height"]
    if width % 2 or height % 2:
        raise ValueError("Expected even dimensions")
    include_claude = "claude" in streams
    include_v2 = "opencode-v2" in streams
    if include_v2 and not include_claude:
        raise ValueError("The six-view layout requires --claude-run")
    columns = 3 if include_claude else 2
    suffix = "-all.mp4" if include_v2 else ("-with-claude.mp4" if include_claude else ".mp4")
    dest = folder / "comparison" / (source["id"] + suffix)
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    if dest.exists():
        raise FileExistsError(dest)
    with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
        args = docker(files, stage, "ffmpeg") + [
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "error",
            "-filter_complex_threads",
            "2",
        ]
        for label, _ in files:
            args += ["-threads", "1", "-i", f"/{label}.mp4"]
        names = {
            "original": "Reference",
            "codex": "Codex",
            "opencode": "OpenCode 1",
            "dsh": "dsh",
            "claude": "Claude Code",
            "opencode-v2": "OpenCode 2",
        }
        captions = [names[label] for label, _ in files]
        parts = []
        for i, caption in enumerate(captions):
            parts.append(
                f"[{i}:v]setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                "drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf:"
                f"text='{caption}':x=20:y=h-th-21:fontsize={max(18,height//29)}:fontcolor=white:"
                f"box=1:boxcolor=black@0.7:boxborderw=9[v{i}]"
            )
        if include_v2:
            # Order follows the native, legacy and reference versions, never the directory order.
            labels = {name: i for i, (name, _) in enumerate(files)}
            order = ["claude", "original", "codex", "opencode", "opencode-v2", "dsh"]
            inputs = "".join(f"[v{labels[k]}]" for k in order)
            parts.append(inputs + "xstack=inputs=6:layout=0_0|w0_0|w0+w1_0|0_h0|w0_h0|w0+w1_h0[out]")
            captions = [names[k] for k in order]
        elif include_claude:
            # Each client sits next to the reference, preserving the same scale in all cells.
            parts += [
                "[v0]split=2[ref1][ref2]",
                "[v4][ref1][v1][v2][ref2][v3]xstack=inputs=6:layout=0_0|w0_0|w0+w1_0|0_h0|w0_h0|w0+w1_h0[out]",
            ]
            captions = ["Claude Code", "Reference", "Codex", "OpenCode 1", "Reference", "dsh"]
        else:
            parts.append("[v0][v1][v2][v3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0[out]")
        subprocess.run(
            [
                *args,
                "-filter_complex",
                ";".join(parts),
                "-map",
                "[out]",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "17",
                "-threads",
                "4",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                "/out/grid.mp4",
            ],
            check=True,
        )
        temp = Path(stage) / "grid.mp4"
        result = probe("grid", temp)
        sync({"grid": result}, source)
        if (result["width"], result["height"]) != (columns * width, 2 * height):
            raise ValueError("Unexpected composition")
        os.link(temp, dest)
    print(
        json.dumps(
            dict(
                video=str(dest),
                labels=captions,
                inputs=streams,
                output=result,
                bytes=dest.stat().st_size,
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=ident)
    parser.add_argument("item", type=ident)
    parser.add_argument("--claude-run", type=ident)
    parser.add_argument("--v2-run", type=ident, help="add the OpenCode 2 native goal experiment")
    parser.add_argument("--host", choices=("h4", "h5"), default="h4")
    args = parser.parse_args()
    base = DATA / "harnesses" / args.run
    if args.v2_run and not args.claude_run:
        parser.error("--v2-run requires --claude-run")
    files, source = read_sources(base, args.item, v2_run=args.v2_run)
    if args.claude_run:
        files = add_claude(files, source, args.claude_run, args.host)
    video(files, source, base)
