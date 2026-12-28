# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Starting the factory with Havre, and the API of its page."""
import json
import threading
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_factory import ApiFactory
from factory import service as service_module
from factory.chat import Status
from factory.intake import PUBLIC_REPOSITORY
from factory.service import create_factory
from llms.github_service import GitHubApiError
from server import Server
from tests.test_github_app import pem

SECRET = "discord-secret"


@pytest.fixture
def config(tmp_path):
    return MagicMock(**{
        "load_data_persistence_path.return_value": str(tmp_path / "data.json"),
        "load_sandbox_provider.return_value": "e2b",
    })  # fmt: skip


@pytest.fixture
def environment(tmp_path, monkeypatch):
    key = tmp_path / "key.pem"
    key.write_bytes(pem(rsa.generate_private_key(public_exponent=65537, key_size=2048)))
    for name, value in {
        "AGENTS_FACTORY": "true", "DISCORD_BOT_TOKEN": SECRET, "DISCORD_CHANNEL_ID": "100", "FACTORY_APPROVERS": "1",
        "FACTORY_REPO": "acme/shop", "GITHUB_APP_ID": "5", "GITHUB_APP_PRIVATE_KEY_PATH": str(key),
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    for name in ("MOCK_AI", "FACTORY_MODE", "FACTORY_INTAKE_MODEL", "FACTORY_ALLOW_PUBLIC_REPO"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


class GitHub:
    """Answers of the real service's HTTP call."""

    def __init__(self):
        self.failure = None
        self.private = True

    def __call__(self, endpoint, token=None, method="GET", payload=None):
        if self.failure:
            raise self.failure
        if endpoint.endswith("/installation"):
            return {"id": 1}
        if endpoint.endswith("/access_tokens"):
            return {"token": "ghs_secret", "expires_at": "2999-01-01T00:00:00Z"}
        return [] if "/issues" in endpoint else {"private": self.private}


@pytest.fixture
def github():
    answers = GitHub()
    with patch("llms.github_service.GitHubService._make_request", side_effect=answers):
        yield answers


@pytest.fixture
def discord():
    """The connection to Discord, which must be opened only by a factory that works."""
    started = threading.Event()
    with (
        patch("factory.discord_source.DiscordSource.start", side_effect=lambda listener: started.set()),
        patch("factory.discord_source.DiscordSource.stop") as stop,
    ):
        yield MagicMock(started=started, stop=stop)


def serve(factory, tmp_path):
    """Havre's real server, with its login, around only the factory's API."""
    config = MagicMock(**{"load_data_persistence_path.return_value": str(tmp_path / "data.json")})
    config.load_knowledge_pack_path.return_value = str(tmp_path)
    api = MagicMock(factory=factory)
    api.add_endpoints.side_effect = lambda app: factory and ApiFactory(app, factory)
    keys = MagicMock(**{"is_mcp_endpoint.return_value": False})
    return Server(MagicMock(), config, keys, api).create()


def test_off_means_that_nothing_exists(config, environment, discord, tmp_path):
    environment.setenv("AGENTS_FACTORY", "false")
    environment.setenv("AUTH_SWITCHED_OFF", "true")
    factory = create_factory(config)
    assert factory is None
    with TestClient(serve(factory, tmp_path)) as client:
        assert client.get("/api/factory").status_code == 404
    assert not discord.started.is_set() and not (tmp_path / "agent_ops.db").exists()


def test_it_starts_and_stops_with_the_server(config, environment, github, discord, tmp_path):
    environment.setenv("AUTH_SWITCHED_OFF", "true")
    app = serve(create_factory(config), tmp_path)
    assert not discord.started.is_set()
    with TestClient(app) as client:
        assert discord.started.wait(5)
        assert client.get("/api/factory").json()["problems"] == []
        discord.stop.assert_not_called()
    discord.stop.assert_called()


def test_missing_settings_leave_havre_running_and_are_shown(config, environment, discord, tmp_path):
    environment.setenv("AUTH_SWITCHED_OFF", "true")
    environment.delenv("DISCORD_CHANNEL_ID")
    with TestClient(serve(create_factory(config), tmp_path)) as client:
        answer = client.get("/api/factory").json()
    assert answer["problems"] == ["DISCORD_CHANNEL_ID is not set"] and answer["requests"] == []
    assert not discord.started.is_set()


@pytest.mark.parametrize(
    "break_it, expected",
    [
        (lambda env, config, path: (path / "key.pem").write_text("no key"), "GITHUB_APP_PRIVATE_KEY_PATH"),
        (lambda env, config, path: (env.setenv("FACTORY_INTAKE_MODEL", "x"), config.get_model.configure_mock(side_effect=ValueError)), "FACTORY_INTAKE_MODEL"),
        (lambda env, config, path: (path / "agent_ops.db").mkdir(), "could not be set up (OperationalError)"),
    ],
)  # fmt: skip
def test_unusable_settings_are_shown(config, environment, discord, tmp_path, break_it, expected):
    break_it(environment, config, tmp_path)
    factory = create_factory(config)
    factory.start()
    assert expected in factory.overview()["problems"][0]
    factory.stop()
    assert not discord.started.is_set()


def test_a_rejected_app_keeps_it_off_until_that_is_solved(config, environment, github, discord):
    github.failure = GitHubApiError("Bad credentials", 401)
    factory = create_factory(config)
    waited = threading.Event()
    with patch.object(service_module, "RETRY_SECONDS", 0.05), patch.object(service_module, "HaivenLogger") as log:
        log.get.return_value.error.side_effect = lambda message: waited.set()
        factory.start()
        assert waited.wait(5)
        assert "rejected the App" in factory.overview()["problems"][0] and not discord.started.is_set()
        github.failure = None
        assert discord.started.wait(5)
    assert factory.overview()["problems"] == []
    factory.stop()


def test_stopping_while_github_is_unreachable_starts_nothing(config, environment, github, discord):
    github.failure = GitHubApiError("down")
    factory = create_factory(config)
    factory.start()
    factory.stop()
    for thread in threading.enumerate():
        if thread.name == "factory-start":
            thread.join(5)
            assert not thread.is_alive()
    assert not discord.started.is_set()


def test_a_public_repository_is_shown_as_watched(config, environment, github, discord):
    environment.setenv("FACTORY_MODE", "live")
    github.private = False
    factory = create_factory(config)
    assert factory.overview()["mode"] == "live"
    factory.start()
    assert discord.started.wait(5)
    assert factory.overview()["mode"] == "watch" and factory.overview()["problems"] == [PUBLIC_REPOSITORY]
    factory.stop()


def test_the_overview_lists_requests_and_holds_no_secret(config, environment, github):
    factory = create_factory(config)
    store = factory._parts.store
    for number in (1, 2):
        store.record_evaluation("100", number, [{"state": "watched", "kind": "bug", "title": f"T{number}", "summary": "S", "conversation_url": "https://c"}])
    store.record_evaluation("100", 3, error="The model's answer was not usable")
    factory._parts.intake.check()
    with patch("factory.discord_source.DiscordSource.status", return_value=Status(False, "The bot's Message Content Intent is off")):
        answer = factory.overview()
    assert [request["title"] for request in answer["requests"]] == ["T2", "T1"]
    assert answer["requests"][0]["conversationUrl"] == "https://c" and answer["requests"][0]["state"] == "watched"
    assert answer["failedEvaluations"][0]["error"] == "The model's answer was not usable"
    assert answer["problems"] == ["The bot's Message Content Intent is off"] and answer["discordConnected"] is False
    assert answer["limits"] == {"issues": {"used": 0, "max": 10}, "builds": {"used": 0, "max": 5}}
    assert not any(secret in json.dumps(answer) for secret in (SECRET, "ghs_secret", "key.pem"))


def test_the_api_needs_a_login_and_cannot_change_anything(config, environment, tmp_path):
    environment.delenv("AUTH_SWITCHED_OFF", raising=False)
    client = TestClient(serve(create_factory(config), tmp_path))
    answer = client.get("/api/factory", follow_redirects=False)
    assert answer.status_code == 307 and answer.headers["location"] == "/login"
    app = FastAPI()
    ApiFactory(app, create_factory(config))
    client = TestClient(app)
    assert client.get("/api/factory").status_code == 200
    assert {client.request(method, "/api/factory").status_code for method in ("POST", "PUT", "PATCH", "DELETE")} == {405}


def test_builds_do_not_know_the_projects(config, environment):
    dev_service = create_factory(config)._parts.builds._dev_service
    assert dev_service.data_repository is None and dev_service.reference_resolver.is_enabled()
    assert dev_service.reference_resolver.resolve(None, "python", "anchor").candidates == []


def test_the_page_is_served(config, environment, tmp_path):
    environment.setenv("AUTH_SWITCHED_OFF", "true")
    out = tmp_path / "out"
    out.mkdir()
    (out / "factory.html").write_text("the factory page")
    with patch.object(Server, "boba_build_dir_path", str(out)):
        client = TestClient(serve(None, tmp_path))
        with patch("builtins.open", side_effect=lambda path, *rest, _open=open: _open(str(path).removeprefix("./"), *rest)):
            assert client.get("/boba/factory").text == "the factory page"
