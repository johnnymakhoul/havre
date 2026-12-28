# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The factory's settings. They come from the environment only, so nothing an
agent or the web page can reach changes who may approve a build."""
import os
import re
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional

WATCH = "watch"
LIVE = "live"

_NUMBER = re.compile(r"[0-9]{1,20}")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")


@dataclass(frozen=True)
class FactorySettings:
    enabled: bool = False
    mode: str = WATCH
    discord_bot_token: str = field(default="", repr=False)
    discord_channel_id: str = ""
    approvers: FrozenSet[str] = frozenset()
    repo: str = ""
    github_app_id: str = ""
    github_app_private_key_path: str = ""
    allow_public_repo: bool = False
    quiet_minutes: int = 5
    max_issues_per_day: int = 10
    max_builds_per_day: int = 5
    intake_model: Optional[str] = None
    # What keeps an enabled factory off: names of settings, never their values.
    problems: List[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return self.enabled and not self.problems

    @property
    def live(self) -> bool:
        return self.mode == LIVE


def factory_enabled() -> bool:
    return os.environ.get("AGENTS_FACTORY", "").strip().lower() == "true"


def load_factory_settings() -> FactorySettings:
    """The settings; when the factory is on, with everything that is missing or
    unusable listed in problems at once."""
    if not factory_enabled():
        return FactorySettings()

    problems: List[str] = []

    def text(name: str) -> str:
        return os.environ.get(name, "").strip()

    def required(name: str, pattern: Optional[re.Pattern] = None, expected: str = "") -> str:
        value = text(name)
        if not value:
            problems.append(f"{name} is not set")
        elif pattern and not pattern.fullmatch(value):
            problems.append(f"{name} must be {expected}")
        return value

    def positive(name: str, default: int) -> int:
        value = text(name)
        if not value:
            return default
        if not _NUMBER.fullmatch(value) or int(value) < 1:
            problems.append(f"{name} must be a whole number of at least 1")
            return default
        return int(value)

    mode = text("FACTORY_MODE").lower() or WATCH
    if mode not in (WATCH, LIVE):
        problems.append(f"FACTORY_MODE must be {WATCH} or {LIVE}")
        mode = WATCH
    if os.environ.get("MOCK_AI"):
        mode = WATCH

    values: Dict = dict(
        discord_bot_token=required("DISCORD_BOT_TOKEN"),
        discord_channel_id=required("DISCORD_CHANNEL_ID", _NUMBER, "a Discord channel ID (a number)"),
        repo=required("FACTORY_REPO", _REPO, "written as owner/repo"),
        github_app_id=required("GITHUB_APP_ID", _NUMBER, "the GitHub App's ID (a number)"),
        github_app_private_key_path=required("GITHUB_APP_PRIVATE_KEY_PATH"),
    )
    key_path = values["github_app_private_key_path"]
    if key_path and not (os.path.isfile(key_path) and os.access(key_path, os.R_OK)):
        problems.append("GITHUB_APP_PRIVATE_KEY_PATH does not name a readable file")

    approvers = frozenset(part.strip() for part in text("FACTORY_APPROVERS").split(",") if part.strip())
    if not approvers:
        problems.append("FACTORY_APPROVERS is not set")
    elif not all(_NUMBER.fullmatch(approver) for approver in approvers):
        problems.append("FACTORY_APPROVERS must be Discord user IDs (numbers) separated by commas")

    return FactorySettings(
        enabled=True,
        mode=mode,
        approvers=approvers,
        allow_public_repo=text("FACTORY_ALLOW_PUBLIC_REPO").lower() == "true",
        quiet_minutes=positive("FACTORY_QUIET_MINUTES", 5),
        max_issues_per_day=positive("FACTORY_MAX_ISSUES_PER_DAY", 10),
        max_builds_per_day=positive("FACTORY_MAX_BUILDS_PER_DAY", 5),
        intake_model=text("FACTORY_INTAKE_MODEL") or None,
        problems=problems,
        **values,
    )
