# Feasibility, providers and plan

## Highest risks

1. **Live recognition during recording.** AcoustID is designed for identifying full
   audio files, not short snippets. It can identify tracks after they are split.
   Identifying while the record plays needs a different (likely commercial) service.
2. **Real hardware.** Behaviour differs between drivers and operating systems, and
   only a Linux virtual device has been tried.
3. **Lyrics rights.** An open API does not by itself grant the right to show or store
   lyrics. This is unresolved.
4. **Dolby B/C/S.** No decoder will be promised without a licensed or validated one.
5. **Restoration quality.** Click and hiss removal can easily damage music; each
   module needs measured tests and level-matched listening.
6. **Python in the audio path.** Needs a long stress test on slow machines.

## Providers (checked 10 December 2026)

Check these again before building against any of them.

| Service | Use | Terms and limits | Fallback |
| --- | --- | --- | --- |
| [MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting) | Metadata | About 1 request/s per IP; a User-Agent with contact details is required | Manual entry |
| [Cover Art Archive](https://wiki.musicbrainz.org/Cover_Art_Archive/API) | Artwork | No rate limit stated at present; image licensing not covered on the API page | Local image |
| [AcoustID](https://acoustid.org/webservice) | Recognition of whole tracks | Free for non-commercial use only; 3 requests/s; app key; a per-user key is required for lookups from 1 January 2027. [Not built for snippets](https://acoustid.org/faq) | Manual search |
| LRCLIB | Lyrics | **Terms and lyric rights not verified.** Users [report intermittent rate limiting](https://github.com/tranxuanthang/lrclib/issues/130) | Local `.lrc` files |
| ACRCloud or similar | Recognition while recording | **Not yet evaluated** (cost, privacy, terms) | Identify after splitting |

Audio leaves the computer only if a recognition provider is switched on. None exists
in this version.

## beets

Recommendation: query MusicBrainz directly for the interactive match-and-review
screen, and offer beets later as an optional external tool for organising an existing
collection. beets' import is built around its own command line and database, so making
it the core would create two sources of truth.

Decision (12 Dec 2026): MusicBrainz is queried directly (done). beets stays optional and
external. `ripper.core.beets` can find `beet`, preview an import (`beet import --pretend`)
and run a quiet import that does not copy files or write tags unless asked. It was written
from beets' CLI reference and tested only against a stub script, and it has no UI yet.

## Licence
GPL-3.0-or-later (chosen 13 Dec 2026; personal, non-commercial use). PySide6 and libsndfile
are LGPL and PortAudio is permissive, so all are compatible. Chromaprint's `fpcalc` is run as
a separate program. GPL libraries such as `mutagen` are now allowed, though the FLAC writer is
already our own. Service terms still apply on their own (AcoustID is non-commercial only).

## Roadmap

| Phase | Content | Done when |
| --- | --- | --- |
| 1 Foundation (mostly built) | Capture, sessions, markers, export, player, activity log | One LP side recorded and exported on your own hardware with no gaps |
| 2 Library intelligence (built; provider code not live-verified) | MusicBrainz matching, artwork, FLAC tag writing, local lyrics | An album is matched, corrected by hand, and the correction survives a rescan |
| 3 Recognition and splitting (built; AcoustID not live-verified) | Whole-track recognition, better boundary proposals | Low-confidence matches are never applied by themselves |
| 4 Restoration lab (click repair, rumble/hum, hiss built; see `docs/RESTORATION.md`) | Rumble, click, hum, hiss modules; A/B; reports | Each module passes tests on synthetic defects; bypass is bit-exact |
| 5 Live processing (playback DSP built; source classification not started) | Playback DSP, assisted source classification | Switching modules causes no clicks or dropouts |
| 6 Release | Installers, signing, accessibility, backup | Clean install works on each supported system |

Still open in phase 1: Windows and macOS testing (CI is configured, results unknown), input
monitoring on real hardware, an installer, and a clean 10-minute soak (see README).

Still open in phase 2: run the providers against the live services (the development sandbox
could not reach them), tag writing for MP3/other formats, and lyrics (below).

## Questions for the owner

None block the next step. These shape phase 2 and later:

- Which operating system and audio interface do you record with?
- Licence decided 13 Dec 2026: GPL-3.0-or-later, non-commercial use. (Answered, not open.)

Assumed until you say otherwise: Windows, macOS and Linux; personal, non-commercial
use; English interface.
