"""Split proposals guided by a release's track lengths.

Silence alone is weak evidence. Once a release is chosen we also know how long each track
should be, so we look for the quietest spot near each expected boundary. Every proposal
carries its evidence and stays a suggestion for the user to review.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

from ripper.analysis.silence import WINDOW_SECONDS


@dataclass(frozen=True)
class Proposal:
    frame: int
    confidence: str  # low | medium
    evidence: str


def envelope(
    path: Path, progress: Callable[[float], None] = lambda f: None
) -> tuple[np.ndarray, int]:
    """Level in dB per 50 ms window, and the sample rate."""
    levels = []
    with sf.SoundFile(path) as file:
        rate = file.samplerate
        window = max(1, int(rate * WINDOW_SECONDS))
        total, done = max(1, file.frames), 0
        while len(block := file.read(window * 200, dtype="float32", always_2d=True)):
            edges = np.arange(0, len(block), window)
            counts = np.diff(np.append(edges, len(block)))
            power = np.add.reduceat(np.square(block).max(axis=1), edges) / counts
            levels.append(10 * np.log10(power + 1e-12))
            done += len(block)
            progress(done / total)
    return (np.concatenate(levels) if levels else np.zeros(0)), rate


def propose(
    db: np.ndarray,
    rate: int,
    first_start: int,
    lengths: Sequence[float | None],
    reach: float = 10.0,
    quiet_db: float = -45.0,
) -> list[Proposal]:
    """Propose the start of each track after the first.

    ``first_start`` is where track 1 begins (frames); ``lengths`` are the release's track
    lengths in seconds (None if unknown). Expected positions drift when a side runs at a
    slightly different speed, so we search +-``reach`` seconds and widen the pick when the
    drift accumulates by anchoring each search on the previous pick.
    """
    window = max(1, int(rate * WINDOW_SECONDS))
    span = int(reach / WINDOW_SECONDS)
    out: list[Proposal] = []
    previous = first_start
    for number, length in enumerate(lengths[:-1], start=1):
        if length is None:
            break
        expected = previous + int(length * rate)
        centre = expected // window
        lo, hi = max(0, centre - span), min(len(db), centre + span)
        if hi - lo < 4:
            break
        # a gap is a run of quiet windows; take the quietest run's middle
        smooth = np.convolve(db[lo:hi], np.ones(5) / 5, mode="same")
        best = int(np.argmin(smooth)) + lo
        level = float(db[max(0, best - 2) : best + 3].mean())
        quiet = level < quiet_db
        # cut a little before the music returns: walk forward while still quiet
        end = best
        while end < len(db) - 1 and db[end] < quiet_db + 6:
            end += 1
        frame = max(best * window, end * window - int(0.3 * rate)) if quiet else best * window
        drift = (frame - expected) / rate
        out.append(
            Proposal(
                frame,
                "medium" if quiet and abs(drift) <= reach / 2 else "low",
                f"track {number + 1} expected near {expected / rate:.1f} s; "
                f"{'quietest point' if not quiet else 'gap'} {drift:+.1f} s away "
                f"({level:.0f} dBFS)",
            )
        )
        previous = frame
    return out
