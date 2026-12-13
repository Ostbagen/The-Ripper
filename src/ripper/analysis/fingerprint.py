"""Acoustic fingerprints through Chromaprint's ``fpcalc`` program.

``fpcalc`` is an external tool. It is not bundled; the app downloads it once if missing
(see ``fpcalc_install``). We run it on a short temporary WAV cut from the master, so the
master is only ever read. Only the fingerprint, never the audio, is sent to AcoustID.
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


def find_fpcalc(tools_dir: Path | None = None) -> str | None:
    """The FPCALC variable, then PATH, then the copy the app downloaded into ``tools_dir``."""
    configured = os.environ.get(FPCALC_ENV)
    if configured:
        return configured if Path(configured).is_file() else None
    if found := shutil.which("fpcalc"):
        return found
    if tools_dir is not None:
        own = tools_dir / ("fpcalc.exe" if os.name == "nt" else "fpcalc")
        if own.is_file():
            return str(own)
    return None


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
    return clip_with_position(master, start, end, seconds)[0]


def clip_with_position(
    master: Path, start: int, end: int, seconds: float = 20.0
) -> tuple[bytes, float]:
    """A short mono FLAC clip for services that take audio, and where it starts (seconds
    into the track).

    The clip is the steadiest, loudest stretch between 10% and 90% of the track, so it
    avoids quiet intros, gaps and run-out. The master is only read.
    """
    import io

    with sf.SoundFile(master) as source:
        rate = source.samplerate
        length = (end - start) / rate
        if length < 8.0:
            raise FingerprintError("this track is too short to send for recognition")
        take = min(seconds, length * 0.6)
        source.seek(start)
        whole = source.read(end - start, dtype="float32", always_2d=True)
    seconds_count = max(1, int(length))
    level = np.array(
        [
            float(np.sqrt(np.mean(np.square(whole[int(i * rate) : int((i + 1) * rate)]))))
            if int((i + 1) * rate) <= len(whole)
            else 0.0
            for i in range(seconds_count)
        ]
    )
    window = max(1, int(take))
    first, last = int(length * 0.1), max(int(length * 0.9) - window, int(length * 0.1))
    floor = 0.25 * float(np.median(level)) if level.size else 0.0
    best_at, best_score = first, -1.0
    for at in range(first, last + 1):
        part = level[at : at + window]
        if not part.size:
            continue
        score = float(part.mean()) * (0.3 if float(part.min()) < floor else 1.0)
        if score > best_score:
            best_at, best_score = at, score
    audio = whole[int(best_at * rate) : int((best_at + take) * rate)]
    mono = audio.mean(axis=1)
    if float(np.abs(mono).max(initial=0.0)) < 0.1 * float(np.abs(audio).max(initial=0.0)):
        mono = audio[:, 0]  # the channels cancel when mixed (opposite phase): keep one
    if float(np.abs(mono).max(initial=0.0)) < 1e-4:
        raise FingerprintError("this part of the recording is silent")
    out = io.BytesIO()
    sf.write(out, mono, rate, format="FLAC", subtype="PCM_16")
    return out.getvalue(), float(best_at)
