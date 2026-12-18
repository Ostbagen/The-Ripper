"""Automatic click detection and repair for vinyl transfers (pure numpy).

Follows ``docs/RESTORATION.md``: "detect aggressively, classify conservatively, reconstruct
selectively".

1. *Detect.* Fit an autoregressive (AR) model to the local audio. The forward residual says
   "this sample does not follow from the past", the backward residual "it does not follow from
   the future". A click breaks both, a musical attack usually fits one of them, so the detector
   uses the smaller of the two, relative to a robust local noise level.
2. *Classify.* Each candidate gets a confidence from its strength, its width, what the other
   channel does, and a simplified audibility estimate (does the click stand out from the music
   around it, band by band, on an ERB-spaced scale?).
3. *Reconstruct.* Only confident candidates are rewritten, by least-squares AR interpolation
   from both sides (cubic for one- and two-sample clicks, and as a fallback).

Limits you should know about: the thresholds and confidence weights are starting points tuned on
synthetic material, not on real records, and the confidence is a score, not a probability. The
audibility model is a small heuristic, not a validated psychoacoustic model. Stereo is used to
judge candidates; reconstruction is per channel (no vector AR yet).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

# Assumed playback level for the audibility estimate: a full-scale sine is this loud.
REFERENCE_SPL = 85.0


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    summary: str
    k_high: float  # a click is seeded where the detector exceeds this many noise units
    k_low: float  # and grown outwards while it stays above this
    max_ms: float  # longer events are left alone and reported
    repair_at: float  # confidence needed to repair
    maybe_at: float  # medium band: repaired only if clearly audible, with no padding
    maybe_margin_db: float


PROFILES: dict[str, Profile] = {
    p.id: p
    for p in (
        Profile(
            "conservative",
            "Conservative",
            "Repairs obvious clicks only; anything ambiguous is left untouched.",
            8.0,
            3.0,
            2.0,
            0.60,
            1.0,
            99.0,
        ),
        Profile(
            "balanced",
            "Balanced",
            "Removes more clicks and crackle. Small risk of touching a sharp musical attack.",
            6.0,
            2.5,
            4.0,
            0.50,
            0.40,
            6.0,
        ),
        Profile(
            "aggressive",
            "Aggressive",
            "Goes after quieter and wider defects. Higher risk of altering musical transients.",
            4.5,
            2.2,
            8.0,
            0.40,
            0.30,
            3.0,
        ),
    )
}
DEFAULT_PROFILE = "conservative"

BLOCK = 16384  # samples whose events a block owns
CONTEXT = 4096  # extra samples each side, for AR estimation and event surroundings
LOCAL = 2048  # each candidate is re-judged on this much audio either side of it
SEED = 0.7  # block-level candidates use a relaxed threshold; the local re-check decides
NOISE_CHUNK = 128
PAD = 3  # samples repaired beyond each detected edge


@dataclass
class Event:
    channel: int
    start: int  # frame, inclusive (absolute)
    end: int  # frame, exclusive
    peak: float  # detector value (noise units)
    confidence: float = 0.0
    margin_db: float = 0.0
    stereo: str = ""
    action: str = "preserved"  # repaired | repaired-tight | preserved | too-long
    reason: str = ""
    method: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "start_frame": self.start,
            "end_frame": self.end,
            "samples": self.end - self.start,
            "peak": round(self.peak, 2),
            "confidence": round(self.confidence, 3),
            "audibility_margin_db": round(self.margin_db, 1),
            "stereo": self.stereo,
            "action": self.action,
            "reason": self.reason,
            "method": self.method,
        }


# -- autoregressive model --------------------------------------------------


def order_for(samplerate: int) -> int:
    return 32 if samplerate <= 48000 else 64


def fit_ar(x: np.ndarray, order: int) -> np.ndarray | None:
    """Prediction coefficients ``a`` with ``x[n] ~ sum a[k-1] x[n-k]`` (Levinson-Durbin)."""
    n = len(x)
    if n < order * 4:
        return None
    w = np.hanning(n)
    xw = (x - x.mean()) * w
    size = 1 << (2 * n - 1).bit_length()
    spectrum = np.fft.rfft(xw, size)
    r = np.fft.irfft(spectrum * np.conj(spectrum), size)[: order + 1]
    if r[0] <= 1e-18:
        return None
    r = r.copy()
    r[0] *= 1.0 + 1e-9  # tiny white-noise correction keeps the recursion stable
    a = np.zeros(order)
    err = r[0]
    for i in range(order):
        acc = r[i + 1] - np.dot(a[:i], r[i:0:-1][:i]) if i else r[1]
        k = acc / err
        prev = a[:i].copy()
        a[:i] = prev - k * prev[::-1]
        a[i] = k
        err *= 1.0 - k * k
        if err <= 0:
            return None
    return a


def residuals(x: np.ndarray, a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Forward and backward prediction errors, aligned with ``x`` (edges are zero)."""
    p = len(a)
    c = np.concatenate(([1.0], -a))
    forward = np.convolve(x, c)[: len(x)]
    backward = np.convolve(x[::-1], c)[: len(x)][::-1]
    forward[:p] = 0.0
    backward[len(x) - p :] = 0.0
    return forward, backward


def noise_level(e: np.ndarray, floor: float) -> np.ndarray:
    """Robust local scale of the residual (median absolute deviation per chunk, interpolated)."""
    n = len(e)
    chunks = max(1, n // NOISE_CHUNK)
    trimmed = np.abs(e[: chunks * NOISE_CHUNK]).reshape(chunks, -1)
    med = np.median(trimmed, axis=1) * 1.4826
    if chunks == 1:
        return np.full(n, max(float(med[0]), floor))
    centres = (np.arange(chunks) + 0.5) * NOISE_CHUNK
    sigma = np.interp(np.arange(n), centres, med)
    return np.maximum(sigma, floor)


def detector(x: np.ndarray, a: np.ndarray, floor: float) -> tuple[np.ndarray, np.ndarray]:
    """Bidirectional click statistic in noise units, and the forward residual."""
    forward, backward = residuals(x, a)
    # The scale comes from each direction's own residual, not from their minimum (which would
    # be biased low). The median keeps clicks from inflating it.
    sigma = np.maximum(noise_level(forward, floor), noise_level(backward, floor))
    stat = np.minimum(np.abs(forward), np.abs(backward)) / sigma
    return stat, forward


def candidates(
    stat: np.ndarray, profile: Profile, samplerate: int, seed: float = 1.0
) -> list[tuple[int, int, float]]:
    """Group the statistic into regions: seeded high, grown while above the low threshold."""
    above = stat >= profile.k_low
    if not above.any():
        return []
    edges = np.diff(above.astype(np.int8), prepend=0, append=0)
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1)
    found: list[tuple[int, int, float]] = []
    for s, e in zip(starts, ends, strict=True):
        peak = float(stat[s:e].max())
        if peak >= profile.k_high * seed:
            found.append((int(s), int(e), peak))
    # Regions separated by a few samples are one damaged region.
    gap = max(4, order_for(samplerate) // 4)
    merged: list[tuple[int, int, float]] = []
    for lo, hi, top in found:
        if merged and lo - merged[-1][1] <= gap:
            first, _, best = merged[-1]
            merged[-1] = (first, hi, max(best, top))
        else:
            merged.append((lo, hi, top))
    return merged


# -- reconstruction --------------------------------------------------------


def interpolate_ar(x: np.ndarray, start: int, end: int, a: np.ndarray) -> np.ndarray | None:
    """Least-squares AR interpolation of ``x[start:end]`` from the samples around it."""
    p = len(a)
    m = end - start
    lo = start - p
    hi = end + p
    if m <= 0 or lo < 0 or hi > len(x):
        return None
    c = np.concatenate(([1.0], -a))
    r = np.array([np.dot(c[: p + 1 - k], c[k:]) for k in range(p + 1)])
    idx = np.arange(lo, hi)
    unknown = (idx >= start) & (idx < end)
    lag = np.abs(idx[:, None] - idx[None, :])
    phi = np.where(lag <= p, r[np.minimum(lag, p)], 0.0)
    known = ~unknown
    a_uu = phi[np.ix_(unknown, unknown)]
    b = -phi[np.ix_(unknown, known)] @ x[idx[known]]
    try:
        return np.linalg.solve(a_uu, b)
    except np.linalg.LinAlgError:
        return None


def interpolate_cubic(x: np.ndarray, start: int, end: int) -> np.ndarray | None:
    """Cubic through four samples on each side (falls back to a line near the edges)."""
    m = end - start
    if start < 4 or end + 4 > len(x) or m <= 0:
        return None
    left = np.arange(start - 4, start)
    right = np.arange(end, end + 4)
    idx = np.concatenate((left, right))
    coef = np.polyfit(idx - start, x[idx], 3)
    return np.polyval(coef, np.arange(m))


def reconstruct(
    x: np.ndarray, start: int, end: int, a: np.ndarray
) -> tuple[np.ndarray | None, str]:
    """Best estimate of the damaged samples, with the method used, or ``None``."""
    m = end - start
    if m <= 2:
        cubic = interpolate_cubic(x, start, end)
        if cubic is not None:
            return cubic, "cubic"
    est = interpolate_ar(x, start, end, a)
    before = x[max(0, start - 64) : start]
    after = x[end : end + 64]
    around = np.concatenate((before, after))
    limit = 1.5 * float(np.abs(around).max(initial=1e-9)) + 1e-6
    if est is not None and np.all(np.isfinite(est)) and np.abs(est).max() <= limit:
        return est, "ar"
    cubic = interpolate_cubic(x, start, end)
    if cubic is not None and np.abs(cubic).max() <= limit:
        return cubic, "cubic"
    return None, ""


# -- classification --------------------------------------------------------


def _erb_edges(samplerate: int, n: int) -> np.ndarray:
    """FFT bin edges of ERB-spaced bands from 50 Hz up to 16 kHz (or Nyquist)."""
    top = min(16000.0, samplerate / 2 * 0.95)

    def erb_number(f: float) -> float:
        return 21.4 * np.log10(4.37e-3 * f + 1.0)

    numbers = np.arange(erb_number(50.0), erb_number(top), 1.0)
    freqs = (10 ** (numbers / 21.4) - 1.0) / 4.37e-3
    bins = np.unique(np.round(freqs / samplerate * n).astype(int))
    return np.append(bins, int(top / samplerate * n))


def audibility_margin(clean: np.ndarray, damage: np.ndarray, centre: int, samplerate: int) -> float:
    """How far (dB) the removed click rises above what the music around it masks.

    ``clean`` is the repaired signal, ``damage`` the removed difference (same length); both are
    looked at in a short Hann window centred on ``centre``. Positive means likely audible.
    Simplified model: ERB-spaced bands, upward-and-downward spreading of the music's level, a
    fixed offset below it, and Terhardt's absolute threshold of hearing. Not validated against
    listening tests.
    """
    n = 1 << max(7, round(float(np.log2(0.012 * samplerate))))
    lo = max(0, min(len(clean) - n, centre - n // 2))
    if len(clean) < n:
        return 0.0
    w = np.hanning(n)
    norm = n * float((w**2).sum())
    spec_x = np.abs(np.fft.rfft(clean[lo : lo + n] * w)) ** 2 * 2 / norm
    spec_d = np.abs(np.fft.rfft(damage[lo : lo + n] * w)) ** 2 * 2 / norm
    edges = _erb_edges(samplerate, n)
    bands = len(edges) - 1
    if bands < 4:
        return 0.0
    px = np.add.reduceat(spec_x, edges[:-1])[:bands] + 1e-20
    pd = np.add.reduceat(spec_d, edges[:-1])[:bands] + 1e-20
    to_spl = REFERENCE_SPL + 3.0  # a full-scale sine has mean square 0.5
    lx = 10 * np.log10(px) + to_spl
    ld = 10 * np.log10(pd) + to_spl
    steps = np.abs(np.arange(bands)[:, None] - np.arange(bands)[None, :])
    spread = lx[None, :] - 12.0 * steps  # music level reaching each band
    mask = spread.max(axis=1) - 8.0
    centres = np.sqrt(edges[:-1] * np.maximum(edges[1:], edges[:-1] + 1))[:bands]
    khz = np.maximum(centres * samplerate / n / 1000.0, 0.05)
    ath = 3.64 * khz**-0.8 - 6.5 * np.exp(-0.6 * (khz - 3.3) ** 2) + 1e-3 * khz**4
    return float((ld - np.maximum(mask, ath)).max())


def _stereo(
    event: Event, others: list[tuple[np.ndarray, np.ndarray]], channel: int
) -> tuple[str, float]:
    """Judge a candidate by what the other channel did at the same place."""
    if len(others) < 2:
        return "mono", 0.9
    stat_o, fwd_o = others[1 - channel]
    _, fwd_s = others[channel]
    s, e = event.start, event.end
    seen = float(stat_o[max(0, s - 2) : e + 2].max())
    if seen < 3.0:
        return "one channel only", 1.0
    a = fwd_s[s:e]
    b = fwd_o[s:e]
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    rho = float((a * b).sum() / denom) if denom > 0 else 0.0
    if rho < -0.6:
        return "both channels, opposite phase", 1.0
    if rho > 0.6:
        return "both channels, same phase (may be music)", 0.5
    return "both channels, unrelated", 0.85


def _attack_factor(forward: np.ndarray, start: int, end: int) -> float:
    """A click leaves the audio around it alike; an attack or decay changes its character."""
    before = forward[max(0, start - 160) : max(0, start - 8)]
    after = forward[end + 8 : end + 160]
    if len(before) < 64 or len(after) < 64:
        return 1.0
    b = float(np.median(np.abs(before))) + 1e-12
    a = float(np.median(np.abs(after))) + 1e-12
    return 0.5 if max(a / b, b / a) > 3.0 else 1.0


def _confidence(event: Event, profile: Profile, samplerate: int, stereo: float) -> float:
    strength = 0.7 + 0.3 * float(np.clip(np.log2(event.peak / profile.k_high) / 2, 0, 1))
    ms = (event.end - event.start) / samplerate * 1000
    width = 1.0 - 0.4 * float(np.clip((ms - 0.5) / max(profile.max_ms - 0.5, 0.1), 0, 1))
    audible = float(np.interp(event.margin_db, [-6.0, 0.0, 6.0], [0.2, 0.6, 1.0]))
    return strength * width * stereo * audible


# -- one block ------------------------------------------------------------


def process_block(
    chunk: np.ndarray,
    own: tuple[int, int],
    offset: int,
    profile: Profile,
    samplerate: int,
    floor: float,
) -> tuple[np.ndarray, list[Event]]:
    """Find and repair events whose start lies in ``own`` (chunk indices).

    ``chunk`` is ``(frames, channels)`` float64. Returns the possibly repaired chunk and every
    event considered, with frames made absolute by ``offset``.
    """
    order = order_for(samplerate)
    frames, channels = chunk.shape
    work = chunk.copy()
    models: list[np.ndarray | None] = []
    stats: list[tuple[np.ndarray, np.ndarray]] = []
    zero = np.zeros(frames)
    for ch in range(channels):
        x = chunk[:, ch]
        a = fit_ar(x, order)
        if a is not None:
            stat, fwd = detector(x, a, floor)
            # Second look: refit on audio with the obvious clicks taken out.
            cleaned = x.copy()
            for s, e, _ in candidates(stat, profile, samplerate):
                est = interpolate_cubic(cleaned, s, e) if e - s < 200 else None
                if est is not None:
                    cleaned[s:e] = est
            refit = fit_ar(cleaned, order)
            if refit is not None:
                a = refit
                stat, fwd = detector(x, a, floor)
        else:
            stat, fwd = zero, zero
        models.append(a)
        stats.append((stat, fwd))
    events: list[Event] = []
    max_len = int(profile.max_ms / 1000 * samplerate)
    seeds = [
        candidates(stats[ch][0], profile, samplerate, SEED) if models[ch] is not None else []
        for ch in range(channels)
    ]
    for ch in range(channels):
        if models[ch] is None:
            continue
        for s, e, _ in seeds[ch]:
            if not own[0] <= s - PAD < own[1]:
                continue
            if e - s > max_len:
                peak = float(stats[ch][0][s:e].max())
                if peak >= profile.k_high:
                    event = Event(ch, s, e, peak)
                    event.action = "too-long"
                    event.reason = "wider than this profile repairs"
                    events.append(event)
                continue
            # Re-judge on audio centred on the event, so the verdict does not depend on where
            # this block happens to start.
            lo, hi = max(0, s - LOCAL), min(frames, e + LOCAL)
            local = _local_views(chunk, lo, hi, seeds, profile, samplerate, floor, order)
            found = _local_region(local[ch], s - lo, e - lo, profile, samplerate)
            if found is None:
                continue
            a, (ls, le, peak), views = found
            s2, e2 = ls + lo, le + lo
            event = Event(ch, s2, e2, peak)
            if e2 - s2 > max_len:
                event.action = "too-long"
                event.reason = "wider than this profile repairs"
                events.append(event)
                continue
            rel = Event(ch, ls, le, peak)
            event.stereo, factor = _stereo(rel, [v[1:] for v in local], ch)
            ps, pe = max(order, s2 - PAD, own[0]), min(frames - order, e2 + PAD)
            est, method = reconstruct(work[:, ch], ps, pe, a)
            if est is None:
                event.reason = "no safe reconstruction"
                events.append(event)
                continue
            clean = work[lo:hi, ch].copy()
            damage = np.zeros(hi - lo)
            damage[ps - lo : pe - lo] = work[ps:pe, ch] - est
            clean[ps - lo : pe - lo] = est
            event.margin_db = audibility_margin(clean, damage, (ps + pe) // 2 - lo, samplerate)
            attack = _attack_factor(views[1], ls, le)
            if attack < 1.0:
                event.stereo += "; level changes around it (may be an attack)"
            event.confidence = _confidence(event, profile, samplerate, factor * attack)
            event.method = method
            if event.confidence >= profile.repair_at:
                event.action = "repaired"
            elif (
                event.confidence >= profile.maybe_at and event.margin_db >= profile.maybe_margin_db
            ):
                # Medium confidence, clearly audible: repair only the detected samples.
                ps, pe = max(order, s2, own[0]), min(frames - order, e2)
                est, method = reconstruct(work[:, ch], ps, pe, a)
                if est is None:
                    event.reason = "no safe reconstruction"
                    events.append(event)
                    continue
                event.action, event.method = "repaired-tight", method
            else:
                event.reason = (
                    "inaudible next to the music"
                    if event.margin_db < 0
                    else "not confident enough to change"
                )
                events.append(event)
                continue
            work[ps:pe, ch] = np.clip(est, -1.0, 1.0 - 2**-31)
            event.start, event.end = ps, pe
            events.append(event)
    for event in events:
        event.start += offset
        event.end += offset
    return work, events


def _local_views(
    chunk: np.ndarray,
    lo: int,
    hi: int,
    seeds: list[list[tuple[int, int, float]]],
    profile: Profile,
    samplerate: int,
    floor: float,
    order: int,
) -> list[tuple[np.ndarray | None, np.ndarray, np.ndarray]]:
    """Per channel: an AR model fitted on this window (other clicks taken out), and the
    detector statistic and forward residual over it."""
    views: list[tuple[np.ndarray | None, np.ndarray, np.ndarray]] = []
    for ch in range(chunk.shape[1]):
        x = chunk[lo:hi, ch]
        cleaned = x.copy()
        for s, e, _ in seeds[ch]:
            if s < hi and e > lo and e - s < 200:
                est = interpolate_cubic(cleaned, max(0, s - lo), min(hi - lo, e - lo))
                if est is not None:
                    cleaned[max(0, s - lo) : min(hi - lo, e - lo)] = est
        a = fit_ar(cleaned, order)
        if a is None:
            zero = np.zeros(hi - lo)
            views.append((None, zero, zero))
        else:
            stat, fwd = detector(x, a, floor)
            views.append((a, stat, fwd))
    return views


def _local_region(
    view: tuple[np.ndarray | None, np.ndarray, np.ndarray],
    s: int,
    e: int,
    profile: Profile,
    samplerate: int,
) -> tuple[np.ndarray, tuple[int, int, float], tuple[np.ndarray, np.ndarray]] | None:
    """The region the local statistic puts where the block-level candidate was, if any."""
    a, stat, fwd = view
    if a is None:
        return None
    best: tuple[int, int, float] | None = None
    for ls, le, peak in candidates(stat, profile, samplerate):
        if ls < e + PAD and le > s - PAD and (best is None or peak > best[2]):
            best = (ls, le, peak)
    if best is None:
        return None
    return a, best, (stat, fwd)
