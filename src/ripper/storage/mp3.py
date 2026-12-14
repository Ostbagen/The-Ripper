"""MP3 export helpers: quality presets, a bitrate check, and ID3 tags (via mutagen).

Encoding is done by libsndfile's LAME (the ``soundfile`` wheels bundle it), so nothing extra
has to be installed. libsndfile exposes quality as a 0..1 "compression level"; for constant
bitrate I measured which levels give which standard bitrate (libsndfile 1.2.2, 44.1 and 48 kHz
share the table) and chose the middle of each band. Every export re-reads the first frame
header and refuses the file if the bitrate is not the one asked for, so a different
libsndfile cannot silently give the wrong rate. MP3 is lossy: the sample-for-sample check
used for FLAC/WAV/AIFF cannot apply, see ``verify``.

Only the MPEG-1 sample rates (32, 44.1, 48 kHz) are used. Captures at other rates (88.2,
96, 176.4, 192 kHz ...) are resampled on the way out with libsoxr (``soxr``, "VHQ" quality,
LGPL-2.1-or-later), to 44.1 kHz for multiples of 11.025 kHz and to 48 kHz otherwise. The master
is never changed; only the exported MP3 is at the new rate.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf

RATES = (32000, 44100, 48000)
BLOCK = 65536

# kbps -> compression level in the middle of libsndfile's band for that bitrate
_CBR_LEVELS = {
    320: 0.05,
    256: 0.19,
    224: 0.33,
    192: 0.44,
    160: 0.55,
    128: 0.65,
    112: 0.72,
    96: 0.78,
    80: 0.83,
    64: 0.875,
    56: 0.91,
    48: 0.94,
    40: 0.97,
    32: 0.99,
}
# LAME's published typical averages for its VBR quality numbers
_VBR_TYPICAL = {0: 245, 1: 225, 2: 190, 3: 175, 4: 165, 5: 130, 6: 115, 7: 100, 8: 85, 9: 65}
_MPEG1_BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)


@dataclass(frozen=True)
class Quality:
    id: str
    label: str
    mode: str  # libsndfile bitrate mode
    level: float
    kbps: int  # exact for constant bitrate, typical for variable


def _build() -> dict[str, Quality]:
    out: dict[str, Quality] = {}
    for kbps, level in _CBR_LEVELS.items():
        out[f"cbr{kbps}"] = Quality(f"cbr{kbps}", f"{kbps} kbps constant", "CONSTANT", level, kbps)
    for n, typical in _VBR_TYPICAL.items():
        label = f"VBR V{n} (about {typical} kbps)" + (", best" if n == 0 else "")
        out[f"vbr{n}"] = Quality(f"vbr{n}", label, "VARIABLE", n / 10, typical)
    return out


QUALITIES = _build()
DEFAULT_QUALITY = "cbr320"


def quality(quality_id: str) -> Quality:
    try:
        return QUALITIES[quality_id]
    except KeyError:
        raise ValueError(f"unknown MP3 quality: {quality_id}") from None


def target_rate(samplerate: int) -> int:
    """The MP3 sample rate to encode at: the capture's own if MP3 supports it."""
    if samplerate in RATES:
        return samplerate
    return 44100 if samplerate % 11025 == 0 else 48000


def check(samplerate: int, channels: int) -> None:
    if samplerate < 8000:
        raise ValueError(f"a {samplerate} Hz capture is too low for MP3; choose FLAC, WAV or AIFF")
    if channels > 2:
        raise ValueError("MP3 holds at most two channels; choose FLAC, WAV or AIFF")


def first_frame_bitrate(path: Path) -> int:
    """Bitrate in kbps from the first MPEG-1 Layer III frame header, or 0 if none is found."""
    data = path.read_bytes()[:65536]
    if data[:3] == b"ID3" and len(data) >= 10:
        size = (data[6] & 127) << 21 | (data[7] & 127) << 14 | (data[8] & 127) << 7 | data[9] & 127
        data = path.read_bytes()[10 + size : 10 + size + 65536]
    i = data.find(b"\xff")
    while 0 <= i < len(data) - 3:
        version, layer, index = (data[i + 1] >> 3) & 3, (data[i + 1] >> 1) & 3, data[i + 2] >> 4
        if data[i + 1] & 0xE0 == 0xE0 and version == 3 and layer == 1 and 0 < index < 15:
            return _MPEG1_BITRATES[index]
        i = data.find(b"\xff", i + 1)
    return 0


def verify(
    path: Path, wanted: Quality, frames: int, source_rms: float, tolerance: int = 4608
) -> None:
    """Check an encoded file: right bitrate (constant), decodes, right length, right level.

    This is weaker than the sample-for-sample comparison used for lossless exports, and the
    report says so. Raises OSError with a plain message on failure.
    """
    if wanted.mode == "CONSTANT":
        got = first_frame_bitrate(path)
        if got != wanted.kbps:
            raise OSError(f"{path.name}: encoded at {got} kbps, not the {wanted.kbps} requested")
    decoded = 0
    energy = 0.0
    with sf.SoundFile(path) as file:
        while len(block := file.read(BLOCK, dtype="float32", always_2d=True)):
            decoded += len(block)
            energy += float(np.square(block, dtype=np.float64).sum())
        channels = file.channels
    if abs(decoded - frames) > tolerance:  # encoder delay and padding: a few codec frames
        raise OSError(f"{path.name}: decoded length {decoded} differs from the {frames} written")
    if source_rms > 1e-4:
        rms = (energy / max(1, decoded * channels)) ** 0.5
        if not 0.7 <= rms / source_rms <= 1.4:
            raise OSError(f"{path.name}: decoded loudness does not match the source")


@dataclass(frozen=True)
class Tags:
    title: str = ""
    artist: str = ""
    album: str = ""
    album_artist: str = ""
    track: int = 0
    track_total: int = 0
    disc: int = 0
    year: str = ""
    genre: str = ""
    comment: str = ""
    musicbrainz: tuple[tuple[str, str], ...] = ()  # (TXXX description, value)
    recording_mbid: str = ""


def write_tags(
    path: Path,
    tags: Tags,
    cover: tuple[bytes, str] | None,
    container: str = "mp3",
    merge: bool = False,
) -> None:
    """ID3v2.3 (the most widely understood version) with the cover as the front picture.

    ``container`` is "mp3" (tag at the start of the file) or "wav"/"aiff" (an ID3 chunk).
    Audio data is not touched, so a lossless export can still be checked sample for sample.
    With ``merge`` the frames already in an MP3 stay unless one of the new frames replaces them.
    """
    from mutagen.id3 import (
        APIC,
        COMM,
        ID3,
        TALB,
        TCON,
        TDRC,
        TIT2,
        TPE1,
        TPE2,
        TPOS,
        TRCK,
        TSSE,
        TXXX,
        UFID,
        ID3NoHeaderError,
    )

    try:
        id3 = ID3(path) if merge and container == "mp3" else ID3()
    except ID3NoHeaderError:
        id3 = ID3()
    text = 1  # UTF-16 with BOM: valid in ID3v2.3 and shows non-Latin text correctly
    if tags.title:
        id3.add(TIT2(encoding=text, text=tags.title))
    if tags.artist:
        id3.add(TPE1(encoding=text, text=tags.artist))
    if tags.album:
        id3.add(TALB(encoding=text, text=tags.album))
    if tags.album_artist:
        id3.add(TPE2(encoding=text, text=tags.album_artist))
    if tags.track:
        number = f"{tags.track}/{tags.track_total}" if tags.track_total else str(tags.track)
        id3.add(TRCK(encoding=text, text=number))
    if tags.disc:
        id3.add(TPOS(encoding=text, text=str(tags.disc)))
    if tags.year:
        id3.add(TDRC(encoding=text, text=tags.year))
    if tags.genre:
        id3.add(TCON(encoding=text, text=tags.genre))
    if tags.comment:
        id3.add(COMM(encoding=text, lang="eng", desc="", text=tags.comment))
    for description, value in tags.musicbrainz:
        if value:
            id3.add(TXXX(encoding=text, desc=description, text=value))
    if tags.recording_mbid:  # Picard's convention for the recording id
        id3.add(UFID(owner="http://musicbrainz.org", data=tags.recording_mbid.encode("ascii")))
    id3.add(TSSE(encoding=text, text="The Ripper"))
    if cover:
        data, mime = cover
        id3.add(APIC(encoding=text, mime=mime, type=3, desc="Front cover", data=data))
    if container == "mp3":
        id3.save(path, v2_version=3)
        return
    from mutagen.aiff import AIFF
    from mutagen.wave import WAVE

    chunked = WAVE(path) if container == "wav" else AIFF(path)
    if chunked.tags is None:
        chunked.add_tags()
    assert chunked.tags is not None
    for frame in id3.values():
        chunked.tags.add(frame)
    chunked.save(v2_version=3)
