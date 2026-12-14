"""Renaming exported files after the metadata was corrected."""

import os
from pathlib import Path

import pytest
from conftest import png

from ripper.storage import export, naming, rename, retag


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


def album(make_session, core, tmp_path, template=naming.DEFAULT_TEMPLATE, fmt="flac"):
    cover = tmp_path / "cover.png"
    cover.write_bytes(png(64, 64))
    session = make_session(
        [(2, 0.4), (2, 0.3)], album="Old Album", album_artist="Band", year="1970"
    )
    session.add_split(2 * session.samplerate)
    session.artwork = {"path": str(cover)}
    session.set_track_field(0, "title", "Alpha")
    session.set_track_field(1, "title", "Beta")
    session.save()
    core.settings.naming_template = template
    root = core.settings.exports_dir
    tracks = export.plan(session, root, template, fmt)
    export.run(session, tracks, fmt)
    for t in tracks:
        core.db.upsert_file(**_row(t.path))
    return session, tracks, root


def _row(path):
    from ripper.library import scanner

    return {**scanner.read_info(Path(path)), "source_format": "vinyl", "session_id": None}


def moved(core, session, root, only=None):
    moves = core.rename_plan(session)
    chosen = [m for m in moves if m.actionable and (only is None or m in only)]
    return rename.apply(session, root, chosen, core._library_move), moves


def test_corrected_names_move_files_folders_cover_and_library_rows(make_session, core, tmp_path):
    session, tracks, root = album(make_session, core, tmp_path)
    old_dir = tracks[0].path.parent
    sidecar = tracks[0].path.with_suffix(".lrc")
    sidecar.write_text("[00:01.00]hello", encoding="utf-8")
    digest = retag._audio_digest(tracks[0].path)
    session.album, session.year = "New Album", "1971"
    session.set_track_field(0, "title", "Alpha Prime")
    report, _ = moved(core, session, root)
    assert report["error"] == "" and all(m["ok"] for m in report["moves"])
    new_paths = [Path(m["new"]) for m in report["moves"]]
    assert all(p.is_file() and "New Album" in str(p) for p in new_paths)
    assert not old_dir.exists(), "the empty old album folder is gone"
    first = next(p for p in new_paths if "Alpha Prime" in p.name)
    assert retag._audio_digest(first) == digest, "the same audio, just renamed"
    assert first.with_suffix(".lrc").read_text(encoding="utf-8") == "[00:01.00]hello"
    assert (first.parent / "cover.png").is_file()
    in_library = {r["path"] for r in core.db.files("")}
    assert in_library == {str(p) for p in new_paths}
    again = [m for m in core.rename_plan(session) if m.actionable]
    assert again == [], "after renaming, nothing is left to do"
    # re-tagging still finds the files at their new names
    assert {c.path for c in retag.plan(session)} == set(new_paths)


def test_tracks_that_swap_names_do_not_overwrite_each_other(make_session, core, tmp_path):
    session, tracks, root = album(make_session, core, tmp_path, template="{title}")
    one, two = tracks[0].path, tracks[1].path
    d_one, d_two = retag._audio_digest(one), retag._audio_digest(two)
    session.set_track_field(0, "title", "Beta")
    session.set_track_field(1, "title", "Alpha")
    report, _ = moved(core, session, root)
    assert report["error"] == ""
    assert retag._audio_digest(two) == d_one, "Beta.flac now holds the first track's audio"
    assert retag._audio_digest(one) == d_two
    assert not list(root.rglob(".*.rename*")), "no temporary names left"


def test_a_taken_name_is_never_overwritten(make_session, core, tmp_path):
    session, tracks, root = album(make_session, core, tmp_path, template="{title}")
    blocker = root / "Gamma.flac"
    blocker.write_bytes(b"someone else's file")
    session.set_track_field(0, "title", "Gamma")
    report, _ = moved(core, session, root)
    assert blocker.read_bytes() == b"someone else's file"
    assert (root / "Gamma (2).flac").is_file() and report["error"] == ""


def test_any_failure_puts_every_file_back(make_session, core, tmp_path, monkeypatch):
    session, tracks, root = album(make_session, core, tmp_path, template="{title}")
    before = {t.path: t.path.read_bytes() for t in tracks}
    session.set_track_field(0, "title", "One")
    session.set_track_field(1, "title", "Two")
    real, calls = os.rename, []

    def flaky(a, b):
        calls.append(a)
        if len(calls) == 3:  # during the second phase
            raise OSError("disk went away")
        return real(a, b)

    monkeypatch.setattr(rename.os, "rename", flaky)
    report, _ = moved(core, session, root)
    monkeypatch.setattr(rename.os, "rename", real)
    assert "put back" in report["error"] and not any(m["ok"] for m in report["moves"])
    assert {p: p.read_bytes() for p in before} == before
    assert sorted(p.name for p in root.glob("*.flac")) == sorted(p.name for p in before)
    assert {r["path"] for r in core.db.files("")} == {str(p) for p in before}


def test_undo_restores_names_and_library(make_session, core, tmp_path):
    session, tracks, root = album(make_session, core, tmp_path)
    session.album = "New Album"
    report, _ = moved(core, session, root)
    assert all(not t.path.exists() for t in tracks)
    reports = sorted(session.folder.glob("rename-*.json"))
    result = core.undo_rename(session, reports[-1])
    assert result["error"] == "" and all(t.path.is_file() for t in tracks)
    assert {r["path"] for r in core.db.files("")} == {str(t.path) for t in tracks}
    assert retag.moves_map(session) == {Path(m["old"]): Path(m["new"]) for m in result["moves"]}
    assert {c.path for c in retag.plan(session)} == {t.path for t in tracks}


def test_files_outside_the_export_folder_are_left_alone(make_session, core, tmp_path):
    session, tracks, root = album(make_session, core, tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    new = elsewhere / tracks[0].path.name
    tracks[0].path.rename(new)
    reports = sorted(session.folder.glob("export-*.json"))
    text = (
        reports[-1]
        .read_text(encoding="utf-8")
        .replace(str(tracks[0].path).replace("\\", "\\\\"), str(new).replace("\\", "\\\\"))
    )
    reports[-1].write_text(text, encoding="utf-8")
    session.album = "New Album"
    moves = core.rename_plan(session)
    skipped = [m for m in moves if m.note]
    assert len(skipped) == 1 and "not inside the export folder" in skipped[0].note
    assert skipped[0].old == new


def test_dialog_lists_names_and_renames_in_the_background(make_session, core, tmp_path):
    import time

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from ripper.ui.renamedialog import RenameDialog

    app = QApplication.instance() or QApplication([])
    session, tracks, root = album(make_session, core, tmp_path)
    session.album = "New Album"
    dialog = RenameDialog(core, session)
    assert dialog.grid.rowCount() == 2
    assert "New Album" in dialog.grid.item(0, 2).text()
    assert dialog.grid.item(0, 0).checkState() == Qt.CheckState.Checked
    assert not dialog.undo_button.isEnabled()
    dialog.rename_files()
    deadline = time.time() + 20
    while "Renamed 2" not in dialog.status.text() and time.time() < deadline:
        app.processEvents()
        time.sleep(0.02)
    assert "Renamed 2 file" in dialog.status.text(), dialog.status.text()
    assert all(not t.path.exists() for t in tracks) and dialog.undo_button.isEnabled()
    dialog.undo_last()
    assert all(t.path.is_file() for t in tracks)
    dialog.close()
