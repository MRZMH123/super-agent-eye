"""Verify the bundled runtime locally or restore pinned upstream assets."""

import argparse
import base64
import hashlib
import io
import os
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen


DEST = Path(__file__).resolve().parents[1] / "vendor" / "mediapipe"
PACKAGE_URL = "https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-0.10.21.tgz"
PACKAGE_SHA512 = base64.b64decode(
    "TuhKH+credq4zLksGbYrnvJ1aLIWMc5r0UHwzxzql4BHECJwIAoBR61ZrqwGOW6ZmSBIzU1t4VtKj8hbxFaKeA=="
).hex()
RUNTIME_FILES = (
    "vision_bundle.mjs",
    "wasm/vision_wasm_internal.js",
    "wasm/vision_wasm_internal.wasm",
    "wasm/vision_wasm_nosimd_internal.js",
    "wasm/vision_wasm_nosimd_internal.wasm",
)
SOURCES = {
    "hand_landmarker.task": (
        "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task",
        "fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1",
    ),
    "LICENSE.txt": (
        "https://raw.githubusercontent.com/google-ai-edge/mediapipe/cad7f3ab99ebf175947e40c5252c642612aae927/LICENSE",
        "8707eef0533987efc5b155d64761eeb6e20793f50b9bd1a68dad1cf4719d0ed8",
    ),
}


def download(url, algorithm, expected):
    with urlopen(url, timeout=90) as response:
        data = response.read()
    if hashlib.new(algorithm, data).hexdigest() != expected:
        raise ValueError(f"Unexpected {algorithm} for {url}")
    return data


def checksums(files):
    lines = [f"{hashlib.sha256(files[name]).hexdigest()}  {name}\n" for name in sorted(files)]
    return "".join(lines).encode("ascii")


def restore():
    package = download(PACKAGE_URL, "sha512", PACKAGE_SHA512)
    with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as archive:
        files = {}
        for name in RUNTIME_FILES:
            with archive.extractfile(f"package/{name}") as source:
                files[name] = source.read()
    for name, (url, expected) in SOURCES.items():
        files[name] = download(url, "sha256", expected)
    files["SHA256SUMS"] = checksums(files)

    DEST.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DEST) as staging_dir:
        for name, data in files.items():
            staged = Path(staging_dir) / name
            staged.parent.mkdir(parents=True, exist_ok=True)
            staged.write_bytes(data)
            output = DEST / name
            output.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, output)


def verify():
    expected = (DEST / "SHA256SUMS").read_text(encoding="ascii").splitlines()
    files = {name: (DEST / name).read_bytes() for name in (*RUNTIME_FILES, *SOURCES)}
    actual = checksums(files).decode("ascii").splitlines()
    if actual != expected:
        differences = sorted(set(actual) - set(expected))
        details = "\n".join(differences) or "The checksum manifest differs."
        raise ValueError(f"Asset verification failed. Actual checksums:\n{details}")
    print(f"Verified {len(files)} assets ({sum(map(len, files.values())):,} bytes).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="check local SHA-256 values (default)")
    mode.add_argument("--restore", action="store_true", help="download and regenerate the vendor directory")
    if parser.parse_args().restore:
        restore()
    verify()
