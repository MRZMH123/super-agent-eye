"""Build the Windows x64 application-local Python runtime from verified archives."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
STORAGE = ROOT / "runtime-assets"
RUNTIME = STORAGE / "windows-x64"
LOCK = Path(__file__).with_name("runtime-lock.json")


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download(item):
    cache = STORAGE / "downloads"
    cache.mkdir(parents=True, exist_ok=True)
    file = cache / item["name"]
    if file.is_file() and digest(file) == item["sha256"]:
        return file
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        print("Downloading", file.name, flush=True)
        with urlopen(item["url"], timeout=120) as response, pending.open("wb") as target:
            while chunk := response.read(1024 * 1024):
                target.write(chunk)
        if digest(pending) != item["sha256"]:
            raise ValueError(f"SHA-256 mismatch for {item['name']}")
        pending.replace(file)
        return file
    finally:
        pending.unlink(missing_ok=True)


def read_runtime_files():
    """Return only verified distribution files, ignoring transient Python caches."""
    manifest = json.loads((RUNTIME / "files.json").read_text(encoding="utf-8"))
    if manifest["lockSha256"] != digest(LOCK):
        raise ValueError("Runtime lock changed; run tools/runtime.py again.")
    paths = []
    for name, expected in manifest["files"].items():
        file = RUNTIME / name
        if not file.is_file() or digest(file) != expected:
            raise ValueError(f"Changed or missing runtime file: {name}")
        paths.append(file)
    return paths


def prepare():
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=4) as executor:
        python, *wheels = executor.map(download, [lock["python"], *lock["wheels"]])
    RUNTIME.mkdir(parents=True, exist_ok=True)
    files = set()
    for path, destination in [(python, RUNTIME), *((wheel, RUNTIME / "packages") for wheel in wheels)]:
        with ZipFile(path) as archive:
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                if ".data/" in entry.filename:
                    raise ValueError(f"Wheel uses a separate install scheme: {entry.filename}")
                # Ensure runtime paths exist under the portable directory after extraction.
                relative = Path(archive.extract(entry, destination)).relative_to(RUNTIME)
                files.add(relative.as_posix())
    # Startup adds the moving application root explicitly. The embedded interpreter
    # ignores user/system packages, registry paths and PYTHONPATH.
    (RUNTIME / "python313._pth").write_bytes(b"python313.zip\r\n.\r\npackages\r\n")
    manifest = {"lockSha256": digest(LOCK), "files": {name: digest(RUNTIME / name) for name in sorted(files)}}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=RUNTIME, delete=False) as file:
        json.dump(manifest, file)
    Path(file.name).replace(RUNTIME / "files.json")
    print("Prepared", len(files), "runtime files in", RUNTIME)


if __name__ == "__main__":
    prepare()
