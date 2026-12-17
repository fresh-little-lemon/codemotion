"""Review aligned reconstructions together, optionally including the earlier Claude Code run."""

import argparse
import json
import os
import subprocess
import tempfile
from fractions import Fraction
from pathlib import Path

from run import DATA, MODEL, ident


def select_runs(folder, item, *, v2_run=None, legacy_view=False):
    """A missing v2 output cannot select a historical 1.x clip implicitly."""
    v2 = folder.parent / v2_run if v2_run else folder
    if not v2_run and not (folder / "opencode-v2").exists():
        # The v2 pilot was deliberately launched separately from scene02.
        split = folder.parent / ("v2" + folder.name)
        if (split / "opencode-v2" / MODEL / "trace" / item / "log/run.json").is_file():
            v2 = split
    selected = [(folder, "codex"), (v2, "opencode-v2"), (folder, "dsh")]
    if legacy_view:
        selected[1] = (folder, "opencode")
        if v2_run:
            selected.append((v2, "opencode-v2"))
    return selected


def read_sources(folder, item, *, v2_run=None, legacy_view=False, plan=False, codex_pair=False):
    streams = []
    origin = None
    sources = ([(folder, "codex")] if codex_pair
               else select_runs(folder, item, v2_run=v2_run, legacy_view=legacy_view))
    for directory, cli in sources:
        root = directory / cli / MODEL
        logs = root / "trace" / item / "log"
        if not (logs / "run.json").is_file():
            raise ValueError(f"{cli}: no matching task in {directory.name}")
        event = json.loads((logs / "status.jsonl").read_text().splitlines()[-1])
        if not plan and event["event"] != "delivered":
            raise ValueError(f"{cli}: wait for delivery")
        source = json.loads((logs / "run.json").read_bytes())["item"]
        if origin is None:
            origin = source
        if any(
            source[k] != origin[k] for k in ("id", "video", "frames", "fps", "clip_start", "duration_s")
        ):
            raise ValueError(f"{cli}: source mismatch")
        if source["id"] != item or source["clip_start"] != 0 or abs(
            float(source.get("clip_seconds", source["duration_s"])) - float(source["duration_s"])
        ) > 0.001:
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


def layout(files):
    names = {
        "original": "Reference", "codex": "Codex", "opencode": "OpenCode 1",
        "dsh": "dsh", "claude": "Claude Code", "opencode-v2": "OpenCode 2",
    }
    labels = {name: i for i, (name, _) in enumerate(files)}
    if list(labels) == ["original", "codex"]:
        captions = ["Reference", "Codex"]
        return captions, captions, ["[v0][v1]hstack=inputs=2[out]"], "-codex.mp4"
    include_claude = "claude" in labels
    both = "opencode-v2" in labels and "opencode" in labels
    if both and not include_claude:
        raise ValueError("Showing both OpenCode versions requires --claude-run")
    client = "opencode-v2" if "opencode-v2" in labels else "opencode"
    suffix = "-v2" if client == "opencode-v2" else "-legacy"
    grid = []
    if both:
        order = ["claude", "original", "codex", "opencode", "opencode-v2", "dsh"]
        suffix = "-all"
    elif include_claude:
        order = ["claude", "original", "codex", client, "original", "dsh"]
        suffix += "-with-claude"
        grid.append(f"[v{labels['original']}]split=2[ref1][ref2]")
    else:
        order = ["original", "codex", client, "dsh"]
    inputs = [f"[v{labels[name]}]" for name in order]
    if include_claude and not both:
        inputs[1], inputs[4] = "[ref1]", "[ref2]"
    positions = "0_0|w0_0|w0+w1_0|0_h0|w0_h0|w0+w1_h0" if include_claude else "0_0|w0_0|0_h0|w0_h0"
    grid.append("".join(inputs) + f"xstack=inputs={len(inputs)}:layout={positions}[out]")
    return [names[key] for key, _ in files], [names[key] for key in order], grid, suffix + ".mp4"


def video(files, source, folder, *, plan=False):
    input_labels, captions, grid, suffix = layout(files)
    dest = folder / "comparison" / (source["id"] + suffix)
    if plan:
        print(json.dumps(dict(video=str(dest), labels=captions, inputs={name: str(p) for name, p in files},
                              pending=[name for name, p in files if not p.is_file()])))
        return
    streams = {label: probe(label, path) for label, path in files}
    sync(streams, source)
    width, height = streams["original"]["width"], streams["original"]["height"]
    if width % 2 or height % 2:
        raise ValueError("Expected even dimensions")
    rows = 1 if len(captions) == 2 else 2
    columns = len(captions) // rows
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
        parts = []
        for i, caption in enumerate(input_labels):
            parts.append(
                f"[{i}:v]setpts=PTS-STARTPTS,scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,"
                "drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf:"
                f"text='{caption}':x=20:y=h-th-21:fontsize={max(18,height//29)}:fontcolor=white:"
                f"box=1:boxcolor=black@0.7:boxborderw=9[v{i}]"
            )
        parts.extend(grid)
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
        if (result["width"], result["height"]) != (columns * width, rows * height):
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
    parser.add_argument("--v2-run", type=ident, help="use a separately recorded native OpenCode 2 run")
    parser.add_argument("--legacy-view", action="store_true", help="explicitly include historical OpenCode 1 video")
    parser.add_argument("--codex-pair", action="store_true", help="only the reference and Codex, side by side")
    parser.add_argument("--plan", action="store_true", help="print matched paths and labels before rendering")
    parser.add_argument("--host", choices=("h4", "h5"), default="h4")
    args = parser.parse_args()
    base = DATA / "harnesses" / args.run
    if args.codex_pair and (args.claude_run or args.v2_run or args.legacy_view):
        parser.error("--codex-pair cannot be combined with additional views")
    if args.legacy_view and args.v2_run and not args.claude_run:
        parser.error("--legacy-view with --v2-run requires --claude-run")
    files, source = read_sources(base, args.item, v2_run=args.v2_run,
                                 legacy_view=args.legacy_view, plan=args.plan, codex_pair=args.codex_pair)
    if args.claude_run:
        files = add_claude(files, source, args.claude_run, args.host)
    video(files, source, base, plan=args.plan)
