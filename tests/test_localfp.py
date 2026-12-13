"""audD adapter, the local fingerprint library and the cheapest-first identify pipeline."""

import json
import threading

import numpy as np
import pytest
from fakeserver import fast_client

from ripper.analysis import fingerprint
from ripper.core import secrets
from ripper.core.coordinator import Coordinator, Providers
from ripper.core.settings import Settings
from ripper.engine.client import EngineClient
from ripper.intelligence import localprint
from ripper.intelligence.acoustid import AcoustId
from ripper.intelligence.audd import Audd, AuddError, parse
from ripper.intelligence.coverart import CoverArtArchive
from ripper.intelligence.musicbrainz import MusicBrainz
from ripper.library.db import Database

RATE = 44100


def random_print(seed, n=400):
    return tuple(int(x) for x in np.random.default_rng(seed).integers(0, 2**32, n, dtype=np.uint64))


def flip_bits(raw, fraction, seed=0):
    rng = np.random.default_rng(seed)
    out = np.array(raw, dtype=np.uint64)
    for i in range(len(out)):
        for bit in np.flatnonzero(rng.random(32) < fraction):
            out[i] ^= np.uint64(1) << np.uint64(int(bit))
    return tuple(int(x) for x in out)


# -- the local library -----------------------------------------------------------


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "d.sqlite")
    yield database
    database.close()


def test_similarity_finds_shifted_noisy_copies_and_rejects_strangers():
    a = random_print(1)
    near = np.asarray(flip_bits(a, 0.05), dtype="<u4")
    sim = localprint.similarity(np.asarray(a, dtype="<u4"), near)
    assert sim.ber == pytest.approx(0.05, abs=0.02) and sim.score > 0.8
    shifted = np.asarray(a[30:], dtype="<u4")  # the copy starts about 3.7 s later
    sim = localprint.similarity(np.asarray(a, dtype="<u4"), shifted)
    assert sim.ber == 0.0 and sim.shift_seconds == pytest.approx(-30 * localprint.ITEM_SECONDS)
    stranger = localprint.similarity(
        np.asarray(a, dtype="<u4"), np.asarray(random_print(2), dtype="<u4")
    )
    assert stranger.ber > 0.4
    assert (
        localprint.similarity(np.asarray(a[:50], dtype="<u4"), np.asarray(a, dtype="<u4")) is None
    )


def test_remember_find_and_no_duplicates(db):
    raw = random_print(1)
    first = localprint.remember(db, raw, 200.0, "Song", "Band", "Album", "mbid-1", "manual")
    assert first and db.fingerprint_count() == 1
    again = localprint.remember(db, flip_bits(raw, 0.03), 201.0, "Song (renamed)", "Band")
    assert again == first and db.fingerprint_count() == 1, "a known recording is updated"
    found = localprint.find(db, flip_bits(raw, 0.04, seed=3), 199.0)
    assert [c.title for c in found] == ["Song (renamed)"] and found[0].source == "library"
    assert found[0].local_id == first and found[0].score > 0.8
    assert localprint.find(db, random_print(9), 200.0) == []
    assert localprint.find(db, raw, 400.0) == [], "very different length is not even compared"
    assert localprint.remember(db, raw, 200.0, "  ") is None
    assert localprint.remember(db, (), 200.0, "x") is None
    db.forget_fingerprints()
    assert db.fingerprint_count() == 0


def test_usage_counts_per_month(db):
    assert db.requests_this_month("audd") == 0
    db.count_request("audd")
    db.count_request("audd")
    assert db.requests_this_month("audd") == 2 and db.requests_this_month("other") == 0


# -- audD --------------------------------------------------------------------------


def test_audd_reply_parsing():
    ok = {
        "status": "success",
        "result": {
            "artist": "Band",
            "title": "Song",
            "album": "LP",
            "release_date": "1977-01-01",
            "label": "Lab",
            "timecode": "01:02",
        },
    }
    found = parse(json.dumps(ok).encode())
    assert (found.title, found.artist, found.album_titles) == ("Song", "Band", ("LP",))
    assert found.source == "audd" and not found.scored and "1977" in found.note
    assert parse(b'{"status": "success", "result": null}') is None
    assert parse(b'{"status": "success", "result": []}') is None
    for bad in (b"<html>", b"[]", b'{"status": "error", "error": {"error_code": 900}}'):
        with pytest.raises(AuddError):
            parse(bad)


def test_audd_upload_is_multipart_and_never_retried(server):
    ok = {"status": "success", "result": {"artist": "Band", "title": "Song"}}
    server.routes["/"] = [(200, {}, json.dumps(ok).encode())]
    service = Audd(fast_client(), "SECRET-TOKEN", base=server.url + "/")
    assert service.recognize(b"fLaC-bytes").title == "Song"
    body = server.bodies[0]
    assert b'name="api_token"' in body and b"SECRET-TOKEN" in body
    assert b'name="file"; filename="clip.flac"' in body and b"fLaC-bytes" in body
    assert "SECRET-TOKEN" not in server.requests[0][0]
    assert server.requests[0][1]["Content-Type"].startswith("multipart/form-data; boundary=")
    server.routes["/"] = [(503, {}, b"")]
    before = len(server.requests)
    with pytest.raises(Exception) as error:
        service.recognize(b"x")
    assert len(server.requests) == before + 1, "a paid request is not repeated"
    assert "SECRET-TOKEN" not in str(error.value)
    with pytest.raises(AuddError, match="too large"):
        service.recognize(b"x" * (10 * 1024 * 1024))
    with pytest.raises(ValueError):
        Audd(fast_client(), " ")


def test_clip_is_mono_flac_from_inside_the_track(make_session):
    import io

    import soundfile as sf

    session = make_session([(60, 0.3)], rate=RATE)
    clip = fingerprint.clip_flac(session.master, 0, 60 * RATE)
    info = sf.info(io.BytesIO(clip))
    assert (
        info.format == "FLAC" and info.channels == 1 and info.duration == pytest.approx(20, abs=0.1)
    )
    assert len(clip) < 3 * 1024 * 1024
    with pytest.raises(fingerprint.FingerprintError, match="too short"):
        fingerprint.clip_flac(session.master, 0, 5 * RATE)


# -- the pipeline ----------------------------------------------------------------------


@pytest.fixture
def core(tmp_path, server, monkeypatch):
    monkeypatch.setenv(secrets.ENV, "ak")
    monkeypatch.setenv(secrets.AUDD_ENV, "tok")
    client = fast_client()
    providers = Providers(
        client,
        MusicBrainz(client, base=server.url + "/ws/2"),
        CoverArtArchive(client),
        None,
        AcoustId(client, "ak", base=server.url + "/v2"),
        Audd(client, "tok", base=server.url + "/audd/"),
    )
    engine = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    settings = Settings(
        library_root=str(tmp_path / "lib"),
        samplerate=RATE,
        acoustid_enabled=True,
        audd_enabled=True,
        audd_monthly_limit=2,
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


def three_tracks(make_session):
    session = make_session([(40, 0.3), (40, 0.3), (40, 0.3)], rate=RATE)
    session.add_split(40 * RATE)
    session.add_split(80 * RATE)
    return session


def run(core, session, **kw):
    done = threading.Event()
    box = {}

    def receive(_id, results, summary):
        box["results"], box["summary"] = results, summary
        done.set()

    core.identify_tracks(session, receive, **kw)
    assert done.wait(30)
    return box["results"], box["summary"]


def audd_ok(title, artist):
    return json.dumps({"status": "success", "result": {"title": title, "artist": artist}}).encode()


def acoustid_reply(title, score):
    rec = {"id": "r-" + title, "title": title, "artists": [{"name": "Band"}]}
    return json.dumps({"status": "ok", "results": [{"score": score, "recordings": [rec]}]}).encode()


def test_cheapest_source_first(core, make_session, server, monkeypatch):
    session = three_tracks(make_session)
    prints = {0: random_print(1), 1: random_print(2), 2: random_print(3)}
    monkeypatch.setattr(
        fingerprint,
        "fingerprint_region",
        lambda master, start, end, fpcalc=None, timeout=60.0: fingerprint.Fingerprint(
            (end - start) / RATE, f"FP{start // RATE}", prints[start // (40 * RATE)]
        ),
    )
    localprint.remember(core.db, flip_bits(prints[0], 0.03), 40.0, "Known Song", "Band")
    server.routes["/v2/lookup"] = [
        (200, {}, acoustid_reply("Heard", 0.95)),
    ]
    server.routes["/audd/"] = [
        (
            200,
            {},
            json.dumps(
                {"status": "success", "result": {"title": "By Ear", "artist": "B"}}
            ).encode(),
        )
    ]
    # track 1 is known locally; track 2 is recognised by AcoustID; track 3 is not recognised
    server.routes["/v2/lookup"] = [
        (200, {}, acoustid_reply("Heard", 0.95)),
        (200, {}, b'{"status": "ok", "results": []}'),
    ]
    results, summary = run(core, session, use_audd=True)
    assert results[0][0].source == "library" and results[0][0].title == "Known Song"
    assert results[1][0].source == "acoustid" and results[1][0].title == "Heard"
    assert results[2][0].source == "audd" and not results[2][0].scored
    lookups = [r for r in server.requests if r[0].startswith("/v2/lookup")]
    audd_calls = [r for r in server.requests if r[0].startswith("/audd/")]
    assert len(lookups) == 2, "the library answered track 1 without asking AcoustID"
    assert len(audd_calls) == 1, "only the track nobody else recognised went to the paid service"
    assert core.db.requests_this_month("audd") == 1 and "audD 1" in summary


def test_audd_is_never_used_unless_asked_and_respects_the_limit(
    core, make_session, server, monkeypatch
):
    session = three_tracks(make_session)
    monkeypatch.setattr(
        fingerprint,
        "fingerprint_region",
        lambda master, start, end, fpcalc=None, timeout=60.0: fingerprint.Fingerprint(
            (end - start) / RATE, "FP", random_print(start // RATE + 100)
        ),
    )
    server.routes["/v2/lookup"] = [(200, {}, b'{"status": "ok", "results": []}')]
    server.routes["/audd/"] = [
        (
            200,
            {},
            json.dumps({"status": "success", "result": {"title": "T", "artist": "A"}}).encode(),
        )
    ]
    results, _ = run(core, session)  # use_audd defaults to False
    assert not [r for r in server.requests if r[0].startswith("/audd/")]
    assert all(v == [] for v in results.values())

    results, summary = run(core, session, use_audd=True)  # limit is 2 of 3 unknown tracks
    assert len([r for r in server.requests if r[0].startswith("/audd/")]) == 2
    assert "monthly limit" in results[2] and core.db.requests_this_month("audd") == 2
    assert "audD 2" in summary


def test_audd_errors_are_reported_per_track_and_not_repeated(
    core, make_session, server, monkeypatch
):
    session = three_tracks(make_session)
    monkeypatch.setattr(
        fingerprint,
        "fingerprint_region",
        lambda master, start, end, fpcalc=None, timeout=60.0: fingerprint.Fingerprint(
            (end - start) / RATE, "FP", random_print(start // RATE + 7)
        ),
    )
    server.routes["/v2/lookup"] = [(200, {}, b'{"status": "ok", "results": []}')]
    server.routes["/audd/"] = [(503, {}, b"")]
    core.settings.audd_monthly_limit = 10
    results, _ = run(core, session, use_audd=True)
    assert all(isinstance(v, str) and "audD" in v for v in results.values())
    assert len([r for r in server.requests if r[0].startswith("/audd/")]) == 3
    assert core.db.requests_this_month("audd") == 3, "failed requests still count against the cap"


def test_remembering_tracks_makes_the_next_lookup_free(core, make_session, server, monkeypatch):
    session = three_tracks(make_session)
    prints = {0: random_print(11), 1: random_print(12), 2: random_print(13)}
    monkeypatch.setattr(
        fingerprint,
        "fingerprint_region",
        lambda master, start, end, fpcalc=None, timeout=60.0: fingerprint.Fingerprint(
            (end - start) / RATE, "FP", prints[start // (40 * RATE)]
        ),
    )
    session.set_track_field(0, "title", "One")
    session.set_track_field(1, "title", "Two")
    done = threading.Event()
    core.remember_tracks(session, None, "manual", lambda n: done.set())
    assert done.wait(20) and core.db.fingerprint_count() == 2, "untitled tracks are skipped"
    core.settings.acoustid_enabled = False
    core.settings.audd_enabled = False
    results, _ = run(core, session)
    assert [results[i][0].title for i in (0, 1)] == ["One", "Two"]
    assert results[2] == []
    assert not server.requests, "nothing went online"


def test_the_clip_comes_from_the_steadiest_stretch_not_a_quiet_gap(make_session):
    import io

    import numpy as np
    import soundfile as sf

    # 0-25 s quiet intro (0.02), 25-80 s loud music (0.4), 80-100 s quiet run-out
    session = make_session([(25, 0.02), (55, 0.4), (20, 0.02)], rate=RATE)
    clip, at = fingerprint.clip_with_position(session.master, 0, 100 * RATE)
    assert 25 <= at <= 60, at
    audio, _ = sf.read(io.BytesIO(clip))
    assert float(np.abs(audio).max()) > 0.3, "the clip holds the loud part"
