"""Build a versioned client-only image from the exact v8b base. Never retag a running image."""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess as sp
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
BASE = "codemotion-base:4980b80908d8"
BASE_ID = "sha256:4980b80908d8dda80032373d097f27204667d8e3fdfb6c43c9982d544641b952"


def registry(package, version):
    with urlopen(f"https://registry.npmjs.org/@anthropic-ai%2f{package}/{version}", timeout=45) as req:
        return json.load(req)


def fetch(dest, info):
    with TemporaryDirectory(dir=dest) as tmp:
        tgz = Path(tmp) / "package.tgz"
        url = info["dist"]["tarball"]
        if not url.startswith("https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/"):
            raise ValueError("unexpected npm tarball")
        digest = hashlib.sha512()
        with urlopen(url, timeout=90) as src, tgz.open("wb") as out:
            while chunk := src.read(1024 * 1024):
                digest.update(chunk)
                out.write(chunk)
        if "sha512-" + base64.b64encode(digest.digest()).decode() != info["dist"]["integrity"]:
            raise ValueError("npm tarball integrity mismatch")
        with tarfile.open(tgz) as archive:
            for name in ("claude", "LICENSE.md"):
                member = archive.getmember("package/" + name)
                if not member.isfile():
                    raise ValueError(name)
                with archive.extractfile(member) as src, (dest / name).open("wb") as out:
                    shutil.copyfileobj(src, out)
        (dest / "claude").chmod(0o755)


def inspect(tag):
    return json.loads(sp.check_output(["docker", "image", "inspect", tag]))[0]


def check(tag, version):
    line = sp.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--pull",
            "never",
            "--network",
            "none",
            "--runtime",
            "runc",
            "--entrypoint",
            "claude",
            tag,
            "--version",
        ],
        text=True,
    )
    if line.split()[0] != version:
        raise RuntimeError((tag, line))
    print(tag, inspect(tag)["Id"], line.strip(), flush=True)


def build(want):
    base = inspect(BASE)
    if base["Id"] != BASE_ID:
        raise ValueError("v8b base image changed")
    check(BASE, "2.1.310")
    version = registry("claude-code", want)["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("expected stable CLI version")
    tag = "codemotion-claude:v8b-" + version
    dest = ROOT / "env/claude-code" / version
    dest.mkdir(exist_ok=True, parents=True)
    record = dest / "image.json"
    if sp.run(["docker", "image", "inspect", tag], stdout=sp.DEVNULL, stderr=sp.DEVNULL).returncode == 0:
        if not record.exists() or inspect(tag)["Id"] != json.loads(record.read_bytes())["id"]:
            raise FileExistsError(tag)
        check(tag, version)
        return
    info = registry("claude-code-linux-x64", version)
    if not (dest / "claude").is_file() or not (dest / "LICENSE.md").is_file():
        fetch(dest, info)
    recipe = Path(__file__).with_name("Dockerfile")
    sp.run(
        [
            "docker",
            "build",
            "--network",
            "none",
            "--pull=false",
            "--progress",
            "plain",
            "--build-arg",
            "VERSION=" + version,
            "--tag",
            tag,
            "--file",
            str(recipe),
            str(dest),
        ],
        check=True,
    )
    image = inspect(tag)
    assert image["RootFS"]["Layers"][: len(base["RootFS"]["Layers"])] == base["RootFS"]["Layers"]
    assert image["Config"]["User"] == base["Config"]["User"]
    check(tag, version)
    check(BASE, "2.1.310")
    record.write_text(
        json.dumps(
            dict(
                tag=tag,
                version=version,
                base=BASE,
                base_id=BASE_ID,
                id=image["Id"],
                package=info["name"],
                url=info["dist"]["tarball"],
                integrity=info["dist"]["integrity"],
            ),
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="latest")
    build(ap.parse_args().version)
