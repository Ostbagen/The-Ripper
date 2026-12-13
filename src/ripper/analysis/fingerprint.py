"""Acoustic fingerprints through Chromaprint's ``fpcalc`` program.

``fpcalc`` is an external tool (it is not bundled). We run it on a short temporary WAV
cut from the master, so the master is only ever read. Only the fingerprint, never the
audio, is sent to a recognition service.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

FPCALC_ENV = "FPCALC"
ANALYSE_SECONDS = 120  # fpcalc's own default: fingerprint the first two minutes
MIN_SECONDS = 20.0


class FingerprintError(RuntimeError):
    pass


@dataclass(frozen=True)
class Fingerprint:
    duration: float  # seconds of the whole track, as AcoustID expects
    value: str


def find_fpcalc() -> str | None:
    configured = os.environ.get(FPCALC_ENV)
    if configured:
        return configured if Path(configured).is_file() else None
    return shutil.which("fpcalc")


def parse_output(text: str) -> tuple[float, str]:
    duration, value = None, None
    for line in text.splitlines():
        key, _, rest = line.partition("=")
        if key == "DURATION":
            duration = float(rest)
        elif key == "FINGERPRINT":
            value = rest.strip()
    if duration is None or not value:
        raise FingerprintError("fpcalc gave no fingerprint (is the audio silent or too short?)")
    return duration, value


def fingerprint_region(
    master: Path, start: int, end: int, fpcalc: str | None = None, timeout: float = 60.0
) -> Fingerprint:
    """Fingerprint frames ``[start, end)`` of ``master`` (read-only)."""
    fpcalc = fpcalc or find_fpcalc()
    if not fpcalc:
        raise FingerprintError(
            "fpcalc (Chromaprint) was not found. Install it, or set the FPCALC "
            "environment variable to its path."
        )
    with sf.SoundFile(master) as source:
        rate = source.samplerate
        if (end - start) / rate < MIN_SECONDS:
            raise FingerprintError("this track is too short to fingerprint reliably")
        source.seek(start)
        keep = min(end - start, ANALYSE_SECONDS * rate)
        audio = source.read(keep, dtype="float32", always_2d=True)
    if float(np.abs(audio).max(initial=0.0)) < 1e-4:
        raise FingerprintError("this part of the recording is silent")
    with tempfile.TemporaryDirectory(prefix="ripper-fp-") as folder:
        clip = Path(folder) / "clip.wav"
        sf.write(clip, audio, rate, subtype="PCM_16")
        try:
            done = subprocess.run(
                [fpcalc, "-length", str(ANALYSE_SECONDS), str(clip)],
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FingerprintError(f"fpcalc could not run: {exc}") from exc
    if done.returncode != 0:
        raise FingerprintError(f"fpcalc failed: {done.stderr.strip()[:200]}")
    _, value = parse_output(done.stdout)
    # AcoustID wants the length of the whole track, not just the part analysed.
    return Fingerprint((end - start) / rate, value)
