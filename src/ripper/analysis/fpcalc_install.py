"""Fetch Chromaprint's ``fpcalc`` once, into the user's own folder, when it is missing.

The builds are the official ones published by the Chromaprint project on GitHub (v1.5.1).
Each archive's SHA-256 is pinned here and checked before anything is unpacked. The Windows
hash was also compared with the SHA-512 that the Chocolatey ``fpcalc`` package publishes for
the same file; the macOS and Linux hashes were taken from the downloads on 13 Dec 2026, so
they prove the file has not changed since then, not that it was independently vouched for.
Nothing is bundled in this repository: the program is downloaded, not redistributed.
Not tested on a real Windows or macOS machine.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import subprocess
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ripper.net.http import HttpClient, NetworkError

VERSION = "1.5.1"
BASE = f"https://github.com/acoustid/chromaprint/releases/download/v{VERSION}/"
MAX_ARCHIVE = 8 * 1024 * 1024


@dataclass(frozen=True)
class Build:
    archive: str
    sha256: str
    member: str  # file inside the archive


_PREFIX = f"chromaprint-fpcalc-{VERSION}-"
BUILDS = {
    "windows": Build(
        _PREFIX + "windows-x86_64.zip",
        "36b478e16aa69f757f376645db0d436073a42c0097b6bb2677109e7835b59bbc",
        _PREFIX + "windows-x86_64/fpcalc.exe",
    ),
    "macos": Build(
        _PREFIX + "macos-universal.tar.gz",
        "d4d8faff4b5f7c558d9be053da47804f9501eaa6c2f87906a9f040f38d61c860",
        _PREFIX + "macos-universal/fpcalc",
    ),
    "linux": Build(
        _PREFIX + "linux-x86_64.tar.gz",
        "4d7433a7f778e5946d7225230681cbcd634e153316ecac87c538c33ac32387a5",
        _PREFIX + "linux-x86_64/fpcalc",
    ),
}


class InstallError(RuntimeError):
    pass


def exe_name() -> str:
    return "fpcalc.exe" if sys.platform == "win32" else "fpcalc"


def installed_path(tools_dir: Path) -> Path:
    return tools_dir / exe_name()


def build_for_this_machine() -> Build:
    machine = platform.machine().lower()
    if sys.platform == "win32":
        return BUILDS["windows"]  # Windows on Arm runs the x64 build under emulation
    if sys.platform == "darwin":
        return BUILDS["macos"]
    if sys.platform.startswith("linux") and machine in ("x86_64", "amd64"):
        return BUILDS["linux"]
    raise InstallError(
        f"There is no ready-made fpcalc for {sys.platform} on {machine or 'this CPU'}. Install "
        f"Chromaprint with your package manager, or set the FPCALC variable to its path."
    )


def extract(data: bytes, build: Build) -> bytes:
    """The program's bytes from a verified archive (only the one named member is read)."""
    if hashlib.sha256(data).hexdigest() != build.sha256:
        raise InstallError("The download did not match its expected checksum, so it was discarded.")
    try:
        if build.archive.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                return z.read(build.member)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            handle = t.extractfile(build.member)
            if handle is None:
                raise InstallError("The download did not contain fpcalc.")
            return handle.read()
    except (KeyError, zipfile.BadZipFile, tarfile.TarError) as exc:
        raise InstallError("The download did not contain fpcalc.") from exc


def install(client: HttpClient, tools_dir: Path, cancel=lambda: False) -> Path:
    """Download, verify and place fpcalc in ``tools_dir``; raises InstallError in plain words."""
    build = build_for_this_machine()
    try:
        data = client.get(
            BASE + build.archive, accept="application/octet-stream", cancel=cancel,
            max_bytes=MAX_ARCHIVE,
        ).body  # fmt: skip
    except NetworkError as exc:
        raise InstallError(f"Could not download fpcalc: {exc}") from None
    program = extract(data, build)
    tools_dir.mkdir(parents=True, exist_ok=True)
    target = installed_path(tools_dir)
    temp = target.with_name(target.name + ".part")
    temp.write_bytes(program)
    try:
        temp.chmod(0o755)
        check = subprocess.run(  # noqa: S603
            [str(temp), "-version"], capture_output=True, text=True, timeout=30, check=False
        )
        if check.returncode != 0 or "fpcalc" not in (check.stdout + check.stderr).lower():
            raise InstallError("The downloaded fpcalc would not start on this computer.")
        os.replace(temp, target)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError(f"The downloaded fpcalc would not start: {exc}") from None
    finally:
        temp.unlink(missing_ok=True)
    return target
