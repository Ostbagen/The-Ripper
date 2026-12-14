"""The application's workflows, independent of any UI toolkit.

Call from one thread (the UI thread). Engine events must be forwarded to
:meth:`handle_event` on that same thread.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from ripper import __version__
from ripper.analysis import boundaries, fingerprint, fpcalc_install, landmarks, peaks, silence
from ripper.core import secrets
from ripper.core.jobs import JobContext, JobRunner
from ripper.core.settings import Settings, config_dir
from ripper.engine.client import EngineError, EngineTimeout
from ripper.intelligence import localprint, lyrics, matching
from ripper.intelligence import shazam as shazam_service
from ripper.intelligence.acoustid import AcoustId, AcoustIdError
from ripper.intelligence.audd import Audd, AuddError
from ripper.intelligence.coverart import CoverArtArchive
from ripper.intelligence.lyrics import Lrclib
from ripper.intelligence.models import ArtworkFile, ArtworkImage, Candidate, ReleaseInfo
from ripper.intelligence.musicbrainz import MusicBrainz
from ripper.library import scanner
from ripper.library.db import Database
from ripper.net.cache import Cache
from ripper.net.http import Cancelled as NetCancelled
from ripper.net.http import HttpClient, NetworkError, NotFound, Offline
from ripper.storage import export
from ripper.storage.session import (
    Session,
    list_sessions,
    recover_interrupted,
    sha256_file,
)
from ripper.wav import SAMPLE_BYTES

MIN_FREE_BYTES = 500 * 1024 * 1024
REPO_URL = "https://github.com/Ostbagen/The-Ripper"
MAX_RELEASE_LOOKUPS = 6


class ProviderDisabled(RuntimeError):
    """An online lookup was asked for but is switched off. The message says how to enable it."""


@dataclass
class Providers:
    client: HttpClient
    musicbrainz: MusicBrainz
    artwork: CoverArtArchive
    lyrics: Lrclib | None = None
    acoustid: AcoustId | None = None
    audd: Audd | None = None
    shazam: shazam_service.Shazam | None = None


class SaveError(RuntimeError):
    pass


class Engine(Protocol):
    def request(self, cmd: str, timeout: float = 15.0, **args: Any) -> Any: ...


def device_key(device: dict[str, Any]) -> str:
    return f"{device['name']}|{device['hostapi']}"


class Coordinator:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        engine: Engine,
        jobs: JobRunner | None = None,
        providers: Providers | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self._providers = providers
        self._injected = providers is not None  # tests supply their own
        self.cache_dir = cache_dir or config_dir() / "cache"
        self.settings = settings
        self.db = db
        self.engine = engine
        self.jobs = jobs or JobRunner(db)
        self.recording: Session | None = None
        self.paused = False
        self._exports: dict[str, str] = {}  # session id -> job id
