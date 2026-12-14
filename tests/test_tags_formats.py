"""Ogg Vorbis, Opus, WAV and AIFF exports: tags, cover, quality choices, verification."""

import base64

import numpy as np
import pytest
import soundfile as sf
from conftest import png
from mutagen.flac import Picture
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from ripper.storage import export, naming, vorbis


def run_export(session, tmp_path, fmt, quality="", name="out"):
    tracks = export.plan(session, tmp_path / name, naming.DEFAULT_TEMPLATE, fmt)
    report = export.run(session, tracks, fmt, quality=quality)
    return tracks, report


def tagged_session(make_session, tmp_path, **kw):
    cover = tmp_path / "cover.png"
    cover.write_bytes(png(64, 64))
    session = make_session(
        [(2, 0.4), (2, 0.3)], album="LP", album_artist="Band", year="1977", genre="Rock", **kw
    )
    session.artwork = {"path": str(cover)}
    session.add_split(2 * session.samplerate)
    session.set_track_field(0, "title", "Zäh Ünïcode")
    session.release = {"provider": "musicbrainz", "mbid": "rel-1", "label": "Lab"}
    session.segments[0].recording_mbid = "rec-1"
    return session, cover


@pytest.mark.parametrize("quality_id", list(vorbis.VORBIS_QUALITIES))
def test_every_vorbis_quality_encodes(make_session, tmp_path, quality_id):
    session = make_session([(2, 0.4)])
    tracks, report = run_export(session, tmp_path, "ogg", quality_id)
    assert report["quality"] == quality_id and tracks[0].path.suffix == ".ogg"
    with sf.SoundFile(tracks[0].path) as decoded:
        assert decoded.format == "OGG" and decoded.subtype == "VORBIS"


@pytest.mark.parametrize("quality_id", list(vorbis.OPUS_QUALITIES))
def test_every_opus_quality_encodes_at_48k(make_session, tmp_path, quality_id):
    session = make_session([(2, 0.4)])
    tracks, report = run_export(session, tmp_path, "opus", quality_id)
    with sf.SoundFile(tracks[0].path) as decoded:
        assert decoded.subtype == "OPUS" and decoded.samplerate == 48000
    assert "resampled from 44100 to 48000" in report["processing"]


def test_lower_quality_is_smaller(make_session, tmp_path):
    session = make_session([(3, 0.4)])
    for fmt, best, worst in (("ogg", "q10", "q0"), ("opus", "opus256", "opus16")):
        big, _ = run_export(session, tmp_path, fmt, best, f"{fmt}-best")
        small, _ = run_export(session, tmp_path, fmt, worst, f"{fmt}-worst")
        assert big[0].path.stat().st_size > small[0].path.stat().st_size


@pytest.mark.parametrize(("fmt", "reader"), [("ogg", OggVorbis), ("opus", OggOpus)])
def test_vorbis_comments_and_cover(make_session, tmp_path, fmt, reader):
    session, cover = tagged_session(make_session, tmp_path)
    tracks, _ = run_export(session, tmp_path, fmt, "q6" if fmt == "ogg" else "opus128")
    tags = reader(tracks[0].path)
    assert tags["title"] == ["Zäh Ünïcode"] and tags["album"] == ["LP"]
    assert tags["albumartist"] == ["Band"] and tags["tracknumber"] == ["1"]
    assert tags["tracktotal"] == ["2"] and tags["musicbrainz_trackid"] == ["rec-1"]
    picture = Picture(base64.b64decode(tags["metadata_block_picture"][0]))
    assert picture.type == 3 and picture.data == cover.read_bytes() and picture.mime == "image/png"


def test_opus_high_rate_capture_keeps_pitch_and_length(make_session, tmp_path):
    session = make_session([(2, 0.4)], rate=96000)
    tracks, _ = run_export(session, tmp_path, "opus", "opus128")
    with sf.SoundFile(tracks[0].path) as decoded:
        audio = decoded.read(dtype="float32")[:, 0]
        assert decoded.samplerate == 48000
    assert abs(len(audio) - 96000) < 4608
    spectrum = np.abs(np.fft.rfft(audio[24000:72000]))
    assert abs(int(np.argmax(spectrum)) - 440) <= 1


@pytest.mark.parametrize("fmt", ["wav", "aiff"])
def test_wav_and_aiff_get_the_full_tag_set_and_stay_sample_exact(make_session, tmp_path, fmt):
    from mutagen.aiff import AIFF
    from mutagen.wave import WAVE

    session, cover = tagged_session(make_session, tmp_path)
    tracks, report = run_export(session, tmp_path, fmt)  # run() compares every sample
    assert all(item["verified"] for item in report["tracks"])
    tags = (WAVE if fmt == "wav" else AIFF)(tracks[0].path).tags
    assert str(tags["TIT2"]) == "Zäh Ünïcode" and str(tags["TPE2"]) == "Band"
    assert str(tags["TRCK"]) == "1/2" and tags["APIC:Front cover"].data == cover.read_bytes()
    with sf.SoundFile(tracks[0].path) as audio:
        assert audio.frames == tracks[0].end - tracks[0].start


def test_unknown_quality_names_are_refused():
    with pytest.raises(ValueError, match="unknown ogg quality"):
        vorbis.quality("ogg", "q99")
    with pytest.raises(ValueError, match="unknown opus quality"):
        vorbis.quality("opus", "cbr320")
