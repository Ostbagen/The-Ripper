"""Ogg Vorbis and Opus export helpers: quality presets, sample rates, Vorbis comments.

Both are encoded by libsndfile (bundled libvorbis / libopus) through its 0..1 "compression
level". I measured the mapping on noise at 44.1/48 kHz stereo (libsndfile 1.2.2): for Vorbis,
level 0 is best quality and ``level = 1 - q/10`` for LAME-style quality numbers q0..q10; for
Opus the target bitrate is about ``512 kbps * (1 - level)``. Neither check is exact, so unlike
MP3 constant bitrate these are not compared to a header; the file is verified by decoding.
Opus only allows 8/12/16/24/48 kHz, so other captures are resampled to 48 kHz (libsoxr).
Tags are Vorbis comments written with mutagen; the cover goes in as a
METADATA_BLOCK_PICTURE comment, the way players expect it.
"""

from __future__ import annotations

import base64
from pathlib import Path

from ripper.storage.mp3 import Quality

# Vorbis nominal bitrates for 44.1 kHz stereo, from the libvorbis documentation
_VORBIS_NOMINAL = {0: 64, 1: 80, 2: 96, 3: 112, 4: 128, 5: 160, 6: 192, 7: 224, 8: 256, 9: 320}
_VORBIS_NOMINAL[10] = 500
OPUS_KBPS = (256, 192, 160, 128, 96, 80, 64, 48, 32, 24, 16)
OPUS_RATES = (8000, 12000, 16000, 24000, 48000)


def _vorbis() -> dict[str, Quality]:
    out = {}
    for q in range(10, -1, -1):
        label = f"Vorbis q{q} (about {_VORBIS_NOMINAL[q]} kbps)" + (", best" if q == 10 else "")
        out[f"q{q}"] = Quality(f"q{q}", label, "VARIABLE", round(1 - q / 10, 2), _VORBIS_NOMINAL[q])
    return out


def _opus() -> dict[str, Quality]:
    return {
        f"opus{k}": Quality(
            f"opus{k}", f"Opus about {k} kbps", "VARIABLE", round(1 - k / 512, 4), k
        )
        for k in OPUS_KBPS
    }


VORBIS_QUALITIES = _vorbis()
OPUS_QUALITIES = _opus()
DEFAULT_VORBIS = "q6"
DEFAULT_OPUS = "opus128"


def quality(fmt: str, quality_id: str) -> Quality:
    table = VORBIS_QUALITIES if fmt == "ogg" else OPUS_QUALITIES
    try:
        return table[quality_id]
    except KeyError:
        raise ValueError(f"unknown {fmt} quality: {quality_id}") from None


def target_rate(fmt: str, samplerate: int) -> int:
    if fmt == "opus" and samplerate not in OPUS_RATES:
        return 48000
    return samplerate


def write_tags(
    path: Path,
    fmt: str,
    comments: dict[str, str],
    cover: tuple[bytes, str, int, int] | None,
    merge: bool = False,
) -> None:
    """Vorbis comments (and the front cover) into an Ogg Vorbis or Ogg Opus file."""
    from mutagen.flac import Picture
    from mutagen.oggopus import OggOpus
    from mutagen.oggvorbis import OggVorbis

    audio = OggVorbis(path) if fmt == "ogg" else OggOpus(path)
    if not merge:
        audio.delete()
    for key, value in comments.items():
        if value:
            audio[key] = [value]
    if cover:
        data, mime, width, height = cover
        picture = Picture()
        picture.type, picture.mime, picture.desc = 3, mime, "Front cover"
        picture.width, picture.height, picture.depth, picture.data = width, height, 24, data
        audio["metadata_block_picture"] = [base64.b64encode(picture.write()).decode("ascii")]
    audio.save()
