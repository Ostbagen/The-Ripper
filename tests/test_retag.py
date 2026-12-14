"""Re-tagging exported files after the metadata was corrected."""

import numpy as np
import pytest
import soundfile as sf
from conftest import png

from ripper.storage import export, naming, retag


def exported_album(make_session, tmp_path, fmt, quality=""):
    tmp_path.mkdir(parents=True, exist_ok=True)
    cover = tmp_path / "cover.png"
    cover.write_bytes(png(64, 64))
    session = make_session([(2, 0.4), (2, 0.3)], album="Old Album", album_artist="Band")
    session.add_split(2 * session.samplerate)
    session.artwork = {"path": str(cover)}
    session.set_track_field(0, "title", "Old Title")
    session.save()
    tracks = export.plan(session, tmp_path / "out", naming.DEFAULT_TEMPLATE, fmt)
    export.run(session, tracks, fmt, quality=quality)
    return session, tracks


def correct(session):
    session.album = "New Album"
    session.year = "1977"
    session.genre = "Rock"
    session.set_track_field(0, "title", "New Title")
    session.save()


FORMATS = [
    ("flac", ""),
    ("wav", ""),
    ("aiff", ""),
    ("mp3", "cbr192"),
    ("ogg", "q5"),
    ("opus", "opus96"),
]


@pytest.mark.parametrize(("fmt", "quality"), FORMATS)
def test_retagging_changes_tags_but_never_the_audio(make_session, tmp_path, fmt, quality):
    session, tracks = exported_album(make_session, tmp_path, fmt, quality)
    path = tracks[0].path
    audio_before = retag._audio_digest(path)
    assert retag.plan(session) == [] or all(not c.actionable for c in retag.plan(session))
    correct(session)
    changes = retag.plan(session)
    first = next(c for c in changes if c.path == path)
    assert first.changes["title"] == ("Old Title", "New Title")
    assert first.changes["album"] == ("Old Album", "New Album")
    assert first.changes["year"][1] == "1977" and first.changes["genre"] == ("", "Rock")
    assert first.actionable and not first.outside_edit
    report = retag.apply(session, [c for c in changes if c.actionable])
    assert all(item["ok"] for item in report["files"]), report
    now = retag.read_tags(path, fmt)
    assert (now["title"], now["album"], now["year"], now["genre"]) == (
        "New Title",
        "New Album",
        "1977",
        "Rock",
    )
    assert now["album_artist"] == "Band" and now["track"] == "1" and now["cover"]
    assert retag.plan(session) == [] or all(not c.actionable for c in retag.plan(session))
    assert retag._audio_digest(path) == audio_before, "the audio is exactly what it was"
    assert not list(path.parent.glob(".*")), "no temporary files left behind"


def test_files_edited_elsewhere_are_listed_but_not_ticked_and_untouched_unasked(
    make_session, tmp_path
):
    from mutagen.flac import FLAC

    session, tracks = exported_album(make_session, tmp_path, "flac")
    flac = FLAC(tracks[0].path)
    flac["title"] = ["Fixed by hand in another program"]
    flac.save()
    correct(session)
    item = next(c for c in retag.plan(session) if c.path == tracks[0].path)
    assert item.outside_edit and "outside The Ripper" in item.note and item.actionable


def test_extra_tags_added_by_other_programs_survive(make_session, tmp_path):
    from mutagen.flac import FLAC
    from mutagen.id3 import ID3, TXXX

    session, tracks = exported_album(make_session, tmp_path, "flac")
    flac = FLAC(tracks[0].path)
    flac["REPLAYGAIN_TRACK_GAIN"] = ["-6.5 dB"]
    flac.save()
    mp3_session, mp3_tracks = exported_album(make_session, tmp_path / "m", "mp3", "cbr128")
    id3 = ID3(mp3_tracks[0].path)
    id3.add(TXXX(encoding=1, desc="MY TAG", text="keep me"))
    id3.save(v2_version=3)
    for s in (session, mp3_session):
        correct(s)
        retag.apply(s, [c for c in retag.plan(s) if c.actionable])
    assert FLAC(tracks[0].path)["replaygain_track_gain"] == ["-6.5 dB"]
    assert str(ID3(mp3_tracks[0].path)["TXXX:MY TAG"]) == "keep me"


def test_moved_boundaries_are_skipped_with_a_reason(make_session, tmp_path):
    session, tracks = exported_album(make_session, tmp_path, "flac")
    session.segments[1].start += 4410  # the boundary moved after the export
    session.save()
    items = retag.plan(session)
    moved = [c for c in items if c.note.startswith("skipped")]
    assert moved and not any(c.actionable for c in moved)
    report = retag.apply(session, moved)
    assert not report["files"][0]["ok"] and "boundaries" in report["files"][0]["error"]


def test_a_failed_audio_check_leaves_the_original_untouched(make_session, tmp_path, monkeypatch):
    session, tracks = exported_album(make_session, tmp_path, "mp3", "cbr128")
    before = tracks[0].path.read_bytes()
    correct(session)
    real = retag._audio_digest
    calls = []

    def fake(path):
        calls.append(path)
        return real(path) if len(calls) == 1 else "different"

    monkeypatch.setattr(retag, "_audio_digest", fake)
    report = retag.apply(session, [c for c in retag.plan(session) if c.path == tracks[0].path])
    assert not report["files"][0]["ok"] and "audio changed" in report["files"][0]["error"]
    assert tracks[0].path.read_bytes() == before
    assert not list(tracks[0].path.parent.glob(".*"))


def test_a_report_records_before_and_after(make_session, tmp_path):
    session, tracks = exported_album(make_session, tmp_path, "flac")
    correct(session)
    report = retag.apply(session, [c for c in retag.plan(session) if c.actionable])
    entry = report["files"][0]
    assert entry["before"]["title"] == "Old Title" and entry["after"]["title"] == "New Title"
    assert list(session.folder.glob("retag-*.json"))
    assert np.isclose(sf.info(tracks[0].path).duration, 2.0)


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


def test_dialog_shows_changes_leaves_outside_edits_unticked_and_updates(
    make_session, tmp_path, core
):
    import time

    from mutagen.flac import FLAC
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from ripper.ui.retagdialog import RetagDialog

    app = QApplication.instance() or QApplication([])
    session, tracks = exported_album(make_session, tmp_path, "flac")
    flac = FLAC(tracks[1].path)
    flac["artist"] = ["Someone else"]
    flac.save()
    correct(session)
    dialog = RetagDialog(core, session)
    assert dialog.grid.rowCount() == 2
    assert "New Title" in dialog.grid.item(0, 2).text()
    assert dialog.grid.item(0, 0).checkState() == Qt.CheckState.Checked
    assert dialog.grid.item(1, 0).checkState() == Qt.CheckState.Unchecked
    assert "outside The Ripper" in dialog.grid.item(1, 2).text()
    assert [c.path for c in dialog.ticked()] == [tracks[0].path]
    dialog.update_files()
    deadline = time.time() + 20
    while "Updated" not in dialog.status.text() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    assert "Updated 1 file" in dialog.status.text(), dialog.status.text()
    assert retag.read_tags(tracks[0].path, "flac")["title"] == "New Title"
    assert retag.read_tags(tracks[1].path, "flac")["artist"] == "Someone else", "untouched"
    row = core.db.files("")
    assert any(r["title"] == "New Title" for r in row), "the library index follows"
    dialog.close()
