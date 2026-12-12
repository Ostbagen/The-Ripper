"""Level measurement on raw PCM blocks (never called from the audio callback)."""

from __future__ import annotations

import numpy as np


def to_float(data: bytes, sample_format: str, channels: int) -> np.ndarray:
    """Return (frames, channels) floats in [-1, 1)."""
    if sample_format == "int16":
        values = np.frombuffer(data, "<i2") / 32768.0
    elif sample_format == "int32":
        values = np.frombuffer(data, "<i4") / 2147483648.0
    else:
        raw = np.frombuffer(data, np.uint8).reshape(-1, 3)
        wide = np.zeros((len(raw), 4), np.uint8)
        wide[:, 1:] = raw
        values = wide.view("<i4")[:, 0] / 2147483648.0
    return values.reshape(-1, channels)


def measure(block: np.ndarray) -> tuple[list[float], list[float], list[bool]]:
    """Per-channel peak, RMS and clip flag (a sample at digital full scale)."""
    magnitude = np.abs(block)
    peak = magnitude.max(axis=0)
    rms = np.sqrt(np.mean(np.square(block), axis=0))
    clipped = peak >= 32767 / 32768
    return peak.tolist(), rms.tolist(), clipped.tolist()
