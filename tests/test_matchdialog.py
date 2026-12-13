"""The Find release dialog, against a local server with hand-written MusicBrainz replies."""

import os
import time

import fixtures_mb as fx
import pytest
from conftest import png
from fakeserver import fast_client

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402

from ripper.core.coordinator import Coordinator, Providers  # noqa: E402
from ripper.core.settings import Settings  # noqa: E402
from ripper.engine.client import EngineClient  # noqa: E402
from ripper.intelligence.coverart import CoverArtArchive  # noqa: E402
from ripper.intelligence.models import ArtworkImage  # noqa: E402
from ripper.intelligence.musicbrainz import MusicBrainz  # noqa: E402
from ripper.library.db import Database  # noqa: E402
from ripper.ui.matchdialog import MatchDialog  # noqa: E402


def pump(app, seconds, until=lambda: False):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        app.processEvents()
        time.sleep(0.01)


@pytest.fixture
def core(tmp_path, server):
    server.json("/ws/2/release", fx.SEARCH)
    server.json(f"/ws/2/release/{fx.RELEASE['id']}", fx.RELEASE)
    client = fast_client()
    providers = Providers(
        client, MusicBrainz(client, base=server.url + "/ws/2"), CoverArtArchive(client)
    )
    engine = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    settings = Settings(library_root=str(tmp_path / "lib"), samplerate=44100)
    coordinator = Coordinator(
        settings,
        Database(tmp_path / "db.sqlite"),
        engine,
        providers=providers,
        cache_dir=tmp_path / "cache",
    )
    yield coordinator
    coordinator.shutdown()
    engine.close()


def side_session(make_session):
    rate = 44100
    lengths = [ms / 1000 for ms in fx.LENGTHS[:5]]
    session = make_session([(s + 4, 0.3) for s in lengths], rate=rate)
    # the generator separates parts with gaps; place splits at each part start instead
    session.segments = session.segments[:1]
    start = 0
    for s in lengths[:-1]:
        start += int((s + 4) * rate)
        session.add_split(start)
    return session


def test_search_review_apply_and_protect(core, make_session, server, tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    session = side_session(make_session)
    assert len(session.segments) == 5
    session.set_track_field(1, "title", "Typed by me")
    dialog = MatchDialog(core, session)
    dialog.album.setText("Night Signals")
    dialog.artist.setText("The Test Band")
    dialog.search()
    pump(app, 10, lambda: dialog.candidates.rowCount() > 0)
    # the reissue in the search reply is not served by the fixture, so it is skipped
    assert dialog.candidates.rowCount() == 1, dialog.status.text()
    assert "High" in dialog.candidates.item(0, 3).text()
    assert "fits the recorded durations" in dialog.evidence.toPlainText()

    rows = {dialog.diff.item(r, 1).text(): r for r in range(dialog.diff.rowCount())}
    mine = rows["Track 2 title"]
    Checked, Unchecked = Qt.CheckState.Checked, Qt.CheckState.Unchecked
    assert dialog.diff.item(mine, 0).checkState() == Unchecked
    assert "you typed this" in dialog.diff.item(mine, 2).text()
    assert dialog.diff.item(rows["Track 1 title"], 0).checkState() == Checked

    dialog.apply()
    assert session.segments[0].title == "Song 1"
    assert session.segments[1].title == "Typed by me", "unticked protected field stays"
    assert session.release["mbid"] == fx.RELEASE["id"]
    assert core.db.choices(core.query_key("Night Signals", "The Test Band"))[0]

    # now agree to replace the field you typed
    mine = next(
        r for r in range(dialog.diff.rowCount()) if dialog.diff.item(r, 1).text() == "Track 2 title"
    )
    dialog.diff.item(mine, 0).setCheckState(Checked)
    dialog.apply()
    assert session.segments[1].title == "Song 2"

    # cover art: images come from the provider; download from the local server
    server.routes["/cover.png"] = [(200, {"Content-Type": "image/png"}, png(600, 600))]
    dialog._show_images([ArtworkImage("1", server.url + "/cover.png", "", ("Front",), True, False)])
    dialog.download_art()
    pump(app, 10, lambda: bool(session.artwork))
    assert session.artwork["width"] == 600 and session.artwork["provider"] == "coverartarchive"
    from ripper.storage.session import Session

    assert Session.load(session.folder).artwork["path"] == session.artwork["path"]


def test_offline_mode_and_disabled_providers_are_explained(core, make_session):
    session = side_session(make_session)
    dialog = MatchDialog(core, session)
    dialog.album.setText("Night Signals")
    core.settings.offline_mode = True
    dialog.search()
    assert "Offline mode is on" in dialog.status.text()
    assert dialog._job == "" and dialog.search_button.isEnabled()
    core.settings.offline_mode = False
    core.settings.musicbrainz_enabled = False
    dialog.search()
    assert "switched off" in dialog.status.text()


def test_a_failing_service_leaves_the_session_alone(core, make_session, server):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    server.routes["/ws/2/release"] = [(503, {}, b"")]
    session = side_session(make_session)
    before = session.segments[0].title
    dialog = MatchDialog(core, session)
    dialog.album.setText("Night Signals")
    dialog.search()
    pump(app, 10, lambda: "failed" in dialog.status.text())
    assert "failed" in dialog.status.text() and "recording is not affected" in dialog.status.text()
    assert dialog.search_button.isEnabled() and session.segments[0].title == before


def test_the_dialog_can_always_be_closed_and_sections_fold(core, make_session):
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    session = side_session(make_session)
    dialog = MatchDialog(core, session)
    dialog.show()
    screen = dialog.screen().availableGeometry()
    assert dialog.width() <= screen.width() and dialog.height() <= screen.height()
    assert dialog.close_button.isVisible() and dialog.apply_button.isVisible()

    # Escape closes it and does NOT record "not this release"
    dialog._matches = []
    app.sendEvent(
        dialog, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
    )
    assert not dialog.isVisible()
    assert core.db.execute("SELECT COUNT(*) AS n FROM release_choices")[0]["n"] == 0

    dialog = MatchDialog(core, session)
    dialog.show()
    for name, section in dialog.sections.items():
        was = section.height()
        section.set_expanded(False)
        assert not section.body.isVisible() and section.maximumHeight() < 60, name
        section.set_expanded(True)
        assert section.body.isVisible() and section.maximumHeight() > 1000, (name, was)
    dialog.close_button.click()
    assert not dialog.isVisible()
