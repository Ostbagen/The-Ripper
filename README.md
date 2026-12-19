# The Ripper

A desktop workstation for capturing music from physical media, reviewing track
boundaries, exporting tracks and playing them.

**Status: 0.1, an early first slice.** It records, splits, exports and plays. It does
not yet identify music, fetch metadata, artwork or lyrics, or restore audio.

## Run it

Needs Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m ripper
```

On Linux also install PortAudio and the Qt system libraries, for example
`sudo apt install libportaudio2 libegl1 libxkbcommon0`. The Windows and macOS
packages of `sounddevice` and `soundfile` include their native libraries.

To try the interface without audio hardware, set `RIPPER_AUDIO_BACKEND=fake`
(a synthetic 440 Hz input; playback is silent).

## First recording

1. **Recording studio:** pick the input, sample rate and bit depth, press
   **Enable input** and set the level on your source or interface.
2. Choose the source (vinyl, cassette, ...), then **Record**. Press **M** at each new
   track if you like. **Stop** saves.
3. **Track review:** drag boundaries, split or merge, or use **Suggest splits** to find
   quiet gaps. Name the tracks and listen.
4. **Preview names**, then **Export tracks** (FLAC, WAV, AIFF, MP3, Ogg Vorbis or Opus). For MP3 pick a constant bitrate from 320 down to 32 kbps or VBR V0 to V9, for Vorbis q0 to q10, for Opus 16 to 256 kbps.
5. **Library:** play the exported tracks. **Activity** shows what happened.

Shortcuts: Space play/pause, Ctrl+R record, Ctrl+P pause, Ctrl+. stop, M marker,
Ctrl+1 to Ctrl+5 pages.

## Where your files go

By default `Music/The Ripper/`:

```
Sessions/<date_time>/master.wav      untouched capture, set read-only
                     master.sha256   checksum of the master
                     session.json    boundaries, names, notes
                     master.cue      written on export
                     export-*.json   what was exported, and that it was verified
Library/<artist>/<year - album>/...  exported tracks
```

Back up the `Sessions` folder: it holds everything needed to export again.
Settings and the library index live in `%APPDATA%\the-ripper`,
`~/Library/Application Support/the-ripper` or `~/.config/the-ripper`.

## Tests

```bash
pytest                              # synthetic audio device, runs anywhere
RIPPER_HARDWARE_TEST=1 pytest tests/test_hardware.py   # needs an audio loopback
ruff check . && mypy
```

## What has and has not been tested

Tested on Linux only, with a synthetic device and a PulseAudio virtual loopback. This
includes one five-minute 96 kHz / 24-bit recording under heavy background load, with
no gaps and no discontinuities in the test tone.

The loopback test depends on the virtual device and is not perfectly repeatable: one
run read the signal level 6% low, which could not be reproduced in 16 further runs.

**Not yet tested:** Windows, macOS, a physical audio interface or turntable, a full
LP side or longer, and unplugging a real device.

## Known limitations

- No recognition, metadata lookup, artwork, lyrics, restoration or source detection.
  The source format is a label you choose.
- No input monitoring (listening through the app while recording), pre-roll or auto-stop.
- The master holds what the operating system delivers. Shared-mode drivers may
  resample or mix; exclusive and bit-perfect modes are not supported.
- Exported tags do not include album artist, and no cover art is embedded.
- "Update exported tags…" on the Review page re-writes titles, album details, MusicBrainz ids and cover into files exported earlier (FLAC, WAV, AIFF, MP3, Ogg, Opus). It shows every change first, only adds or replaces values (never removes tags other programs added), leaves files edited elsewhere unticked, and checks that the decoded audio is identical before replacing a file. Files whose track boundaries moved since the export are skipped (export again).
- "Rename exported files…" renames and moves earlier exports to match the corrected details and your naming template, under the current export folder. It lists every old and new name first, never overwrites (a taken name gets (2)), moves `.lrc`/`.txt` lyrics with the track, copies the cover into a new album folder, removes folders left empty, updates the library index, is all-or-nothing, and can be undone (the last rename). Files outside the export folder are left alone.
- "Restore…" (Review page) has three steps, each writing a new file next to the capture plus a `-difference.flac` of what it changed and a JSON report; the original is never changed, and each step reads the one before it (clicks, then rumble/hum, then hiss). Running a step again removes the steps after it. Exports use the restored file unless you untick "Export the restored version".
  - **Clicks** (design in `docs/RESTORATION.md`): a bidirectional autoregressive detector, stereo and audibility checks, a confidence score per click, and AR interpolation for the ones it is sure about. Profiles: Conservative (default), Balanced, Aggressive. Every sample outside a repair is verified identical to the master. Each click is judged on the audio around it, so the result does not depend on where analysis blocks fall. A first listening check on 45 s of real vinyl found only clicks and crackle in the difference files. Quiet ringing click tails may remain.
  - **Rumble and hum:** one linear-phase filter (no timing smear): a 24 dB/octave high-pass at 15-40 Hz, plus notches at 50 or 60 Hz and its multiples, only where a steady line clearly stands out in most of the recording. Notes that come and go near those frequencies are left alone. Tested on synthetic hum; on your 45 s clip it found no hum and changed only the sub-20 Hz range.
  - **Hiss:** generic spectral-subtraction noise reduction with a limit of 6, 10 or 15 dB. It is not Dolby or any noise-reduction decoder. Stronger settings can dull quiet high-frequency detail; start light.
  - **Live:** the **Restore** button in the player bar applies the same steps while you listen (click repair at Conservative or Balanced, rumble cut, hum notches, hiss reduction). Switch it on and off to compare with the original; the change is crossfaded, so there are no clicks. It works for any file you play, not only your recordings. It runs ahead of playback in the engine process; if your computer cannot keep up you hear the original until it catches up ("preparing…"). Tested against the offline result and for click-free switching with a simulated output; not tried on real speakers or on slow machines.
  - None of this has been listened to beyond the click check, and nothing here was tuned on tape.
- Lossy export is MP3, Ogg Vorbis and Opus (no AAC or ALAC). MP3 export of an 88.2/96/176.4/192 kHz capture is resampled to 44.1/48 kHz with libsoxr (VHQ); the master is untouched. Lossy files are checked by decoding (length, loudness, and the bitrate of constant-bitrate MP3), not sample for sample, and were only tested here on Linux and on synthetic audio, never listened to. Vorbis and Opus quality-to-bitrate mappings were measured on noise only. WAV and AIFF carry the full tag set as an ID3 chunk, which many Windows tools ignore.
- No gapless playback, playlists, ratings, history or media keys. The queue is not saved.
- Library entries cannot be edited, and deleted files are not removed from the index.
- Enabling an input and rescanning devices briefly freeze the window.
- No installer.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/PLAN.md](docs/PLAN.md).

## Status notes
- Input monitoring is tested with the fake backend only, not on real hardware.
- Long soak (`scripts/soak.py 10 48000`): two of three 10-minute runs showed two ~9 ms silent glitches in the test loopback; a third passed clean. An independent recorder (`parecord`) captured the same glitch at the same moment, so it happens before capture (PulseAudio null sink or playback side of the loopback), not in the Ripper's recorder. The playback side now counts buffer underruns and device-flagged callbacks to help pin it down. A real loopback cable has not been tested.
- Windows/macOS support is unverified until CI has run.
- Online metadata: see `docs/PROVIDERS.md`.
- Lyrics (LRC, embedded, sidecar; online LRCLIB is opt-in, off by default) and the beets bridge (`ripper.core.beets`, no UI) are tested against local fixtures and a stub only.
- Recognition needs `fpcalc` (Chromaprint): if it is not on your PATH, the app downloads the official v1.5.1 build once into its own tools folder (checksum-pinned; Windows, macOS and x86-64 Linux; not tested on real Windows/macOS), or set `FPCALC`. It also needs your own AcoustID key; it is off by default and only fingerprints are sent. Verified with the real `fpcalc` locally and a fake AcoustID server only.
- Optional, **unofficial** Shazam lookups (ShazamIO, `pip install the-ripper[shazam]`) imitate the Shazam app and almost certainly break Apple's terms; off by default with a warning in Settings; never tested against the live service.
- The local library now also uses a pure-Python landmark matcher (no `fpcalc` needed), tested on synthetic audio only.
- audD recognition is paid, opt-in and uploads audio; it was written from audD's docs and tested only against a local fake server. The local fingerprint library's match thresholds were set on synthetic audio, not real vinyl.

## Licence
GPL-3.0-or-later. See `LICENSE`. PySide6 (LGPL) and the other dependencies are compatible; `fpcalc` (Chromaprint, LGPL) is run as a separate program.
