# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""From an approver's reaction to one draft pull request (design D5 and D6 of
openspec/changes/add-discord-factory-loop).

Reactions and messages are handled by the reader's thread, builds by a thread of
their own. They share only the store: what a build has to say is saved with its
new state as a notice, which the reader's thread posts when Discord is connected."""
import re
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from factory import texts
from factory.chat import APPROVE, REJECT, ChatError, ChatNotFound, ChatSource, Reaction
from factory.github_app import GitHubApp, GitHubAppError
from factory.settings import FactorySettings
from factory.store import BUILDING, DONE, FAILED, OPEN, QUEUED, REJECTED, FactoryStore
from llms.code_development_service import NO_TESTS_NOTICE, CodeDevelopmentService
from llms.github_service import GitHubApiError, GitHubService
from logger import HaivenLogger

STEP_SECONDS = 5
RETRY_SECONDS = 60
AGENT_SECONDS = 45 * 60  # per coding pass
TEST_SECONDS = 15 * 60
TEST_RETRIES = 2
SETUP_SECONDS = 15 * 60
SANDBOX_SECONDS = (1 + TEST_RETRIES) * (AGENT_SECONDS + TEST_SECONDS) + SETUP_SECONDS

INTERRUPTED = "Havre was restarted during the build"

# Exit code 5 of pytest and unittest means that they found no tests.
TEST_COMMAND = f"""cd /home/user/app && export CI=true && \
if [ -f package.json ] && grep -q '"test"' package.json; then npm test; \
elif [ -f pytest.ini ] || [ -d tests ] || ls test_*.py >/dev/null 2>&1; then \
if python3 -m pytest --version >/dev/null 2>&1; then python3 -m pytest; else python3 -m unittest; fi; \
code=$?; if [ $code -eq 5 ]; then echo '{NO_TESTS_NOTICE}'; else exit $code; fi; \
elif [ -f index.test.js ]; then node --test index.test.js; \
else echo '{NO_TESTS_NOTICE}'; fi"""


class Builds:
    def __init__(
        self,
        settings: FactorySettings,
        source: ChatSource,
        store: FactoryStore,
        app: GitHubApp,
        dev_service: CodeDevelopmentService,
        github: Optional[GitHubService] = None,
        clock: Callable[[], float] = time.time,
    ):
        """dev_service has to be the factory's own: its sandboxes are closed after
        each build, and it must not know the projects' task lists."""
        self._settings = settings
        self._source = source
        self._store = store
        self._app = app
        self._dev_service = dev_service
        self._github = github or GitHubService()
        self._clock = clock
        self._retry_at: Dict[Tuple[str, str], float] = {}
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        for request in self._store.in_state(BUILDING):
            self._fail(request, INTERRUPTED)
        if self._settings.live:
            self._thread = threading.Thread(target=self._run, name="factory-builder", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()
        # Ends the command that a running build is waiting for.
        self._dev_service.close_sandboxes()
        if self._thread:
            self._thread.join(timeout=10)

    # --- reactions ----------------------------------------------------------------------

    def reaction(self, reaction: Reaction) -> None:
        if reaction.user_id not in self._settings.approvers:
            return
        request = self._store.by_message(str(reaction.message_id))
        if not request:
            return
        if reaction.emoji == APPROVE:
            self._approve(request)
        elif reaction.emoji == REJECT:
            self._reject(request)

    def _approve(self, request: Dict) -> None:
        if request["state"] not in (OPEN, FAILED):
            return
        queued = len(self._store.in_state(QUEUED))
        available = self._store.available_at(BUILDING, self._settings.max_builds_per_day, ahead=queued)
        earliest = available if available > self._clock() else None
        ahead = queued + len(self._store.in_state(BUILDING))
        self._store.change_state(
            request["id"], request["state"], QUEUED,
            error=None, notice=texts.approved_message(request, ahead, earliest),
        )  # fmt: skip
        self._wake.set()

    def _reject(self, request: Dict) -> None:
        for state in (OPEN, QUEUED):
            if self._store.change_state(
                request["id"], state, REJECTED, error=None, notice=texts.rejected_message(request)
            ):
                return
        if self._store.get(request["id"])["state"] in (BUILDING, DONE, FAILED):
            self._source.post(request["thread_id"], texts.too_late_message(request))

    def announce(self) -> None:
        """Post what is still to be said; for a rejected request, close its issue first."""
        for request in self._store.with_notice():
            key = ("announce", request["id"])
            if self._clock() < self._retry_at.get(key, 0):
                continue
            try:
                if request["state"] == REJECTED:
                    self._close_issue(request)
                try:
                    self._source.post(request["thread_id"], request["notice"])
                except ChatNotFound:
                    pass  # nowhere to say it
                self._store.clear_notice(request["id"], request["notice"])
                self._retry_at.pop(key, None)
            except (ChatError, GitHubAppError, GitHubApiError) as error:
                HaivenLogger.get().error(f"Factory: could not report on request {request['id']}: {error}")
                if request["state"] == REJECTED:
                    self._store.update(request["id"], error=str(error))
                self._retry_at[key] = self._clock() + RETRY_SECONDS

    def _close_issue(self, request: Dict) -> None:
        if self._issue(request)["state"] == "open":
            self._github.close_issue(self._app.repo, self._app.token(), request["issue_number"])
        if ("announce", request["id"]) in self._retry_at:
            self._store.update(request["id"], error=None)

    def _issue(self, request: Dict) -> Dict:
        try:
            return self._github.get_issue(self._app.repo, self._app.token(), request["issue_number"])
        except GitHubApiError as error:
            if error.status == 410:  # deleted
                return {"state": "closed"}
            raise

    # --- the queue ------------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stopping.is_set():
            self._wake.clear()
            try:
                built = self.step()
            except Exception as error:
                HaivenLogger.get().error(f"Factory: the build queue failed ({type(error).__name__})")
                built = False
            if not built:
                self._wake.wait(STEP_SECONDS)

    def step(self) -> bool:
        """Build the request that was approved first, if any can be built now."""
        limit = self._settings.max_builds_per_day
        for request in self._store.in_state(QUEUED):
            if self._stopping.is_set() or self._store.available_at(BUILDING, limit) > self._clock():
                return False
            key = ("build", request["id"])
            if self._clock() < self._retry_at.get(key, 0):
                continue
            try:
                prepared = self._prepare(request)
            except (GitHubAppError, GitHubApiError) as error:
                HaivenLogger.get().error(f"Factory: the build of request {request['id']} has to wait: {error}")
                self._store.update(request["id"], error=str(error))
                self._retry_at[key] = self._clock() + RETRY_SECONDS
                continue
            self._retry_at.pop(key, None)
            if prepared and self._store.change_state(
                request["id"], QUEUED, BUILDING, daily_limit=limit, error=None
            ):
                self._build(request, *prepared)
                return True
        return False

    def _prepare(self, request: Dict) -> Optional[Tuple[Dict, str]]:
        """The issue as it is now and the default branch, or None if there is
        nothing to build any more."""
        repo, token = self._app.repo, self._app.token()
        issue = self._issue(request)
        if issue["state"] != "open":
            # Not by an approver here, so there is no issue left to close.
            self._store.change_state(
                request["id"], QUEUED, REJECTED, error="The issue was closed on GitHub", notice=texts.closed_message(request)
            )
            return None
        pull_request = self._github.find_pull_request(repo, token, _branch(request))
        if pull_request:
            url = pull_request["html_url"]
            self._store.change_state(
                request["id"], QUEUED, DONE, error=None, pr_url=url, notice=texts.already_open_message(request, url)
            )
            return None
        return issue, self._github.verify_connection(repo, token)["default_branch"]

    def _build(self, request: Dict, issue: Dict, default_branch: str) -> None:
        try:
            result = self._dev_service.execute_task(
                wbs_code="",
                title=issue["title"],
                github_config={"repoUrl": self._app.repo, "defaultBranch": default_branch},
                token_source=self._app.token,
                texts=texts.build_texts(request, issue),
                existing_issue=issue,
                branch_name=_branch(request),
                test_command=TEST_COMMAND,
                test_timeout_seconds=TEST_SECONDS,
                max_test_retries=TEST_RETRIES,
                agent_timeout_seconds=AGENT_SECONDS,
                timeout_seconds=SANDBOX_SECONDS,
            )
        except Exception as error:
            HaivenLogger.get().error(f"Factory: a build ended with {type(error).__name__}")
            result = {"error": str(error)}
        finally:
            self._dev_service.close_sandboxes()

        url = (result.get("pr_info") or {}).get("html_url")
        if url:
            self._store.change_state(
                request["id"], BUILDING, DONE,
                pr_url=url, notice=texts.done_message(request, url, bool(result.get("tests_ran"))),
            )  # fmt: skip
        else:
            self._fail(request, INTERRUPTED if self._stopping.is_set() else _reason(result))

    def _fail(self, request: Dict, reason: str) -> None:
        self._store.change_state(
            request["id"], BUILDING, FAILED, error=reason, notice=texts.failed_message(request, reason)
        )


def _branch(request: Dict) -> str:
    return f"haiven/factory-issue-{request['issue_number']}"


def _reason(result: Dict) -> str:
    """Why there is no pull request, in fixed words: the errors themselves can hold
    output of the project or the coding agent. They are in the server's log."""
    if result.get("tests_passed") is False:
        return "the tests still failed after the automatic retries"
    error = str(result.get("publish_error") or result.get("error") or "").lower()
    if result.get("tests_passed"):
        known: List[Tuple[str, str]] = [
            ("no changes to push", "the coding agent changed nothing"),
            ("exceeds the limit", "the work is too large to publish"),
            ("workflow", "GitHub refused it because it changes the workflows in .github, which Havre may not do"),
        ]
        reason = "the work could not be published on GitHub"
    else:
        known = [
            ("sandbox is not configured", "the coding sandbox is not set up in Havre"),
            ("could not clone", "the repository could not be copied into the sandbox"),
            (r"time(d )?.?out|deadline", "it took too long"),
        ]
        reason = "the coding agent or its sandbox stopped with an error"
    return next((words for pattern, words in known if re.search(pattern, error)), reason)
