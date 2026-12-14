"""MP3 export: every bitrate really comes out as asked, tags and cover are readable."""

import pytest
import soundfile as sf
from conftest import png
from mutagen.id3 import ID3

from ripper.storage import export, mp3, naming
from ripper.storage.session import Session


def exported(session, tmp_path, quality, name="out"):
    tracks = export.plan(session, tmp_path / name, naming.DEFAULT_TEMPLATE, "mp3")
    return tracks, export.run(session, tracks, "mp3", quality=quality)


@pytest.mark.parametrize("quality_id", [q for q in mp3.QUALITIES if q.startswith("cbr")])
def test_every_constant_bitrate_is_what_was_asked(make_session, tmp_path, quality_id):
    session = make_session([(2, 0.4)])
    tracks, report = exported(session, tmp_path, quality_id)
    wanted = mp3.QUALITIES[quality_id].kbps
    assert mp3.first_frame_bitrate(tracks[0].path) == wanted
    assert report["quality"] == quality_id and "lossy" in report["processing"]


def test_variable_qualities_encode_and_get_smaller_as_quality_drops(make_session, tmp_path):
    session = make_session([(3, 0.4)])
    sizes = []
    for n in (0, 4, 9):
        tracks, _ = exported(session, tmp_path, f"vbr{n}", f"v{n}")
        sizes.append(tracks[0].path.stat().st_size)
    assert sizes[0] > sizes[1] > sizes[2]


def test_tags_and_cover_are_written_as_id3(make_session, tmp_path):
    cover = tmp_path / "cover.png"
    cover.write_bytes(png(64, 64))
    session = make_session([(1, 0.4), (1, 0.3)], album="LP", album_artist="Band", year="1977")
    session.artwork = {"path": str(cover)}
    session.add_split(44100)
    session.set_track_field(0, "title", "Zäh Ünïcode")
    tracks, _ = exported(session, tmp_path, "cbr192")
    tags = ID3(tracks[0].path)
    assert str(tags["TIT2"]) == "Zäh Ünïcode" and str(tags["TALB"]) == "LP"
    assert str(tags["TPE2"]) == "Band" and str(tags["TRCK"]) == "1/2"
    assert (
        tags["APIC:Front cover"].data == cover.read_bytes() and tags["APIC:Front cover"].type == 3
    )
    assert tags.version[:2] == (2, 3)
    with sf.SoundFile(tracks[0].path) as decoded:
        assert abs(decoded.frames - tracks[0].end + tracks[0].start) < 4608


def test_master_is_untouched_and_nothing_is_overwritten(make_session, tmp_path):
    session = make_session([(1, 0.4)])
    before = session.master.read_bytes()
    tracks, _ = exported(session, tmp_path, "cbr128")
    assert session.master.read_bytes() == before
    again = export.plan(session, tmp_path / "out", naming.DEFAULT_TEMPLATE, "mp3")
    assert again[0].path != tracks[0].path, "a second export gets a new name"


def test_unknown_qualities_and_too_many_channels_are_refused_plainly():
    with pytest.raises(ValueError, match="unknown MP3 quality"):
        mp3.quality("cbr999")
    with pytest.raises(ValueError, match="at most two channels"):
        mp3.check(44100, 6)


def test_target_rates():
    assert [mp3.target_rate(r) for r in (32000, 44100, 48000)] == [32000, 44100, 48000]
    assert [mp3.target_rate(r) for r in (88200, 176400, 22050)] == [44100] * 3
    assert [mp3.target_rate(r) for r in (96000, 192000, 24000)] == [48000] * 3


@pytest.mark.parametrize(("rate", "out_rate"), [(96000, 48000), (88200, 44100)])
def test_high_rate_captures_are_resampled_with_the_pitch_and_length_kept(
    make_session, tmp_path, rate, out_rate
):
    import numpy as np

    session = make_session([(2, 0.4)], rate=rate)
    master_before = session.master.read_bytes()
    tracks, report = exported(session, tmp_path, "cbr192")
    with sf.SoundFile(tracks[0].path) as decoded:
        assert decoded.samplerate == out_rate
        audio = decoded.read(dtype="float32")[:, 0]
    assert abs(len(audio) - 2 * out_rate) < 4608
    spectrum = np.abs(np.fft.rfft(audio[out_rate // 2 : out_rate // 2 + out_rate]))
    assert abs(int(np.argmax(spectrum)) - 440) <= 1, "still 440 Hz, not shifted"
    assert f"resampled from {rate} to {out_rate} Hz" in report["processing"]
    assert session.master.read_bytes() == master_before


def test_a_wrong_bitrate_is_caught_by_verification(make_session, tmp_path):
    session = make_session([(1, 0.4)])
    tracks, _ = exported(session, tmp_path, "cbr128")
    with pytest.raises(OSError, match="not the 320 requested"):
        mp3.verify(tracks[0].path, mp3.QUALITIES["cbr320"], tracks[0].end - tracks[0].start, 0.0)


def test_48k_session_works(make_session, tmp_path):
    session = make_session([(1, 0.4)], rate=48000)
    tracks, _ = exported(session, tmp_path, "cbr256")
    assert mp3.first_frame_bitrate(tracks[0].path) == 256
    assert isinstance(session, Session)


def test_the_library_reads_album_artist_year_and_musicbrainz_ids_from_id3(make_session, tmp_path):
    from ripper.library import scanner

    session = make_session([(1, 0.4)], album="LP", album_artist="Band", year="1977")
    session.release = {"provider": "musicbrainz", "mbid": "rel-1"}
    session.segments[0].recording_mbid = "rec-1"
    tracks, _ = exported(session, tmp_path, "cbr160")
    info = scanner.read_info(tracks[0].path)
    assert (info["album_artist"], info["year"]) == ("Band", "1977")
    assert (info["release_mbid"], info["recording_mbid"]) == ("rel-1", "rec-1")


@pytest.fixture
def core(tmp_path):
    from ripper.core.coordinator import Coordinator
    from ripper.core.settings import Settings
    from ripper.engine.client import EngineClient
    from ripper.library.db import Database

    engine = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    coordinator = Coordinator(
        Settings(library_root=str(tmp_path / "lib")),
        Database(tmp_path / "db.sqlite"),
        engine,
        cache_dir=tmp_path / "cache",
    )
    yield coordinator
    coordinator.shutdown()
    engine.close()


def test_review_page_offers_every_quality_only_for_mp3(core):
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QApplication

    from ripper.ui.review import ReviewPage

    class Player(QObject):
        position = Signal(str, int)

    app = QApplication.instance() or QApplication([])
    page = ReviewPage(core, Player())
    page.show()
    app.processEvents()
    assert page.quality.isHidden() and core.settings.mp3_quality == "cbr320"
    page.format.setCurrentIndex(page.format.findData("mp3"))
    page._export_settings()
    assert page.quality.count() == len(mp3.QUALITIES) == 24
    page.quality.setCurrentIndex(page.quality.findData("vbr2"))
    page._export_settings()
    app.processEvents()
    assert page.quality.isVisible()
    assert (core.settings.export_format, core.settings.mp3_quality) == ("mp3", "vbr2")
    page.format.setCurrentIndex(page.format.findData("opus"))
    page._export_settings()
    assert page.quality.count() == 11 and page.quality.currentData() == "opus128"
    page.format.setCurrentIndex(page.format.findData("flac"))
    page._export_settings()
    assert page.quality.isHidden() and core.settings.mp3_quality == "vbr2", "each format remembers"
    page.close()
