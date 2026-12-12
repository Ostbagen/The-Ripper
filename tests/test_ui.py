"""Drive the real window (offscreen) against the synthetic audio backend."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from ripper.core.settings import Settings  # noqa: E402


def pump(app, seconds, until=lambda: False):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        app.processEvents()
        time.sleep(0.01)


def test_record_split_export_play(tmp_path, monkeypatch):
    monkeypatch.setenv("RIPPER_AUDIO_BACKEND", "fake")
    monkeypatch.setenv("RIPPER_HOME", str(tmp_path / "config"))
    from ripper.ui.app import build

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window, clients = build(Settings(library_root=str(tmp_path / "lib"), samplerate=48000))
    try:
        window.show()
        window.start()
        page = window.recording
        assert not page.record_button.isEnabled()
        page.open_input()
        assert page.record_button.isEnabled()
        page.album.setText("Test pressing")
        page.record()
        pump(app, 1.0)
        page.marker()
        pump(app, 0.7)
        assert page.timer.text() != "0:00.0"
        assert not page.album.isEnabled()
        page.stop()
        pump(app, 5, lambda: not window.core.jobs.busy)

        review = window.review
        assert window.stack.currentWidget() is review
        assert review.tracks.rowCount() == 2
        review.tracks.item(0, 3).setText("First")
        review.wave.marker_frame = 10_000
        review.split()
        assert review.tracks.rowCount() == 3
        review.merge()
        assert [s.title for s in review.session.segments] == ["First", ""]
        review.preview()
        assert "First.flac" in review.preview_box.toPlainText()
        review.export()
        pump(app, 10, lambda: not window.core.jobs.busy)

        window.nav.setCurrentRow(0)
        assert window.library.table.rowCount() == 2
        window.library.play(0)
        pump(app, 0.4)
        assert window.player.state == "playing"
        assert window.player.title.text() == "First"
        pump(app, 4, lambda: window.player.title.text() != "First")
        assert window.player.title.text() == "Track 02", "the queue advances on its own"

        # An engine crash is reported and a new engine takes over.
        old = window.core.engine
        old.process.kill()
        pump(app, 5, lambda: window.core.engine is not old)
        assert window.core.engine.request("list_devices")
        window.nav.setCurrentRow(3)
        assert window.activity.log.rowCount() > 3
    finally:
        window.close()
        for client in clients:
            client.close()


def test_monitor_toggle(tmp_path, monkeypatch):
    monkeypatch.setenv("RIPPER_AUDIO_BACKEND", "fake")
    monkeypatch.setenv("RIPPER_HOME", str(tmp_path / "config"))
    from ripper.ui.app import build

    QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window, clients = build(Settings(library_root=str(tmp_path / "lib"), samplerate=48000))
    try:
        window.start()
        page = window.recording
        problems = []
        page.problem.connect(problems.append)
        page.monitor_box.setChecked(True)
        assert not page.monitor_box.isChecked() and "Enable an input" in problems[0]
        page.open_input()
        page.monitor_box.setChecked(True)
        assert page.monitor_box.isChecked() and "ms delay" in page.monitor_info.text()
        page.monitor_box.setChecked(False)
        assert page.monitor_info.text() == ""
    finally:
        window.close()
        for client in clients:
            client.close()
