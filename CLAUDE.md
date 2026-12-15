# The Ripper: notes for Claude

A desktop workstation (PySide6) for capturing, splitting, identifying and playing music from
vinyl, tape and similar sources. It coordinates mature libraries; it does not fork Audacity,
beets or a player. Read `docs/ARCHITECTURE.md` and `docs/PLAN.md` first, `docs/PROVIDERS.md`
before touching anything online.

## Commands
- Tests: `QT_QPA_PLATFORM=offscreen python -m pytest -q` (tests marked `hardware` need a
  PortAudio device and are skipped otherwise)
- Lint/format/types: `ruff check .`, `ruff format .`, `mypy` (line length 100)
- Run the app: `python -m ripper`; engine alone: `python -m ripper.engine`
- Long loopback test: `PYTHONPATH=src python scripts/soak.py 10 48000`
- Linux loopback setup: PulseAudio null sink as default sink, its monitor as default source

## Layout (`src/ripper/`)
- `engine/`: audio capture/playback in a **separate process**, JSON lines over stdin/stdout.
  The PortAudio callback only copies bytes into a ring buffer. No metadata, no network here.
- `storage/`: session folders (authoritative), WAV writer, export, FLAC tags, click-repair files (`restore.py`; derived `restored-*.wav`, never the master).
- `library/`: SQLite index (migrations via `PRAGMA user_version`, backup before migrating).
- `core/`: coordinator, background jobs, settings, metadata policy, beets bridge.
- `intelligence/`, `net/`: MusicBrainz, Cover Art Archive, LRCLIB, matching, HTTP client.
- `ui/`: Qt pages and dialogs. Worker threads never touch Qt or `Session`; results come back
  through signals.

## Rules that must hold
- The original capture (`master.wav`) is immutable: never overwrite, never edit in place.
  Exports are written to a temp file, verified sample-for-sample, then published without
  overwriting. MP3 is lossy, so it is verified by decoding (bitrate, length, loudness) instead
  and the export report says so.
- Capture and playback must work with no network. A provider failure never loses a recording.
- Automatic results are suggestions. Fields the user typed (`provenance == "user"`) are never
  overwritten without explicit consent.
- Never fake an integration. Mark things supported, experimental or unavailable, and say when
  provider code was not verified against the live service.
- No scraping, no bundled lyrics. Online lyrics stay opt-in and off by default.
- Verify a provider's API and terms before using it. The project is GPL-3.0-or-later (chosen 13 Dec 2026), so GPL dependencies are now allowed, but check each dependency's licence is GPLv3-compatible. Online services' own terms still apply (AcoustID: non-commercial).
- Do not call generic hiss reduction "Dolby". Do not apply RIAA equalisation blindly.
- API keys stay out of logs and plain-text config.
- Paid or audio-uploading services (audD) stay opt-in, off by default, capped per month, never auto-retried, and never ticked for the user.
- Identify cheapest first: local fingerprint library (landmarks, then Chromaprint), then AcoustID, then Shazam (unofficial), then audD.
- Always send an identifying User-Agent, respect rate limits, HTTPS only. One owner-approved exception: ShazamIO (`intelligence/shazam.py`) makes its own requests imitating the Shazam app, breaks Apple's terms, and is opt-in, off by default, warned about in Settings. Add no other exceptions.

## Working style
- Small increments; after each milestone report files changed, features, tests run, known
  limitations and the next step. Push each finished part to `main`.
- Tests for provider code use a local fixture server with hand-written JSON (`tests/fakeserver.py`,
  `tests/fixtures_mb.py`). Do not present them as live verification.
- Commit messages end with the attribution trailers the session asks for.
