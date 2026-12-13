"""Fingerprinting, AcoustID, release-guided split proposals. No live service is contacted."""

import json
import urllib.parse

import numpy as np
import pytest
import soundfile as sf
from fakeserver import fast_client

from ripper.analysis import boundaries, fingerprint
from ripper.core import secrets
from ripper.intelligence.acoustid import AcoustId, AcoustIdError, parse
from ripper.net.http import Offline

RATE = 44100
REPLY = {
    "status": "ok",
    "results": [
        {
            "id": "a1",
            "score": 0.97,
            "recordings": [
                {
                    "id": "rec-1",
                    "title": "Song 1",
                    "artists": [{"id": "x", "name": "The Test Band"}, {"name": "Guest"}],
                    "releasegroups": [{"id": "rg-1", "title": "Night Signals", "type": "Album"}],
                }
            ],
        },
        {"id": "a2", "score": 0.4, "recordings": [{"id": "rec-2", "title": "Other"}]},
        {"id": "a3", "score": 0.9},
    ],
}


def noise_wav(path, seconds=40, seed=1):
    """A seeded tune of changing notes, so different regions fingerprint differently."""
    rng = np.random.default_rng(seed)
    scale = np.array([220, 247, 262, 294, 330, 349, 392, 440, 494, 523], float)
    audio = np.zeros(int(seconds * RATE))
    step = int(0.25 * RATE)
    for i in range(0, len(audio), step):
        n = np.arange(min(step, len(audio) - i)) / RATE
        for f in rng.choice(scale, 2, replace=False):
            audio[i : i + len(n)] += 0.15 * np.sin(2 * np.pi * f * n) * np.hanning(len(n))
    audio += rng.normal(0, 0.005, len(audio))
    sf.write(path, np.stack([audio, audio], 1).astype("float32"), RATE, subtype="PCM_24")


# -- fpcalc ----------------------------------------------------------------


def test_fpcalc_output_parsing():
    assert fingerprint.parse_output("FILE=x\nDURATION=211\nFINGERPRINT=AQAA=\n") == (211.0, "AQAA=")
    with pytest.raises(fingerprint.FingerprintError):
        fingerprint.parse_output("DURATION=3\n")


def test_missing_fpcalc_is_explained(tmp_path, monkeypatch):
    monkeypatch.setenv("FPCALC", str(tmp_path / "nope"))
    assert fingerprint.find_fpcalc() is None
    noise_wav(tmp_path / "m.wav")
    with pytest.raises(fingerprint.FingerprintError, match="not found"):
        fingerprint.fingerprint_region(tmp_path / "m.wav", 0, 30 * RATE)


@pytest.mark.skipif(fingerprint.find_fpcalc() is None, reason="fpcalc not installed")
def test_real_fpcalc_on_a_region_and_refusals(tmp_path):
    master = tmp_path / "m.wav"
    noise_wav(master, 60)
    before = master.read_bytes()
    one = fingerprint.fingerprint_region(master, 0, 40 * RATE)
    again = fingerprint.fingerprint_region(master, 0, 40 * RATE)
    assert one.value == again.value and one.duration == pytest.approx(40)
    assert fingerprint.fingerprint_region(master, 10 * RATE, 50 * RATE).value != one.value
    assert master.read_bytes() == before, "the master is only read"
    with pytest.raises(fingerprint.FingerprintError, match="too short"):
        fingerprint.fingerprint_region(master, 0, 5 * RATE)
    silent = tmp_path / "s.wav"
    sf.write(silent, np.zeros((30 * RATE, 2), "float32"), RATE)
    with pytest.raises(fingerprint.FingerprintError, match="silent"):
        fingerprint.fingerprint_region(silent, 0, 30 * RATE)


# -- AcoustID --------------------------------------------------------------


def test_reply_parsing_orders_by_score_and_tolerates_gaps():
    found = parse(json.dumps(REPLY).encode())
    assert [c.recording_mbid for c in found] == ["rec-1", "rec-2"]
    assert found[0].artist == "The Test Band & Guest" and found[0].album_titles == (
        "Night Signals",
    )
    assert found[1].artist == "" and found[1].album_titles == ()
    assert parse(b'{"status": "ok", "results": []}') == []
    for bad in (b"<html>", b'{"status": "error", "error": {"message": "invalid API key"}}'):
        with pytest.raises(AcoustIdError):
            parse(bad)


def test_lookup_is_a_form_post_and_never_leaks_the_key(server):
    server.routes["/v2/lookup"] = [(200, {}, json.dumps(REPLY).encode())]
    service = AcoustId(fast_client(), "SECRET-KEY", base=server.url + "/v2")
    found = service.lookup(211.4, "AQAAfingerprint")
    assert found[0].score == 0.97
    form = urllib.parse.parse_qs(server.bodies[0].decode())
    assert form["client"] == ["SECRET-KEY"] and form["duration"] == ["211"]
    assert form["fingerprint"] == ["AQAAfingerprint"] and "recordings" in form["meta"][0]
    assert "SECRET-KEY" not in server.requests[0][0], "the key is in the body, not the URL"
    server.routes["/v2/lookup"] = [(400, {}, b"{}")]
    with pytest.raises(AcoustIdError) as error:
        service.lookup(100, "x")
    assert "SECRET-KEY" not in str(error.value)
    client = fast_client()
    client.offline = True
    with pytest.raises(Offline):
        AcoustId(client, "k", base=server.url + "/v2").lookup(1, "x")
    with pytest.raises(ValueError):
        AcoustId(fast_client(), "  ")


def test_key_comes_from_the_environment_never_from_settings(monkeypatch):
    monkeypatch.delenv(secrets.ENV, raising=False)
    monkeypatch.setattr(secrets, "_keyring", lambda: None)
    secrets._session.clear()
    assert secrets.acoustid_key() == "" and not secrets.can_store()
    assert "kept only until you close" in secrets.save_acoustid_key("k")
    assert secrets.acoustid_key() == "k", "without a keychain it still works for this run"
    assert secrets.save_acoustid_key("") == "Removed." and secrets.acoustid_key() == ""
    monkeypatch.setenv(secrets.ENV, " abc ")
    assert secrets.acoustid_key() == "abc"
    from ripper.core.settings import Settings

    assert "abc" not in json.dumps(Settings().__dict__)


# -- release-guided boundaries ------------------------------------------------


def side_envelope(lengths, gaps=2.0, quiet=-70.0, loud=-20.0, lead=3.0, scale=1.0):
    """dB per 50 ms window for tracks with gaps between them; ``scale`` simulates drift."""
    parts = [np.full(int(lead / 0.05), quiet)]
    for n, length in enumerate(lengths):
        parts.append(np.full(int(length * scale / 0.05), loud))
        if n < len(lengths) - 1:
            parts.append(np.full(int(gaps / 0.05), quiet))
    parts.append(np.full(int(lead / 0.05), quiet))
    return np.concatenate(parts)


def test_boundaries_land_in_the_gaps_even_when_the_speed_drifts():
    lengths = [180.0, 200.0, 150.0, 210.0]
    for scale in (1.0, 1.01, 0.985):
        db = side_envelope(lengths, scale=scale)
        first = int(3.0 * RATE)
        found = boundaries.propose(db, RATE, first, lengths)
        assert len(found) == 3 and all(p.confidence == "medium" for p in found)
        cursor = 3.0
        for p, length in zip(found, lengths[:-1], strict=False):
            cursor += length * scale + 2.0
            assert cursor - 2.0 - 0.1 <= p.frame / RATE <= cursor, (scale, p.frame / RATE, cursor)
            assert "expected near" in p.evidence


def test_without_a_gap_the_proposal_is_low_confidence_and_unknown_lengths_stop():
    db = np.full(int(700 / 0.05), -20.0)
    db[int(300 / 0.05)] = -35.0
    found = boundaries.propose(db, RATE, 0, [180.0, 180.0, 180.0])
    assert found and all(p.confidence == "low" for p in found)
    assert boundaries.propose(db, RATE, 0, [180.0, None, 180.0])[1:] == []
    assert boundaries.propose(db, RATE, 0, [180.0]) == []
    assert boundaries.propose(np.zeros(3), RATE, 0, [1.0, 1.0]) == []


def test_envelope_matches_the_file(tmp_path):
    master = tmp_path / "m.wav"
    noise_wav(master, 10)
    db, rate = boundaries.envelope(master)
    assert rate == RATE and len(db) == pytest.approx(200, abs=2) and db.max() < 0


class FakeKeychain:
    def __init__(self, broken=False):
        self.items, self.broken = {}, broken

    def set_password(self, service, account, value):
        if self.broken:
            raise OSError("keychain is locked")
        self.items[(service, account)] = value

    def get_password(self, service, account):
        if self.broken:
            raise OSError("keychain is locked")
        return self.items.get((service, account))

    def delete_password(self, service, account):
        self.items.pop((service, account), None)


def test_keys_are_saved_in_the_keychain_and_survive_a_restart(monkeypatch):
    monkeypatch.delenv(secrets.ENV, raising=False)
    monkeypatch.delenv(secrets.AUDD_ENV, raising=False)
    secrets._session.clear()
    keychain = FakeKeychain()
    monkeypatch.setattr(secrets, "_keyring", lambda: keychain)
    assert secrets.save_acoustid_key(" ak ") == "Saved in your system keychain."
    assert secrets.save_audd_token("tok").startswith("Saved")
    secrets._session.clear()  # a fresh start: nothing in memory
    assert (secrets.acoustid_key(), secrets.audd_token()) == ("ak", "tok")
    assert secrets.acoustid_key() != secrets.audd_token(), "separate slots"
    secrets.save_acoustid_key("")
    assert secrets.acoustid_key() == "" and secrets.audd_token() == "tok"


def test_a_broken_keychain_is_reported_not_silent(monkeypatch):
    monkeypatch.delenv(secrets.ENV, raising=False)
    secrets._session.clear()
    monkeypatch.setattr(secrets, "_keyring", lambda: FakeKeychain(broken=True))
    message = secrets.save_acoustid_key("ak")
    assert "Could not use the system keychain" in message and "OSError" in message
    assert "ak" not in message
    assert secrets.acoustid_key() == "ak"
    secrets._session.clear()


def test_audd_auth_error_is_explained_and_flagged():
    from ripper.intelligence.audd import AuddError, parse

    body = json.dumps(
        {"status": "error", "error": {"error_code": 901, "error_message": "no api_token passed"}}
    ).encode()
    with pytest.raises(AuddError) as caught:
        parse(body)
    assert caught.value.auth_failed and "Settings" in str(caught.value)
    assert "api_token passed" not in str(caught.value), "plain words, not the raw API text"


def test_audd_remembers_which_token_it_was_built_with():
    from ripper.intelligence.audd import Audd

    audd = Audd(fast_client(), " abc ")
    assert audd.uses("abc") and not audd.uses("other")


def test_a_400_shows_the_servers_own_reason_and_flags_a_bad_key(server):
    reply = {"status": "error", "error": {"code": 4, "message": "invalid API key"}}
    server.routes["/v2/lookup"] = [(400, {}, json.dumps(reply).encode())]
    service = AcoustId(fast_client(), "SECRET-KEY", base=server.url + "/v2")
    with pytest.raises(AcoustIdError) as error:
        service.lookup(100, "x")
    text = str(error.value)
    assert "invalid API key" in text and "400" in text and "SECRET-KEY" not in text
    assert error.value.key_rejected and "Settings" in text
    server.routes["/v2/lookup"] = [(400, {}, b"<html>")]
    with pytest.raises(AcoustIdError) as plain:
        service.lookup(100, "x")
    assert "400" in str(plain.value) and not plain.value.key_rejected


def test_repeated_notes_are_grouped():
    from ripper.ui.identifydialog import _group

    notes = [f"Track {n}: AcoustID: boom" for n in (1, 2, 4)] + ["Track 3: other"]
    assert _group(notes) == ["Tracks 1, 2, 4: AcoustID: boom", "Track 3: other"]
