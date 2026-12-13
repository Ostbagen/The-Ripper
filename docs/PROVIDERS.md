# Online providers

Everything here is optional. Capture, playback and export never depend on it, and the
**offline switch** (Settings) stops all requests.

| Provider | Use | Status |
|---|---|---|
| MusicBrainz ws/2 | release search and lookup | implemented, **not verified against the live service** |
| Cover Art Archive | cover images | implemented, **not verified against the live service** |
| audD | whole-track recognition by audio clip | implemented, opt-in, **off by default**, **paid**; request/reply format taken from audD's docs, **not verified against the live service** |
| Local fingerprint library | recognise tracks you confirmed before | implemented, on by default, offline; thresholds tuned on synthetic audio only |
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
second, and designed for whole tracks. Needs `fpcalc` from Chromaprint. It is not bundled: if it is missing
(and offline mode is off) the app downloads the official v1.5.1 build from the Chromaprint
GitHub releases into its tools folder, after checking a pinned SHA-256 (`analysis/fpcalc_install.py`).
Set `FPCALC` to use your own copy instead. `fpcalc` is run on a
temporary clip cut from the master, which is only read. **Only the fingerprint and the track
length are sent, never audio.** Your key is read from `RIPPER_ACOUSTID_KEY` or the system
keychain (`keyring`: Windows Credential Manager, macOS Keychain, Linux Secret Service); it is never written to settings or
logs. Results are suggestions: a typed name is never ticked for you, and a high score can still
be a different edition of the same recording.

## Split proposals from a release
After Find release, "Splits from release" looks for the quietest spot within 10 s of where
each track should end, anchoring on the previous pick so speed drift does not accumulate. A
real gap gives medium confidence; no gap gives low. Proposals are always for you to check.

## Identify order and cost control
For each track: (1) your **local fingerprint library**, free and offline; (2) **AcoustID**, if
on; (3) **audD**, only if it is on *and* you tick "Also ask audD" for that run, and only for
tracks still unknown. A confident answer from an earlier source stops the search, so a track
you have identified before never costs a request. audD requests are counted per month, a
failed request still counts (it might be billed), the cap is set in Settings (default 30),
and a paid request is never retried automatically.

## audD
`POST https://api.audd.io/` with your token and a ~20 s mono FLAC clip from inside the track
(standard endpoint, 10 MB limit). **Unlike AcoustID, audio leaves your computer.** The first
300 requests are free, then it is paid (see audd.io/pricing). The docs I read do not say how
long uploaded audio is kept or whether commercial use is restricted: read audD's terms before
enabling. The standard endpoint gives no confidence score, so audD results are shown as
"no score" and are never ticked for you. The token is read from `RIPPER_AUDD_TOKEN` or the
system keychain (optional `keyring`), never from settings or logs. Whether audD really is more
accurate than AcoustID has not been measured here.

## Local fingerprint library
Confirming a name in Identify (or pressing "Remember these tracks") stores the track's
Chromaprint fingerprint and name in the library database. Later recordings are compared by bit
error rate at several time shifts, so a different pressing or a later start still matches.
On synthetic test audio, hiss and crackle barely changed the score, but a copy played 1% fast
sat at the edge of acceptance, so wrong-speed copies will not match (neither will they in
AcoustID). Matching is a linear scan limited to tracks of similar length; a very large
library would need an index. "Forget my fingerprint library" in Settings deletes it.

## Where keys are kept
Keys and tokens go to the system keychain through the `keyring` package, which is now a
required dependency. Settings tells you after each save where the key went. If the keychain
cannot be used, the key is held in memory until you close the app (never written to a file) and
Settings says so; set the `RIPPER_ACOUSTID_KEY` / `RIPPER_AUDD_TOKEN` environment variable to
keep it. Not yet tested against the real Windows Credential Manager.

## Lyrics lookup strategy
LRCLIB's exact lookup needs the album to match and the length to be within 2 s, which a ripped
track rarely satisfies. So after a miss we search by title and artist (also with bracketed or
"- Remastered" parts removed) and pick the closest result ourselves: title and artist must
resemble ours, the length within 20 s (to skip live versions), synced lyrics preferred. No
acceptable result means no lyrics rather than the wrong ones. The `/api/search` details follow
LRCLIB's published docs and are not verified against the live service.
