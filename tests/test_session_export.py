import numpy as np
import pytest
import soundfile as sf

from ripper import wav
from ripper.analysis import peaks, silence
from ripper.storage import export, naming
from ripper.storage.session import Session, recover_interrupted, sha256_file


def test_boundary_editing_keeps_tracks_contiguous(make_session):
    session = make_session([(10, 0.5)])
    rate = session.samplerate
    assert session.add_split(6 * rate) == 1
    assert session.add_split(3 * rate) == 1
    assert session.add_split(3 * rate) is None
    assert session.add_split(session.frames) is None
    assert session.move_split(1, 100 * rate) == 6 * rate - 1
    session.move_split(1, 2 * rate)
    session.segments[2].title = "Third"
    session.remove_split(1)
    assert [s.start for s in session.segments] == [0, 6 * rate]
    assert session.segments[1].title == "Third"
    with pytest.raises(ValueError):
        session.remove_split(0)
    session.save()
    assert Session.load(session.folder) == session


def test_export_is_sample_exact_gapless_tagged_and_leaves_master_alone(make_session, tmp_path):
    session = make_session([(1, 0.5), (1, 0.2)], album="LP", album_artist="Band", year="1977")
    session.add_split(30000)
    session.segments[0].title = "One"
    before = sha256_file(session.master)
    tracks = export.plan(session, tmp_path / "out", naming.DEFAULT_TEMPLATE, "flac")
    assert not (tmp_path / "out").exists(), "planning must not write"
    report = export.run(session, tracks, "flac")
    master = sf.read(session.master, dtype="int32")[0]
    joined = np.concatenate([sf.read(t.path, dtype="int32")[0] for t in tracks])
    assert np.array_equal(joined, master)
    assert sha256_file(session.master) == before
    assert tracks[0].path.relative_to(tmp_path / "out").as_posix() == (
        "Band/1977 - LP/1-01 - Band - One.flac"
    )
    with sf.SoundFile(tracks[0].path) as file:
        assert (file.title, file.album, file.tracknumber, file.subtype) == (
            "One",
            "LP",
            "1",
            "PCM_24",
        )
    assert all(t["verified"] for t in report["tracks"])
    assert "INDEX 01 00:00:51" in (session.folder / "master.cue").read_text()
    assert not list((tmp_path / "out").rglob("*.partial"))


def test_export_never_overwrites_and_skips_excluded_tracks(make_session, tmp_path):
    session = make_session([(1, 0.5)])
    session.add_split(1000)
    session.segments[0].include = False
    first = export.plan(session, tmp_path, "{title}", "wav")
    export.run(session, first, "wav")
    second = export.plan(session, tmp_path, "{title}", "wav")
    assert [t.path.name for t in first] == ["Track 01.wav"]
    assert [t.path.name for t in second] == ["Track 01 (2).wav"]
    with pytest.raises(FileExistsError):
        export.run(session, first, "wav")


def test_cancelled_export_leaves_no_partial_file(make_session, tmp_path):
    session = make_session([(5, 0.5)])
    tracks = export.plan(session, tmp_path / "out", "{title}", "flac")

    def cancel(fraction, message):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        export.run(session, tracks, "flac", cancel)
    assert not [p for p in (tmp_path / "out").rglob("*") if p.is_file()]


def test_names_are_safe_everywhere():
    values = dict(
        album_artist="AC/DC",
        year="",
        album='..\\..\\"x"?',
        disc=1,
        track=3,
        artist="CON",
        title="a:b*c. ",
    )
    path = naming.render(naming.DEFAULT_TEMPLATE, values)
    assert path.parts[0] == "AC_DC"
    assert ".." not in path.parts and len(path.parts) == 3
    assert not set('<>:"\\|?*') & set("".join(path.parts))
    assert naming.render("{artist}", values).name == "_CON"
    assert naming.render("{disc}: {track}?", values).name == "1_ 3_"
    assert naming.render("../{title}", values).parts[0] == "_"
    for bad in ("{title.__class__}", "{nope}", "{}"):
        with pytest.raises(ValueError):
            naming.render(bad, values)


def test_recovery_repairs_dead_recordings(tmp_path):
    session = Session.create(tmp_path, samplerate=44100)
    writer = wav.WavWriter(session.master, 44100, 2, "int24")
    session.add_split(100)
    session.add_split(10_000)  # beyond the audio that reached the disk
    session.save()
    writer.write(bytes(6 * 500))
    writer._file.close()  # simulate a crash: header never updated
    [recovered] = recover_interrupted(tmp_path)
    assert (recovered.status, recovered.frames) == ("recovered", 500)
    assert [s.start for s in recovered.segments] == [0, 100]
    assert sf.info(recovered.master).frames == 500
    assert recovered.master.stat().st_mode & 0o222 == 0
    assert recover_interrupted(tmp_path) == []


def test_silence_suggestions_ignore_lead_in_and_short_pauses(make_session):
    session = make_session([(2, 0), (3, 0.5), (2.5, 0.0005), (3, 0.5), (0.5, 0), (3, 0.5), (3, 0)])
    [found] = silence.suggest(session.master)
    assert found.frame / session.samplerate == pytest.approx(7.2, abs=0.1)
    assert "below -45 dBFS" in found.evidence


def test_peaks_are_cached(make_session):
    session = make_session([(2, 0.5)])
    first = peaks.load_or_compute(session.master)
    assert len(first) == 100
    assert first[:, 1].max() == pytest.approx(0.5, abs=0.01)
    assert np.array_equal(peaks.load_or_compute(session.master), first)
