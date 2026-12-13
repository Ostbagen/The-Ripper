"""Where the AcoustID key lives: never in settings.json, never in logs.

Order: the ``RIPPER_ACOUSTID_KEY`` environment variable, then the operating system's
keychain if the optional ``keyring`` package is installed.
"""

from __future__ import annotations

import contextlib
import os

ENV = "RIPPER_ACOUSTID_KEY"
SERVICE = "The Ripper"
ACCOUNT = "acoustid-key"


def _keyring():
    try:
        import keyring

        return keyring
    except ImportError:
        return None


def acoustid_key() -> str:
    key = os.environ.get(ENV, "").strip()
    if key:
        return key
    store = _keyring()
    if store:
        try:
            return (store.get_password(SERVICE, ACCOUNT) or "").strip()
        except Exception:  # a locked or missing keychain must not break the app
            return ""
    return ""


def can_store() -> bool:
    return _keyring() is not None


def save_acoustid_key(key: str) -> None:
    store = _keyring()
    if store is None:
        raise RuntimeError(
            f"No keychain support is installed. Set the {ENV} environment variable instead."
        )
    if key.strip():
        store.set_password(SERVICE, ACCOUNT, key.strip())
    else:
        with contextlib.suppress(Exception):
            store.delete_password(SERVICE, ACCOUNT)
