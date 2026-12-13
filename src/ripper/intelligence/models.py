"""Provider-neutral records for releases, tracks and artwork."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class TrackInfo:
    position: int  # position within its medium
    number: str  # as printed, e.g. "A1" on vinyl
    title: str
    artist: str
    length_ms: int | None
    recording_id: str = ""
    track_id: str = ""

    @property
    def seconds(self) -> float | None:
        return self.length_ms / 1000 if self.length_ms else None


@dataclass(frozen=True)
class MediumInfo:
    position: int
    format: str
    title: str
    tracks: tuple[TrackInfo, ...]


@dataclass(frozen=True)
class ReleaseInfo:
    mbid: str
    title: str
    artist: str
    date: str = ""
    country: str = ""
    label: str = ""
    catalog_number: str = ""
    barcode: str = ""
    status: str = ""
    release_group_id: str = ""
    formats: tuple[str, ...] = ()
    track_count: int = 0
    provider_score: int = 0  # the provider's own 0-100 score, uncalibrated
    media: tuple[MediumInfo, ...] = ()  # empty until the release is looked up in full

    @property
    def year(self) -> str:
        return self.date[:4] if self.date[:4].isdigit() else ""

    @property
    def detailed(self) -> bool:
        return any(m.tracks for m in self.media)


@dataclass(frozen=True)
class ArtworkImage:
    image_id: str
    url: str  # full-size image
    thumbnail_url: str
    types: tuple[str, ...]
    front: bool
    back: bool
    comment: str = ""
    approved: bool = True


@dataclass
class ArtworkFile:
    path: str
    checksum: str
    width: int
    height: int
    content_type: str
    source_url: str
    provider: str
    retrieved_at: str
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Candidate:
    """One possible identity for a recorded track, from any recognition source."""

    score: float  # 0..1; only meaningful when ``scored``
    recording_mbid: str
    title: str
    artist: str
    album_titles: tuple[str, ...] = ()
    releasegroup_mbids: tuple[str, ...] = ()
    source: str = "acoustid"  # acoustid | audd | library
    scored: bool = True  # audD gives no confidence value, so its results are unscored
    note: str = ""
    local_id: int = 0  # row in the local fingerprint library, for "library" results
