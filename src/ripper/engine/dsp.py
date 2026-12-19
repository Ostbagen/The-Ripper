"""Live restoration for playback: the offline stages, run ahead of the play position.

The audio callback never sees any of this. A worker thread computes a *wet* copy of the file
(click repair, then rumble/hum filter, then hiss reduction, the same code and order as the
offline stages) a few seconds ahead of where playback is, in blocks on a fixed grid. The reader
thread then chooses, block by block, between the original (*dry*) and the wet copy and
crossfades over one block (about 45 ms) whenever the choice changes. Both are the same length
and perfectly aligned, so switching is click-free; if the wet copy is not ready yet playback
simply stays on whatever it was playing (dry at worst) rather than stopping.

Click repair is limited to the Conservative and Balanced profiles here: Aggressive needs about
real time on a laptop-class CPU, which leaves no margin. Nothing is written to disk.
"""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import soundfile as sf

from ripper.analysis import clicks, filters, hiss

BLOCK = 32768  # output samples per wet block
LOOKAHEAD = 4  # blocks computed ahead of the play position
EDGE = filters.HALF + 2 * hiss.CONTEXT  # context each side so block edges are exact
LIVE_CLICK_PROFILES = ("conservative", "balanced")
MAX_CHANNELS = 2
CLICK_CACHE = 24


@dataclass(frozen=True)
class DspSettings:
    clicks: str = ""  # "" (off), "conservative" or "balanced"
    rumble_hz: int = 0  # 0 = off
    hum: bool = False  # detect and notch steady mains hum
    hiss: str = ""  # "" (off), "light", "medium" or "strong"

    @property
    def enabled(self) -> bool:
        return bool(self.clicks or self.rumble_hz or self.hum or self.hiss)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> DspSettings:
        data = data or {}
        settings = cls(
            clicks=str(data.get("clicks") or ""),
            rumble_hz=int(data.get("rumble_hz") or 0),
            hum=bool(data.get("hum")),
            hiss=str(data.get("hiss") or ""),
        )
        if settings.clicks and settings.clicks not in LIVE_CLICK_PROFILES:
            raise ValueError(f"live click repair supports {', '.join(LIVE_CLICK_PROFILES)}")
        if settings.hiss and settings.hiss not in hiss.STRENGTHS:
            raise ValueError(f"unknown hiss strength '{settings.hiss}'")
        if not 0 <= settings.rumble_hz <= 100:
            raise ValueError("rumble cut-off must be between 0 and 100 Hz")
        return settings

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _bits(subtype: str) -> int:
    return {"PCM_16": 16, "PCM_32": 32}.get(subtype, 24)


class LiveChain:
    """Wet audio for one file, computed ahead of the play position."""

    def __init__(
        self, path: str, settings: DspSettings, cache: dict[str, Any] | None = None
    ) -> None:
        info = sf.info(path)
        self.path = path
        self.samplerate = info.samplerate
        self.channels = info.channels
        self.total = info.frames
        self.floor = 2.0 ** -(_bits(info.subtype) - 2)
        self.supported = self.channels <= MAX_CHANNELS
        self._file = sf.SoundFile(path)
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self.generation = 0
        self.settings = DspSettings()
        self._wet: dict[int, dict[int, np.ndarray]] = {}
        self._position = 0
        self._clicks: dict[int, tuple[np.ndarray, tuple[int, np.ndarray, np.ndarray] | None]] = {}
        self._click_profile = ""
        self._taps: tuple[Any, np.ndarray] | None = None
        # Measured once per file and kept across seeks (the player passes the same dict).
        self._cache: dict[str, Any] = {} if cache is None else cache
        self.error = ""
        self.configure(settings)
        self._thread = threading.Thread(target=self._run, name="live-dsp", daemon=True)
        self._thread.start()

    # -- control from the reader thread ---------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self.supported and self.settings.enabled

    def configure(self, settings: DspSettings) -> None:
        with self._lock:
            if settings == self.settings and self.generation:
                return
            self.settings = settings
            self.generation += 1
            self._wet[self.generation] = {}
            for old in [g for g in self._wet if g < self.generation - 1]:
                del self._wet[old]
        self._wake.set()

    def hint(self, frame: int) -> None:
        self._position = frame

    def fetch(self, generation: int, start: int, count: int) -> np.ndarray | None:
        """The wet samples ``[start, start+count)`` of a generation, or ``None`` if not ready."""
        with self._lock:
            blocks = self._wet.get(generation)
            if blocks is None:
                return None
            pieces = []
            frame, end = start, start + count
            while frame < end:
                block = blocks.get(frame // BLOCK)
                if block is None:
                    return None
                offset = frame - (frame // BLOCK) * BLOCK
                take = min(end - frame, len(block) - offset)
                if take <= 0:
                    return None
                pieces.append(block[offset : offset + take])
                frame += take
        return pieces[0] if len(pieces) == 1 else np.concatenate(pieces)

    def ahead_seconds(self) -> float:
        with self._lock:
            blocks = self._wet.get(self.generation, {})
            k = self._position // BLOCK
            ready = 0
            while (k + ready) in blocks:
                ready += 1
        return max(0.0, (ready * BLOCK - (self._position - k * BLOCK)) / self.samplerate)

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join()
        self._file.close()

    # -- worker thread ------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stop.is_set():
            job = self._next_job()
            if job is None:
                self._wake.wait(0.05)
                self._wake.clear()
                continue
            generation, settings, k = job
            try:
                wet = self._compute(settings, k)
            except Exception as exc:  # never take playback down with the worker
                self.error = str(exc) or type(exc).__name__
                self._wake.wait(0.5)
                continue
            with self._lock:
                if generation in self._wet:
                    self._wet[generation][k] = wet
                    keep = self._position // BLOCK - 2
                    for blocks in self._wet.values():
                        for stale in [i for i in blocks if i < keep]:
                            del blocks[stale]

    def _next_job(self) -> tuple[int, DspSettings, int] | None:
        with self._lock:
            if not self.enabled:
                return None
            blocks = self._wet.get(self.generation, {})
            first = self._position // BLOCK
            last = min(first + LOOKAHEAD, (self.total - 1) // BLOCK)
            for k in range(first, last + 1):
                if k not in blocks:
                    return self.generation, self.settings, k
        return None

    def _read(self, lo: int, hi: int) -> np.ndarray:
        """Raw audio ``[lo, hi)`` as float64, zero outside the file."""
        a, b = max(lo, 0), min(hi, self.total)
        out = np.zeros((hi - lo, self.channels))
        if b > a:
            self._file.seek(a)
            out[a - lo : b - lo] = self._file.read(b - a, dtype="float64", always_2d=True)
        return out

    def _compute(self, settings: DspSettings, k: int) -> np.ndarray:
        a = k * BLOCK
        b = min(a + BLOCK, self.total)
        lo, hi = a - EDGE, b + EDGE
        window = self._repaired(settings, lo, hi) if settings.clicks else self._read(lo, hi)
        taps = self._filter_taps(settings)
        if taps is not None:
            window = self._run_blocks(window, lambda r, n, cb: filters.apply(r, n, taps, cb))
        if settings.hiss:
            noise = self._noise_profile()
            limit = hiss.STRENGTHS[settings.hiss].limit_db
            window = self._run_blocks(window, lambda r, n, cb: hiss.apply(r, n, noise, limit, cb))
        return window[EDGE : EDGE + (b - a)].astype(np.float32)

    @staticmethod
    def _run_blocks(window: np.ndarray, call) -> np.ndarray:
        out = np.zeros_like(window)

        def on_block(start: int, block: np.ndarray) -> None:
            out[start : start + len(block)] = block

        call(lambda lo, hi: window[lo:hi], len(window), on_block)
        return out

    # -- stages ---------------------------------------------------------------------------

    def _filter_taps(self, settings: DspSettings) -> np.ndarray | None:
        if not (settings.rumble_hz or settings.hum):
            return None
        if settings.hum and "notches" not in self._cache:
            _, lines = filters.scan_hum(self._read, self.total, self.samplerate)
            self._cache["notches"] = [(x.hz, x.cut_db) for x in lines if x.cut_db > 0]
        notches = self._cache["notches"] if settings.hum else []
        key = (settings.rumble_hz, tuple(notches))
        if self._taps is None or self._taps[0] != key:
            if not settings.rumble_hz and not notches:
                return None
            self._taps = (key, filters.kernel(self.samplerate, settings.rumble_hz, notches))
        return self._taps[1]

    def _noise_profile(self) -> np.ndarray:
        if "noise" not in self._cache:
            self._cache["noise"] = hiss.noise_profile(self._read, self.total)
        return self._cache["noise"]

    def _repaired(self, settings: DspSettings, lo: int, hi: int) -> np.ndarray:
        """Click-repaired audio ``[lo, hi)`` assembled from cached blocks on a fixed grid."""
        if settings.clicks != self._click_profile:
            self._clicks.clear()
            self._click_profile = settings.clicks
        a, b = max(lo, 0), min(hi, self.total)
        out = np.zeros((hi - lo, self.channels))
        if b <= a:
            return out
        for kc in range(a // clicks.BLOCK, (b - 1) // clicks.BLOCK + 1):
            core, start = self._click_block(settings.clicks, kc)
            s, e = max(a, start), min(b, start + len(core))
            out[s - lo : e - lo] = core[s - start : e - start]
        return out

    def _click_block(self, profile: str, kc: int) -> tuple[np.ndarray, int]:
        """One repaired block, with the repairs spilling over from the block before it."""
        core, _ = self._click_raw(profile, kc)
        start = kc * clicks.BLOCK
        if kc:
            _, spill = self._click_raw(profile, kc - 1)
            if spill is not None:
                at, values, mask = spill
                n = min(len(core), len(values))
                if at == start and n:
                    core = core.copy()
                    view = core[:n]
                    view[mask[:n]] = values[:n][mask[:n]]
        return core, start

    def _click_raw(self, profile: str, kc: int):
        cached = self._clicks.get(kc)
        if cached is not None:
            return cached
        start = kc * clicks.BLOCK
        end = min(start + clicks.BLOCK, self.total)
        lo, hi = max(0, start - clicks.CONTEXT), min(self.total, end + clicks.CONTEXT)
        chunk = self._read(lo, hi)
        work, _ = clicks.process_block(
            chunk,
            (start - lo, end - lo),
            lo,
            clicks.PROFILES[profile],
            self.samplerate,
            self.floor,
        )
        changed = work != chunk
        tail = changed[end - lo :]
        spill = (end, work[end - lo :], tail) if tail.any() else None
        result = (work[start - lo : end - lo], spill)
        while len(self._clicks) >= CLICK_CACHE:
            del self._clicks[next(iter(self._clicks))]
        self._clicks[kc] = result
        return result
