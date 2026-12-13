"""LRC parsing, local lyrics precedence, the LRCLIB adapter and the opt-in rule."""

import json

import pytest
from fakeserver import fast_client

from ripper.core.coordinator import ProviderDisabled
from ripper.intelligence import lyrics
from ripper.intelligence.lyrics import Lrclib, line_index, parse_lrc
from ripper.net.cache import Cache
from ripper.net.http import NetworkError

LRC = """﻿[ti:Song]
[ar:Someone]
[offset:500]
[00:10.00]Second line
[00:05.50]First line
[01:02]<01:02.10>Word <01:02.50>tagged
[00:30.00][01:30.00]Chorus
this line has no stamp
[bad:stamp
"""


def test_lrc_parsing_order_offsets_and_junk():
    parsed = parse_lrc(LRC)
    assert parsed.meta["ti"] == "Song" and parsed.meta["ar"] == "Someone"
    assert [(round(line.time, 2), line.text) for line in parsed.lines] == [
        (5.0, "First line"),
        (9.5, "Second line"),
        (29.5, "Chorus"),
        (61.5, "Word tagged"),
        (89.5, "Chorus"),
    ]
    assert parse_lrc("just words\nno stamps") is None
    assert parse_lrc("") is None


def test_the_current_line_follows_the_clock():
    parsed = parse_lrc("[00:05.00]a\n[00:10.00]b")
    assert [line_index(parsed, t) for t in (0, 4.99, 5.0, 9.9, 10.0, 999)] == [-1, -1, 0, 0, 1, 1]


def test_local_lyrics_precedence(tmp_path):
    audio = tmp_path / "t.flac"
    audio.write_bytes(b"not really flac")
    assert lyrics.find_local(audio) is None
    (tmp_path / "t.txt").write_text("plain words", encoding="utf-8")
    assert lyrics.find_local(audio).source == "sidecar-txt"
    (tmp_path / "t.lrc").write_bytes("[00:01.00]Grüße".encode("cp1252"))
    found = lyrics.find_local(audio)
    assert found.source == "sidecar-lrc" and found.synced and "Grüße" in found.text
    (tmp_path / "t.lrc").write_text("no stamps here", encoding="utf-8")
    assert lyrics.find_local(audio).source == "sidecar-txt", "an .lrc with no timing is ignored"


def test_embedded_lyrics_are_read_from_flac_tags(tmp_path):
    import numpy as np
    import soundfile as sf

    from ripper.storage import flactags

    audio = tmp_path / "e.flac"
    sf.write(audio, np.zeros((4410, 2), dtype="float32"), 44100, format="FLAC")
    flactags.write(audio, {"LYRICS": "[00:01.00]embedded line"})
    found = lyrics.find_local(audio)
    assert found.source == "embedded" and found.synced
    assert found.parsed().lines[0].text == "embedded line"


def test_huge_lyrics_files_are_ignored(tmp_path):
    audio = tmp_path / "x.flac"
    (tmp_path / "x.lrc").write_text("[00:01.00]" + "a" * (lyrics.MAX_LYRICS_BYTES + 1))
    assert lyrics.find_local(audio) is None


def serve(server, body, status=200):
    server.routes["/api/get"] = [
        (status, {"Content-Type": "application/json"}, json.dumps(body).encode())
    ]


def test_lrclib_lookup_cache_and_replies(server, tmp_path):
    serve(server, {"syncedLyrics": "[00:01.00]hi", "plainLyrics": "hi", "instrumental": False})
    lrclib = Lrclib(fast_client(), Cache(tmp_path / "c"), base=server.url)
    got = lrclib.get("Song", "Band", "Album", 215.4)
    assert got.synced and got.text.startswith("[00:01")
    path = server.requests[0][0]
    assert "track_name=Song" in path and "artist_name=Band" in path
    assert "album_name=Album" in path and "duration=215" in path
    lrclib.get("Song", "Band", "Album", 215.4)
    assert len(server.requests) == 1, "second lookup is served from the cache"

    serve(server, {"plainLyrics": "only plain"})
    assert not lrclib.get("Other", "Band").synced
    serve(server, {"instrumental": True, "plainLyrics": "x"})
    assert lrclib.get("Wordless", "Band") is None
    serve(server, {"statusCode": 404, "name": "TrackNotFound"}, status=404)
    assert lrclib.get("Unknown", "Band") is None
    server.routes["/api/get"] = [(200, {}, b"<html>")]
    with pytest.raises(NetworkError):
        lrclib.get("Broken", "Band")
    with pytest.raises(ValueError):
        lrclib.get("", "Band")


def test_online_lyrics_are_off_by_default_and_blocked_offline(tmp_path):
    from ripper.core.coordinator import Coordinator
    from ripper.core.settings import Settings
    from ripper.engine.client import EngineClient
    from ripper.library.db import Database

    engine = EngineClient(lambda e: None, env={"RIPPER_AUDIO_BACKEND": "fake"})
    core = Coordinator(
        Settings(library_root=str(tmp_path / "lib")),
        Database(tmp_path / "d.db"),
        engine,
        cache_dir=tmp_path / "cache",
    )
    try:
        assert core.settings.online_lyrics_enabled is False
        with pytest.raises(ProviderDisabled, match="switched off"):
            core.find_lyrics(tmp_path / "a.flac", "t", "a", "", 100, lambda *_: None)
        core.settings.online_lyrics_enabled = True
        core.settings.offline_mode = True
        with pytest.raises(ProviderDisabled, match="Offline"):
            core.find_lyrics(tmp_path / "a.flac", "t", "a", "", 100, lambda *_: None)
        core.db.save_lyrics(str(tmp_path / "a.flac"), "lrclib", "synced", "[00:01.00]kept")
        found = core.local_lyrics(tmp_path / "a.flac")
        assert found.source == "lrclib" and found.synced, "a saved copy works offline"
    finally:
        core.shutdown()
        engine.close()


def hit(title, artist, duration, synced="[00:01.00]la", plain="la", album="LP"):
    return {
        "trackName": title,
        "artistName": artist,
        "albumName": album,
        "duration": duration,
        "instrumental": False,
        "syncedLyrics": synced,
        "plainLyrics": plain,
    }


def test_a_ripped_track_is_found_even_when_album_and_length_do_not_match_exactly(server, tmp_path):
    # The exact lookup refuses (the rip is 9 s longer than the streaming master), so we search.
    server.routes["/api/get"] = [(404, {}, b'{"name": "TrackNotFound"}')]
    server.routes["/api/search"] = [
        (
            200,
            {},
            json.dumps(
                [
                    hit("Song (Live)", "Band", 310.0, synced=None, plain="live words"),
                    hit("Other Song", "Band", 205.0, synced=None, plain="wrong song"),
                    hit("Song", "Someone Else Entirely", 205.0, synced=None, plain="wrong artist"),
                    hit("Song", "The Band", 206.0, synced=None, plain="plain version"),
                    hit("Song", "The Band", 207.0),
                ]
            ).encode(),
        )
    ]
    lrclib = Lrclib(fast_client(), Cache(tmp_path / "c"), base=server.url)
    got = lrclib.get("Song", "The Band", "Deluxe Edition", 214.0)
    assert got is not None and got.synced and got.text.startswith("[00:01"), "closest, synced"
    assert [r[0].split("?")[0] for r in server.requests] == ["/api/get", "/api/search"]
    assert "artist_name=The+Band" in server.requests[1][0]


def test_decorated_titles_are_retried_without_the_decoration(server, tmp_path):
    server.routes["/api/get"] = [(404, {}, b"{}")]
    plain = (200, {}, json.dumps([hit("Song", "Band", 200.0)]).encode())
    server.routes["/api/search"] = [(200, {}, b"[]"), plain]
    lrclib = Lrclib(fast_client(), base=server.url)
    got = lrclib.get("Song (Remastered 2011)", "Band", "", 202.0)
    assert got is not None
    searches = [r[0] for r in server.requests if r[0].startswith("/api/search")]
    assert (
        "track_name=Song+%28Remastered" in searches[0] and "track_name=Song&" in searches[1] + "&"
    )
    assert lyrics.clean_title("Song - Remastered 2009") == "Song"
    assert lyrics.clean_title("A [live] Song (x)") == "A Song"


def test_nothing_acceptable_means_no_lyrics_not_wrong_lyrics(server):
    server.routes["/api/get"] = [(404, {}, b"{}")]
    server.routes["/api/search"] = [
        (
            200,
            {},
            json.dumps([hit("Song", "Band", 500.0), hit("Different", "Band", 200.0)]).encode(),
        )
    ]
    assert Lrclib(fast_client(), base=server.url).get("Song", "Band", "", 200.0) is None
