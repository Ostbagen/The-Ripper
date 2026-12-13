"""Identify dialog, release-guided splits and the opt-in rules, against a local server."""

import json
import os
import time

import pytest
from fakeserver import fast_client

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import Qt  # noqa: E402

from ripper.analysis import fingerprint  # noqa: E402
from ripper.core import secrets  # noqa: E402
from ripper.core.coordinator import Coordinator, ProviderDisabled, Providers  # noqa: E402
from ripper.core.settings import Settings  # noqa: E402
from ripper.engine.client import EngineClient  # noqa: E402
from ripper.intelligence.acoustid import AcoustId  # noqa: E402
from ripper.intelligence.coverart import CoverArtArchive  # noqa: E402
from ripper.intelligence.musicbrainz import MusicBrainz  # noqa: E402
from ripper.library.db import Database  # noqa: E402
from ripper.ui.identifydialog import IdentifyDialog  # noqa: E402

RATE = 44100


def pump(app, seconds, until=lambda: False):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        app.processEvents()
        time.sleep(0.01)


@pytest.fixture
def core(tmp_path, server, monkeypatch):
    monkeypatch.setenv(secrets.ENV, "test-key")
    client = fast_client()
    providers = Providers(
        client,
        MusicBrainz(client, base=server.url + "/ws/2"),
        CoverArtArchive(client),
        None,
        AcoustId(client, "test-key", base=server.url + "/v2"),
    )
    engine = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    settings = Settings(
        library_root=str(tmp_path / "lib"),
        samplerate=RATE,
        acoustid_enabled=True,
        local_fingerprints_enabled=False,
    )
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


def album_session(make_session):
    parts = [(30, 0.3), (3, 0), (35, 0.3), (3, 0), (25, 0.3)]
    session = make_session(parts, rate=RATE)
    session.add_split(int(33 * RATE))
    session.add_split(int(71 * RATE))
    return session


def reply(title, artist, score, album="Night Signals"):
    return {
        "status": "ok",
        "results": [
            {
                "id": "r",
                "score": score,
                "recordings": [
                    {
                        "id": f"rec-{title}",
                        "title": title,
                        "artists": [{"name": artist}],
                        "releasegroups": [{"id": "rg", "title": album}],
                    }
                ],
            }
        ],
    }


def test_identify_review_and_protect_typed_names(core, make_session, server, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    session = album_session(make_session)
    session.set_track_field(1, "title", "My name")
    seen = []

    def fake_fp(master, start, end, fpcalc=None, timeout=60.0):
        seen.append((start, end))
        if end - start < 30 * RATE:
            raise fingerprint.FingerprintError("this track is too short to fingerprint reliably")
        return fingerprint.Fingerprint((end - start) / RATE, f"FP{start}")

    monkeypatch.setattr(fingerprint, "fingerprint_region", fake_fp)
    server.routes["/v2/lookup"] = [
        (200, {}, json.dumps(reply("Heard Title", "The Test Band", 0.97)).encode())
    ]
    dialog = IdentifyDialog(core, session)
    dialog.run()
    pump(app, 10, lambda: dialog.grid.rowCount() > 0)
    assert len(seen) == 3 and dialog.grid.rowCount() == 2, (
        dialog.status.text() + dialog.details.toPlainText()
    )
    assert "no match" not in (dialog.status.text() + dialog.details.toPlainText())
    assert "too short" in (dialog.status.text() + dialog.details.toPlainText()), (
        "a track that cannot be fingerprinted is explained"
    )
    ticks = {
        dialog.grid.item(r, 1).text().split()[0]: dialog.grid.item(r, 0).checkState()
        for r in range(2)
    }
    assert ticks["1"] == Qt.CheckState.Checked
    assert ticks["2"] == Qt.CheckState.Unchecked, "typed names are never ticked for you"
    dialog.apply()
    assert session.segments[0].title == "Heard Title"
    assert session.segments[0].provenance["title"] == "acoustid"
    assert session.segments[0].recording_mbid == "rec-Heard Title"
    assert session.segments[1].title == "My name"
    assert len(server.bodies) == 2 and b"test-key" in server.bodies[0]

    seen_release = []
    dialog.search_release.connect(lambda a, b: seen_release.append((a, b)))
    dialog.use_for_release()
    assert seen_release == [("Night Signals", "The Test Band")]


def test_recognition_is_off_until_enabled_and_needs_a_key(core, monkeypatch, make_session):
    session = album_session(make_session)
    core.settings.acoustid_enabled = False
    with pytest.raises(ProviderDisabled, match="No recognition source is on"):
        core.identify_tracks(session, lambda *_: None)
    core.settings.acoustid_enabled = True
    monkeypatch.delenv(secrets.ENV)
    monkeypatch.setattr(secrets, "_keyring", lambda: None)
    with pytest.raises(ProviderDisabled, match="No recognition source is on"):
        core.identify_tracks(session, lambda *_: None)
    core.settings.offline_mode = True
    monkeypatch.setenv(secrets.ENV, "k")
    with pytest.raises(ProviderDisabled, match="No recognition source is on"):
        core.identify_tracks(session, lambda *_: None)


def test_a_failing_service_is_reported_per_track(core, make_session, server, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    session = album_session(make_session)
    monkeypatch.setattr(
        fingerprint, "fingerprint_region", lambda *a, **k: fingerprint.Fingerprint(60.0, "FP")
    )
    server.routes["/v2/lookup"] = [(503, {}, b"")]
    dialog = IdentifyDialog(core, session)
    dialog.run()
    pump(app, 20, lambda: "tracks have" in (dialog.status.text() + dialog.details.toPlainText()))
    assert "the server answered 503" in (dialog.status.text() + dialog.details.toPlainText())
    assert dialog.grid.rowCount() == 0 and not dialog.apply_button.isEnabled()
    assert session.segments[0].title == ""


def test_release_lengths_guide_split_proposals(core, make_session):
    parts = [(30, 0.3), (3, 0), (35, 0.3), (3, 0), (25, 0.3)]
    session = make_session(parts, rate=RATE)
    with pytest.raises(RuntimeError, match="Find release"):
        core.analyse_release_splits(session, lambda *_: None)
    session.release = {"track_lengths": [31000, 36000, 26000]}  # a release slightly longer
    found = []
    job = core.analyse_release_splits(session, lambda sid, f: found.extend(f))
    end = time.monotonic() + 20
    while not core.jobs.is_done(job) and time.monotonic() < end:
        time.sleep(0.05)
    assert len(found) == 2
    for p, gap_end in zip(found, (33, 71), strict=True):
        assert gap_end - 3 <= p.frame / RATE <= gap_end, p
    assert all(p.confidence == "medium" for p in found)
    added = core.apply_suggestions(session, found, "release-length")
    assert added == 2 and session.segments[1].method == "release-length"
    assert core.apply_suggestions(session, found, "release-length") == 0, "no duplicates"


def test_shazam_is_hidden_until_enabled_and_warned_about_in_settings(core, make_session):
    from ripper.ui.pages import SettingsPage

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    session = album_session(make_session)
    assert IdentifyDialog(core, session).shazam.isHidden(), "off by default: no checkbox at all"
    page = SettingsPage(core)
    page.refresh()
    assert not page.shazam.isChecked()
    warning = page.shazam_warning.text()
    assert "WARNING" in warning and "Apple" in warning and "Off by default" in warning
    core.settings.shazam_enabled = True
    dialog = IdentifyDialog(core, session)
    dialog.show()
    app.processEvents()
    assert dialog.shazam.isVisible() and not dialog.shazam.isChecked(), "never ticked for you"
    dialog.close()
