# Architecture

The Ripper is an integration project: it owns the workflow, interface, settings and
communication between parts. Mature libraries do the heavy lifting.

```mermaid
flowchart TD
    UI["ripper.ui (Qt)<br/>recording, review, library, activity"] --> CORE["ripper.core<br/>coordinator, jobs, queue, settings"]
    CORE -- "JSON lines over stdin/stdout" --> ENGINE["ripper.engine (own process)<br/>capture, playback, meters"]
    CORE --> STORAGE["ripper.storage<br/>sessions, naming, export"]
    CORE --> ANALYSIS["ripper.analysis<br/>peaks, silence gaps"]
    CORE --> LIBRARY["ripper.library<br/>SQLite index, activity log"]
    CORE -. "interfaces only" .-> INTEL["ripper.intelligence<br/>recognition, metadata, artwork, lyrics"]
    ENGINE --> HW["PortAudio: interfaces, decks, speakers"]
```

## The audio engine is a separate process

It imports no interface, database or network code. A slow or crashing interface
cannot stall capture, and if the interface dies the engine finalises the recording and
exits. If the engine dies, the interface restarts it and repairs the master.

Capture path: PortAudio callback (copies bytes only) → preallocated 10 s ring →
writer thread (disk, meters). Messages leave through their own thread, so a reader
that stops reading cannot block the writer.

The protocol is documented in `engine/server.py`. Because it is the only contract,
the engine could be rewritten in Rust or C++ without changing the rest.

## Safety rules

- The master is written byte for byte, never overwritten, and set read-only when done.
- Sizes in the WAV header are refreshed every second; RF64 is used above 4 GB.
- A lock file marks a live recording so recovery never touches it.
- Record is only offered once the device is really delivering audio.
- Lost data (overflow, or less audio than the clock says) is reported, not hidden.
- Export never replaces a file, and each track is read back and compared with the
  master before it is reported as done.

## Data model and source of truth

- **Session folder** (authoritative for recordings): `session.json` holds the format,
  source, notes, release details, gaps and a list of segments. A segment stores only
  its start, so boundaries cannot overlap or leave holes.
- **SQLite** (authoritative for the library index and history): `files`, `tasks`,
  `events`. Sessions are not copied into it. Schema changes go through
  `library/db.py: MIGRATIONS`.

Artists, releases, lyrics, artwork, processing chains and playlists get tables in the
phase that first needs them.

## Technology choices

| Choice | Why | Trade-off |
| --- | --- | --- |
| Python + PySide6 (Qt) | One codebase for three systems; beets is Python; fast to iterate | Python is not a hard real-time language; packaging is more work |
| PortAudio (`sounddevice`) | Mature, covers the common desktop audio APIs | Limited control of exclusive modes |
| libsndfile (`soundfile`) | WAV, FLAC, AIFF with sample-exact I/O; MP3, Ogg Vorbis and Opus encoding (bundled LAME, libvorbis, libopus) | Few tag fields |
| soxr / libsoxr (LGPL-2.1-or-later) | Resampling for MP3 export of high-rate captures | Only used for export |
| mutagen (GPL-2.0-or-later) | ID3v2.3 tags and cover for MP3, and reading them back | ID3 for MP3/WAV/AIFF, Vorbis comments for Ogg/Opus |
| SQLite | Local, no server | Single writer |

Alternatives considered: C++ with JUCE (strongest real-time behaviour, slower to
build, its own licence terms); Rust with Tauri (good real-time behaviour, more audio
plumbing to write); Electron (weak access to audio devices). The process boundary
keeps the option of moving only the engine later.

## Restoration: offline and live

Offline (`storage/restore.py`, `storage/cleanup.py`, `storage/stages.py`): an ordered chain
(clicks, rumble/hum, hiss), each stage a job that reads the previous stage's file and writes a
new one plus a difference file and a report. `master.wav` is never opened for writing.

Live (`engine/dsp.py`, `engine/playback.py`): the same analysis code (`ripper.analysis`, numpy
only) runs inside the engine process, but never in the audio callback. A worker thread computes
a *wet* copy of the file in 32768-sample blocks a few seconds ahead of the play position; the
reader thread picks dry or wet block by block and crossfades over one block (about 45 ms) when
the choice changes, so switching is click-free. If the wet audio is not ready, playback stays on
what it was playing. Live click repair is limited to Conservative and Balanced; Aggressive runs
at about real time and would leave no margin. The playback ring is 0.5 s so a switch is heard
within about half a second. Nothing live is written to disk.
