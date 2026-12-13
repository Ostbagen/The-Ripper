"""Where the AcoustID key and audD token live: never in settings.json, never in logs.

Order: the ``RIPPER_ACOUSTID_KEY`` / ``RIPPER_AUDD_TOKEN`` environment variable, then the
operating system's keychain (``keyring``: Windows Credential Manager, macOS Keychain,
Linux Secret Service). If the keychain is unusable the key is held in memory for this run
only; it is never written to a file.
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


_session: dict[str, str] = {}  # keys the keychain could not store: kept for this run only


def _get(env: str, account: str) -> str:
    value = os.environ.get(env, "").strip()
    if value:
        return value
    store = _keyring()
    if store:
        try:
            stored = (store.get_password(SERVICE, account) or "").strip()
            if stored:
                return stored
        except Exception:  # a locked or missing keychain must not break the app
            pass
    return _session.get(account, "")


def _save(env: str, account: str, value: str) -> str:
    """Store a secret and say in plain words where it went. Never raises, never logs it."""
    value = value.strip()
    store = _keyring()
    if not value:
        _session.pop(account, None)
        if store:
            with contextlib.suppress(Exception):
                store.delete_password(SERVICE, account)
        return "Removed."
    if store is not None:
        try:
            store.set_password(SERVICE, account, value)
            _session.pop(account, None)
            return "Saved in your system keychain."
        except Exception as exc:  # no backend, locked keychain, permission refused...
            reason = type(exc).__name__
    else:
        reason = "the keyring package is not installed"
    _session[account] = value
    return (
        f"Could not use the system keychain ({reason}). The key is kept only until you close "
        f"The Ripper. To keep it, set the {env} environment variable."
    )


def acoustid_key() -> str:
    return _get(ENV, ACCOUNT)


def audd_token() -> str:
    return _get(AUDD_ENV, AUDD_ACCOUNT)


def can_store() -> bool:
    return _keyring() is not None


def save_acoustid_key(key: str) -> str:
    return _save(ENV, ACCOUNT, key)


def save_audd_token(token: str) -> str:
    return _save(AUDD_ENV, AUDD_ACCOUNT, token)
