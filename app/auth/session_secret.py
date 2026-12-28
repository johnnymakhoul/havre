# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The secret that signs session cookies: SESSION_SECRET, or one generated on
first start and kept with the app's data."""
import os
import secrets

MIN_LENGTH = 32
FILE_NAME = "session_secret"


def load_session_secret(data_dir: str) -> str:
    configured = os.environ.get("SESSION_SECRET")
    if configured:
        if len(configured) < MIN_LENGTH:
            raise RuntimeError(f"SESSION_SECRET must have at least {MIN_LENGTH} characters")
        return configured

    path = os.path.join(data_dir or ".", FILE_NAME)
    try:
        return _read(path) if os.path.exists(path) else _create(path)
    except OSError as error:
        raise RuntimeError(
            f"Could not read or save the session secret at {path} ({error.strerror}). "
            "Set SESSION_SECRET, or make the folder writable."
        ) from error


def _create(path: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    secret = secrets.token_urlsafe(48)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return _read(path)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(secret)
    except OSError:
        os.unlink(path)
        raise
    return secret


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as file:
        secret = file.read().strip()
    if len(secret) < MIN_LENGTH:
        raise RuntimeError(f"The session secret in {path} is damaged. Delete the file or set SESSION_SECRET.")
    return secret
