"""Rank candidate releases against a recording. Pure functions, no I/O.

A recording is usually one side of a record or a whole disc, so it covers only a
contiguous run of a release's tracks. Each release is therefore scored by sliding
the recorded tracks over every medium and keeping the best-fitting run, using track
durations as evidence. All of this produces *suggestions with evidence*; nothing is
applied without the user's say-so.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from ripper.intelligence.models import ReleaseInfo, TrackInfo

# A recorded segment includes the gap that follows its track, and playback speed
# is only approximately right, so recordings run a little longer than the listed time.
SLACK_LONG = 12.0  # seconds a segment may exceed the listed length without penalty
SLACK_SHORT = 0.02  # fraction a segment may fall short of the listed length
FAIL_LONG = 40.0
FAIL_SHORT = 0.12


@dataclass(frozen=True)
class RecordedTrack:
    duration: float  # seconds
    title: str = ""


@dataclass(frozen=True)
class Alignment:
    medium: int  # index into release.media
    start: int  # index of the first matched track in that medium
    tracks: tuple[TrackInfo, ...]
    score: float  # 0..1
    evidence: tuple[str, ...]
    whole_medium: bool


@dataclass(frozen=True)
class Match:
    release: ReleaseInfo
    alignment: Alignment | None
    score: float
    confidence: str  # high | medium | low
    evidence: tuple[str, ...]
    ambiguous: bool = False
    notes: tuple[str, ...] = field(default=())


def normalise(text: str) -> str:
    text = re.sub(r"\(.*?\)|\[.*?\]", " ", text.casefold())
    return re.sub(r"[^\w]+", " ", text).strip()


def similarity(a: str, b: str) -> float:
    a, b = normalise(a), normalise(b)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _clock(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def duration_fit(recorded: float, listed: float) -> float:
    """1.0 when the recording is plausible for the listed length, fading to 0."""
    excess = recorded - listed
    if excess >= 0:
        if excess <= SLACK_LONG:
            return 1.0
        return max(0.0, 1 - (excess - SLACK_LONG) / (FAIL_LONG - SLACK_LONG))
    short = -excess / listed
    if short <= SLACK_SHORT:
        return 1.0
    return max(0.0, 1 - (short - SLACK_SHORT) / (FAIL_SHORT - SLACK_SHORT))


def _side(number: str) -> str:
    m = re.match(r"^([A-Za-z]+)\d+$", number.strip())
    return m.group(1).upper() if m else ""


def align(recorded: list[RecordedTrack], release: ReleaseInfo) -> Alignment | None:
    """Best contiguous run of one medium's tracks for the recorded tracks."""
    n = len(recorded)
    best: Alignment | None = None
    for m_index, medium in enumerate(release.media):
        tracks = medium.tracks
        if n == 0 or n > len(tracks):
            continue
        for start in range(len(tracks) - n + 1):
            window = tracks[start : start + n]
            fits, notes = [], []
            for rec, track in zip(recorded, window, strict=True):
                if track.seconds is None:
                    fits.append(0.5)  # unknown length: neither support nor contradiction
                    notes.append(f"{track.number} {track.title}: no length listed")
                    continue
                fit = duration_fit(rec.duration, track.seconds)
                if rec.title:
                    fit = 0.8 * fit + 0.2 * similarity(rec.title, track.title)
                fits.append(fit)
                notes.append(
                    f"{track.number} {track.title}: recorded {_clock(rec.duration)}, "
                    f"listed {_clock(track.seconds)}"
                )
            score = sum(fits) / n
            sides = {_side(t.number) for t in window}
            if len(sides) == 1 and "" not in sides:
                score += 0.04  # one side of a record or tape
            elif len(sides) > 1:
                score -= 0.08  # a run that crosses sides is unlikely
            whole = n == len(tracks)
            if whole:
                score += 0.04
            score = max(0.0, min(1.0, score))
            if best is None or score > best.score:
                best = Alignment(m_index, start, tuple(window), score, tuple(notes), whole)
    return best


def rank(
    recorded: list[RecordedTrack],
    releases: list[ReleaseInfo],
    album: str = "",
    artist: str = "",
    chosen: set[str] | None = None,
    rejected: set[str] | None = None,
) -> list[Match]:
    """Score and order releases, best first. Releases need full track lists to align."""
    chosen, rejected = chosen or set(), rejected or set()
    matches: list[Match] = []
    for release in releases:
        evidence: list[str] = []
        parts: list[tuple[float, float]] = []  # (weight, value)
        alignment = align(recorded, release) if release.detailed and recorded else None
        if alignment:
            parts.append((0.55, alignment.score))
            span = (
                "the whole medium"
                if alignment.whole_medium
                else f"tracks {alignment.tracks[0].number}-{alignment.tracks[-1].number}"
            )
            evidence.append(
                f"{span} of medium {release.media[alignment.medium].position} fits the "
                f"recorded durations ({alignment.score:.0%})"
            )
        elif recorded and release.detailed:
            evidence.append(f"fewer than {len(recorded)} tracks on any medium")
            parts.append((0.55, 0.0))
        if album:
            sim = similarity(album, release.title)
            parts.append((0.2, sim))
            evidence.append(f"album name similarity {sim:.0%}")
        if artist:
            sim = similarity(artist, release.artist)
            parts.append((0.15, sim))
            evidence.append(f"artist name similarity {sim:.0%}")
        if release.provider_score:
            parts.append((0.1, release.provider_score / 100))
        weight = sum(w for w, _ in parts)
        score = sum(w * v for w, v in parts) / weight if weight else 0.0
        notes: list[str] = []
        if release.mbid in chosen:
            score = min(1.0, score + 0.1)
            notes.append("you chose this release before")
        if release.mbid in rejected:
            score = max(0.0, score - 0.3)
            notes.append("you rejected this release before")
        matches.append(
            Match(release, alignment, score, "low", tuple(evidence), False, tuple(notes))
        )
    matches.sort(key=lambda m: m.score, reverse=True)
    result = []
    for i, m in enumerate(matches):
        runner_up = matches[i + 1].score if i + 1 < len(matches) else 0.0
        rival = matches[i - 1].score if i else 1.0
        close = (i == 0 and m.score - runner_up < 0.05) or (i > 0 and rival - m.score < 0.05)
        if m.score >= 0.85 and (i > 0 or m.score - runner_up >= 0.1):
            label = "high"
        elif m.score >= 0.65:
            label = "medium"
        else:
            label = "low"
        if close and label == "high":
            label = "medium"  # several releases fit equally well: the user must pick
        result.append(
            Match(
                m.release,
                m.alignment,
                m.score,
                label,
                m.evidence,
                close and m.score >= 0.5,
                m.notes,
            )
        )
    return result
