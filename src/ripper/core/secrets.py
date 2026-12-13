"""Where the AcoustID key and audD token live: never in settings.json, never in logs.

Order: the ``RIPPER_ACOUSTID_KEY`` / ``RIPPER_AUDD_TOKEN`` environment variable, then the
operating system's keychain if the optional ``keyring`` package is installed.
"""

from __future__ import annotations

import contextlib
import os

ENV = "RIPPER_ACOUSTID_KEY"
AUDD_ENV = "RIPPER_AUDD_TOKEN"
SERVICE = "The Ripper"
ACCOUNT = "acoustid-key"
AUDD_ACCOUNT = "audd-token"


def _keyring():
    try:
        import keyring

        return keyring
    except ImportError:
        return None


def _get(env: str, account: str) -> str:
    value = os.environ.get(env, "").strip()
    if value:
        return value
    store = _keyring()
    if store:
        try:
            return (store.get_password(SERVICE, account) or "").strip()
        except Exception:  # a locked or missing keychain must not break the app
            return ""
    return ""


def _save(env: str, account: str, value: str) -> None:
    store = _keyring()
    if store is None:
        raise RuntimeError(
            f"No keychain support is installed. Set the {env} environment variable instead."
        )
    if value.strip():
        store.set_password(SERVICE, account, value.strip())
    else:
        with contextlib.suppress(Exception):
            store.delete_password(SERVICE, account)


def acoustid_key() -> str:
    return _get(ENV, ACCOUNT)


def audd_token() -> str:
    return _get(AUDD_ENV, AUDD_ACCOUNT)


def can_store() -> bool:
    return _keyring() is not None


def save_acoustid_key(key: str) -> None:
    _save(ENV, ACCOUNT, key)


def save_audd_token(token: str) -> None:
    _save(AUDD_ENV, AUDD_ACCOUNT, token)
