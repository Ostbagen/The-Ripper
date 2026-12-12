"""Waveform peaks, computed once and cached beside the master."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf

PER_SECOND = 50


def compute(path: Path, progress: Callable[[float], None] = lambda f: None) -> np.ndarray:
    """(buckets, 2) array of min and max across all channels."""
    with sf.SoundFile(path) as file:
        size = max(1, file.samplerate // PER_SECOND)
        total = max(1, file.frames)
        out = []
        done = 0
        while len(block := file.read(size * 256, dtype="float32", always_2d=True)):
            low, high = block.min(axis=1), block.max(axis=1)
            edges = np.arange(0, len(block), size)
            out.append(
                np.stack(
                    [np.minimum.reduceat(low, edges), np.maximum.reduceat(high, edges)], axis=1
                )
            )
            done += len(block)
            progress(done / total)
    return np.concatenate(out) if out else np.zeros((0, 2), np.float32)


def load_or_compute(master: Path, progress: Callable[[float], None] = lambda f: None) -> np.ndarray:
    cache = master.with_name("peaks.npy")
    if cache.exists() and cache.stat().st_mtime >= master.stat().st_mtime:
        try:
            return np.load(cache)
        except (OSError, ValueError):
            pass
    peaks = compute(master, progress)
    temp = master.with_name(f"peaks.{os.getpid()}.{threading.get_ident()}.npy")
    np.save(temp, peaks)
    os.replace(temp, cache)
    return peaks
