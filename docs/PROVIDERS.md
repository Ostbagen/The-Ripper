# Online providers

Everything here is optional. Capture, playback and export never depend on it, and the
**offline switch** (Settings) stops all requests.

| Provider | Use | Status |
|---|---|---|
| MusicBrainz ws/2 | release search and lookup | implemented, **not verified against the live service** |
| Cover Art Archive | cover images | implemented, **not verified against the live service** |
| LRCLIB | synced lyrics | implemented, opt-in and **off by default**, **not verified against the live service**; lyrics rights are your responsibility |
| AcoustID | fingerprinting | not implemented; non-commercial licence, key needed |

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
