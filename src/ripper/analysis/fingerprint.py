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
    value: str  # Chromaprint's compressed text form (what AcoustID takes)
    raw: tuple[int, ...] = ()  # the same fingerprint as 32-bit numbers, for local matching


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


def parse_raw(text: str) -> tuple[float, tuple[int, ...]]:
    """Parse ``fpcalc -raw`` output (comma-separated numbers, possibly negative)."""
    duration, value = parse_output(text)
    try:
        return duration, tuple(int(x) & 0xFFFFFFFF for x in value.split(",") if x.strip())
    except ValueError as exc:
        raise FingerprintError("fpcalc gave an unreadable raw fingerprint") from exc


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
        text = _run(fpcalc, ["-length", str(ANALYSE_SECONDS)], clip, timeout)
        raw_text = _run(fpcalc, ["-raw", "-length", str(ANALYSE_SECONDS)], clip, timeout)
    _, value = parse_output(text)
    _, raw = parse_raw(raw_text)
    # AcoustID wants the length of the whole track, not just the part analysed.
    return Fingerprint((end - start) / rate, value, raw)


def _run(fpcalc: str, options: list[str], clip: Path, timeout: float) -> str:
    try:
        done = subprocess.run(
            [fpcalc, *options, str(clip)],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FingerprintError(f"fpcalc could not run: {exc}") from exc
    if done.returncode != 0:
        raise FingerprintError(f"fpcalc failed: {done.stderr.strip()[:200]}")
    return done.stdout


def clip_flac(master: Path, start: int, end: int, seconds: float = 20.0) -> bytes:
    """A short mono FLAC clip from the middle of a track, for services that take audio.

    Taken a quarter of the way in, away from run-in and run-out. The master is only read.
    """
    import io

    with sf.SoundFile(master) as source:
        rate = source.samplerate
        length = (end - start) / rate
        if length < 8.0:
            raise FingerprintError("this track is too short to send for recognition")
        take = min(seconds, length * 0.6)
        offset = start + int(max(0.0, min(length * 0.25, length - take)) * rate)
        source.seek(offset)
        audio = source.read(int(take * rate), dtype="float32", always_2d=True)
    mono = audio.mean(axis=1)
    if float(np.abs(mono).max(initial=0.0)) < 0.1 * float(np.abs(audio).max(initial=0.0)):
        mono = audio[:, 0]  # the channels cancel when mixed (opposite phase): keep one
    if float(np.abs(mono).max(initial=0.0)) < 1e-4:
        raise FingerprintError("this part of the recording is silent")
    out = io.BytesIO()
    sf.write(out, mono, rate, format="FLAC", subtype="PCM_16")
    return out.getvalue()
