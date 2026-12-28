# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import os
import stat
from base64 import b64encode
from unittest.mock import MagicMock

import itsdangerous
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from auth.session_secret import load_session_secret
from server import Server


@pytest.fixture(autouse=True)
def no_configured_secret(monkeypatch):
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.delenv("AUTH_SWITCHED_OFF", raising=False)


def client(tmp_path):
    config_service = MagicMock()
    config_service.load_data_persistence_path.return_value = str(tmp_path / "haiven_data.json")
    app = FastAPI()

    @app.get("/auth")
    async def log_in(request: Request):
        request.session["user"] = {"email": "test@example.com"}
        return {}

    @app.get("/api/whoami")
    async def whoami(request: Request):
        return request.session.get("user") or {}

    Server(MagicMock(), config_service, None, MagicMock()).user_endpoints(app)
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def test_the_configured_secret_is_used(monkeypatch, tmp_path):
    monkeypatch.setenv("SESSION_SECRET", "s" * 32)
    assert load_session_secret(str(tmp_path)) == "s" * 32
    assert not list(tmp_path.iterdir())


def test_a_short_secret_is_refused_without_printing_it(monkeypatch, tmp_path):
    monkeypatch.setenv("SESSION_SECRET", "hunter2")
    with pytest.raises(RuntimeError, match="SESSION_SECRET") as error:
        load_session_secret(str(tmp_path))
    assert "hunter2" not in str(error.value)


def test_a_generated_secret_is_private_and_kept(tmp_path):
    folder = tmp_path / "new"
    secret = load_session_secret(str(folder))
    assert len(secret) >= 32
    assert stat.S_IMODE(os.stat(folder / "session_secret").st_mode) == 0o600
    assert load_session_secret(str(folder)) == secret
    assert load_session_secret(str(tmp_path / "other")) != secret


def test_a_secret_that_cannot_be_saved_stops_the_server(tmp_path):
    (tmp_path / "file").write_text("")
    with pytest.raises(RuntimeError, match="Set SESSION_SECRET"):
        load_session_secret(str(tmp_path / "file"))


def test_a_damaged_secret_file_stops_the_server(tmp_path):
    (tmp_path / "session_secret").write_text("")
    with pytest.raises(RuntimeError, match="damaged"):
        load_session_secret(str(tmp_path))


def test_a_login_survives_a_restart_but_a_forged_cookie_does_not_work(tmp_path):
    first = client(tmp_path)
    first.get("/auth")
    restarted = client(tmp_path)
    restarted.cookies = first.cookies
    assert restarted.get("/api/whoami").json() == {"email": "test@example.com"}

    forged = client(tmp_path)
    data = b64encode(b'{"user": {"email": "admin@example.com"}}')
    forged.cookies.set("session", itsdangerous.TimestampSigner("!secret").sign(data).decode())
    response = forged.get("/api/whoami")
    assert response.status_code != 200 or response.json() == {}
