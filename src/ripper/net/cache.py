"""Small on-disk cache for provider answers, with separate lifetimes for hits and misses."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any

HIT_TTL = 30 * 24 * 3600
MISS_TTL = 24 * 3600


class Cache:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def _path(self, namespace: str, key: str) -> Path:
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
        return self.folder / namespace / f"{digest}.json"

    def get(self, namespace: str, key: str) -> tuple[bool, Any]:
        """(found, value). A cached miss is (True, None) until it expires."""
        path = self._path(namespace, key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False, None
        ttl = HIT_TTL if data.get("value") is not None else MISS_TTL
        if time.time() - data.get("time", 0) > ttl:
            return False, None
        return True, data.get("value")

    def put(self, namespace: str, key: str, value: Any) -> None:
        path = self._path(namespace, key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(f".{os.getpid()}.tmp")
            temp.write_text(json.dumps({"time": time.time(), "key": key, "value": value}))
            os.replace(temp, path)
        except OSError:
            pass  # a cache that cannot be written is not an error

    def clear(self, namespace: str | None = None) -> int:
        """Delete cached answers; returns how many files were removed."""
        removed = 0
        root = self.folder / namespace if namespace else self.folder
        if root.is_dir():
            for file in root.rglob("*.json"):
                file.unlink(missing_ok=True)
                removed += 1
        return removed
