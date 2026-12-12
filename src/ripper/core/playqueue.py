"""Playback queue order, shuffle and repeat. No audio, no UI."""

from __future__ import annotations

import random
from dataclasses import dataclass

REPEAT_MODES = ("off", "all", "one")


@dataclass(frozen=True)
class QueueItem:
    path: str
    title: str
    artist: str = ""
    start: int = 0
    end: int | None = None


class PlayQueue:
    def __init__(self, rng: random.Random | None = None) -> None:
        self.items: list[QueueItem] = []
        self.index = -1
        self.repeat = "off"
        self.shuffle = False
        self._rng = rng or random.Random()
        self._played: set[int] = set()  # id() of items heard in this shuffle round
        self._history: list[QueueItem] = []

    @property
    def current(self) -> QueueItem | None:
        return self.items[self.index] if 0 <= self.index < len(self.items) else None

    def replace(self, items: list[QueueItem], start: int = 0) -> QueueItem | None:
        self.items = list(items)
        self._played.clear()
        self._history.clear()
        self.index = -1
        return self.jump(start)

    def jump(self, index: int) -> QueueItem | None:
        if not 0 <= index < len(self.items):
            return None
        if self.current:
            self._history.append(self.current)
        self.index = index
        self._played.add(id(self.items[index]))
        return self.current

    def append(self, item: QueueItem) -> None:
        self.items.append(item)

    def add_next(self, item: QueueItem) -> None:
        self.items.insert(self.index + 1, item)

    def remove(self, index: int) -> None:
        del self.items[index]
        if index <= self.index:
            self.index -= 1

    def move(self, index: int, target: int) -> None:
        if not 0 <= target < len(self.items):
            return
        current = self.current
        self.items.insert(target, self.items.pop(index))
        if current:
            self.index = next(i for i, item in enumerate(self.items) if item is current)

    def clear(self) -> None:
        self.items.clear()
        self._history.clear()
        self.index = -1

    def advance(self, finished: bool = False) -> QueueItem | None:
        """The next item. ``finished`` means the track ended on its own."""
        if finished and self.repeat == "one":
            return self.current
        if not self.items:
            return None
        if self.shuffle:
            left = [i for i, item in enumerate(self.items) if id(item) not in self._played]
            if not left:
                if self.repeat != "all":
                    return None
                self._played.clear()
                left = [i for i in range(len(self.items)) if i != self.index] or [0]
            return self.jump(self._rng.choice(left))
        if self.index + 1 < len(self.items):
            return self.jump(self.index + 1)
        return self.jump(0) if self.repeat == "all" else None

    def previous(self) -> QueueItem | None:
        while self.shuffle and self._history:
            wanted = self._history.pop()
            for i, item in enumerate(self.items):
                if item is wanted:
                    self.index = i
                    return item
        if self.index > 0:
            self.index -= 1
        return self.current
