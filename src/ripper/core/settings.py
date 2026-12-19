"""User settings stored as JSON in the platform's configuration folder."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from ripper.storage.naming import DEFAULT_TEMPLATE


def config_dir() -> Path:
    if override := os.environ.get("RIPPER_HOME"):
        return Path(override)
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "the-ripper"


def _default_root() -> str:
    return str(Path.home() / "Music" / "The Ripper")


@dataclass
class Settings:
    library_root: str = field(default_factory=_default_root)
    input_device: str = ""  # "name|host API"; indexes change between runs
    output_device: str = ""
    samplerate: int = 44100
    sample_format: str = "int24"
    channels: int = 2
    export_format: str = "flac"
    mp3_quality: str = "cbr320"  # see storage/mp3.py for every choice
    ogg_quality: str = "q6"  # Ogg Vorbis, see storage/vorbis.py
    opus_quality: str = "opus128"
    naming_template: str = DEFAULT_TEMPLATE
    silence_threshold_db: float = -45.0
    silence_min_gap: float = 1.5
    volume: float = 0.8
    monitor_volume: float = 0.7
    # Live restoration while playing (the Restore button in the player bar; off by default).
    live_on: bool = False
    live_clicks: str = ""  # "", "conservative" or "balanced"
    live_rumble_hz: int = 0
    live_hum: bool = False
    live_hiss: str = ""  # "", "light", "medium" or "strong"
    # Online services. Nothing is sent anywhere unless you start a lookup, and
    # offline mode blocks all of it.
    offline_mode: bool = False
    contact: str = ""  # an email or web address added to the User-Agent (optional)
    musicbrainz_enabled: bool = True
    artwork_enabled: bool = True
    online_lyrics_enabled: bool = False
    acoustid_enabled: bool = False  # sends fingerprints (not audio) to AcoustID
    audd_enabled: bool = False  # PAID; uploads ~20 s of audio per track to audD
    audd_monthly_limit: int = 30  # most audD requests this app will make in a calendar month
    # UNOFFICIAL: ShazamIO imitates the Shazam app and almost certainly breaks Apple's terms.
    shazam_enabled: bool = False
    shazam_monthly_limit: int = 50  # most Shazam requests this app will make in a month
    # Seconds to wait between Shazam requests (helps avoid rate limits).
    shazam_request_delay: float = 3.0
    local_fingerprints_enabled: bool = True  # private library of tracks you confirmed
    remember_confirmed: bool = True  # store a track's fingerprint when you apply its name

    def quality_for(self, fmt: str) -> str:
        """The chosen quality preset for a lossy export format."""
        return {"mp3": self.mp3_quality, "ogg": self.ogg_quality, "opus": self.opus_quality}.get(
            fmt, ""
        )

    def live_dsp(self) -> dict:
        """What to ask the engine for; everything off while the Restore button is off."""
        if not self.live_on:
            return {}
        return {
            "clicks": self.live_clicks,
            "rumble_hz": self.live_rumble_hz,
            "hum": self.live_hum,
            "hiss": self.live_hiss,
        }

    @property
    def sessions_dir(self) -> Path:
        return Path(self.library_root) / "Sessions"

    @property
    def exports_dir(self) -> Path:
        return Path(self.library_root) / "Library"

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or config_dir() / "settings.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})

    def save(self, path: Path | None = None) -> None:
        path = path or config_dir() / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        os.replace(temp, path)
