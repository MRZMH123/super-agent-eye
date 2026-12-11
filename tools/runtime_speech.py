"""Verify bundled speech assets offline or restore their original pinned bytes."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from zipfile import ZipFile

from runtime import ROOT, digest, download


ASSETS = ROOT / "speech-assets"
LOCK = Path(__file__).with_name("runtime-speech-lock.json")
DLLS = ("libvosk.dll", "libgcc_s_seh-1.dll", "libstdc++-6.dll", "libwinpthread-1.dll")


def restore():
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    jobs = [lock["model"], lock["wheel"], *lock["licenses"]]
    with ThreadPoolExecutor(max_workers=4) as executor:
        model, wheel, *licenses = executor.map(download, jobs)
    ASSETS.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ASSETS) as temp:
        stage = Path(temp)
        with ZipFile(model) as archive:
            archive.extractall(stage)
        (stage / "win-x64").mkdir()
        with ZipFile(wheel) as archive:
            for name in DLLS:
                (stage / "win-x64" / name).write_bytes(archive.read("vosk/" + name))
        (stage / "licenses").mkdir()
        for item, path in zip(lock["licenses"], licenses):
            (stage / "licenses" / item["name"]).write_bytes(path.read_bytes())
        rows = []
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                name = path.relative_to(stage).as_posix()
                rows.append(f"{digest(path)}  {name}\n")
                target = ASSETS / name
                target.parent.mkdir(parents=True, exist_ok=True)
                path.replace(target)
        manifest = stage / "SHA256SUMS"
        manifest.write_bytes("".join(rows).encode("ascii"))
        manifest.replace(ASSETS / "SHA256SUMS")


def verified_files():
    paths = []
    manifest = ASSETS / "SHA256SUMS"
    for line in manifest.read_text(encoding="ascii").splitlines():
        expected, name = line.split(maxsplit=1)
        path = ASSETS / name
        if digest(path) != expected:
            raise ValueError(f"Speech asset checksum mismatch: {name}")
        paths.append(path)
    return [*paths, manifest, ASSETS / "NOTICE.md"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore", action="store_true", help="download and restore the locked sources")
    if parser.parse_args().restore:
        restore()
    print("Verified", len(verified_files()) - 2, "speech assets")
