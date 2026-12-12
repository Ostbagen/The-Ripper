"""Acceptance scenario: record, mark, edit, export, find in the library."""

import time

import pytest
import soundfile as sf

from ripper.core.coordinator import Coordinator
from ripper.core.jobs import JobRunner
from ripper.core.settings import Settings
from ripper.engine.client import EngineClient
from ripper.library.db import Database
from ripper.storage.session import Session, sha256_file


@pytest.fixture
def app(tmp_path):
    events = []
    client = EngineClient(events.append, env={"RIPPER_AUDIO_BACKEND": "fake"})
    settings = Settings(library_root=str(tmp_path / "lib"), samplerate=48000)
    coordinator = Coordinator(settings, Database(tmp_path / "db.sqlite"), client)
    yield coordinator
    coordinator.shutdown()
    client.close()


def finish_jobs(app):
    deadline = time.monotonic() + 30
    while app.jobs.busy:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_record_review_export(app):
    [device] = app.devices()
    app.open_input(device)
    session = app.start_recording(device["name"], 2, album="Side A", source_format="vinyl")
    time.sleep(0.6)
    app.add_marker()
    time.sleep(0.4)
    app.toggle_pause()
    app.toggle_pause()
    done = app.stop_recording()
    finish_jobs(app)
    assert done.status == "complete" and len(done.segments) == 2
    assert done.master_sha256 == sha256_file(done.master)

    reviewed = Session.load(session.folder)
    reviewed.move_split(1, reviewed.segments[1].start + 100)
    reviewed.segments[0].title = "Opener"
    reviewed.save()
    app.export_session(reviewed)
    finish_jobs(app)
    rows = app.db.files("opener")
    assert len(rows) == 1 and rows[0]["source_format"] == "vinyl"
    assert len(app.db.files()) == 2
    assert sf.info(rows[0]["path"]).frames == reviewed.segments[1].start
    assert sha256_file(done.master) == done.master_sha256
    messages = [e["message"] for e in app.db.events()]
    assert "Exported and verified 2 tracks" in messages and "Recording started" in messages


def test_rescan_keeps_provenance(app, make_session):
    session = make_session()
    app.db.upsert_file(
        path=str(session.master.resolve()),
        title="t",
        artist="",
        album="",
        track=None,
        duration=1,
        samplerate=44100,
        channels=2,
        codec="x",
        source_format="cassette",
        session_id=session.id,
    )
    app.scan_folder(session.folder)
    finish_jobs(app)
    [row] = app.db.files()
    assert row["source_format"] == "cassette" and row["codec"] == "WAVEX PCM_24"


def test_job_failure_cancel_and_restart(tmp_path):
    db = Database(tmp_path / "db.sqlite")
    jobs = JobRunner(db)

    def boom(job):
        raise OSError("provider unavailable")

    failed = jobs.submit("Lookup", "x", boom)

    def slow(job):
        for step in range(500):
            time.sleep(0.01)
            job.progress(step / 500)

    cancelled = jobs.submit("Slow", "y", slow)
    jobs.cancel(cancelled)
    jobs.wait(failed)
    jobs.wait(cancelled)
    status = {t["id"]: t["status"] for t in jobs.tasks()}
    assert status == {failed: "failed", cancelled: "cancelled"}
    db.execute("UPDATE tasks SET status='running' WHERE id=?", (failed,))
    JobRunner(db)
    assert db.execute("SELECT message FROM tasks WHERE id=?", (failed,))[0][0].startswith(
        "Interrupted"
    )


def test_rescan_forgets_deleted_files_but_never_deletes_any(app, tmp_path):
    import numpy as np

    folder = tmp_path / "music"
    folder.mkdir()
    for name in ("a", "b"):
        sf.write(folder / f"{name}.flac", np.zeros((4800, 2)), 48000, "PCM_16")
    app.scan_folder(folder)
    finish_jobs(app)
    assert len(app.db.files()) == 2
    (folder / "a.flac").unlink()
    app.scan_folder(folder)
    finish_jobs(app)
    assert [r["title"] for r in app.db.files()] == ["b"]
    assert (folder / "b.flac").exists()
