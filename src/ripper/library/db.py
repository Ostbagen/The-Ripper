"""SQLite store for the library index and activity log.

Recording sessions are *not* duplicated here; their folders are authoritative.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import threading
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

MIGRATIONS = [
    """
    CREATE TABLE files (
        path TEXT PRIMARY KEY,
        title TEXT NOT NULL, artist TEXT NOT NULL, album TEXT NOT NULL,
        track INTEGER, duration REAL NOT NULL, samplerate INTEGER NOT NULL,
        channels INTEGER NOT NULL, codec TEXT NOT NULL,
        source_format TEXT NOT NULL DEFAULT 'unknown', session_id TEXT,
        added TEXT NOT NULL
    );
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, subject TEXT NOT NULL,
        status TEXT NOT NULL, progress REAL, message TEXT NOT NULL DEFAULT '',
        detail TEXT NOT NULL DEFAULT '', started TEXT NOT NULL, finished TEXT
    );
    CREATE TABLE events (
        id INTEGER PRIMARY KEY, time TEXT NOT NULL, level TEXT NOT NULL,
        subject TEXT NOT NULL, message TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
        task_id TEXT
    );
    """,
    # 2: release choices (what the user accepted or rejected), cached lyrics, richer files
    """
    CREATE TABLE release_choices (
        query_key TEXT NOT NULL, release_mbid TEXT NOT NULL,
        verdict TEXT NOT NULL CHECK (verdict IN ('chosen', 'rejected')),
        at TEXT NOT NULL, PRIMARY KEY (query_key, release_mbid)
    );
    CREATE TABLE lyrics (
        path TEXT PRIMARY KEY, provider TEXT NOT NULL, kind TEXT NOT NULL,
        text TEXT NOT NULL, language TEXT NOT NULL DEFAULT '',
        retrieved_at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT ''
    );
    ALTER TABLE files ADD COLUMN album_artist TEXT NOT NULL DEFAULT '';
    ALTER TABLE files ADD COLUMN year TEXT NOT NULL DEFAULT '';
    ALTER TABLE files ADD COLUMN release_mbid TEXT NOT NULL DEFAULT '';
    ALTER TABLE files ADD COLUMN recording_mbid TEXT NOT NULL DEFAULT '';
    ALTER TABLE files ADD COLUMN cover TEXT NOT NULL DEFAULT '';
    """,
    """
    CREATE TABLE fingerprints (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        raw BLOB NOT NULL,
        duration REAL NOT NULL,
        title TEXT NOT NULL,
        artist TEXT NOT NULL DEFAULT '',
        album TEXT NOT NULL DEFAULT '',
        recording_mbid TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL,
        created TEXT NOT NULL,
        hits INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX fingerprints_duration ON fingerprints(duration);
    CREATE TABLE usage (
        provider TEXT NOT NULL,
        month TEXT NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (provider, month)
    );
    """,
    """
    CREATE TABLE landmarks (
        hash INTEGER NOT NULL,
        fid INTEGER NOT NULL,
        t INTEGER NOT NULL,
        PRIMARY KEY (hash, fid, t)
    ) WITHOUT ROWID;
    CREATE INDEX landmarks_fid ON landmarks(fid);
    """,
]


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def month() -> str:
    return datetime.now().strftime("%Y-%m")


class Database:
    def __init__(self, path: Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._path = Path(path)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError("the library was created by a newer version of The Ripper")
        if 0 < version < len(MIGRATIONS):  # keep a copy before changing an existing library
            backup = self._path.with_name(f"{self._path.name}.bak-v{version}")
            if not backup.exists():
                shutil.copy2(self._path, backup)
        for number, script in enumerate(MIGRATIONS[version:], version + 1):
            self._db.executescript(f"BEGIN;{script}PRAGMA user_version={number};COMMIT;")

    def execute(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock, self._db:
            return self._db.execute(sql, params).fetchall()

    def close(self) -> None:
        self._db.close()

    # -- activity ---------------------------------------------------------

    def log(
        self,
        level: str,
        message: str,
        subject: str = "",
        detail: str = "",
        task_id: str | None = None,
    ) -> None:
        try:
            self.execute(
                "INSERT INTO events (time, level, subject, message, detail, task_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (now(), level, subject, message, detail, task_id),
            )
        except sqlite3.Error as exc:  # a full disk must not break the recording workflow
            print(f"activity log unavailable ({exc}): {message}", file=sys.stderr)

    def events(self, search: str = "", level: str = "", limit: int = 500) -> list[sqlite3.Row]:
        like = f"%{search}%"
        return self.execute(
            "SELECT * FROM events WHERE (message LIKE ? OR subject LIKE ? OR detail LIKE ?) "
            "AND (? = '' OR level = ?) ORDER BY id DESC LIMIT ?",
            (like, like, like, level, level, limit),
        )

    # -- library ----------------------------------------------------------

    def upsert_file(self, **row: Any) -> None:
        row.setdefault("added", now())
        row.setdefault("source_format", "unknown")
        row.setdefault("session_id", None)
        for name in ("album_artist", "year", "release_mbid", "recording_mbid", "cover"):
            row.setdefault(name, "")
        # A rescan refreshes what the file says; where it came from is kept.
        self.execute(
            "INSERT INTO files (path, title, artist, album, track, duration, samplerate, "
            "channels, codec, source_format, session_id, added, album_artist, year, "
            "release_mbid, recording_mbid, cover) VALUES (:path, :title, "
            ":artist, :album, :track, :duration, :samplerate, :channels, :codec, "
            ":source_format, :session_id, :added, :album_artist, :year, :release_mbid, "
            ":recording_mbid, :cover) ON CONFLICT(path) DO UPDATE SET "
            "title=excluded.title, artist=excluded.artist, album=excluded.album, "
            "track=excluded.track, duration=excluded.duration, "
            "samplerate=excluded.samplerate, channels=excluded.channels, codec=excluded.codec, "
            "album_artist=excluded.album_artist, year=excluded.year, "
            "release_mbid=excluded.release_mbid, recording_mbid=excluded.recording_mbid, "
            "cover=excluded.cover",
            row,
        )

    def save_lyrics(self, path: str, provider: str, kind: str, text: str) -> None:
        self.execute(
            "INSERT OR REPLACE INTO lyrics (path, provider, kind, text, retrieved_at, status) "
            "VALUES (?, ?, ?, ?, ?, 'ok')",
            (path, provider, kind, text, now()),
        )

    def cached_lyrics(self, path: str) -> sqlite3.Row | None:
        rows = self.execute("SELECT * FROM lyrics WHERE path=? AND status='ok'", (path,))
        return rows[0] if rows else None

    def add_fingerprint(
        self,
        raw: bytes,
        duration: float,
        title: str,
        artist: str,
        album: str,
        recording_mbid: str,
        source: str,
    ) -> int:
        self.execute(
            "INSERT INTO fingerprints (raw, duration, title, artist, album, recording_mbid, "
            "source, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (raw, duration, title, artist, album, recording_mbid, source, now()),
        )
        return int(self.execute("SELECT last_insert_rowid() AS id")[0]["id"])

    def fingerprints_near(self, duration: float, tolerance: float) -> list[sqlite3.Row]:
        low, high = duration * (1 - tolerance), duration * (1 + tolerance)
        return self.execute(
            "SELECT * FROM fingerprints WHERE duration BETWEEN ? AND ?", (low, high)
        )

    def update_fingerprint(self, fid: int, **fields: str) -> None:
        allowed = {"title", "artist", "album", "recording_mbid"}
        names = [k for k in fields if k in allowed]
        if names:
            sets = ", ".join(f"{k}=?" for k in names)
            self.execute(
                f"UPDATE fingerprints SET {sets} WHERE id=?", (*(fields[k] for k in names), fid)
            )

    def count_fingerprint_hit(self, fid: int) -> None:
        self.execute("UPDATE fingerprints SET hits = hits + 1 WHERE id=?", (fid,))

    def fingerprint_count(self) -> int:
        return int(self.execute("SELECT COUNT(*) AS n FROM fingerprints")[0]["n"])

    def forget_fingerprints(self) -> None:
        self.execute("DELETE FROM fingerprints")
        self.execute("DELETE FROM landmarks")

    def add_landmarks(self, fid: int, hashes: Any, times: Any) -> None:
        rows = [(int(h), fid, int(t)) for h, t in zip(hashes, times, strict=True)]
        with self._lock, self._db:
            self._db.executemany("INSERT OR IGNORE INTO landmarks VALUES (?, ?, ?)", rows)

    def has_landmarks(self, fid: int) -> bool:
        return bool(self.execute("SELECT 1 FROM landmarks WHERE fid=? LIMIT 1", (fid,)))

    def landmark_hits(self, hashes: Sequence[int]) -> list[tuple[int, int, int]]:
        """(hash, fid, t) for every stored landmark whose hash is in ``hashes``."""
        found: list[tuple[int, int, int]] = []
        unique = sorted({int(h) for h in hashes})
        for i in range(0, len(unique), 500):
            chunk = unique[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for row in self.execute(
                f"SELECT hash, fid, t FROM landmarks WHERE hash IN ({marks})", tuple(chunk)
            ):
                found.append((row["hash"], row["fid"], row["t"]))
        return found

    def fingerprint_rows(self, ids: Sequence[int]) -> list[sqlite3.Row]:
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        return self.execute(f"SELECT * FROM fingerprints WHERE id IN ({marks})", tuple(ids))

    def requests_this_month(self, provider: str) -> int:
        rows = self.execute(
            "SELECT requests FROM usage WHERE provider=? AND month=?", (provider, month())
        )
        return int(rows[0]["requests"]) if rows else 0

    def count_request(self, provider: str) -> None:
        self.execute(
            "INSERT INTO usage (provider, month, requests) VALUES (?, ?, 1) "
            "ON CONFLICT(provider, month) DO UPDATE SET requests = requests + 1",
            (provider, month()),
        )

    def record_choice(self, query_key: str, release_mbid: str, verdict: str) -> None:
        self.execute(
            "INSERT INTO release_choices (query_key, release_mbid, verdict, at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(query_key, release_mbid) DO UPDATE SET "
            "verdict=excluded.verdict, at=excluded.at",
            (query_key, release_mbid, verdict, now()),
        )

    def choices(self, query_key: str) -> tuple[set[str], set[str]]:
        rows = self.execute(
            "SELECT release_mbid, verdict FROM release_choices WHERE query_key = ?",
            (query_key,),
        )
        return (
            {r["release_mbid"] for r in rows if r["verdict"] == "chosen"},
            {r["release_mbid"] for r in rows if r["verdict"] == "rejected"},
        )

    def remove_files(self, paths: list[str]) -> None:
        for path in paths:
            self.execute("DELETE FROM files WHERE path = ?", (path,))

    def move_file(self, old: str, new: str) -> None:
        """A file was renamed: keep its row (and its cached lyrics) under the new path."""
        self.execute("DELETE FROM files WHERE path = ?", (new,))
        self.execute("UPDATE files SET path = ? WHERE path = ?", (new, old))
        self.execute("DELETE FROM lyrics WHERE path = ?", (new,))
        self.execute("UPDATE lyrics SET path = ? WHERE path = ?", (new, old))

    def files_under(self, folder: str) -> list[str]:
        prefix = folder.rstrip("/\\") + os.sep
        return [
            r["path"]
            for r in self.execute("SELECT path FROM files")
            if r["path"].startswith(prefix)
        ]

    def file(self, path: str) -> sqlite3.Row | None:
        rows = self.execute("SELECT * FROM files WHERE path=?", (path,))
        return rows[0] if rows else None

    def files(self, search: str = "") -> list[sqlite3.Row]:
        like = f"%{search}%"
        return self.execute(
            "SELECT * FROM files WHERE title LIKE ? OR artist LIKE ? OR album LIKE ? "
            "ORDER BY artist COLLATE NOCASE, album COLLATE NOCASE, track, title",
            (like, like, like),
        )
