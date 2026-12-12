"""Contracts for recognition, metadata, artwork and lyrics providers.

Nothing implements these yet. A provider runs only inside a background job,
never in the audio engine, and returns candidates for the user to accept.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TrackQuery:
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float = 0.0


@dataclass(frozen=True)
class Candidate:
    provider: str
    score: float
    title: str
    artist: str
    album: str = ""
    recording_id: str = ""
    release_id: str = ""


@dataclass(frozen=True)
class Lyrics:
    provider: str
    text: str
    synced: bool


class Recognizer(Protocol):
    name: str

    def identify(self, audio_file: Path) -> list[Candidate]:
        """Identify one complete track file."""
        ...


class MetadataProvider(Protocol):
    name: str

    def search(self, query: TrackQuery) -> list[Candidate]: ...


class ArtworkProvider(Protocol):
    name: str

    def front_cover(self, release_id: str) -> bytes | None: ...


class LyricsProvider(Protocol):
    name: str

    def lyrics(self, query: TrackQuery) -> Lyrics | None: ...
