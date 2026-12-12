"""SQLite store for the library index and activity log.

Recording sessions are *not* duplicated here; their folders are authoritative.
"""

from __future__ import annotations

import sqlite3
import sys
import threading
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
]


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._migrate()

    def _migrate(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError("the library was created by a newer version of The Ripper")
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
        # A rescan refreshes what the file says; where it came from is kept.
        self.execute(
            "INSERT INTO files (path, title, artist, album, track, duration, samplerate, "
            "channels, codec, source_format, session_id, added) VALUES (:path, :title, "
            ":artist, :album, :track, :duration, :samplerate, :channels, :codec, "
            ":source_format, :session_id, :added) ON CONFLICT(path) DO UPDATE SET "
            "title=excluded.title, artist=excluded.artist, album=excluded.album, "
            "track=excluded.track, duration=excluded.duration, "
            "samplerate=excluded.samplerate, channels=excluded.channels, codec=excluded.codec",
            row,
        )

    def files(self, search: str = "") -> list[sqlite3.Row]:
        like = f"%{search}%"
        return self.execute(
            "SELECT * FROM files WHERE title LIKE ? OR artist LIKE ? OR album LIKE ? "
            "ORDER BY artist COLLATE NOCASE, album COLLATE NOCASE, track, title",
            (like, like, like),
        )
