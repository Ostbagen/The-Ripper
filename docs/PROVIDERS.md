# Online providers

Everything here is optional. Capture, playback and export never depend on it, and the
**offline switch** (Settings) stops all requests.

| Provider | Use | Status |
|---|---|---|
| MusicBrainz ws/2 | release search and lookup | implemented, **not verified against the live service** |
| Cover Art Archive | cover images | implemented, **not verified against the live service** |
| LRCLIB | synced lyrics | implemented, opt-in and **off by default**, **not verified against the live service**; lyrics rights are your responsibility |
| AcoustID | whole-track recognition | implemented, opt-in and **off by default**; needs your own key and `fpcalc`; request format checked against pyacoustid's source, **https endpoint and reply shape not verified live** |

## Verification status
The development sandbox could not reach these hosts. The adapters follow the public
documentation and are tested against a local HTTP server returning **hand-written** JSON
(`tests/fixtures_mb.py`). Real-world field differences may still exist; please report them.

## Rules the client enforces
HTTPS only (localhost for tests), identifying User-Agent with contact, about one request
per second per host, retries honouring `Retry-After`, response size caps, cached results
(30 days hit / 1 day miss). Nothing is scraped and no lyrics are bundled.

## Metadata policy
Matches are suggestions. Fields you typed are marked `user` and are never overwritten
unless you accept that field explicitly. The chosen release is remembered per query.

## Lyrics
Lyrics are copyrighted and The Ripper bundles none. Order of preference: a `.lrc` beside the
track, lyrics embedded in FLAC tags (`SYNCEDLYRICS`, `LYRICS`, `UNSYNCEDLYRICS`), a `.txt`,
then, only if "Online lyrics" is switched on and offline mode is off, LRCLIB for one track
you ask about. A fetched copy is saved on your computer (not in your audio files) so it works
offline. The LRCLIB documentation states no rate limit or licensing terms; reports of HTTP
429 mean the client waits and retries gently.

## Recognition (AcoustID)
Free for non-commercial use only (check before any commercial release), 3 requests per
second, and designed for whole tracks. Needs `fpcalc` from Chromaprint, installed separately
(it is not bundled; set `FPCALC` to its path if it is not on the PATH). `fpcalc` is run on a
temporary clip cut from the master, which is only read. **Only the fingerprint and the track
length are sent, never audio.** Your key is read from `RIPPER_ACOUSTID_KEY` or the system
keychain if the optional `keyring` package is installed; it is never written to settings or
logs. Results are suggestions: a typed name is never ticked for you, and a high score can still
be a different edition of the same recording.

## Split proposals from a release
After Find release, "Splits from release" looks for the quietest spot within 10 s of where
each track should end, anchoring on the previous pick so speed drift does not accumulate. A
real gap gives medium confidence; no gap gives low. Proposals are always for you to check.
