"""Steady hiss reduction by spectral subtraction (pure numpy).

This is *generic broadband noise reduction*. It is not Dolby, dbx or any other tape noise
decoder (those undo a specific encoding and need the matching decoder); it only turns down the
bins whose level is close to the estimated noise floor.

How it works: the noise floor of each frequency is the quiet end (10th percentile) of that
frequency's level over the whole recording, corrected for what that percentile means for
random noise. Each short frame is then turned down, frequency by frequency, by as much as its
level exceeds the floor, but never by more than the chosen limit, with the gains smoothed over
neighbouring frequencies and frames so isolated bins do not "twinkle". A recording with no
quiet moments gives a high floor estimate; the limit is what keeps that harmless.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

N = 2048
HOP = 512
BLOCK = 1 << 17  # output samples per block (a multiple of HOP)
CONTEXT = 4096  # extra samples each side (a multiple of HOP, at least N)
ALPHA = 1.5  # over-subtraction: removes a little more than the average noise level
PERCENTILE = 10.0
MAX_PROFILE_FRAMES = 6000
WINDOW = np.sqrt(np.hanning(N + 1)[:-1])  # sqrt-Hann: analysis and synthesis, hop N/4


@dataclass(frozen=True)
class Strength:
    id: str
    label: str
    limit_db: float


STRENGTHS = {
    s.id: s
    for s in (
        Strength("light", "Light (up to 6 dB)", 6.0),
        Strength("medium", "Medium (up to 10 dB)", 10.0),
        Strength("strong", "Strong (up to 15 dB)", 15.0),
    )
}
DEFAULT_STRENGTH = "light"


def _smooth(power: np.ndarray, axis_frames: int, axis_bins: int) -> np.ndarray:
    """Moving average over neighbouring frames (rows) and bins (columns)."""
    out = power
    for axis, size in ((0, axis_frames), (1, axis_bins)):
        if size > 1:
            pad = [(0, 0), (0, 0)]
            pad[axis] = (size // 2 + 1, size // 2)
            total = np.cumsum(np.pad(out, pad, mode="edge"), axis=axis)
            upper = np.take(total, np.arange(size, total.shape[axis]), axis=axis)
            lower = np.take(total, np.arange(total.shape[axis] - size), axis=axis)
            out = (upper - lower) / size
    return out


def _frames(x: np.ndarray) -> np.ndarray:
    return np.asarray(sliding_window_view(x, N)[::HOP] * WINDOW)


def _calibration() -> float:
    """Mean-to-percentile ratio of the smoothed level for pure noise, measured with this code."""
    rng = np.random.default_rng(1)
    power = np.abs(np.fft.rfft(_frames(rng.standard_normal(HOP * 800 + N)), axis=1)) ** 2
    smooth = _smooth(power, 1, 9)
    return float(smooth.mean() / np.percentile(smooth, PERCENTILE))


def noise_profile(read: Callable[[int, int], np.ndarray], total: int) -> np.ndarray:
    """Noise power per FFT bin for each channel, shape ``(channels, N // 2 + 1)``."""
    count = max(1, (total - N) // HOP)
    starts = np.unique(np.linspace(0, count - 1, min(count, MAX_PROFILE_FRAMES)).astype(int) * HOP)
    channels = read(0, 1).shape[1]
    rows: list[list[np.ndarray]] = [[] for _ in range(channels)]
    for s in starts:
        x = read(int(s), int(s) + N)
        for ch in range(channels):
            rows[ch].append(np.abs(np.fft.rfft(x[:, ch] * WINDOW)) ** 2)
    ratio = _calibration()
    profile = []
    for ch in range(channels):
        smooth = _smooth(np.array(rows[ch]), 1, 9)
        profile.append(np.percentile(smooth, PERCENTILE, axis=0) * ratio + 1e-30)
    return np.array(profile)


def reduce_block(x: np.ndarray, noise: np.ndarray, limit_db: float) -> np.ndarray:
    """Filtered copy of one channel's samples ``x`` (frames start at multiples of HOP)."""
    frames = _frames(x)
    spec = np.fft.rfft(frames, axis=1)
    power = _smooth(np.abs(spec) ** 2, 3, 3)
    floor = 10 ** (-limit_db / 10)  # power gain limit
    gain = np.sqrt(np.maximum(floor, 1.0 - ALPHA * noise[None, :] / (power + 1e-30)))
    gain = _smooth(gain, 5, 1)
    pieces = np.fft.irfft(spec * gain, N, axis=1) * WINDOW
    out = np.zeros(len(x))
    for i, piece in enumerate(pieces):
        out[i * HOP : i * HOP + N] += piece
    return out / 2.0  # sqrt-Hann squared sums to 2 at 75 % overlap


def apply(
    read: Callable[[int, int], np.ndarray],
    total: int,
    noise: np.ndarray,
    limit_db: float,
    on_block: Callable[[int, np.ndarray], None],
    progress: Callable[[float], None] = lambda f: None,
) -> None:
    """Reduce hiss over ``total`` frames; results go to ``on_block(start, block)`` in order."""
    channels = noise.shape[0]
    for start in range(0, total, BLOCK):
        end = min(start + BLOCK, total)
        lo, hi = start - CONTEXT, start + BLOCK + CONTEXT
        x = read(max(lo, 0), min(hi, total))
        x = np.pad(x, ((max(0, -lo), max(0, hi - total)), (0, 0)))
        done = np.stack(
            [reduce_block(x[:, ch], noise[ch], limit_db) for ch in range(channels)], axis=1
        )
        on_block(start, done[CONTEXT : CONTEXT + (end - start)])
        progress(end / total)
