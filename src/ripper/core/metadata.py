"""Turning a release match into proposed edits, and applying the ones the user accepts.

Rules: a field the user typed is protected and is only replaced if the user
explicitly ticks it; every applied field records which provider set it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from ripper.intelligence.matching import Match
from ripper.storage.session import Session

PROVIDER = "musicbrainz"


@dataclass(frozen=True)
class Change:
    scope: str  # "album" or "track"
    index: int  # segment index for tracks, 0 for album fields
    field: str
    old: str
    new: str
    protected: bool  # the user set the current value by hand

    @property
    def key(self) -> str:
        return f"{self.scope}:{self.index}:{self.field}"

    @property
    def label(self) -> str:
        where = "Album" if self.scope == "album" else f"Track {self.index + 1}"
        return f"{where} {self.field.replace('_', ' ')}"


def plan(session: Session, match: Match) -> list[Change]:
    """Edits that would make the session agree with ``match``. Nothing is changed."""
    release = match.release
    changes: list[Change] = []

    def album(name: str, new: str) -> None:
        old = getattr(session, name)
        if new and new != old:
            changes.append(
                Change("album", 0, name, old, new, session.provenance.get(name) == "user")
            )

    album("album", release.title)
    album("album_artist", release.artist)
    album("year", release.year)
    if match.alignment:
        for index, track in enumerate(match.alignment.tracks):
            if index >= len(session.segments):
                break
            segment = session.segments[index]
            for name, new in (
                ("title", track.title),
                ("artist", track.artist if track.artist != release.artist else ""),
            ):
                old = getattr(segment, name)
                if new and new != old:
                    changes.append(
                        Change(
                            "track", index, name, old, new, segment.provenance.get(name) == "user"
                        )
                    )
    return changes


def apply(session: Session, match: Match, accepted: set[str] | None = None) -> list[Change]:
    """Apply the accepted changes (default: every unprotected one). Returns what was applied.

    Protected changes are applied only when their key is in ``accepted``.
    """
    applied = []
    for change in plan(session, match):
        if change.protected and (accepted is None or change.key not in accepted):
            continue
        if accepted is not None and not change.protected and change.key not in accepted:
            continue
        if change.scope == "album":
            session.set_album_field(change.field, change.new, PROVIDER)
        else:
            session.set_track_field(change.index, change.field, change.new, PROVIDER)
        applied.append(change)
    release = match.release
    alignment = match.alignment
    if alignment:
        for index, track in enumerate(alignment.tracks):
            if index < len(session.segments):
                session.segments[index].recording_mbid = track.recording_id
                session.segments[index].track_mbid = track.track_id
    session.release = {
        "provider": PROVIDER,
        "mbid": release.mbid,
        "release_group_id": release.release_group_id,
        "title": release.title,
        "artist": release.artist,
        "date": release.date,
        "country": release.country,
        "label": release.label,
        "catalog_number": release.catalog_number,
        "barcode": release.barcode,
        "status": release.status,
        "medium": alignment.medium + 1 if alignment else None,
        "first_track": alignment.tracks[0].number if alignment else None,
        "track_lengths": [tr.length_ms for tr in alignment.tracks] if alignment else [],
        "score": round(match.score, 3),
        "confidence": match.confidence,
        "evidence": list(match.evidence),
        "applied_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    return applied
