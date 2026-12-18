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
from ripper.storage import cleanup, export, rename, restore, retag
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

    # -- startup ----------------------------------------------------------

    def recover(self) -> list[Session]:
        recovered = recover_interrupted(self.settings.sessions_dir)
        for session in recovered:
            self.db.log(
                "warning",
                f"Recovered an interrupted recording ({session.duration:.0f} s)",
                session.label,
            )
            if session.frames:
                self._finish_in_background(session)
        for problem in list_sessions(self.settings.sessions_dir)[1]:
            self.db.log("error", "A session could not be read", detail=problem)
        return recovered

    def sessions(self) -> list[Session]:
        return list_sessions(self.settings.sessions_dir)[0]

    # -- devices ----------------------------------------------------------

    def devices(self, refresh: bool = False) -> list[dict[str, Any]]:
        return self.engine.request("list_devices", refresh=refresh)

    def open_input(self, device: dict[str, Any]) -> dict[str, Any]:
        s = self.settings
        channels = min(s.channels, device["inputs"])
        result = self.engine.request(
            "input_open",
            device=device["id"],
            samplerate=s.samplerate,
            channels=channels,
            sample_format=s.sample_format,
        )
        s.input_device = device_key(device)
        return {**result, "channels": channels}

    def start_monitor(self, output: dict[str, Any] | None) -> float:
        """Hear the input through ``output`` (None for the system default). Returns latency."""
        result = self.engine.request(
            "monitor_start",
            device=output["id"] if output else None,
            volume=self.settings.monitor_volume,
        )
        self.db.log("info", f"Input monitoring on, about {result['latency'] * 1000:.0f} ms delay")
        return result["latency"]

    def stop_monitor(self) -> None:
        self.engine.request("monitor_stop")

    # -- online enrichment (always an explicit user action, always a visible job) ---

    def providers(self, kind: str) -> Providers:
        """The provider set, after checking the user allows ``kind`` ("musicbrainz"/"artwork")."""
        s = self.settings
        if s.offline_mode:
            raise ProviderDisabled("Offline mode is on. Turn it off in Settings to look things up.")
        if kind == "musicbrainz" and not s.musicbrainz_enabled:
            raise ProviderDisabled("MusicBrainz lookups are switched off in Settings.")
        if kind == "artwork" and not s.artwork_enabled:
            raise ProviderDisabled("Artwork downloads are switched off in Settings.")
        if kind == "acoustid":
            if not s.acoustid_enabled:
                raise ProviderDisabled(
                    "Recognition is switched off. Turn on AcoustID in Settings if you want it."
                )
            if not secrets.acoustid_key():
                raise ProviderDisabled(
                    "AcoustID needs your own key (free for non-commercial use). "
                    f"Set it in Settings or in the {secrets.ENV} environment variable."
                )
        if kind == "audd":
            if not s.audd_enabled:
                raise ProviderDisabled("audD is switched off in Settings.")
            if not secrets.audd_token():
                raise ProviderDisabled(
                    "audD needs your token. Set it in Settings or in the "
                    f"{secrets.AUDD_ENV} environment variable."
                )
        if kind == "shazam":
            if not s.shazam_enabled:
                raise ProviderDisabled("Shazam (unofficial) is switched off in Settings.")
            if not shazam_service.installed() and not self._injected:
                raise ProviderDisabled(
                    "Shazam needs the ShazamIO library. Install it with: pip install shazamio"
                )
        if kind == "lyrics" and not s.online_lyrics_enabled:
            raise ProviderDisabled(
                "Online lyrics are switched off. Turn them on in Settings if you want lookups."
            )
        agent = f"The Ripper/{__version__} ( {s.contact.strip() or REPO_URL} )"
        if not self._injected and (
            self._providers is None or self._providers.client.user_agent != agent
        ):
            client = HttpClient(agent)
            cache = Cache(self.cache_dir / "providers")
            self._providers = Providers(
                client, MusicBrainz(client, cache), CoverArtArchive(client), Lrclib(client, cache)
            )
        providers = self._providers
        assert providers is not None
        if kind == "audd" and not (providers.audd and providers.audd.uses(secrets.audd_token())):
            providers.audd = Audd(providers.client, secrets.audd_token())
        if kind == "acoustid" and not (
            providers.acoustid and providers.acoustid.uses(secrets.acoustid_key())
        ):
            providers.acoustid = AcoustId(providers.client, secrets.acoustid_key())
        if kind == "shazam" and providers.shazam is None and not self._injected:
            providers.shazam = shazam_service.Shazam(min_interval=s.shazam_request_delay)
        if kind == "shazam" and providers.shazam is not None:
            providers.shazam.set_min_interval(s.shazam_request_delay)  # follows Settings live
        providers.client.offline = s.offline_mode
        return providers

    @property
    def tools_dir(self) -> Path:
        return self.cache_dir.parent / "tools"

    def ensure_fpcalc(self, cancel: Callable[[], bool] = lambda: False) -> tuple[str | None, str]:
        """fpcalc's path, downloading it once if it is missing. Returns (path, note)."""
        if found := fingerprint.find_fpcalc(self.tools_dir):
            return found, ""
        if os.environ.get(fingerprint.FPCALC_ENV):
            return None, f"{fingerprint.FPCALC_ENV} points to a file that does not exist."
        if self._injected:  # tests supply their own providers and must never download
            return None, ""
        if self.settings.offline_mode:
            return None, "fpcalc is missing and offline mode is on, so it was not downloaded."
        try:
            client = self._tool_client()
            path = fpcalc_install.install(client, self.tools_dir, cancel)
        except fpcalc_install.InstallError as exc:
            self.db.log("warning", "fpcalc install failed", "", str(exc))
            return None, str(exc)
        self.db.log("info", f"Installed fpcalc {fpcalc_install.VERSION}", "", str(path))
        return str(path), f"Downloaded fpcalc {fpcalc_install.VERSION} (one time)."

    def _tool_client(self) -> HttpClient:
        s = self.settings
        client = HttpClient(f"The Ripper/{__version__} ( {s.contact.strip() or REPO_URL} )")
        client.offline = s.offline_mode
        return client

    @staticmethod
    def query_key(album: str, artist: str) -> str:
        return f"{matching.normalise(album)}|{matching.normalise(artist)}"

    def find_releases(
        self,
        session: Session,
        album: str,
        artist: str,
        barcode: str,
        catalog_number: str,
        on_result: Callable[[str, list[matching.Match], str], None],
    ) -> str:
        """Search MusicBrainz and rank releases against this recording, in the background."""
        providers = self.providers("musicbrainz")
        recorded = [
            matching.RecordedTrack((session.segment_end(i) - s.start) / session.samplerate, s.title)
            for i, s in enumerate(session.segments)
        ]
        key = self.query_key(album, artist)
        session_id = session.id

        def work(job: JobContext) -> str:
            job.progress(0.02, "Searching MusicBrainz")
            found = providers.musicbrainz.search_releases(
                album, artist, barcode, catalog_number, limit=10, cancel=job.cancelled
            )
            detailed: list[ReleaseInfo] = []
            top = found[:MAX_RELEASE_LOOKUPS]
            for i, release in enumerate(top):
                job.progress(0.1 + 0.85 * i / max(1, len(top)), f"Reading {release.title}")
                try:
                    full = providers.musicbrainz.lookup_release(release.mbid, job.cancelled)
                except NotFound:
                    continue
                except NetworkError as exc:
                    if isinstance(exc, NetCancelled) or (not detailed and i == len(top) - 1):
                        raise
                    job.warn(f"Could not read '{release.title}': {exc}")
                    continue
                # The search score belongs to the search result, not the lookup.
                detailed.append(replace(full, provider_score=release.provider_score))
            chosen, rejected = self.db.choices(key)
            matches = matching.rank(recorded, detailed, album, artist, chosen, rejected)
            on_result(session_id, matches, key)
            return f"Found {len(matches)} candidate releases"

        return self.jobs.submit("Find release", session.label, work)

    def remember_choice(self, query_key: str, release_mbid: str, accepted: bool) -> None:
        self.db.record_choice(query_key, release_mbid, "chosen" if accepted else "rejected")

    def find_artwork(
        self,
        release_mbid: str,
        label: str,
        on_result: Callable[[str, list[ArtworkImage]], None],
    ) -> str:
        providers = self.providers("artwork")

        def work(job: JobContext) -> str:
            images = providers.artwork.list_images(release_mbid, job.cancelled)
            on_result(release_mbid, images)
            if not images:
                return "No artwork is listed for this release"
            return f"Found {len(images)} images"

        return self.jobs.submit("Find artwork", label, work)

    def download_artwork(
        self,
        image: ArtworkImage,
        folder: Path,
        label: str,
        on_done: Callable[[ArtworkFile], None],
    ) -> str:
        providers = self.providers("artwork")

        def work(job: JobContext) -> str:
            job.progress(0.1, "Downloading")
            file = providers.artwork.fetch(image, folder, job.cancelled)
            if file.width < 500 or file.height < 500:
                job.warn(f"The image is small ({file.width} x {file.height}); it is not upscaled")
            on_done(file)
            return f"Downloaded artwork ({file.width} x {file.height})"

        return self.jobs.submit("Download artwork", label, work)

    # -- lyrics -----------------------------------------------------------

    def local_lyrics(self, path: Path) -> lyrics.Found | None:
        """Lyrics stored with the file, else a copy kept from an earlier online lookup."""
        found = lyrics.find_local(path)
        if found:
            return found
        row = self.db.cached_lyrics(str(path))
        if row:
            return lyrics.Found(row["provider"], row["text"], row["kind"] == "synced")
        return None

    def find_lyrics(
        self,
        path: Path,
        title: str,
        artist: str,
        album: str,
        duration: float,
        on_result: Callable[[str, lyrics.Found | None], None],
    ) -> str:
        """Ask LRCLIB for one track, in the background. Only when you switched it on."""
        providers = self.providers("lyrics")
        service = providers.lyrics
        if service is None:
            raise ProviderDisabled("No lyrics provider is available.")

        def work(job: JobContext) -> str:
            job.progress(0.1, "Asking LRCLIB")
            result = service.get(title, artist, album, duration, job.cancelled)
            if result is None:
                on_result(str(path), None)
                return "No lyrics found"
            found = lyrics.Found(result.provider, result.text, result.synced)
            self.db.save_lyrics(
                str(path), result.provider, "synced" if result.synced else "plain", result.text
            )
            on_result(str(path), found)
            return "Found synced lyrics" if result.synced else "Found plain lyrics"

        return self.jobs.submit("Find lyrics", title or path.name, work)

    def seconds_of_space(self, channels: int) -> float:
        root = Path(self.settings.library_root)
        while not root.exists():
            root = root.parent
        free = max(0, shutil.disk_usage(root).free - MIN_FREE_BYTES)
        rate = self.settings.samplerate * channels * SAMPLE_BYTES[self.settings.sample_format]
        return free / rate

    # -- recording --------------------------------------------------------

    def start_recording(self, device_name: str, channels: int, **details: str) -> Session:
        if self.recording:
            raise RuntimeError("a recording is already running")
        if self.seconds_of_space(channels) <= 0:
            raise RuntimeError("less than 500 MB of disk space is left")
        session = Session.create(
            self.settings.sessions_dir,
            samplerate=self.settings.samplerate,
            channels=channels,
            sample_format=self.settings.sample_format,
            device=device_name,
            **details,
        )
        try:
            self.engine.request("record_start", path=str(session.master))
        except EngineTimeout:
            self._abandon_slow_start(session)
            raise
        except Exception:
            if not session.master.exists() or session.master.stat().st_size <= 128:
                shutil.rmtree(session.folder, ignore_errors=True)  # holds no audio
            raise
        self.recording, self.paused = session, False
        self.db.log("info", "Recording started", session.label)
        return session

    def _abandon_slow_start(self, session: Session) -> None:
        """The engine did not answer in time; it may well be recording. Keep everything."""
        self.db.log(
            "error",
            "The audio engine was too slow to start recording",
            session.label,
            f"The session folder has been kept: {session.folder}",
        )
        self.recording = session
        try:
            summary = self.engine.request("record_stop", timeout=60.0)
        except EngineError:
            self.recording = None  # recovery will repair it once the engine lets go
        else:
            self._close_recording(summary)

    def toggle_pause(self) -> bool:
        if not self.recording:
            return False
        self.engine.request("record_resume" if self.paused else "record_pause")
        self.paused = not self.paused
        self.db.log(
            "info", "Recording paused" if self.paused else "Recording resumed", self.recording.label
        )
        return self.paused

    def add_marker(self) -> int | None:
        if not self.recording:
            return None
        frame = self.engine.request("record_mark")["frame"]
        if self.recording.add_split(frame, "recording-marker") is None:
            return None
        self.recording.save()
        self.db.log(
            "info",
            f"Marker added at {frame / self.recording.samplerate:.1f} s",
            self.recording.label,
        )
        return frame

    def stop_recording(self) -> Session | None:
        if not self.recording:
            return None
        try:
            summary = self.engine.request("record_stop", timeout=60.0)
        except EngineTimeout:
            raise  # still stopping; the user can try again
        except EngineError:
            self.recording, self.paused = None, False  # the engine is not recording
            self.recover()
            raise
        return self._close_recording(summary)

    def _close_recording(self, summary: dict[str, Any]) -> Session | None:
        session = self.recording
        if session is None or Path(summary["path"]) != session.master:
            return None
        self.recording, self.paused = None, False
        problem = summary.get("error") or ""
        session.gaps = summary["gaps"]
        try:
            session.finalise(summary["frames"], "partial" if problem else "complete", problem)
        except OSError as exc:
            message = (
                f"The recording could not be saved ({exc.strerror or exc}). The audio is "
                "on disk: free some space and restart to recover it."
            )
            self.db.log("error", message, session.label, f"{session.folder}\n{problem}")
            raise SaveError(message) from exc
        if problem:
            self.db.log(
                "error",
                f"Recording stopped early: {problem}",
                session.label,
                "The audio captured before the problem has been kept.",
            )
        else:
            self.db.log("info", f"Recording saved ({session.duration:.1f} s)", session.label)
        short = summary.get("short_seconds", 0.0)
        if not problem and short > max(1.0, session.duration * 0.005):
            self.db.log(
                "warning",
                f"The recording is {short:.1f} s shorter than the time spent recording",
                session.label,
                "The audio driver may have dropped data without reporting it.",
            )
        if session.frames:
            self._finish_in_background(session)
        return session

    def handle_event(self, event: dict[str, Any]) -> Session | None:
        """Returns the session if the event ended a recording."""
        kind = event["event"]
        label = self.recording.label if self.recording else ""
        if kind == "record_failed":
            return self._close_recording(event)
        if kind == "overrun":
            self.db.log(
                "warning",
                "Audio was lost: the computer could not keep up",
                label,
                f"At frame {event['frame']}, {event['lost_frames']} frames not buffered",
            )
        elif kind == "input_lost":
            self.db.log("error", "The input device stopped delivering audio", label)
        elif kind == "playback_error":
            self.db.log("error", "Playback failed", detail=event["message"])
        elif kind == "engine_exited":
            self.db.log("error", "The audio engine stopped unexpectedly", label)
            self.recording, self.paused = None, False
        return None

    def _finish_in_background(self, session: Session) -> str:
        def work(job: JobContext) -> str:
            digest = sha256_file(session.master, lambda f: job.progress(f * 0.6, "Checksum"))
            peaks.load_or_compute(session.master, lambda f: job.progress(0.6 + f * 0.4, "Waveform"))
            session.store_checksum(digest)
            return "Master checksummed and waveform ready"

        return self.jobs.submit("Prepare recording", session.label, work)

    # -- review and export ------------------------------------------------

    def analyse_splits(
        self, session: Session, on_found: Callable[[str, list[silence.Suggestion]], None]
    ) -> str:
        """Look for quiet gaps in the background. ``on_found`` runs on a worker thread."""
        master, session_id = session.master, session.id
        threshold = self.settings.silence_threshold_db
        min_gap = self.settings.silence_min_gap

        def work(job: JobContext) -> str:
            found = silence.suggest(master, threshold, min_gap, progress=job.progress)
            on_found(session_id, found)
            return f"Silence analysis found {len(found)} quiet gaps"

        return self.jobs.submit("Find track gaps", session.label, work)

    def analyse_release_splits(
        self,
        session: Session,
        on_found: Callable[[str, list[boundaries.Proposal]], None],
    ) -> str:
        """Propose boundaries near where the chosen release says each track should end."""
        lengths = [
            None if ms is None else ms / 1000 for ms in session.release.get("track_lengths", [])
        ]
        if len(lengths) < 2:
            raise RuntimeError("Choose a release with track lengths first (Find release).")
        master, session_id = session.master, session.id
        quiet = self.settings.silence_threshold_db

        def work(job: JobContext) -> str:
            db, rate = boundaries.envelope(master, job.progress)
            loud = np.flatnonzero(db > quiet + 15)
            first = int(loud[0]) * max(1, int(rate * 0.05)) if len(loud) else 0
            found = boundaries.propose(db, rate, first, lengths, quiet_db=quiet)
            on_found(session_id, found)
            return f"Release lengths gave {len(found)} proposed boundaries"

        return self.jobs.submit("Propose splits from release", session.label, work)

    def identify_tracks(
        self,
        session: Session,
        on_result: Callable[[str, dict[int, list[Candidate] | str], str], None],
        use_audd: bool = False,
        use_shazam: bool = False,
    ) -> str:
        """Identify each included track, cheapest source first, in the background.

        Order: your own fingerprint library (free, offline), then AcoustID (free, sends a
        fingerprint), then audD only if ``use_audd`` is set (paid, uploads a short clip) and
        the monthly limit allows. A confident answer from one source stops the search, so
        later, costlier sources are asked only about tracks still unknown. Results map the
        track index to candidates or to a plain-words reason. Nothing is applied here.
        """
        s = self.settings
        notes: list[str] = []
        acoustid = self._optional("acoustid", notes)
        audd = self._optional("audd", notes) if use_audd else None
        shazam = self._optional("shazam", notes) if use_shazam else None
        if not (s.local_fingerprints_enabled or acoustid or audd or shazam):
            raise ProviderDisabled(
                "No recognition source is on. Turn on the local fingerprint library, "
                "AcoustID or audD in Settings. " + " ".join(notes)
            )
        service = acoustid.acoustid if acoustid else None
        paid = audd.audd if audd else None
        unofficial = shazam.shazam if shazam else None
        master, session_id = session.master, session.id
        spans = [
            (i, seg.start, session.segment_end(i))
            for i, seg in enumerate(session.segments)
            if seg.include
        ]
        confident_local = 1.0 - 2.0 * localprint.CONFIDENT_BER

        def work(job: JobContext) -> str:
            results: dict[int, list[Candidate] | str] = {}
            fpcalc, tool_note = self.ensure_fpcalc(job.cancelled)
            if tool_note:
                notes.append(tool_note)
            if not fpcalc:
                notes.append(
                    "Without fpcalc (Chromaprint) your library and AcoustID were skipped. "
                    f"Install it, or set {fingerprint.FPCALC_ENV} to its path."
                )
            used = {"library": 0, "acoustid": 0, "shazam": 0, "audd": 0}
            shazam_ok = True
            online = True
            audd_ok = True
            acoustid_ok = True
            for n, (index, start, end) in enumerate(spans):
                if job.cancelled():
                    raise NetCancelled("cancelled")
                job.progress(n / max(1, len(spans)), f"Track {index + 1}")
                found: list[Candidate] = []
                reasons: list[str] = []
                fp = None
                try:
                    if fpcalc:
                        fp = fingerprint.fingerprint_region(master, start, end, fpcalc)
                except fingerprint.FingerprintError as exc:
                    reasons.append(str(exc))
                if s.local_fingerprints_enabled:
                    found = self._local_matches(master, start, end, fp, session.samplerate, reasons)
                    used["library"] += bool(found)
                done = bool(found) and found[0].score >= confident_local
                if fp and service and online and acoustid_ok and not done:
                    try:
                        heard = service.lookup(fp.duration, fp.value, job.cancelled)
                        used["acoustid"] += bool(heard)
                        found = sorted([*found, *heard], key=lambda c: -c.score)
                        done = bool(heard) and heard[0].score >= 0.9
                    except NetCancelled:
                        raise
                    except NetworkError as exc:
                        reasons.append(f"AcoustID: {exc}")
                        online = not isinstance(exc, Offline)
                        if isinstance(exc, AcoustIdError) and exc.key_rejected:
                            acoustid_ok = False  # every further lookup would fail too
                            notes.append("AcoustID was stopped for this run: " + str(exc))
                if unofficial and online and shazam_ok and not done:
                    left = s.shazam_monthly_limit - self.db.requests_this_month("shazam")
                    if left <= 0:
                        reasons.append(
                            f"Shazam monthly limit of {s.shazam_monthly_limit} requests reached"
                        )
                    else:
                        try:
                            clip, at = fingerprint.clip_with_position(master, start, end, 12.0)
                            self.db.count_request("shazam")
                            heard_by_shazam = unofficial.recognize(clip, job.cancelled)
                            where = f"{int(at) // 60}:{int(at) % 60:02d}"
                            if heard_by_shazam:
                                used["shazam"] += 1
                                found.append(heard_by_shazam)
                                done = True  # an answer: do not spend the paid service on it
                                outcome = f"matched '{heard_by_shazam.title}'"
                            else:
                                outcome = "did not recognise it"
                                reasons.append(
                                    f"Shazam listened to 12 s from {where} and did not recognise it"
                                )
                            self.db.log(
                                "info",
                                f"Shazam (unofficial) {outcome}",
                                session.label,
                                f"Track {index + 1}: 12 s clip from {where}; {outcome}.",
                            )
                        except fingerprint.FingerprintError as exc:
                            reasons.append(str(exc))
                        except NetCancelled:
                            raise
                        except NetworkError as exc:
                            reasons.append(str(exc))
                            self.db.log("warning", "Shazam request failed", session.label, str(exc))
                            shazam_ok = False  # blocked or broken: stop knocking for this run
                            notes.append("Shazam was stopped for this run: " + str(exc))
                if paid and online and audd_ok and not done:
                    left = s.audd_monthly_limit - self.db.requests_this_month("audd")
                    if left <= 0:
                        reasons.append(
                            f"audD monthly limit of {s.audd_monthly_limit} requests reached"
                        )
                    else:
                        try:
                            clip, at = fingerprint.clip_with_position(master, start, end)
                            self.db.count_request("audd")  # counted first: a failure may bill
                            heard_by_ear = paid.recognize(clip, job.cancelled)
                            where = f"{int(at) // 60}:{int(at) % 60:02d}"
                            if heard_by_ear:
                                used["audd"] += 1
                                found.append(heard_by_ear)
                                outcome = f"matched '{heard_by_ear.title}'"
                            else:
                                outcome = "did not recognise it"
                                reasons.append(
                                    f"audD listened to 20 s from {where} and did not recognise it"
                                )
                            self.db.log(
                                "info",
                                f"audD {outcome}",
                                session.label,
                                f"Track {index + 1}: {len(clip) // 1024} KB FLAC clip from "
                                f"{where}; {outcome}.",
                            )
                        except fingerprint.FingerprintError as exc:
                            reasons.append(str(exc))
                        except NetCancelled:
                            raise
                        except (AuddError, NetworkError) as exc:
                            reasons.append(f"audD: {exc}")
                            self.db.log("warning", "audD request failed", session.label, str(exc))
                            if isinstance(exc, AuddError) and exc.auth_failed:
                                audd_ok = False  # every further request would fail too
                                notes.append("audD was stopped for this run: " + str(exc))
                results[index] = found if found or not reasons else "; ".join(reasons)
            summary = (
                f"library {used['library']}, AcoustID {used['acoustid']}, "
                f"Shazam {used['shazam']}, audD {used['audd']} "
                f"(audD this month: {self.db.requests_this_month('audd')} of "
                f"{s.audd_monthly_limit})"
            )
            on_result(session_id, results, "\n".join([*notes, summary]))
            return f"Identified: {summary}"

        return self.jobs.submit("Identify tracks", session.label, work)

    def _local_matches(
        self,
        master: Path,
        start: int,
        end: int,
        fp: fingerprint.Fingerprint | None,
        samplerate: int,
        reasons: list[str],
    ) -> list[Candidate]:
        """Your own library: landmarks first (no fpcalc needed), then Chromaprint."""
        found: list[Candidate] = []
        long_enough = (end - start) / samplerate > 70
        try:
            marks = landmarks.region_landmarks(
                master, start, end, 45.0, 10.0 if long_enough else 0.0
            )
            found += localprint.find_landmarks(self.db, *marks)
        except (OSError, RuntimeError, ValueError) as exc:
            reasons.append(f"landmark matching failed: {exc}")
        if fp:
            known = {c.local_id for c in found}
            found += [
                c for c in localprint.find(self.db, fp.raw, fp.duration) if c.local_id not in known
            ]
        return sorted(found, key=lambda c: -c.score)

    def _optional(self, kind: str, notes: list[str]) -> Providers | None:
        """A provider if it is on and usable, else None with the reason noted."""
        try:
            providers = self.providers(kind)
        except ProviderDisabled as exc:
            notes.append(str(exc))
            return None
        return providers

    def remember_tracks(
        self,
        session: Session,
        indices: Sequence[int] | None = None,
        source: str = "manual",
        on_done: Callable[[int], None] | None = None,
    ) -> str:
        """Store the fingerprints of named tracks in your local library, in the background."""
        master = session.master
        album = session.album
        samplerate = session.samplerate
        spans = [
            (
                i,
                seg.start,
                session.segment_end(i),
                seg.title,
                seg.artist or session.album_artist,
                seg.recording_mbid,
            )
            for i, seg in enumerate(session.segments)
            if seg.include and seg.title and (indices is None or i in indices)
        ]

        def work(job: JobContext) -> str:
            fpcalc, _ = self.ensure_fpcalc(job.cancelled)
            stored = 0
            problems = 0
            for n, (_, start, end, title, artist, mbid) in enumerate(spans):
                job.progress(n / max(1, len(spans)), title)
                fp = None
                try:
                    if fpcalc:
                        fp = fingerprint.fingerprint_region(master, start, end, fpcalc)
                except fingerprint.FingerprintError:
                    pass
                try:
                    marks = landmarks.region_landmarks(master, start, end)
                except (OSError, RuntimeError, ValueError):
                    marks = None
                if fp is None and (marks is None or not len(marks[0])):
                    problems += 1
                    continue
                if localprint.remember(
                    self.db,
                    fp.raw if fp else (),
                    fp.duration if fp else (end - start) / samplerate,
                    title,
                    artist,
                    album,
                    mbid,
                    source,
                    marks,
                ):
                    stored += 1
            if on_done:
                on_done(stored)
            extra = f" ({problems} could not be fingerprinted)" if problems else ""
            return f"Remembered {stored} track(s){extra}"

        return self.jobs.submit("Remember tracks", session.label, work)

    def apply_suggestions(
        self,
        session: Session,
        found: Sequence[silence.Suggestion | boundaries.Proposal],
        method: str = "silence",
    ) -> int:
        """Add suggested boundaries, leaving existing ones (and their names) alone."""
        near = session.samplerate * 5
        added = 0
        for item in found:
            if any(abs(item.frame - s.start) < near for s in session.segments[1:]):
                continue
            if session.add_split(item.frame, method, item.confidence, item.evidence) is not None:
                added += 1
        session.save()
        return added

    def export_plan(self, session: Session) -> list[export.PlannedTrack]:
        return export.plan(
            session,
            self.settings.exports_dir,
            self.settings.naming_template,
            self.settings.export_format,
        )

    def retag_plan(self, session: Session) -> list[retag.FileChange]:
        """Which exported files have tags that differ from the session's metadata (no writes)."""
        return retag.plan(session)

    def retag_session(
        self,
        session: Session,
        chosen: list[retag.FileChange],
        on_done: Callable[[dict], None] | None = None,
    ) -> str:
        """Update the chosen files' tags in a background job; audio is verified unchanged."""
        if self.recording and self.recording.id == session.id:
            raise RuntimeError("stop the recording before re-tagging its exports")
        snapshot = Session.load(session.folder)

        def work(job: JobContext) -> str:
            report = retag.apply(snapshot, chosen, job.progress)
            done = [r for r in report["files"] if r["ok"]]
            for record in done:
                info = scanner.read_info(Path(record["file"]))
                self.db.upsert_file(
                    **info, source_format=snapshot.source_format, session_id=snapshot.id
                )
            failed = len(report["files"]) - len(done)
            if on_done:
                on_done(report)
            if failed:
                job.warn(f"{failed} file(s) could not be re-tagged; see the retag report")
            return f"Updated tags in {len(done)} file(s); audio verified unchanged"

        return self.jobs.submit("Re-tag", snapshot.label, work, lane="export")

    def restore_session(
        self,
        session: Session,
        profile: str,
        on_done: Callable[[dict], None] | None = None,
    ) -> str:
        """Repair clicks in a background job; writes a new file, never the master."""
        if self.recording and self.recording.id == session.id:
            raise RuntimeError("stop the recording before repairing it")
        snapshot = Session.load(session.folder)

        def work(job: JobContext) -> str:
            report = restore.run(snapshot, profile, job.progress)
            if on_done:
                on_done(report)
            n = report["counts"].get("repaired", 0) + report["counts"].get("repaired-tight", 0)
            if not n:
                return "No clicks needed repairing; nothing was changed"
            return f"Repaired {n} clicks ({profile}); the master is untouched"

        return self.jobs.submit("Repair clicks", snapshot.label, work, lane="export")

    def filter_session(
        self,
        session: Session,
        rumble_hz: int,
        hum: bool,
        on_done: Callable[[dict], None] | None = None,
    ) -> str:
        """Rumble high-pass and hum notches in a background job; writes a new file."""
        if self.recording and self.recording.id == session.id:
            raise RuntimeError("stop the recording before filtering it")
        snapshot = Session.load(session.folder)

        def work(job: JobContext) -> str:
            report = cleanup.run_filters(snapshot, rumble_hz, hum, job.progress)
            if on_done:
                on_done(report)
            if report.get("clipped_samples"):
                job.warn(f"{report['clipped_samples']} samples clipped; see the report")
            if not report["file"]:
                return "No steady hum found and no rumble filter chosen; nothing was changed"
            return "Filtered rumble and hum; the master is untouched"

        return self.jobs.submit("Rumble and hum", snapshot.label, work, lane="export")

    def denoise_session(
        self,
        session: Session,
        strength: str,
        on_done: Callable[[dict], None] | None = None,
    ) -> str:
        """Hiss reduction in a background job; writes a new file."""
        if self.recording and self.recording.id == session.id:
            raise RuntimeError("stop the recording before reducing its hiss")
        snapshot = Session.load(session.folder)

        def work(job: JobContext) -> str:
            report = cleanup.run_hiss(snapshot, strength, job.progress)
            if on_done:
                on_done(report)
            if report.get("clipped_samples"):
                job.warn(f"{report['clipped_samples']} samples clipped; see the report")
            return f"Reduced hiss ({strength}); the master is untouched"

        return self.jobs.submit("Hiss reduction", snapshot.label, work, lane="export")

    def rename_plan(self, session: Session) -> list[rename.Move]:
        """New names for earlier exports under the current naming template (writes nothing)."""
        return rename.plan(session, self.settings.exports_dir, self.settings.naming_template)

    def _library_move(self, old: Path, new: Path) -> None:
        self.db.move_file(str(old), str(new))

    def rename_session(
        self,
        session: Session,
        chosen: list[rename.Move],
        on_done: Callable[[dict], None] | None = None,
    ) -> str:
        """Rename the chosen exported files in a background job (all or nothing)."""
        if self.recording and self.recording.id == session.id:
            raise RuntimeError("stop the recording before renaming its exports")
        snapshot = Session.load(session.folder)
        root = self.settings.exports_dir

        def work(job: JobContext) -> str:
            report = rename.apply(snapshot, root, chosen, self._library_move, job.progress)
            if on_done:
                on_done(report)
            if report["error"]:
                raise RuntimeError(report["error"])
            return f"Renamed {len(report['moves'])} file(s)"

        return self.jobs.submit("Rename", snapshot.label, work, lane="export")

    def undo_rename(self, session: Session, report_path: Path) -> dict:
        snapshot = Session.load(session.folder)
        return rename.undo(snapshot, report_path, self.settings.exports_dir, self._library_move)

    def export_session(self, session: Session) -> str:
        if self.recording and self.recording.id == session.id:
            raise RuntimeError("stop the recording before exporting it")
        previous = self._exports.get(session.id)
        if previous and not self.jobs.is_done(previous):
            raise RuntimeError("this recording is already being exported")
        snapshot = Session.load(session.folder)
        self.export_plan(snapshot)  # report naming or selection problems straight away
        destination = self.settings.exports_dir
        template = self.settings.naming_template
        fmt = self.settings.export_format
        quality = self.settings.quality_for(fmt)

        def work(job: JobContext) -> str:
            if not snapshot.master_sha256:
                snapshot.store_checksum(sha256_file(snapshot.master))
            # Chosen now, so exports queued earlier are already on disk.
            tracks = export.plan(snapshot, destination, template, fmt)
            report = export.run(
                snapshot, tracks, fmt, job.progress, quality, snapshot.export_source
            )
            for item in report["tracks"]:
                info = scanner.read_info(Path(item["file"]))
                self.db.upsert_file(
                    **info, source_format=snapshot.source_format, session_id=snapshot.id
                )
            if snapshot.gaps:
                job.warn("The master has capture gaps; see the activity log")
            return f"Exported and verified {len(tracks)} tracks"

        job_id = self.jobs.submit("Export", snapshot.label, work, lane="export")
        self._exports[session.id] = job_id
        return job_id

    def scan_folder(self, folder: Path) -> str:
        def work(job: JobContext) -> str:
            added, failed = scanner.scan(self.db, folder, job.progress)
            for message in failed:
                job.warn(message)
            return f"Library scan found {added} files"

        return self.jobs.submit("Library scan", str(folder), work)

    def shutdown(self) -> None:
        if self.recording:
            self.stop_recording()
        self.jobs.shutdown()
