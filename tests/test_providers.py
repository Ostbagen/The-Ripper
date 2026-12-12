"""Provider adapters, matching and metadata policy, against a local fixture server."""

import json
from pathlib import Path

import fixtures_mb as fx
import pytest
from conftest import png
from fakeserver import UA, fast_client

from ripper.core import metadata
from ripper.intelligence import matching
from ripper.intelligence.coverart import CoverArtArchive, image_size
from ripper.intelligence.models import ReleaseInfo
from ripper.intelligence.musicbrainz import (
    MusicBrainz,
    MusicBrainzError,
    build_query,
    parse_release,
)
from ripper.net.cache import Cache
from ripper.net.http import Cancelled as NetCancelled
from ripper.net.http import (
    HttpClient,
    Limits,
    NotFound,
    Offline,
    Refused,
    Unavailable,
)

# -- HTTP client ---------------------------------------------------------------


def test_client_needs_an_identifying_user_agent():
    for bad in ("", "curl", "python-urllib"):
        with pytest.raises(ValueError):
            HttpClient(bad)


def test_client_sends_identity_and_refuses_plain_http_and_offline(server):
    server.json("/x", {"ok": 1})
    client = fast_client()
    assert json.loads(client.get(server.url + "/x").body) == {"ok": 1}
    assert server.requests[0][1]["User-Agent"] == UA
    with pytest.raises(Refused):
        client.get("http://example.com/x")
    client.offline = True
    with pytest.raises(Offline):
        client.get(server.url + "/x")
    assert len(server.requests) == 1


def test_client_retries_rate_limits_and_honours_retry_after(server):
    server.routes["/r"] = [(429, {"Retry-After": "7"}, b""), (200, {}, b"fine")]
    naps = []
    now = [0.0]
    client = HttpClient(
        UA,
        default=Limits(0, 5, 2),
        sleep=lambda s: (naps.append(s), now.__setitem__(0, now[0] + s)),
        clock=lambda: now[0],
    )
    assert client.get(server.url + "/r").body == b"fine"
    assert sum(naps) >= 7, "waited at least as long as the server asked"


def test_client_gives_up_cleanly(server):
    server.routes["/down"] = [(503, {}, b"")]
    server.routes["/denied"] = [(403, {}, b"")]
    client = fast_client()
    with pytest.raises(Unavailable):
        client.get(server.url + "/down")
    assert len([r for r in server.requests if r[0] == "/down"]) == 3  # 1 try + 2 retries
    with pytest.raises(Refused):
        client.get(server.url + "/denied")
    assert len([r for r in server.requests if r[0] == "/denied"]) == 1, "no retry on 403"
    with pytest.raises(NotFound):
        client.get(server.url + "/missing")
    dead = HttpClient(UA, default=Limits(0, 1, 0), sleep=lambda s: None)
    with pytest.raises(Unavailable):
        dead.get("http://127.0.0.1:9/x")


def test_client_spaces_requests_to_one_host(server):
    server.routes["/a"] = [(200, {}, b"a")]
    now = [100.0]
    naps = []
    client = HttpClient(
        UA,
        default=Limits(1.1, 5, 0),
        sleep=lambda s: (naps.append(s), now.__setitem__(0, now[0] + s)),
        clock=lambda: now[0],
    )
    client.get(server.url + "/a")
    client.get(server.url + "/a")
    assert sum(naps) == pytest.approx(1.1, abs=0.3)


def test_client_limits_body_size_and_redirect_targets(server):
    server.routes["/big"] = [(200, {}, b"x" * 5000)]
    server.routes["/to-http"] = [(307, {"Location": "http://example.com/img"}, b"")]
    server.routes["/to-local"] = [(307, {"Location": server.url + "/big"}, b"")]
    client = fast_client()
    with pytest.raises(Refused):
        client.get(server.url + "/big", max_bytes=1000)
    with pytest.raises(Refused):
        client.get(server.url + "/to-http")
    assert len(client.get(server.url + "/to-local").body) == 5000


def test_client_can_be_cancelled(server):
    server.routes["/a"] = [(503, {}, b"")]
    client = HttpClient(UA, default=Limits(0, 5, 3), sleep=lambda s: None)
    with pytest.raises(NetCancelled):
        client.get(server.url + "/a", cancel=lambda: True)


# -- MusicBrainz ---------------------------------------------------------------


def test_queries_are_escaped():
    assert build_query('Rock "n" Roll', "AC/DC") == 'release:"Rock \\"n\\" Roll" AND artist:"AC/DC"'
    assert build_query(barcode="5012345678900") == 'barcode:"5012345678900"'
    with pytest.raises(ValueError):
        build_query()


def test_release_parsing_reads_the_documented_fields():
    release = parse_release(fx.RELEASE)
    assert (release.title, release.artist, release.year, release.country) == (
        "Night Signals",
        "The Test Band",
        "1977",
        "GB",
    )
    assert (release.label, release.catalog_number, release.barcode) == (
        "Test Records",
        "TST 1",
        "5012345678900",
    )
    assert release.release_group_id.startswith("33333333")
    [medium] = release.media
    assert medium.format == '12" Vinyl' and len(medium.tracks) == 10
    first = medium.tracks[0]
    assert (first.number, first.title, first.length_ms) == ("A1", "Song 1", 215000)
    assert first.recording_id.endswith("000000000002")
    assert parse_release({"id": "x"}).media == ()  # tolerant of missing fields


def test_search_lookup_cache_and_errors(server, tmp_path):
    server.json("/ws/2/release", fx.SEARCH)
    mbid = fx.RELEASE["id"]
    server.json(f"/ws/2/release/{mbid}", fx.RELEASE)
    mb = MusicBrainz(fast_client(), Cache(tmp_path / "cache"), base=server.url + "/ws/2")
    found = mb.search_releases("Night Signals", "The Test Band")
    assert [r.title for r in found] == ["Night Signals", "Night Signals (reissue)"]
    assert found[0].provider_score == 100 and found[0].track_count == 10
    path, _ = server.requests[0]
    assert "fmt=json" in path and "query=release%3A%22Night+Signals%22" in path
    mb.search_releases("Night Signals", "The Test Band")
    assert len(server.requests) == 1, "second identical search comes from the cache"
    assert mb.lookup_release(mbid).media[0].tracks[4].number == "A5"
    assert "inc=recordings" in server.requests[1][0]
    with pytest.raises(ValueError):
        mb.lookup_release("../../etc/passwd")
    with pytest.raises(NotFound):
        mb.lookup_release("99999999-9999-4999-8999-999999999999")
    with pytest.raises(NotFound):
        mb.lookup_release("99999999-9999-4999-8999-999999999999")
    assert len([r for r in server.requests if "99999999" in r[0]]) == 1, "misses are cached too"
    server.routes["/ws/2/release/22222222-2222-4222-8222-222222222222"] = [(200, {}, b"<html>")]
    with pytest.raises(MusicBrainzError):
        mb.lookup_release("22222222-2222-4222-8222-222222222222")
    server.json("/ws/2/release", {"unexpected": True})
    with pytest.raises(MusicBrainzError):
        MusicBrainz(fast_client(), base=server.url + "/ws/2").search_releases("x")


# -- matching ------------------------------------------------------------------


def release(lengths, letters, mbid="m1", title="Night Signals", artist="The Test Band", score=0):
    data = {
        **fx.RELEASE,
        "id": mbid,
        "title": title,
        "media": [{"position": 1, "format": '12" Vinyl', "tracks": fx._tracks(letters, lengths)}],
    }
    return ReleaseInfo(
        **{**parse_release(data).__dict__, "artist": artist, "provider_score": score}
    )


def side(lengths, gap=4.0):
    return [matching.RecordedTrack(ms / 1000 + gap) for ms in lengths]


def test_a_recorded_side_finds_its_place_in_the_release():
    rel = release(fx.LENGTHS, fx.LETTERS)
    for first, expected in ((0, "A1"), (5, "B1")):
        recorded = side(fx.LENGTHS[first : first + 5])
        alignment = matching.align(recorded, rel)
        assert alignment and alignment.tracks[0].number == expected
        assert alignment.score > 0.9 and not alignment.whole_medium


def test_whole_disc_and_wrong_release():
    rel = release(fx.LENGTHS, fx.LETTERS)
    assert matching.align(side(fx.LENGTHS), rel).whole_medium
    wrong = [matching.RecordedTrack(s) for s in (500, 90, 61, 400, 30)]
    assert matching.align(wrong, rel).score < 0.5
    assert matching.align(side(fx.LENGTHS + [200000]), rel) is None, "more tracks than exist"


def test_duration_fit_tolerates_gaps_and_speed_but_not_nonsense():
    assert matching.duration_fit(245, 240) == 1.0
    assert matching.duration_fit(236, 240) == 1.0
    assert 0 < matching.duration_fit(262, 240) < 1
    assert matching.duration_fit(320, 240) == 0.0
    assert matching.duration_fit(150, 240) == 0.0


def test_ranking_prefers_the_right_release_and_demands_a_choice_when_unsure():
    good = release(fx.LENGTHS, fx.LETTERS, "good", score=100)
    other = release(
        [100000 + i * 7000 for i in range(10)],
        fx.LETTERS,
        "other",
        title="Night Signals (live)",
        score=95,
    )
    recorded = side(fx.LENGTHS[:5])
    ranked = matching.rank(recorded, [other, good], "Night Signals", "The Test Band")
    assert ranked[0].release.mbid == "good" and ranked[0].confidence == "high"
    assert ranked[1].confidence == "low" and not ranked[0].ambiguous
    assert any("fits the recorded durations" in e for e in ranked[0].evidence)

    twin = release(fx.LENGTHS, fx.LETTERS, "twin", score=100)  # same tracks, another pressing
    ranked = matching.rank(recorded, [good, twin], "Night Signals", "The Test Band")
    assert all(m.ambiguous for m in ranked) and all(m.confidence != "high" for m in ranked)

    ranked = matching.rank(
        recorded, [good, twin], "Night Signals", "The Test Band", chosen={"twin"}, rejected={"good"}
    )
    assert ranked[0].release.mbid == "twin" and "you chose this release before" in ranked[0].notes


def test_unknown_lengths_neither_help_nor_hurt_much():
    rel = release([None] * 10, fx.LETTERS)
    alignment = matching.align(side(fx.LENGTHS[:5]), rel)
    assert 0.4 < alignment.score < 0.7


# -- applying a match to a session ----------------------------------------------


def best_match(session_lengths=fx.LENGTHS[:5]):
    return matching.rank(
        side(session_lengths), [release(fx.LENGTHS, fx.LETTERS)], "Night Signals", "The Test Band"
    )[0]


def make_side(make_session, count=5):
    rate = 44100
    session = make_session([(count * 4, 0.3)], rate=rate)
    for i in range(1, count):
        session.add_split(i * 4 * rate)
    return session


def test_applying_fills_fields_and_records_provenance(make_session):
    session = make_side(make_session)
    match = best_match()
    changes = metadata.plan(session, match)
    assert {c.key for c in changes} >= {"album:0:album", "track:0:title", "track:4:title"}
    assert not any(c.protected for c in changes)
    metadata.apply(session, match)
    assert (session.album, session.album_artist, session.year) == (
        "Night Signals",
        "The Test Band",
        "1977",
    )
    assert [s.title for s in session.segments] == [f"Song {i}" for i in range(1, 6)]
    assert session.segments[0].artist == "", "same as the album artist, so not repeated"
    assert session.segments[2].provenance["title"] == "musicbrainz"
    assert session.segments[0].recording_mbid.endswith("000000000002")
    assert session.release["mbid"] == "m1" and session.release["first_track"] == "A1"
    assert session.release["evidence"]
    session.save()
    from ripper.storage.session import Session

    assert Session.load(session.folder).release == session.release


def test_user_edits_are_never_overwritten_without_consent(make_session):
    session = make_side(make_session)
    session.set_track_field(1, "title", "My own name")
    session.set_album_field("album", "Hand-typed album")
    match = best_match()
    protected = [c for c in metadata.plan(session, match) if c.protected]
    assert {c.key for c in protected} == {"track:1:title", "album:0:album"}
    metadata.apply(session, match)
    assert session.segments[1].title == "My own name" and session.album == "Hand-typed album"
    assert session.segments[2].title == "Song 3", "unprotected fields are still filled"
    metadata.apply(session, match, accepted={"track:1:title"})
    assert session.segments[1].title == "Song 2" and session.album == "Hand-typed album"
    assert session.segments[1].provenance["title"] == "musicbrainz"
    session.set_track_field(1, "title", "Mine again")
    assert session.segments[1].provenance["title"] == "user"


def test_old_session_files_still_load(make_session):
    session = make_side(make_session)
    path = session.folder / "session.json"
    data = json.loads(path.read_text())
    for key in ("release", "artwork", "provenance"):
        data.pop(key)
    for seg in data["segments"]:
        for key in ("recording_mbid", "track_mbid", "provenance"):
            seg.pop(key)
    data["segments"][0]["from_the_future"] = 1
    data["from_the_future"] = 1
    path.write_text(json.dumps(data))
    from ripper.storage.session import Session

    loaded = Session.load(session.folder)
    assert loaded.release == {} and loaded.segments[0].provenance == {}


# -- artwork -------------------------------------------------------------------


def test_image_headers():
    assert image_size(png(640, 480)) == (640, 480, "image/png")
    jpeg = (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        b"\xff\xc0\x00\x11\x08\x01\xe0\x02\x80\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
    )
    assert image_size(jpeg) == (640, 480, "image/jpeg")
    for bad in (b"", b"GIF89a....", b"<html>"):
        with pytest.raises(ValueError):
            image_size(bad)


def test_cover_art_listing_and_download(server, tmp_path):
    mbid = fx.RELEASE["id"]
    # The documented API answers a release request with a redirect to its index.json.
    server.routes[f"/release/{mbid}/"] = [(307, {"Location": server.url + "/idx.json"}, b"")]
    server.json("/idx.json", fx.ARTWORK)
    caa = CoverArtArchive(fast_client(), base=server.url)
    images = caa.list_images(mbid)
    assert [i.image_id for i in images] == ["9002", "9001"], "front cover first"
    assert images[0].url.startswith("https://coverartarchive.org/"), "plain http is upgraded"
    assert caa.list_images("99999999-9999-4999-8999-999999999999") == []

    cover = png(640, 640)
    server.routes["/cover.png"] = [(200, {"Content-Type": "image/png"}, cover)]
    got = caa.fetch(server.url + "/cover.png", tmp_path / "art")
    assert (got.width, got.height, got.content_type) == (640, 640, "image/png")
    assert got.path.endswith(".png") and Path(got.path).read_bytes() == cover
    assert got.source_url.endswith("/cover.png") and got.provider == "coverartarchive"
    again = caa.fetch(server.url + "/cover.png", tmp_path / "art")
    assert again.path == got.path and again.checksum == got.checksum
    server.routes["/evil"] = [(200, {}, b"<html>not an image</html>")]
    with pytest.raises(Refused):
        caa.fetch(server.url + "/evil", tmp_path / "art")
    assert len(list((tmp_path / "art").iterdir())) == 1


# -- export with release data and a cover -------------------------------------


def test_flac_export_carries_the_release_tags_and_cover(make_session, tmp_path):
    import soundfile as sf

    from ripper.storage import export, flactags

    session = make_side(make_session)
    match = best_match()
    metadata.apply(session, match)
    cover = tmp_path / "cover.png"
    cover.write_bytes(png(600, 600))
    session.artwork = {"path": str(cover), "provider": "coverartarchive"}
    session.save()
    plan = export.plan(session, tmp_path / "lib", "{track:02d} {title}", "flac")
    report = export.run(session, plan, "flac")
    assert not report.get("warnings")
    first = plan[0].path
    tags, pictures = flactags.read(first)
    assert tags["MUSICBRAINZ_ALBUMID"] == ["m1"]
    assert tags["MUSICBRAINZ_TRACKID"][0].endswith("000000000002")
    assert tags["ALBUMARTIST"] == ["The Test Band"] and tags["TRACKTOTAL"] == ["5"]
    assert tags["LABEL"] == ["Test Records"] and tags["BARCODE"] == ["5012345678900"]
    assert len(pictures) == 1 and (pictures[0].width, pictures[0].height) == (600, 600)
    assert (first.parent / "cover.png").read_bytes() == cover.read_bytes()
    assert sf.info(first).frames > 0
    assert report["release"]["mbid"] == "m1" and report["artwork"]["provider"] == "coverartarchive"


def test_a_missing_cover_is_a_warning_not_a_failure(make_session, tmp_path):
    from ripper.storage import export

    session = make_side(make_session)
    session.artwork = {"path": str(tmp_path / "gone.png")}
    plan = export.plan(session, tmp_path / "lib", "{track:02d}", "flac")
    report = export.run(session, plan, "flac")
    assert any("cover" in w for w in report["warnings"])
    assert all(t.path.exists() for t in plan)


def test_library_migration_keeps_a_backup(tmp_path):
    import sqlite3

    from ripper.library.db import MIGRATIONS, Database

    path = tmp_path / "lib.sqlite"
    old = sqlite3.connect(path)
    old.executescript(MIGRATIONS[0] + "PRAGMA user_version=1;")
    old.execute(
        "INSERT INTO events (time, level, subject, message) VALUES ('t', 'info', '', 'old row')"
    )
    old.commit()
    old.close()
    db = Database(path)
    assert (tmp_path / "lib.sqlite.bak-v1").exists()
    assert any(e["message"] == "old row" for e in db.events())
    db.record_choice("k", "mbid", "chosen")
    assert db.choices("k")[0] == {"mbid"}
    db.close()
    sqlite3.connect(tmp_path / "lib.sqlite.bak-v1").execute("SELECT * FROM events").fetchall()
