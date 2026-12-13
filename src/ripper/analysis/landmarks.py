"""Landmark fingerprints: a small, pure-numpy take on the "constellation" method.

The idea is the published one used by audio-recognition systems in general (Wang, 2003, and
open implementations such as audfprint): find strong spectral peaks, pair each with a few
peaks just after it, and hash every pair as (frequency 1, frequency difference, time
difference). Two recordings of one song share many such hashes at one consistent time
offset, even when one is noisy, louder, EQ'd differently or starts at another moment.

This is my own implementation, not a port of any code. Choices made here, all **tuned on
synthetic audio only, never on real vinyl or tape**: 8 kHz analysis band 0-4 kHz, 64 ms
windows every 32 ms, a spectral-tilt correction so differing EQ or RIAA curves matter less,
at most ``PEAKS_PER_SECOND`` peaks per second, fan-out of ``FAN_OUT`` pairs per anchor.
Recordings played at a different speed will not match once the drift within a window
exceeds a few frames (about 1% is the practical limit here).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

BAND_HZ = 4000.0
BINS = 256  # 0-4 kHz in steps of 15.625 Hz, whatever the sample rate
WINDOW_S = 0.064
HOP_S = 0.032
FRAME_SECONDS = HOP_S
PEAK_NEIGHBOURHOOD = (9, 21)  # frames, bins either side (full width) for a local maximum
PEAKS_PER_SECOND = 20
FAN_OUT = 3
MAX_DT = 63  # frames between the two peaks of a pair
MAX_DF = 31  # bins
MAX_SECONDS = 360.0  # longest stretch stored per track


def _fast_length(n: int) -> int:
    """Smallest 2/3/5-smooth number >= n (FFT sizes numpy handles quickly)."""
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1


def spectrogram(mono: np.ndarray, rate: int) -> np.ndarray:
    """Log-magnitude, shape (frames, BINS), tilt-corrected. Independent of ``rate``."""
    win = max(64, round(WINDOW_S * rate))
    hop = max(1, round(HOP_S * rate))
    size = _fast_length(win)
    window = np.hanning(win).astype(np.float32)
    freqs = np.arange(size // 2 + 1) * (rate / size)
    grid = np.arange(BINS) * (BAND_HZ / BINS)
    pos = np.interp(grid, freqs, np.arange(len(freqs)))
    lo = np.floor(pos).astype(int)
    frac = (pos - lo).astype(np.float32)
    hi = np.minimum(lo + 1, len(freqs) - 1)
    count = 1 + max(0, (len(mono) - win) // hop)
    out = np.empty((count, BINS), dtype=np.float32)
    chunk = 256
    for first in range(0, count, chunk):
        last = min(count, first + chunk)
        idx = np.arange(first, last)[:, None] * hop + np.arange(win)[None, :]
        frames = mono[idx] * window
        mag = np.abs(np.fft.rfft(frames, n=size, axis=1)).astype(np.float32)
        out[first:last] = mag[:, lo] * (1 - frac) + mag[:, hi] * frac
    out = np.log1p(out * 50.0)
    # remove the slowly varying spectral shape, so EQ / RIAA differences matter less
    kernel = 33
    pad = np.pad(out, ((0, 0), (kernel // 2, kernel // 2)), mode="edge")
    csum = np.cumsum(pad, axis=1, dtype=np.float64)
    csum = np.concatenate([np.zeros((len(out), 1)), csum], axis=1)
    smooth = (csum[:, kernel:] - csum[:, :-kernel]) / kernel
    return (out - smooth).astype(np.float32)


def _running_max(a: np.ndarray, width: int, axis: int) -> np.ndarray:
    half = width // 2
    pad = [(0, 0), (0, 0)]
    pad[axis] = (half, half)
    padded = np.pad(a, pad, mode="constant", constant_values=-np.inf)
    windows = np.lib.stride_tricks.sliding_window_view(padded, width, axis=axis)
    return windows.max(axis=-1)


def peaks(spec: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(frame, bin) arrays of the strongest local maxima, time-ordered."""
    if len(spec) == 0:
        return np.empty(0, dtype=np.int32), np.empty(0, dtype=np.int32)
    dt, df = PEAK_NEIGHBOURHOOD
    big = _running_max(_running_max(spec, df, 1), dt, 0)
    threshold = float(spec.mean() + 0.5 * spec.std())
    t, f = np.nonzero((spec >= big) & (spec > threshold))
    strength = spec[t, f]
    per_second = int(round(1.0 / HOP_S))
    keep = np.zeros(len(t), dtype=bool)
    second = t // per_second
    order = np.lexsort((-strength, second))  # by second, then strongest first
    rank = np.arange(len(order)) - np.searchsorted(second[order], second[order], side="left")
    keep[order[rank < PEAKS_PER_SECOND]] = True
    t, f = t[keep], f[keep]
    order = np.lexsort((f, t))
    return t[order].astype(np.int32), f[order].astype(np.int32)


def hashes(t: np.ndarray, f: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Pair each anchor peak with up to FAN_OUT following peaks: (hash uint32, anchor frame)."""
    out_h: list[int] = []
    out_t: list[int] = []
    n = len(t)
    for i in range(n):
        taken = 0
        j = i + 1
        while j < n and taken < FAN_OUT:
            dt = int(t[j] - t[i])
            if dt > MAX_DT:
                break
            df = int(f[j] - f[i])
            if dt >= 1 and -MAX_DF <= df <= MAX_DF:
                out_h.append((int(f[i]) << 12) | ((df + 32) << 6) | dt)
                out_t.append(int(t[i]))
                taken += 1
            j += 1
    return np.asarray(out_h, dtype=np.uint32), np.asarray(out_t, dtype=np.int32)


def landmarks(mono: np.ndarray, rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Landmark hashes and their frame times for mono audio."""
    if len(mono) < rate * 2:
        return np.empty(0, dtype=np.uint32), np.empty(0, dtype=np.int32)
    spec = spectrogram(np.asarray(mono, dtype=np.float32), rate)
    return hashes(*peaks(spec))


def region_landmarks(
    master: Path, start: int, end: int, max_seconds: float = MAX_SECONDS, skip_seconds: float = 0.0
) -> tuple[np.ndarray, np.ndarray]:
    """Landmarks of frames ``[start, end)`` of a capture (read-only), at most ``max_seconds``."""
    with sf.SoundFile(master) as source:
        rate = source.samplerate
        first = min(end, start + int(skip_seconds * rate))
        source.seek(first)
        audio = source.read(
            min(end - first, int(max_seconds * rate)), dtype="float32", always_2d=True
        )
    return landmarks(audio.mean(axis=1), rate)
