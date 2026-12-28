# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_features import ApiFeatures
from factory.settings import load_factory_settings


@pytest.fixture
def configured(monkeypatch, tmp_path):
    """A complete configuration; returns a function that changes one setting."""
    key = tmp_path / "app.pem"
    key.write_text("key")
    values = {
        "AGENTS_FACTORY": "true",
        "DISCORD_BOT_TOKEN": "bot-secret",
        "DISCORD_CHANNEL_ID": "1234567890123456789",
        "FACTORY_APPROVERS": "111, 222,",
        "FACTORY_REPO": "acme/shop.api",
        "GITHUB_APP_ID": "42",
        "GITHUB_APP_PRIVATE_KEY_PATH": str(key),
    }
    for name in (
        "FACTORY_MODE", "FACTORY_ALLOW_PUBLIC_REPO", "FACTORY_QUIET_MINUTES", "FACTORY_MAX_ISSUES_PER_DAY",
        "FACTORY_MAX_BUILDS_PER_DAY", "FACTORY_INTAKE_MODEL", "MOCK_AI",
    ):  # fmt: skip
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return monkeypatch.setenv


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("AGENTS_FACTORY", raising=False)
    settings = load_factory_settings()
    assert (settings.enabled, settings.ready, settings.problems) == (False, False, [])


def test_a_complete_configuration_watches_with_the_default_limits(configured):
    settings = load_factory_settings()
    assert settings.ready and not settings.live
    assert settings.approvers == {"111", "222"} and settings.repo == "acme/shop.api"
    assert (settings.quiet_minutes, settings.max_issues_per_day, settings.max_builds_per_day) == (5, 10, 5)
    assert settings.allow_public_repo is False and settings.intake_model is None


def test_live_mode_and_limits_can_be_set(configured):
    configured("FACTORY_MODE", "live")
    configured("FACTORY_MAX_BUILDS_PER_DAY", "2")
    settings = load_factory_settings()
    assert settings.live and settings.max_builds_per_day == 2


def test_mock_ai_always_watches(configured):
    configured("FACTORY_MODE", "live")
    configured("MOCK_AI", "true")
    assert load_factory_settings().live is False


REQUIRED = [
    "DISCORD_BOT_TOKEN", "DISCORD_CHANNEL_ID", "FACTORY_APPROVERS",
    "FACTORY_REPO", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY_PATH",
]  # fmt: skip


@pytest.mark.parametrize("name", REQUIRED)
def test_each_missing_setting_is_named(configured, name):
    configured(name, " ")
    settings = load_factory_settings()
    assert settings.ready is False and settings.problems == [f"{name} is not set"]


def test_everything_missing_is_listed_at_once(configured):
    for name in REQUIRED:
        configured(name, "")
    assert len(load_factory_settings().problems) == len(REQUIRED)


@pytest.mark.parametrize(
    "name, value",
    [
        ("DISCORD_CHANNEL_ID", "#general"),
        ("FACTORY_APPROVERS", "111,johnny"),
        ("FACTORY_REPO", "https://github.com/acme/shop"),
        ("GITHUB_APP_ID", "my-app"),
        ("GITHUB_APP_PRIVATE_KEY_PATH", "/nowhere/key.pem"),
        ("FACTORY_MODE", "production"),
        ("FACTORY_QUIET_MINUTES", "0"),
        ("FACTORY_MAX_ISSUES_PER_DAY", "-1"),
        ("FACTORY_MAX_BUILDS_PER_DAY", "many"),
    ],
)
def test_an_unusable_value_is_named_but_not_repeated(configured, name, value):
    configured(name, value)
    settings = load_factory_settings()
    [problem] = settings.problems
    assert name in problem and value not in problem.split()
    assert not settings.ready and not settings.live


def test_the_bot_token_is_not_printed(configured):
    assert "bot-secret" not in repr(load_factory_settings())


@pytest.mark.parametrize("value, expected", [("true", True), ("false", False), ("", False)])
def test_feature_flag(monkeypatch, value, expected):
    monkeypatch.setenv("AGENTS_FACTORY", value)
    app = FastAPI()
    ApiFeatures(app)
    assert TestClient(app).get("/api/features").json()["AGENTS_FACTORY"] is expected
