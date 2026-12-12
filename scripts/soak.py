"""Long loopback recording with background load; checks the audio is gapless.

Needs the default output to be audible on the default input (for example a
PulseAudio null sink and its monitor, or a loopback cable). Usage:

    python scripts/soak.py [minutes] [samplerate] [--no-load]

Plays a pure tone, records it for the given time while analysis jobs hammer the
CPU and disk, then checks that the recording is continuous: a dropped or repeated
block breaks the sine's recurrence x[n+1] = 2cos(w)x[n] - x[n-1].
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import soundfile as sf

from ripper.analysis import peaks, silence
from ripper.engine.client import EngineClient

FREQUENCY = 1000.0


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    minutes = float(args[0]) if args else 10.0
    rate = int(args[1]) if len(args) > 1 else 48000
    load = "--no-load" not in sys.argv
    seconds = int(minutes * 60)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        tone_file = folder / "tone.wav"
        with sf.SoundFile(tone_file, "w", rate, 2, "PCM_24") as out:
            for start in range(0, seconds + 20, 10):
                t = (np.arange(start * rate, (start + 10) * rate)) / rate
                tone = (0.4 * np.sin(2 * np.pi * FREQUENCY * t)).astype("float32")
                out.write(np.stack([tone, tone], axis=1))
        events: list[str] = []
        last_status: dict = {}

        def on_event(event: dict) -> None:
            events.append(event["event"])
            if event["event"] == "position" and event.get("path"):
                last_status.update(event)

        client = EngineClient(on_event)
        client.request(
            "input_open", device=None, samplerate=rate, channels=2, sample_format="int24"
        )
        client.request("record_start", path=str(folder / "rec.wav"))
        client.request("play", path=str(tone_file))
        stop = threading.Event()
        rounds = [0]

        def hammer() -> None:
            while not stop.is_set():
                silence.suggest(tone_file)
                peaks.compute(tone_file)
                rounds[0] += 1

        threads = [threading.Thread(target=hammer) for _ in range(2 if load else 0)]
        for thread in threads:
            thread.start()
        time.sleep(seconds)
        summary = client.request("record_stop", timeout=120)
        stop.set()
        for thread in threads:
            thread.join()
        client.close()
        audio = sf.read(folder / "rec.wav", dtype="float32")[0][:, 0]
        loud = np.flatnonzero(np.abs(audio) > 0.2)
        body = audio[loud[0] + rate : loud[-1] - rate]
        w = 2 * np.pi * FREQUENCY / rate
        residual = np.abs(body[2:] - 2 * np.cos(w) * body[1:-1] + body[:-2])
        bad = np.flatnonzero(residual > 0.002)
        breaks = int(bad.size)
        where = sorted({round((loud[0] + rate + int(i)) / rate, 2) for i in bad})
        print(
            f"recorded {len(audio) / rate:.2f} s of {seconds} s requested; tone checked "
            f"{len(body) / rate:.1f} s; reported gaps {summary['gaps']}; "
            f"short by {summary['short_seconds']} s; discontinuities {breaks}; "
            f"load rounds {rounds[0]}; overrun events {events.count('overrun')}"
        )
        if where:
            print(f"discontinuities at (s into recording): {where[:20]}")
        print(
            f"playback: buffer underruns {last_status.get('underruns')}, "
            f"device-flagged callbacks {last_status.get('device_flags')}"
        )
        kinds = {k: events.count(k) for k in sorted(set(events)) if k != "meter"}
        print(f"engine events other than meters: {kinds}")
        if breaks:
            keep = Path(tempfile.gettempdir()) / "soak-failed.wav"
            sf.write(keep, audio, rate, subtype="PCM_24")
            print(f"kept the recording at {keep}")
        ok = not summary["gaps"] and breaks == 0 and abs(len(audio) / rate - seconds) < 2
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
