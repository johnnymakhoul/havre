# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Puts the factory together, starts and stops it with Havre, and says how it is.
Whatever is wrong with it, Havre itself starts and runs normally."""
import threading
import time
from dataclasses import dataclass, replace
from typing import Callable, Dict, List, Optional

from factory.builds import Builds
from factory.chat import ChatSource, Status
from factory.evaluation import Evaluator, model_call
from factory.github_app import GitHubApp, GitHubAppError
from factory.intake import PUBLIC_REPOSITORY, Intake
from factory.reader import ChannelReader
from factory.settings import WATCH, FactorySettings, load_factory_settings
from factory.store import BUILDING, CREATING, FactoryStore, store_path
from llms.code_development_service import CodeDevelopmentService
from llms.sandbox.reference_apps import ReferenceAppResolver
from logger import HaivenLogger

RETRY_SECONDS = 60
MAX_LISTED = 1000


@dataclass(frozen=True)
class Parts:
    source: ChatSource
    store: FactoryStore
    builds: Builds
    intake: Intake
    reader: ChannelReader


class Factory:
    def __init__(self, settings: FactorySettings, parts: Optional[Parts] = None):
        """Without parts it stays off, for the reasons in settings.problems."""
        self._settings = settings
        self._parts = parts
        self._stopping = threading.Event()
        self._lock = threading.Lock()

    def start(self) -> None:
        for problem in self._settings.problems:
            HaivenLogger.get().error(f"Factory: off, because {problem}")
        if self._parts:
            self._parts.builds.start()
            threading.Thread(target=self._start_reading, name="factory-start", daemon=True).start()

    def _start_reading(self) -> None:
        """Connect to Discord once GitHub accepts the App. Until then nothing could
        be done with what is read; it is caught up on later."""
        while not self._parts.intake.check():
            HaivenLogger.get().error(f"Factory: not started yet: {self._parts.intake.problem}")
            if self._stopping.wait(RETRY_SECONDS):
                return
        with self._lock:
            if not self._stopping.is_set():
                self._parts.reader.start()

    def stop(self) -> None:
        with self._lock:
            self._stopping.set()
        if self._parts:
            self._parts.reader.stop()
            self._parts.builds.stop()

    def overview(self) -> Dict:
        """All that the Factory page shows. Holds no secret and no chat text."""
        settings, parts = self._settings, self._parts
        discord = parts.source.status() if parts else Status()
        problem = parts.intake.problem if parts else None
        return {
            "mode": WATCH if problem == PUBLIC_REPOSITORY else settings.mode,
            "repo": settings.repo,
            "problems": [*settings.problems, *(found for found in (discord.problem, problem) if found)],
            "discordConnected": discord.connected,
            "limits": {
                "issues": {"used": parts.store.used_today(CREATING) if parts else 0, "max": settings.max_issues_per_day},
                "builds": {"used": parts.store.used_today(BUILDING) if parts else 0, "max": settings.max_builds_per_day},
            },
            "failedEvaluations": [
                {"error": failure["error"], "at": failure["evaluated_at"]}
                for failure in (parts.store.failed_evaluations() if parts else [])
            ],
            "requests": [_shown(request) for request in (parts.store.newest(MAX_LISTED) if parts else [])],
        }


def _shown(request: Dict) -> Dict:
    return {
        "id": request["id"],
        "state": request["state"],
        "kind": request["kind"],
        "title": request["title"],
        "summary": request["summary"],
        "question": request["question"],
        "conversationUrl": request["conversation_url"],
        "issueNumber": request["issue_number"],
        "issueUrl": request["issue_url"],
        "prUrl": request["pr_url"],
        "error": request["error"],
        "createdAt": request["created_at"],
        "changedAt": request["state_changed_at"],
    }


def create_factory(config_service, clock: Callable[[], float] = time.time) -> Optional[Factory]:
    """The factory as the environment describes it, not started; None when it is off."""
    settings = load_factory_settings()
    if not settings.enabled:
        return None
    if not settings.ready:
        return Factory(settings)
    try:
        return Factory(settings, _parts(settings, config_service, clock))
    except GitHubAppError as error:
        problems: List[str] = [str(error)]
    except _UnknownModel:
        problems = ["FACTORY_INTAKE_MODEL is not the ID of an enabled model"]
    except Exception as error:
        problems = [f"it could not be set up ({type(error).__name__})"]
    return Factory(replace(settings, problems=problems))


class _UnknownModel(ValueError):
    pass


def _parts(settings: FactorySettings, config_service, clock) -> Parts:
    from factory.discord_source import DiscordSource  # only when it is used

    app = GitHubApp(settings.github_app_id, settings.github_app_private_key_path, settings.repo, clock=clock)
    store = FactoryStore(store_path(config_service.load_data_persistence_path()), clock)
    source = DiscordSource(settings.discord_bot_token, settings.discord_channel_id, may_write=settings.live)
    # Its own service, without the projects: a build must not touch their tasks. The
    # resolver has no reference apps, but finds the repository's language and conventions.
    dev_service = CodeDevelopmentService(
        config_service=config_service, reference_resolver=ReferenceAppResolver(enabled=lambda: True)
    )
    builds = Builds(settings, source, store, app, dev_service, clock=clock)
    evaluator = Evaluator(model_call(_model(settings, config_service)))
    intake = Intake(settings, source, store, evaluator, app, builds=builds, clock=clock)
    return Parts(source, store, builds, intake, ChannelReader(source, store, intake, settings.quiet_minutes, clock))


def _model(settings: FactorySettings, config_service):
    if not settings.intake_model:
        return config_service.get_chat_model()
    try:
        return config_service.get_model(settings.intake_model)
    except ValueError:
        raise _UnknownModel() from None
