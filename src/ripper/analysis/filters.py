"""Rumble and mains-hum removal with one long linear-phase filter (pure numpy).

*Linear phase* means every frequency is delayed by the same amount, which is then undone, so
the filter changes levels only; it does not smear the timing of attacks the way an ordinary
recursive high-pass does. The price is a long filter (about 3 seconds of ringing at 44.1 kHz),
which is irrelevant offline.

* Rumble: a 4th-order Butterworth-shaped high-pass (24 dB per octave) at a cutoff you choose.
* Hum: narrow notches at mains harmonics, but only where a steady line really stands out from
  the spectrum around it in most of the recording, and only as deep as it stands out. Music has
  notes near 100 or 150 Hz too, so a harmonic that comes and goes is left alone.

Nothing here knows what is music; the numbers it reports are what to judge it by.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

HALF = 1 << 16  # the kernel is 2*HALF + 1 taps
STEP = 1 << 18  # output samples per FFT block
FFT = 1 << 19  # >= STEP + 2*HALF + (2*HALF + 1) - 1
SCAN = 1 << 17  # hum analysis frame (about 0.34 Hz per bin at 44.1 kHz)
MAX_FRAMES = 120
NOTCH_SIGMA = 1.2  # Hz, width of each notch's Gaussian
HUM_HARMONICS = 10
MAX_NOTCH_DB = 24.0
MIN_STEADY = 0.9  # fraction of frames in which a line must stand out


@dataclass
class HumLine:
    hz: float
    excess_db: (
        float  # how far it stands out from the spectrum next to it (15th percentile of frames)
    )
    steady: float  # fraction of analysed frames in which it stood out by at least 4 dB
    cut_db: float  # attenuation that will be applied (0 = left alone)

    def as_dict(self) -> dict[str, float]:
        return {k: round(v, 2) for k, v in self.__dict__.items()}


def kernel(samplerate: int, highpass_hz: float, notches: list[tuple[float, float]]) -> np.ndarray:
    """Zero-phase kernel: high-pass (0 = none) times notches ``(hz, cut_db)``.

    The long window softens narrow notches, so each notch is designed deeper until the
    finished filter really cuts what was asked (within about 1 dB).
    """
    freqs = np.fft.rfftfreq(FFT, 1 / samplerate)
    base = np.ones(len(freqs))
    if highpass_hz > 0:
        with np.errstate(divide="ignore"):
            base = 1.0 / np.sqrt(1.0 + (highpass_hz / np.maximum(freqs, 1e-6)) ** 8)
        base[0] = 0.0
    design = [cut for _, cut in notches]
    window = np.blackman(2 * HALF + 1)
    lags = np.arange(-HALF, HALF + 1)
    taps = np.zeros(2 * HALF + 1)
    for _ in range(4):
        gain = base.copy()
        for (hz, _), cut in zip(notches, design, strict=True):
            depth = 1.0 - 10 ** (-cut / 20)
            gain *= 1.0 - depth * np.exp(-0.5 * ((freqs - hz) / NOTCH_SIGMA) ** 2)
        impulse = np.fft.irfft(gain, FFT)
        taps = np.concatenate((impulse[-HALF:], impulse[: HALF + 1])) * window
        for i, (hz, want) in enumerate(notches):
            actual = -20 * np.log10(abs(taps @ np.cos(2 * np.pi * hz / samplerate * lags)) + 1e-12)
            design[i] = float(np.clip(design[i] + (want - actual), 0.0, 60.0))
    return taps


def apply(
    read: Callable[[int, int], np.ndarray],
    total: int,
    taps: np.ndarray,
    on_block: Callable[[int, np.ndarray], None],
    progress: Callable[[float], None] = lambda f: None,
) -> None:
    """Filter ``total`` frames. ``read(lo, hi)`` returns float64 ``(n, channels)``; each
    filtered block is handed to ``on_block(start, block)`` in order."""
    spectrum = np.fft.rfft(taps, FFT)
    for start in range(0, total, STEP):
        end = min(start + STEP, total)
        lo, hi = start - HALF, end + HALF
        x = read(max(lo, 0), min(hi, total))
        pad_before, pad_after = max(0, -lo), max(0, hi - total)
        if pad_before or pad_after:
            x = np.pad(x, ((pad_before, pad_after), (0, 0)))
        y = np.fft.irfft(np.fft.rfft(x, FFT, axis=0) * spectrum[:, None], FFT, axis=0)
        on_block(start, y[2 * HALF : 2 * HALF + (end - start)])
        progress(end / total)


def scan_hum(
    read: Callable[[int, int], np.ndarray], total: int, samplerate: int, threshold_db: float = 6.0
) -> tuple[float, list[HumLine]]:
    """Look for a steady mains line (50 or 60 Hz) and its harmonics.

    Returns the mains frequency that fits better and, for each of its first harmonics, how
    strongly it stands out and what cut would be applied.
    """
    if total < SCAN:
        return 0.0, []
    starts = np.linspace(0, total - SCAN, min(MAX_FRAMES, max(1, total // SCAN * 2))).astype(int)
    window = np.hanning(SCAN)
    bins = np.fft.rfftfreq(SCAN, 1 / samplerate)
    spectra = []
    for s in starts:
        x = read(int(s), int(s) + SCAN).mean(axis=1)
        spectra.append(np.abs(np.fft.rfft((x - x.mean()) * window)) ** 2 + 1e-30)
    power = np.array(spectra)  # frames x bins
    best: tuple[float, list[HumLine]] = (0.0, [])
    best_score = -1.0
    for mains in (50.0, 60.0):
        maybe = [_line(power, bins, mains * k, threshold_db) for k in range(1, HUM_HARMONICS + 1)]
        lines = [x for x in maybe if x is not None]
        score = sum(x.excess_db for x in lines if x.cut_db > 0)
        if score > best_score:
            best, best_score = (mains, lines), score
    return best


def _line(power: np.ndarray, bins: np.ndarray, hz: float, threshold_db: float) -> HumLine | None:
    if hz >= bins[-1] * 0.5:
        return None
    step = bins[1]
    peak = (np.abs(bins - hz) <= 0.7).nonzero()[0]
    ring = ((np.abs(bins - hz) >= 1.5) & (np.abs(bins - hz) <= 6.0)).nonzero()[0]
    if not len(peak) or not len(ring) or step > 1.0:
        return None
    ratio = 10 * np.log10(power[:, peak].max(axis=1) / np.median(power[:, ring], axis=1))
    excess = float(np.percentile(ratio, 15))  # a line must be there in most frames, not just some
    steady = float((ratio >= 4.0).mean())
    cut = 0.0
    if excess >= threshold_db and steady >= MIN_STEADY:
        cut = float(min(MAX_NOTCH_DB, excess - 1.0))
    return HumLine(hz, excess, steady, cut)


def subsonic_db(
    read: Callable[[int, int], np.ndarray], total: int, samplerate: int, cutoff: float
) -> tuple[float, float]:
    """RMS level (dBFS) below ``cutoff`` Hz and of the whole signal, from sampled frames."""
    if total < SCAN:
        return -200.0, -200.0
    starts = np.linspace(0, total - SCAN, min(MAX_FRAMES, max(1, total // SCAN * 2))).astype(int)
    window = np.hanning(SCAN)
    bins = np.fft.rfftfreq(SCAN, 1 / samplerate)
    low = whole = 0.0
    for s in starts:
        x = read(int(s), int(s) + SCAN).mean(axis=1)
        p = np.abs(np.fft.rfft(x * window)) ** 2
        low += float(p[(bins > 1) & (bins < cutoff)].sum())
        whole += float(p.sum())
    norm = len(starts) * SCAN * float((window**2).sum())
    return (
        10 * np.log10(2 * low / norm + 1e-20) + 3.0,
        10 * np.log10(2 * whole / norm + 1e-20) + 3.0,
    )
