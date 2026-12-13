"""A private fingerprint library: recognise tracks you have already confirmed, for free.

Each time you confirm a track's identity (or press "Remember"), its Chromaprint
fingerprint is stored with the name you chose. Next time the same recording turns up,
for example another copy of the record, it is matched locally first, so paid and online
services are asked only about tracks the library has not met.

Matching compares the 32-bit numbers of two fingerprints and counts differing bits (the
bit error rate, BER) at a range of time shifts, because two recordings of one song rarely
start at the same instant. Unrelated music sits near 0.5. The thresholds below are my own
choice, set on synthetic audio: **they have not been measured on real vinyl or tape**.
On that test audio, hiss and crackle barely moved the BER (0.04), but a recording played 0.3%
fast scored 0.19 and 1% fast scored 0.30 (the edge of acceptance), against about 0.37 for a
different tune. So a copy recorded at the wrong speed will not be recognised, here or by
AcoustID. Results are suggestions, and only a very close match is ticked for you.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from ripper.intelligence.models import Candidate
from ripper.library.db import Database

ITEM_SECONDS = 0.1238  # one Chromaprint number covers about this much audio
MAX_SHIFT_SECONDS = 10.0
MIN_OVERLAP_SECONDS = 20.0
DURATION_TOLERANCE = 0.12  # a recording and its copy differ little in length
MAX_BER = 0.30  # above this, not considered a match at all
CONFIDENT_BER = 0.15  # at or below this, the suggestion is ticked for you
SAME_BER = 0.12  # when remembering: this close means "already known"

_POP = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def pack(raw: Sequence[int]) -> bytes:
    return np.asarray(raw, dtype="<u4").tobytes()


def unpack(blob: bytes) -> np.ndarray:
    return np.frombuffer(blob, dtype="<u4")


@dataclass(frozen=True)
class Similarity:
    ber: float
    shift_seconds: float
    overlap_seconds: float

    @property
    def score(self) -> float:
        return float(max(0.0, min(1.0, 1.0 - 2.0 * self.ber)))


def similarity(a: np.ndarray, b: np.ndarray) -> Similarity | None:
    """Best bit error rate of ``a`` against ``b`` over the allowed shifts (None: too little)."""
    max_shift = int(MAX_SHIFT_SECONDS / ITEM_SECONDS)
    need = int(MIN_OVERLAP_SECONDS / ITEM_SECONDS)
    best: tuple[float, int, int] | None = None
    for shift in range(-max_shift, max_shift + 1):
        # a[i] is compared with b[i + shift]
        a_part = a[max(0, -shift) :]
        b_part = b[max(0, shift) :]
        n = min(len(a_part), len(b_part))
        if n < need:
            continue
        diff = np.bitwise_xor(a_part[:n], b_part[:n]).view(np.uint8)
        ber = float(_POP[diff].sum()) / (32.0 * n)
        if best is None or ber < best[0]:
            best = (ber, shift, n)
    if best is None:
        return None
    return Similarity(best[0], best[1] * ITEM_SECONDS, best[2] * ITEM_SECONDS)


def find(db: Database, raw: Sequence[int], duration: float) -> list[Candidate]:
    """Remembered tracks that sound like this fingerprint, best first."""
    if not raw:
        return []
    mine = np.asarray(raw, dtype="<u4")
    found: list[tuple[float, Candidate]] = []
    for row in db.fingerprints_near(duration, DURATION_TOLERANCE):
        sim = similarity(mine, unpack(row["raw"]))
        if sim is None or sim.ber > MAX_BER:
            continue
        note = f"remembered from {row['source']}"
        if row["hits"]:
            note += f", used {row['hits']} time(s) before"
        found.append(
            (
                sim.ber,
                Candidate(
                    sim.score,
                    row["recording_mbid"],
                    row["title"],
                    row["artist"],
                    (row["album"],) if row["album"] else (),
                    source="library",
                    note=note,
                    local_id=int(row["id"]),
                ),
            )
        )
    found.sort(key=lambda item: item[0])
    return [c for _, c in found]


def remember(
    db: Database,
    raw: Sequence[int],
    duration: float,
    title: str,
    artist: str = "",
    album: str = "",
    recording_mbid: str = "",
    source: str = "manual",
) -> int | None:
    """Store a confirmed track. A near-identical one already stored is renamed, not duplicated."""
    if not raw or not title.strip():
        return None
    for known in find(db, raw, duration):
        if known.score >= 1.0 - 2.0 * SAME_BER:
            db.update_fingerprint(
                known.local_id,
                title=title,
                artist=artist,
                album=album,
                recording_mbid=recording_mbid,
            )
            return known.local_id
    return db.add_fingerprint(pack(raw), duration, title, artist, album, recording_mbid, source)
