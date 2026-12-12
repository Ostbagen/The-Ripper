"""Suggest track boundaries from quiet gaps.

Silence is only one clue. Quiet passages, crossfades and live albums will fool
it, so results are suggestions for the user to review.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

WINDOW_SECONDS = 0.05


@dataclass(frozen=True)
class Suggestion:
    frame: int
    confidence: str  # low | medium
    evidence: str


def suggest(
    path: Path,
    threshold_db: float = -45.0,
    min_gap: float = 1.5,
    pre_roll: float = 0.3,
    progress: Callable[[float], None] = lambda f: None,
) -> list[Suggestion]:
    with sf.SoundFile(path) as file:
        rate = file.samplerate
        window = max(1, int(rate * WINDOW_SECONDS))
        total = max(1, file.frames)
        levels = []
        done = 0
        while len(block := file.read(window * 200, dtype="float32", always_2d=True)):
            edges = np.arange(0, len(block), window)
            counts = np.diff(np.append(edges, len(block)))
            power = np.add.reduceat(np.square(block).max(axis=1), edges) / counts
            levels.append(10 * np.log10(power + 1e-12))
            done += len(block)
            progress(done / total)
    if not levels:
        return []
    db = np.concatenate(levels)
    quiet = np.concatenate([[False], db < threshold_db, [False]])
    starts, ends = np.flatnonzero(np.diff(quiet.astype(np.int8))).reshape(-1, 2).T
    results = []
    for start, end in zip(starts, ends, strict=True):
        length = (end - start) * window / rate
        if length < min_gap or start == 0 or end == len(db):
            continue  # too short, or lead-in / run-out rather than a gap between tracks
        # Cut shortly before the music returns, keeping the gap with the previous track.
        frame = max(int(start * window), int(end * window - pre_roll * rate))
        margin = threshold_db - float(np.median(db[start:end]))
        confidence = "medium" if length >= 2 * min_gap and margin >= 6 else "low"
        results.append(
            Suggestion(frame, confidence, f"{length:.1f} s below {threshold_db:.0f} dBFS")
        )
    return results
