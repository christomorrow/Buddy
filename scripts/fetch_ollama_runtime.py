"""Fetch one pinned, verified official portable Ollama runtime into this workspace.

No installer runs, registry changes, PATH mutations, or model downloads occur.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import shutil
import stat
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.40.0"
ASSET = "ollama-windows-amd64.zip"
SHA256 = "3623e256762ca89bd6fa99b0cc4106401919ce9df926411673e632e3ea287bb5"
SIZE = 1468064949
RELEASE = f"https://github.com/ollama/ollama/releases/tag/v{VERSION}"
URL = f"https://github.com/ollama/ollama/releases/download/v{VERSION}/{ASSET}"


def digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def safe_member(name):
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or not path.parts or any(part in {"..", ""} or ":" in part for part in path.parts):
        raise ValueError(f"Unsafe archive member: {name!r}")
    return path


def extract_checked(archive, target):
    target = Path(target).resolve()
    target.mkdir(parents=True, exist_ok=False)
    seen = set()
    with zipfile.ZipFile(archive) as package:
        if sum(info.file_size for info in package.infolist()) > 12 * 1024**3:
            raise ValueError("Runtime archive exceeds the extraction limit.")
        for info in package.infolist():
            relative = safe_member(info.filename)
            key = str(relative).casefold().rstrip("/")
            if key in seen:
                raise ValueError("Runtime archive has duplicate Windows paths.")
            seen.add(key)
            if stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError("Runtime archive contains a symbolic link.")
            destination = target.joinpath(*relative.parts).resolve()
            if not destination.is_relative_to(target):
                raise ValueError("Runtime archive escaped its destination.")
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with package.open(info) as source, destination.open("wb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)


def remove_checked(path, parent):
    path, parent = Path(path).resolve(), Path(parent).resolve()
    if path == parent or not path.is_relative_to(parent):
        raise ValueError("Refusing to remove a path outside the workspace cache.")
    if path.exists():
        shutil.rmtree(path)


def download(path):
    partial = path.with_suffix(path.suffix + ".part")
    for attempt in range(4):
        offset = partial.stat().st_size if partial.exists() else 0
        if offset == SIZE:
            break
        request = urllib.request.Request(URL, headers={"User-Agent": "Buddy-build/0.2",
                                                       **({"Range": f"bytes={offset}-"} if offset else {})})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                append = response.status == 206 and offset > 0
                if append and not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                    raise RuntimeError("Download resumed at an unexpected offset.")
                if not append:
                    offset = 0
                next_progress = offset + 32 * 1024**2
                with partial.open("ab" if append else "wb") as output:
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
                        offset += len(chunk)
                        if offset > SIZE:
                            raise RuntimeError("Download exceeds the pinned release size.")
                        if offset >= next_progress:
                            print(f"Ollama {VERSION}: {offset / SIZE:.0%} ({offset / 1024**2:.0f} MiB)", flush=True)
                            next_progress = offset + 32 * 1024**2
            if offset != SIZE:
                raise RuntimeError("Download ended before the pinned release size.")
            break
        except (OSError, urllib.error.URLError) as error:
            if attempt == 3:
                raise RuntimeError(f"Runtime download failed ({type(error).__name__}).") from error
            print("Download interrupted; resuming the verified release.", flush=True)
            time.sleep(1)
    if partial.stat().st_size != SIZE or digest(partial) != SHA256:
        raise RuntimeError("Official runtime SHA256 verification failed; no files were extracted.")
    partial.replace(path)


def fetch(force=False):
    cache = (ROOT / ".cache").resolve()
    downloads = cache / "downloads"
    runtime_parent = cache / "runtime"
    target = runtime_parent / "ollama"
    downloads.mkdir(parents=True, exist_ok=True)
    runtime_parent.mkdir(parents=True, exist_ok=True)
    provenance = target / "provenance.json"
    if not force and provenance.exists() and (target / "ollama.exe").is_file():
        data = json.loads(provenance.read_text(encoding="utf-8"))
        if data.get("asset_sha256") == SHA256 and digest(target / "ollama.exe") == data.get("executable_sha256"):
            print(str(target), flush=True)
            return target
    archive = downloads / f"ollama-v{VERSION}-{ASSET}"
    if archive.exists() and (archive.stat().st_size != SIZE or digest(archive) != SHA256):
        raise RuntimeError("Cached official runtime checksum mismatch. Remove that archive and retry.")
    if not archive.exists():
        print(f"Fetching official Ollama v{VERSION} portable Windows x64 runtime ({SIZE / 1024**3:.2f} GiB).", flush=True)
        download(archive)
    print("Verified SHA256; extracting within the workspace cache.", flush=True)
    staging = runtime_parent / ("ollama.staging-" + uuid.uuid4().hex)
    try:
        extract_checked(archive, staging)
        if not (staging / "ollama.exe").is_file():
            raise RuntimeError("The official runtime archive is missing ollama.exe.")
        license_url = f"https://raw.githubusercontent.com/ollama/ollama/v{VERSION}/LICENSE"
        request = urllib.request.Request(license_url, headers={"User-Agent": "Buddy-build/0.2"})
        with urllib.request.urlopen(request, timeout=30) as response:
            license_data = response.read(256 * 1024)
        (staging / "LICENSE-Ollama.txt").write_bytes(license_data)
        metadata = {"runtime": "Ollama", "version": VERSION, "platform": "windows-amd64",
                    "official_release": RELEASE, "official_asset": URL,
                    "asset_name": ASSET, "asset_size": SIZE, "asset_sha256": SHA256,
                    "checksum_source": f"https://api.github.com/repos/ollama/ollama/releases/tags/v{VERSION}",
                    "executable_sha256": digest(staging / "ollama.exe"),
                    "license_source": license_url, "license_sha256": hashlib.sha256(license_data).hexdigest(),
                    "models_bundled": False,
                    "notes": "Official CPU/NVIDIA Windows distribution; model weights are downloaded separately by Buddy."}
        (staging / "provenance.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        if target.exists():
            remove_checked(target, runtime_parent)
        staging.replace(target)
    finally:
        remove_checked(staging, runtime_parent)
    print(str(target), flush=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true")
    arguments = parser.parse_args()
    fetch(arguments.force)
