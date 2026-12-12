"""Plain-language warnings from recent input levels."""

from __future__ import annotations

import math
from collections import deque

SILENCE_DB = -60.0
IMBALANCE_DB = 6.0


def db(value: float) -> float:
    return 20 * math.log10(value) if value > 1e-6 else -120.0


class InputCheck:
    def __init__(self, window: int = 60) -> None:  # about three seconds of readings
        self._readings: deque[tuple[list[float], list[float]]] = deque(maxlen=window)
        self.clip_count = 0

    def reset(self) -> None:
        self._readings.clear()
        self.clip_count = 0

    def add(self, peak: list[float], rms: list[float], clipped: list[bool]) -> list[str]:
        self._readings.append((peak, rms))
        if any(clipped):
            self.clip_count += 1
        warnings = []
        if self.clip_count:
            warnings.append("Clipping: the input reached full scale. Lower the source level.")
        if len(self._readings) < self._readings.maxlen:  # type: ignore[operator]
            return warnings
        channels = len(peak)
        peaks = [max(p[c] for p, _ in self._readings) for c in range(channels)]
        if all(db(p) < SILENCE_DB for p in peaks):
            warnings.append("No signal on the input.")
        elif channels == 2:
            power = [sum(r[c] ** 2 for _, r in self._readings) for c in range(2)]
            difference = abs(db(math.sqrt(power[0])) - db(math.sqrt(power[1])))
            if difference > IMBALANCE_DB:
                warnings.append(
                    f"The channels differ by {difference:.0f} dB. Check cables and balance."
                )
        return warnings
