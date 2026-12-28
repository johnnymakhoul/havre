# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""From a finished conversation to GitHub issues (design D3 and D4 of
openspec/changes/add-discord-factory-loop).

evaluate() only decides and records. Everything in Discord and GitHub is done by
work(), from what the store says is unfinished, one step at a time: so it can
stop anywhere and continue after a restart. Before anything is created there,
it looks whether an earlier attempt already did so."""
import time
from datetime import datetime, timezone
from typing import Callable, Dict, List, Optional, Set

from factory import texts
from factory.builds import Builds
from factory.chat import ChatError, ChatNotFound, ChatSource, Message, Reaction
from factory.evaluation import Earlier, EvaluationError, Evaluator, Finding
from factory.github_app import GitHubApp, GitHubAppError
from factory.reader import RETRY_SECONDS, ChatHandler, Conversation, TryLater
from factory.settings import FactorySettings
from factory.store import (
    ASKING,
    CREATING,
    DAY_SECONDS,
    DUPLICATE,
    EXPIRED,
    OPEN,
    REJECTED,
    WAITING,
    WATCHED,
    FactoryStore,
)
from llms.github_service import GitHubApiError, GitHubService
from logger import HaivenLogger

MAX_COMPARED = 100
PUBLIC_REPOSITORY = (
    "The repository is public, so Havre only watches: set FACTORY_ALLOW_PUBLIC_REPO=true to publish "
    "what is said in the channel as issues"
)


class Intake(ChatHandler):
    def __init__(
        self,
        settings: FactorySettings,
        source: ChatSource,
        store: FactoryStore,
        evaluator: Evaluator,
        app: GitHubApp,
        github: Optional[GitHubService] = None,
        builds: Optional[Builds] = None,
        clock: Callable[[], float] = time.time,
    ):
        self._settings = settings
        self._source = source
        self._store = store
        self._evaluator = evaluator
        self._app = app
        self._github = github or GitHubService()
        self._builds = builds
        self._clock = clock
        self._answered: Set[str] = set()
        self._retry_at: Dict[str, float] = {}
        # Shown on the Factory page; None while all is well.
        self.problem: Optional[str] = None

    def check(self) -> bool:
        """Whether GitHub lets Havre work in the repository; if not, problem says why."""
        try:
            self._open_issues()
            self.problem = None
            if self._settings.live:
                self._may_publish()
            return True
        except (GitHubAppError, GitHubApiError) as error:
            self.problem = str(error)
            return False

    # --- called by the reader ----------------------------------------------------------

    def evaluate(self, conversation: Conversation) -> None:
        try:
            issues = self._open_issues()
            self.problem = None
            live = self._settings.live and self._may_publish()
        except (GitHubAppError, GitHubApiError) as error:
            self.problem = str(error)
            raise TryLater(str(error)) from None
        try:
            findings = self._evaluator.evaluate(conversation.messages, issues, self._own_requests(live))
        except EvaluationError as error:
            self._store.record_evaluation(conversation.id, conversation.last_message_id, error=str(error))
            return
        self._store.record_evaluation(
            conversation.id,
            conversation.last_message_id,
            [self._new_request(finding, conversation, live) for finding in findings],
        )

    def reply(self, thread_id: str) -> None:
        self._answered.add(thread_id)

    def reaction(self, reaction: Reaction) -> None:
        if self._builds and self._settings.live:
            self._builds.reaction(reaction)

    def work(self) -> None:
        """Take every unfinished request as far as it goes now."""
        if not self._settings.live:
            return
        steps = {ASKING: self._ask, WAITING: self._accept, CREATING: self._create, OPEN: self._announce, DUPLICATE: self._announce}
        for request in self._store.in_state(*steps):
            if self._clock() < self._retry_at.get(request["id"], 0):
                continue
            try:
                # A step ends where the next one starts, so follow the request.
                while request["state"] in steps and steps[request["state"]](request):
                    request = self._store.get(request["id"])
            except (ChatError, TryLater, GitHubAppError, GitHubApiError) as error:
                HaivenLogger.get().error(f"Factory: request {request['id']} has to wait: {error}")
                self._store.update(request["id"], error=str(error))
                self._retry_at[request["id"]] = self._clock() + RETRY_SECONDS
        if self._builds:
            self._builds.announce()

    # --- deciding ------------------------------------------------------------------------

    def _new_request(self, finding: Finding, conversation: Conversation, live: bool) -> Dict:
        if finding.issue or finding.request:
            state = DUPLICATE
        elif finding.question:
            state = ASKING
        else:
            state = WAITING
        return {
            "state": state if live else WATCHED,
            **self._details(finding),
            "question": texts.plain(finding.question) if finding.question else None,
            "conversation_url": finding.messages[0].url,
            "message_urls": [message.url for message in finding.messages],
            "thread_id": conversation.id if conversation.is_thread else None,
            "anchor_id": None if conversation.is_thread else str(conversation.messages[-1].id),
        }

    @staticmethod
    def _details(finding: Finding, open_points: Optional[List[str]] = None) -> Dict:
        known = finding.issue or {}
        if finding.request:
            own = finding.request
            known = {"number": own["issue_number"], "html_url": own["issue_url"] or own["conversation_url"]}
        return {
            "kind": finding.kind,
            "title": texts.plain(finding.title),
            "summary": texts.issue_text(finding, open_points),
            "issue_number": known.get("number"),
            "issue_url": known.get("html_url"),
        }

    def _open_issues(self) -> List[Dict]:
        return self._github.list_issues(self._app.repo, self._app.token(), sort="updated", limit=MAX_COMPARED)

    def _own_requests(self, live: bool, besides: Optional[str] = None) -> List[Dict]:
        """Requests that no open issue stands for yet; when watching, those Havre
        would have created."""
        states = (ASKING, WAITING, CREATING) if live else (WATCHED,)
        requests = [
            request for request in self._store.in_state(*states)
            if request["id"] != besides and request["issue_url"] is None
        ]  # fmt: skip
        return requests[-MAX_COMPARED:]

    def _may_publish(self) -> bool:
        """Asked each time, because a repository can be made public later."""
        if not self._settings.allow_public_repo and self._github.is_public(self._app.repo, self._app.token()):
            self.problem = PUBLIC_REPOSITORY
            return False
        if self.problem == PUBLIC_REPOSITORY:
            self.problem = None
        return True

    def _require_publishing(self) -> None:
        if not self._may_publish():
            raise TryLater(PUBLIC_REPOSITORY)

    # --- the steps: True when the request moved on -----------------------------------------

    def _ask(self, request: Dict) -> bool:
        if not request["message_id"]:
            self._require_publishing()
            try:
                self._post(request, texts.question_message(request))
            except ChatNotFound:
                return self._store.change_state(
                    request["id"], ASKING, EXPIRED, error="The conversation was deleted before Havre could ask"
                )
            return False

        overdue = self._source.id_at(self._clock() - DAY_SECONDS) >= int(request["message_id"])
        if request["thread_id"] not in self._answered and not overdue:
            return False
        try:
            answers = self._source.history(request["thread_id"], int(request["message_id"]))
        except ChatNotFound:
            answers = []
        if answers:
            quiet_at = answers[-1].sent_at + self._settings.quiet_minutes * 60
            if self._clock() < quiet_at and not overdue:
                self._retry_at[request["id"]] = quiet_at  # still talking
                return False
            return self._take_answer(request, answers)
        if overdue:
            return self._store.change_state(request["id"], ASKING, EXPIRED, error=None)
        self._answered.discard(request["thread_id"])
        return False

    def _take_answer(self, request: Dict, answers: List[Message]) -> bool:
        earlier = Earlier(f"{request['title']}\n\n{request['summary']}", request["question"])
        urls = request["message_urls"] + [message.url for message in answers]
        # The next message will be about the issue, so forget the question's.
        fields = {"message_id": None, "message_urls": urls, "error": None}
        try:
            findings = self._evaluator.evaluate(
                answers, self._open_issues(), self._own_requests(True, besides=request["id"]), earlier
            )
        except EvaluationError:
            unknown = f"{request['summary']}\n\n### Unanswered question\n\n{texts.markdown(request['question'])}"
            return self._store.change_state(request["id"], ASKING, WAITING, **fields, summary=unknown)
        if not findings:
            return self._store.change_state(
                request["id"], ASKING, REJECTED, error="The answer said that this is not needed any more"
            )
        finding = findings[0]
        fields.update(self._details(finding, [finding.question] if finding.question else None))
        new = DUPLICATE if finding.issue or finding.request else WAITING
        return self._store.change_state(request["id"], ASKING, new, **fields)

    def _accept(self, request: Dict) -> bool:
        limit = self._settings.max_issues_per_day
        if self._store.available_at(CREATING, limit) > self._clock():
            return False
        self._require_publishing()
        return self._store.change_state(request["id"], WAITING, CREATING, daily_limit=limit, error=None)

    def _create(self, request: Dict) -> bool:
        self._require_publishing()
        issue = self._created_before(request) or self._github.create_issue(
            self._app.repo, self._app.token(), title=request["title"], body=texts.issue_body(request)
        )
        return self._store.change_state(
            request["id"], CREATING, OPEN, issue_number=issue["number"], issue_url=issue["html_url"], error=None
        )

    def _created_before(self, request: Dict) -> Optional[Dict]:
        since = datetime.fromtimestamp(request["created_at"] - 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        issues = self._github.list_issues(self._app.repo, self._app.token(), state="all", since=since)
        return next((issue for issue in issues if texts.marker(request) in issue["body"]), None)

    def _announce(self, request: Dict) -> bool:
        if request["message_id"] is None:
            text = texts.issue_message(request) if request["state"] == OPEN else texts.duplicate_message(request)
            try:
                self._post(request, text)
            except ChatNotFound:
                # Nowhere to post it, now or later.
                self._store.update(
                    request["id"], message_id="", error="The conversation was deleted, so Havre could not post in Discord"
                )
        return False

    def _post(self, request: Dict, text: str) -> None:
        thread_id = request["thread_id"]
        if not thread_id:
            thread_id = self._source.open_thread(int(request["anchor_id"]), request["title"])
            self._store.update(request["id"], thread_id=thread_id)
        posted = next((message.id for message in self._source.own_messages(thread_id) if message.text == text), None)
        self._store.update(request["id"], message_id=str(posted or self._source.post(thread_id, text)), error=None)
