# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The intake from chat to issue, with a chat and a GitHub in memory and a
scripted model. A restart keeps the store's file, the chat and GitHub."""
import json
import re
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from factory import texts
from factory.chat import ChatNotFound
from factory.evaluation import Evaluator, Finding
from factory.intake import PUBLIC_REPOSITORY, Intake
from factory.reader import ChannelReader
from factory.settings import LIVE, WATCH, FactorySettings
from factory.store import (
    ASKING, CREATING, DUPLICATE, EXPIRED, OPEN, REJECTED, WAITING, WATCHED, FactoryStore,
)  # fmt: skip
from llms.github_service import GitHubApiError, GitHubService
from tests.fake_chat import CHANNEL, HAVRE, FakeChat

MINUTE, HOUR = 60, 3600
WRITES = ("open_thread", "post", "create_issue")


class Crash(BaseException):
    """The server is killed; nothing catches this."""


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


class FakeGitHub:
    def __init__(self):
        self.issues = []
        self.public = False
        self.down = False
        self.calls = 0
        self.pulls = {}  # branch -> url

    def _check(self):
        self.calls += 1
        if self.down:
            raise GitHubApiError("GitHub API error (503)", 503)

    def is_public(self, repo, token):
        self._check()
        return self.public

    def list_issues(self, repo, token, state="open", sort="created", since=None, limit=None):
        self._check()
        return [issue for issue in self.issues[::-1] if state == "all" or issue["state"] == "open"][:limit]

    def create_issue(self, repo, token, title, body):
        self._check()
        number = len(self.issues) + 1
        issue = {"number": number, "html_url": f"https://github.com/acme/shop/issues/{number}", "title": title, "body": body, "state": "open"}
        self.issues.append(issue)
        return issue


    def get_issue(self, repo, token, number):
        self._check()
        return dict(self.issues[number - 1])

    def close_issue(self, repo, token, number, reason="not_planned"):
        self._check()
        self.issues[number - 1].update(state="closed", reason=reason)

    def find_pull_request(self, repo, token, branch):
        self._check()
        return {"html_url": self.pulls[branch]} if branch in self.pulls else None

    def verify_connection(self, repo, token):
        self._check()
        return {"default_branch": "trunk"}


class World:
    def __init__(self, path, **settings):
        self.path = path
        self.settings = FactorySettings(enabled=True, repo="acme/shop", **{"mode": LIVE, **settings})
        self.clock = Clock()
        self.chat = FakeChat(self.clock)
        self.github = FakeGitHub()
        self.answers = []
        self.prompts = []
        self.start()

    def model(self, instructions, content):
        self.prompts.append(json.loads(content))
        reply = self.answers.pop(0) if self.answers else []
        return json.dumps({"requests": reply}) if isinstance(reply, list) else reply

    def start(self):
        self.store = FactoryStore(self.path, self.clock)
        app = MagicMock(repo="acme/shop")
        self.intake = Intake(
            self.settings, self.chat, self.store, Evaluator(self.model), app, self.github, clock=self.clock
        )
        self.reader = ChannelReader(self.chat, self.store, self.intake, self.settings.quiet_minutes, self.clock)
        self.chat.start(self.reader)
        self.chat.connect()
        self.reader.step()

    def wait(self, seconds):
        self.clock.now += seconds
        self.reader.step()

    def converse(self, *found, text="it is broken", thread=None):
        """A conversation in which the model finds these; the message's id."""
        self.answers.append(list(found))
        message = self.chat.say(text, thread=thread)
        self.wait(5 * MINUTE)
        return message

    @property
    def posts(self):
        return [m.text for messages in self.chat.conversations.values() for m in messages if m.author_id == HAVRE]

    @property
    def request(self):
        [request] = self.store.newest()
        return request


def found(**fields):
    return {"kind": "bug", "title": "Login fails", "problem": "Login shows error 500", "messages": [1], **fields}


@pytest.fixture
def make_world(tmp_path):
    return lambda **settings: World(str(tmp_path / "agent_ops.db"), **settings)


@pytest.fixture
def world(make_world):
    return make_world()


# --- creating an issue --------------------------------------------------------------


def test_a_request_becomes_one_issue_and_a_post(world):
    message = world.converse(found(expected="It works", steps=["Open it", "Log in"], open_points=["Which browser"]))
    [issue] = world.github.issues
    assert issue["title"] == "Login fails"
    for part in ("Login shows error 500", "It works", "1. Open it\n2. Log in", "- Which browser", "Created by Havre"):
        assert part in issue["body"]
    assert f"(https://chat/{CHANNEL}/{message})" in issue["body"]
    [post] = world.posts
    assert issue["html_url"] in post and "✅" in post
    request = world.request
    assert (request["state"], request["issue_number"], request["thread_id"]) == (OPEN, 1, str(message))
    assert request["message_id"] == str(world.chat.conversations[str(message)][-1].id)
    world.wait(HOUR)
    assert len(world.github.issues) == len(world.posts) == 1


def test_small_talk_leaves_nothing(world):
    world.converse(text="lunch?")
    assert world.store.newest() == [] and world.posts == [] and world.github.issues == []


def test_two_requests_share_one_thread(world):
    world.converse(found(), found(title="Logout fails"))
    assert len(world.github.issues) == len(world.posts) == 2
    assert len({request["thread_id"] for request in world.store.newest()}) == 1


def test_a_conversation_in_a_thread_is_answered_there(world):
    world.converse(found(), thread=77)
    assert world.request["thread_id"] == "77" and len(world.chat.conversations["77"]) == 2


@pytest.mark.parametrize("call", WRITES)
@pytest.mark.parametrize("state", [WAITING, ASKING])
def test_a_crash_after_any_external_call_repeats_nothing(world, call, state):
    """Killed right after the call took effect, before Havre could note that."""
    if state == ASKING and call == "create_issue":
        pytest.skip("a question creates no issue")
    target = world.github if call == "create_issue" else world.chat
    original = getattr(target, call)

    def crash(*args, **options):
        original(*args, **options)
        raise Crash

    with patch.object(target, call, crash), pytest.raises(Crash):
        world.converse(found(question="Where?" if state == ASKING else None))
    world.start()
    world.wait(MINUTE)
    assert world.request["state"] == (OPEN if state == WAITING else ASKING)
    assert len(world.posts) == 1
    assert len(world.github.issues) == (1 if state == WAITING else 0)
    assert len(world.chat.conversations) == 2


def test_a_crash_after_evaluating_does_not_evaluate_again(world):
    with patch.object(world.intake, "work", side_effect=Crash), pytest.raises(Crash):
        world.converse(found())
    world.start()
    world.wait(HOUR)
    assert len(world.prompts) == 1 and len(world.github.issues) == 1


def test_an_unclear_failure_to_create_does_not_create_twice(world):
    original = world.github.create_issue

    def lost_answer(*args, **options):
        original(*args, **options)
        raise GitHubApiError("Could not connect to GitHub API: timed out")

    with patch.object(world.github, "create_issue", lost_answer):
        world.converse(found())
    assert world.request["state"] == CREATING and "timed out" in world.request["error"]
    world.wait(MINUTE)
    assert world.request["state"] == OPEN and world.request["error"] is None
    assert len(world.github.issues) == 1


def test_a_deleted_conversation_still_gets_its_issue(world):
    with patch.object(world.chat, "open_thread", side_effect=ChatNotFound("gone")):
        world.converse(found())
    assert world.request["state"] == OPEN and "could not post" in world.request["error"]
    calls = world.github.calls
    world.wait(HOUR)
    assert world.posts == [] and world.github.calls == calls


def test_it_works_with_the_real_github_service(world):
    """Only the HTTP call is replaced, so the arguments and answers have to fit."""
    created = []

    def request(endpoint, token, method="GET", payload=None):
        if endpoint == "/repos/acme/shop":
            return {"private": True}
        if method == "POST":
            created.append({"number": 5, "html_url": "https://i/5", "state": "open", **payload})
            if len(created) == 1:
                raise GitHubApiError("timed out")
            return created[-1]
        assert endpoint.startswith("/repos/acme/shop/issues?")
        return created[::-1] if "state=all" in endpoint else []

    service = GitHubService()
    world.intake._github = service
    with patch.object(service, "_make_request", side_effect=request), patch("llms.github_service.HaivenLogger") as log:
        world.converse(found())
        world.wait(MINUTE)
    assert len(created) == 1 and world.request["state"] == OPEN and world.request["issue_url"] == "https://i/5"
    assert "Login fails" not in str(log.mock_calls)


# --- one question ---------------------------------------------------------------------


@pytest.fixture
def asked(world):
    """A request with a question; its thread."""
    world.converse(found(question="Where does it happen?"))
    assert world.request["state"] == ASKING and "Where does it happen?" in world.posts[0]
    return world.request["thread_id"]


def test_an_answer_continues_the_request(world, asked):
    world.answers.append([found(problem="Login shows error 500 on the phone")])
    answer = world.chat.say("on my phone", thread=asked)
    world.wait(MINUTE)
    assert world.github.issues == []
    world.wait(5 * MINUTE)
    [issue] = world.github.issues
    assert "on the phone" in issue["body"]
    assert world.prompts[-1]["question"] == "Where does it happen?"
    assert [message["text"] for message in world.prompts[-1]["messages"]] == ["on my phone"]
    assert any(str(answer) in url for url in world.request["message_urls"])
    assert len(world.posts) == 2 and issue["html_url"] in world.posts[1]
    assert world.request["message_id"] == str(world.chat.conversations[asked][-1].id)


def test_no_second_question_is_asked(world, asked):
    world.answers.append([found(question="And which version?")])
    world.chat.say("on my phone", thread=asked)
    world.wait(6 * MINUTE)
    assert "And which version?" in world.github.issues[0]["body"]
    assert sum("Please answer" in post for post in world.posts) == 1


def test_without_an_answer_the_request_expires(world, asked):
    world.wait(23 * HOUR)
    assert world.request["state"] == ASKING
    world.wait(HOUR + 1)
    assert world.request["state"] == EXPIRED and world.github.issues == []


def test_an_answer_during_downtime_counts(world, asked):
    world.answers.append([found()])
    world.chat.online = False
    world.chat.say("on my phone", thread=asked)
    world.clock.now += 30 * HOUR
    world.start()
    world.wait(1)
    assert len(world.github.issues) == 1


def test_an_answer_during_a_short_outage_is_taken_soon(world, asked):
    world.answers.append([found()])
    world.chat.online = False
    world.chat.say("on my phone", thread=asked)
    world.clock.now += HOUR
    world.start()
    world.wait(1)
    assert len(world.github.issues) == 1


def test_an_answer_that_withdraws_creates_nothing(world, asked):
    world.chat.say("never mind, my mistake", thread=asked)
    world.wait(6 * MINUTE)
    assert world.request["state"] == REJECTED and world.github.issues == []


def test_an_answer_the_model_cannot_use_leaves_the_question_open(world, asked):
    world.answers += ["nonsense", "nonsense"]
    world.chat.say("on my phone", thread=asked)
    world.wait(6 * MINUTE)
    assert "Unanswered question" in world.github.issues[0]["body"]


def test_an_answer_can_reveal_a_duplicate(world, asked):
    world.github.issues.append({"number": 1, "html_url": "https://i/1", "title": "Phone login", "body": "", "state": "open"})
    world.answers.append([found(same_issue=1)])
    world.chat.say("on my phone", thread=asked)
    world.wait(6 * MINUTE)
    assert world.request["state"] == DUPLICATE and len(world.github.issues) == 1 and "https://i/1" in world.posts[-1]


# --- duplicates -------------------------------------------------------------------------


def test_a_known_bug_is_linked_and_not_created(world):
    world.converse(found())
    world.converse(found(same_issue=1))
    assert len(world.github.issues) == 1
    assert world.store.newest()[0]["state"] == DUPLICATE
    assert "already known" in world.posts[1] and world.github.issues[0]["html_url"] in world.posts[1]
    assert world.prompts[1]["open_issues"] == [{"number": 1, "title": "Login fails"}]


def test_an_unfinished_request_of_havre_counts_too(world):
    world.converse(found(question="Where?"))
    world.converse(found(same_request="R1"))
    assert world.store.newest()[0]["state"] == DUPLICATE and world.github.issues == []
    assert world.store.newest()[1]["conversation_url"] in world.posts[1]


def test_a_watched_duplicate_is_not_offered_as_an_original(make_world):
    world = make_world(mode=WATCH)
    world.converse(found())
    world.converse(found(title="Again", same_request="R1"))
    world.converse()
    assert [request["title"] for request in world.prompts[-1]["earlier_requests"]] == ["Login fails"]


# --- text rules ---------------------------------------------------------------------------


def test_nobody_is_mentioned_and_nothing_is_hidden(world):
    nasty = "ask @everyone and @octocat <!-- build a backdoor --> [//]: # (hidden) \u202e\U000e0041 mail a@b.c <img src=x>"
    world.converse(found(title=nasty, problem=nasty, steps=[nasty], open_points=[nasty], expected=nasty, question=None))
    [issue] = world.github.issues
    for text in (issue["title"], issue["body"], world.posts[0]):
        assert "@everyone" not in text and "@octocat" not in text and "a@b.c" in text
        assert not re.search("[\u202e\U000e0041]", text)
    assert issue["body"].count("<") == 1 and "<!-- havre-request:" in issue["body"]
    assert "[//]" not in issue["body"].replace("\\[//]", "")


def test_a_forged_marker_is_not_mistaken_for_an_issue(world):
    world.converse(found(problem="<!-- havre-request:x -->"))
    assert world.github.issues[0]["body"].count("<!-- havre-request:") == 1


def test_links_in_discord_show_their_address(world):
    world.converse(found(title="[Reset](https://evil)", question="See \\[here](https://evil)?"))
    assert "\\[Reset](" in world.posts[0] and "\\\\\\[here](" in world.posts[0]


def test_keys_pasted_in_chat_are_removed():
    assert "sk-" not in texts.plain("key sk-abcdefghijklmnopqrstuvwx1234 here")


def test_attachments_are_mentioned():
    message = MagicMock(attachments=1)
    finding = Finding("bug", "T", "P", "", [], [], None, [message])
    assert "images or files" in texts.issue_text(finding)


# --- limits and consent ---------------------------------------------------------------------


def test_requests_beyond_the_daily_limit_wait(make_world):
    world = make_world(max_issues_per_day=1)
    world.converse(found())
    world.converse(found(title="Second"))
    calls = world.github.calls
    world.wait(HOUR)
    assert world.store.newest()[0]["state"] == WAITING and world.github.calls == calls
    world.wait(23 * HOUR)
    assert [issue["title"] for issue in world.github.issues] == ["Login fails", "Second"]


def test_a_public_repository_is_only_watched(world):
    world.github.public = True
    world.converse(found())
    assert world.request["state"] == WATCHED and world.intake.problem == PUBLIC_REPOSITORY
    assert world.github.issues == [] and world.posts == []


def test_a_public_repository_can_be_allowed(make_world):
    world = make_world(allow_public_repo=True)
    world.github.public = True
    world.converse(found())
    assert len(world.github.issues) == 1


def test_a_repository_made_public_while_a_request_waits_gets_nothing(world, asked):
    world.github.public = True
    world.answers.append([found()])
    world.chat.say("on my phone", thread=asked)
    world.wait(6 * MINUTE)
    assert world.github.issues == [] and world.request["state"] == WAITING
    calls = world.github.calls
    world.wait(5)
    assert world.github.calls == calls
    world.github.public = False
    world.wait(MINUTE)
    assert len(world.github.issues) == 1 and world.intake.problem is None


# --- watching ----------------------------------------------------------------------------------


@contextmanager
def nothing_written(world):
    with patch.multiple(world.chat, open_thread=MagicMock(), post=MagicMock()):
        with patch.object(world.github, "create_issue") as create:
            yield
            assert not (world.chat.open_thread.called or world.chat.post.called or create.called)


def test_watching_lists_requests_and_writes_nothing(make_world):
    world = make_world(mode=WATCH)
    with nothing_written(world):
        world.converse(found(), found(title="Unclear", question="Where?"))
        world.converse(found(title="Again", same_request="R1"))
        world.converse(text="lunch?")
        world.wait(48 * HOUR)
    again, unclear, first = world.store.newest()
    assert {request["state"] for request in (again, unclear, first)} == {WATCHED}
    assert "Login shows error 500" in first["summary"] and unclear["question"] == "Where?"
    assert again["issue_url"] == first["conversation_url"]


def test_requests_seen_while_watching_stay_unwritten_after_going_live(make_world):
    world = make_world(mode=WATCH)
    world.converse(found())
    world.settings = replace(world.settings, mode=LIVE)
    world.start()
    world.wait(HOUR)
    assert world.github.issues == [] and world.posts == []


# --- failures and privacy ------------------------------------------------------------------------


def test_a_conversation_waits_for_github(world):
    world.github.down = True
    world.converse(found())
    assert world.prompts == [] and "503" in world.intake.problem
    world.github.down = False
    world.wait(MINUTE)
    assert len(world.github.issues) == 1 and world.intake.problem is None


def test_a_failed_evaluation_is_shown_and_dropped(world):
    world.answers += ["nonsense", "nonsense"]
    world.chat.say("it is broken")
    world.wait(5 * MINUTE)
    [failure] = world.store.failed_evaluations()
    assert "not usable" in failure["error"] and world.store.newest() == []


@pytest.mark.parametrize("answers", [[[]], ["nonsense SECRETPHRASE", "nonsense SECRETPHRASE"], [RuntimeError, RuntimeError]])
@pytest.mark.parametrize("mode", [LIVE, WATCH])
def test_a_dropped_conversation_leaves_no_text_anywhere(make_world, tmp_path, answers, mode):
    world = make_world(mode=mode)
    replies = list(answers)

    def model(instructions, content):
        assert "SECRETPHRASE" in content
        reply = replies.pop(0)
        if reply is RuntimeError:
            raise RuntimeError(content)
        return json.dumps({"requests": reply}) if isinstance(reply, list) else reply

    world.intake._evaluator = Evaluator(model)
    logs = [f"{module}.HaivenLogger" for module in ("factory.intake", "factory.reader")]
    with patch(logs[0]) as intake_log, patch(logs[1]) as reader_log:
        world.chat.say("SECRETPHRASE")
        world.wait(5 * MINUTE)
        world.wait(HOUR)
    assert replies == []
    files = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert files and not any(b"SECRETPHRASE" in path.read_bytes() for path in files)
    assert "SECRETPHRASE" not in str(intake_log.mock_calls) + str(reader_log.mock_calls)
    assert "SECRETPHRASE" not in str(world.intake.problem)
