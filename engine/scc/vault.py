"""Secrets go to the OS keychain (Windows Credential Manager on Windows), never to disk or the DB."""

from __future__ import annotations

import keyring
from keyring.errors import PasswordDeleteError

SERVICE = "SEOCommandCenter"


def put(name: str, value: str) -> None:
    keyring.set_password(SERVICE, name, value)


def get(name: str) -> str | None:
    return keyring.get_password(SERVICE, name)


def delete(name: str) -> None:
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass
