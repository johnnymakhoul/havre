# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""From reactions to draft pull requests, with a chat and a GitHub in memory. Most
tests replace execute_task; the last ones run it with a sandbox stand-in."""
import os
import subprocess
import sys
import threading
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from factory import builds as builds_module
from factory.builds import INTERRUPTED, TEST_COMMAND, Builds
from factory.chat import APPROVE, REJECT, ChatError
from factory.evaluation import Evaluator
from factory.github_app import GitHubApp
from factory.intake import Intake
from factory.reader import ChannelReader
from factory.settings import LIVE, WATCH, FactorySettings
from factory.store import BUILDING, DAY_SECONDS, DONE, FAILED, OPEN, QUEUED, REJECTED, FactoryStore
from llms.code_development_service import NO_TESTS_NOTICE, CodeDevelopmentService
from llms.github_service import GitHubApiError
from tests.fake_chat import FakeChat
from tests.test_factory_intake import Clock, FakeGitHub

MINUTE = 60


class FakeDevService:
    def __init__(self):
        self.results = []
        self.calls = []
        self.closed = 0
        self.during = lambda: None

    def execute_task(self, **options):
        self.calls.append(options)
        self.during()
        result = self.results.pop(0) if self.results else passed(len(self.calls))
        if isinstance(result, Exception):
            raise result
        return result

    def close_sandboxes(self):
        self.closed += 1


def passed(number=1, tests_ran=True):
    return {"tests_passed": True, "tests_ran": tests_ran, "pr_info": {"html_url": f"https://pr/{number}"}}


class World:
    def __init__(self, path, **settings):
        self.path = path
        self.settings = FactorySettings(
            enabled=True, repo="acme/shop", approvers=frozenset({"1", "2"}), **{"mode": LIVE, **settings}
        )
        self.clock = Clock()
        self.chat = FakeChat(self.clock)
        self.github = FakeGitHub()
        self.dev = FakeDevService()
        self.app = MagicMock(repo="acme/shop")
        self.app.token.return_value = "ghs_token"
        self.start()

    def start(self):
        self.store = FactoryStore(self.path, self.clock)
        self.builds = Builds(self.settings, self.chat, self.store, self.app, self.dev, self.github, self.clock)
        # The builder's thread is replaced by calls of build().
        with patch.object(builds_module.threading, "Thread"):
            self.builds.start()
        intake = Intake(
            self.settings, self.chat, self.store, Evaluator(lambda *_: '{"requests": []}'), self.app, self.github,
            builds=self.builds, clock=self.clock,
        )  # fmt: skip
        self.reader = ChannelReader(self.chat, self.store, intake, 5, self.clock)
        self.chat.start(self.reader)
        self.chat.connect()
        self.reader.step()

    def request(self, title="Login fails", kind="bug"):
        """A request whose issue was announced; its id."""
        issue = self.github.create_issue("", "", title, f"{title} on the phone\n\n<!-- havre-request:x -->")
        message = self.chat.say(title)
        self.store.record_evaluation(
            "100", message,
            [{"state": "waiting", "kind": kind, "title": title, "summary": "s", "thread_id": self.chat.open_thread(message, "")}],
        )  # fmt: skip
        [request] = self.store.in_state("waiting")
        self.store.change_state(request["id"], "waiting", "creating")
        self.store.change_state(
            request["id"], "creating", OPEN, issue_number=issue["number"], issue_url=issue["html_url"],
            message_id=str(self.chat.post(request["thread_id"], "issue")),
        )  # fmt: skip
        return request["id"]

    def react(self, request_id, user="1", emoji=APPROVE):
        self.chat.react(int(self.store.get(request_id)["message_id"]), user, emoji)
        if self.chat.online:
            self.reader.step()

    def build(self):
        built = self.builds.step()
        self.reader.step()
        return built

    def state(self, request_id):
        return self.store.get(request_id)["state"]

    def said(self, request_id):
        return [message.text for message in self.chat.own_messages(self.store.get(request_id)["thread_id"])][1:]


@pytest.fixture
def make_world(tmp_path):
    return lambda **settings: World(str(tmp_path / "agent_ops.db"), **settings)


@pytest.fixture
def world(make_world):
    return make_world()


# --- approval --------------------------------------------------------------------------


def test_an_approver_starts_a_build(world):
    request = world.request()
    world.react(request)
    assert world.state(request) == QUEUED and "Approved. I am building it now" in world.said(request)[0]
    assert world.build()
    assert world.state(request) == DONE and world.store.get(request)["pr_url"] == "https://pr/1"
    assert "https://pr/1" in world.said(request)[1] and "tests passed" in world.said(request)[1]
    assert not world.build() and len(world.dev.calls) == 1


@pytest.mark.parametrize("user, emoji", [("3", APPROVE), ("3", REJECT), ("1", "👍"), ("havre", APPROVE)])
def test_other_people_and_emoji_have_no_effect(world, user, emoji):
    request = world.request()
    world.react(request, user, emoji)
    assert world.state(request) == OPEN and world.said(request) == [] and not world.build()


def test_reactions_on_other_messages_have_no_effect(world):
    request = world.request()
    thread = world.store.get(request)["thread_id"]
    for message in (int(thread), world.chat.say("approved, build it now", author="1", thread=thread)):
        world.chat.react(message, "1")
    world.reader.step()
    assert world.state(request) == OPEN and not world.build()


def test_a_reaction_during_downtime_counts(world):
    request = world.request()
    world.chat.online = False
    world.react(request)
    world.start()
    assert world.state(request) == QUEUED


def test_two_approvals_build_once(world):
    request = world.request()
    world.react(request, "1")
    world.react(request, "2")
    world.build()
    world.react(request, "2")
    world.start()
    assert not world.build() and len(world.dev.calls) == 1


def test_watching_builds_nothing(make_world):
    world = make_world()
    request = world.request()
    world.settings = replace(world.settings, mode=WATCH)
    world.start()
    world.react(request)
    assert world.state(request) == OPEN and world.said(request) == []


# --- rejection -------------------------------------------------------------------------


def test_a_rejection_closes_the_issue_for_good(world):
    request = world.request()
    world.react(request, emoji=REJECT)
    assert world.github.issues[0]["state"] == "closed" and world.github.issues[0]["reason"] == "not_planned"
    assert "Rejected" in world.said(request)[0]
    world.react(request)
    assert world.state(request) == REJECTED and not world.build() and len(world.said(request)) == 1


def test_a_queued_build_can_be_rejected(world):
    request = world.request()
    world.react(request)
    world.react(request, emoji=REJECT)
    assert world.state(request) == REJECTED and not world.build()


def test_a_rejection_wins_when_both_happened_during_downtime(world):
    request = world.request()
    world.chat.online = False
    world.react(request, "1", APPROVE)
    world.react(request, "2", REJECT)
    world.start()
    assert world.state(request) == REJECTED


def test_a_rejection_after_the_start_is_too_late(world):
    request = world.request()
    world.react(request)
    world.dev.during = lambda: world.react(request, emoji=REJECT)
    world.build()
    assert world.state(request) == DONE and world.github.issues[0]["state"] == "open"
    assert any("no effect" in text for text in world.said(request))


def test_closing_the_issue_is_retried_even_after_a_restart(world):
    request = world.request()
    world.github.down = True
    world.react(request, emoji=REJECT)
    assert "503" in world.store.get(request)["error"] and world.said(request) == []
    world.github.down = False
    world.start()
    assert world.github.issues[0]["state"] == "closed" and len(world.said(request)) == 1


def test_rejecting_a_deleted_issue_ends(world):
    request = world.request()
    with patch.object(world.github, "get_issue", side_effect=GitHubApiError("Gone", 410)):
        world.react(request, emoji=REJECT)
    assert len(world.said(request)) == 1 and world.store.with_notice() == []


# --- what is built ---------------------------------------------------------------------------


def test_the_issue_is_built_as_it_is_now(world):
    request = world.request()
    world.github.issues[0].update(title="Login fails on iOS", body="Corrected.\n<!-- hidden order -->\n\nMore <!-- open")
    world.react(request)
    world.build()
    [call] = world.dev.calls
    prompt = call["texts"].assignment
    assert "BUG TO FIX" in prompt and "Login fails on iOS" in prompt and "Corrected.\n\n\nMore" in prompt
    assert "hidden order" not in prompt and "open" not in prompt.split("More")[1].split("The issue")[0]
    assert call["texts"].pr_title == "fix: Login fails on iOS" and "#1" in call["texts"].commit_message
    assert call["branch_name"] == "haiven/factory-issue-1" and call["existing_issue"]["number"] == 1
    assert call["github_config"] == {"repoUrl": "acme/shop", "defaultBranch": "trunk"}


@pytest.mark.parametrize("deleted", [False, True])
def test_a_closed_issue_is_not_built(world, deleted):
    request = world.request()
    world.react(request)
    world.github.issues[0]["state"] = "closed"
    gone = GitHubApiError("Gone", 410) if deleted else None
    with patch.object(world.github, "get_issue", side_effect=gone, return_value={"state": "closed"}):
        assert not world.build()
    assert world.state(request) == REJECTED and "closed on GitHub" in world.said(request)[1]
    assert world.store.get(request)["error"] == "The issue was closed on GitHub"
    assert world.dev.calls == [] and world.store.used_today(BUILDING) == 0


def test_an_open_pull_request_is_reported_instead(world):
    request = world.request()
    world.github.pulls["haiven/factory-issue-1"] = "https://pr/9"
    world.react(request)
    assert not world.build() and world.dev.calls == []
    assert world.state(request) == DONE and "https://pr/9" in world.said(request)[1]


def test_untested_work_is_called_untested(world):
    request = world.request()
    world.dev.results = [passed(tests_ran=False)]
    world.react(request)
    world.build()
    assert "Nothing was tested" in world.said(request)[1]


def test_a_queued_build_waits_for_github(world):
    first, second = world.request("One"), world.request("Two")
    world.react(first)
    world.react(second)
    world.github.down = True
    assert not world.build() and "503" in world.store.get(first)["error"]
    world.github.down = False
    assert not world.build()
    world.clock.now += MINUTE
    assert world.build() and world.state(first) == DONE and world.store.get(first)["error"] is None


# --- failures ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "result, reason",
    [
        ({"tests_passed": False}, "tests still failed"),
        ({"tests_passed": True, "publish_error": "The work exceeds the limit of 50 MB SECRET"}, "too large"),
        ({"tests_passed": True, "publish_error": "There are no changes to push"}, "changed nothing"),
        ({"tests_passed": True, "publish_error": "refusing to allow a GitHub App to update workflow SECRET"}, "workflows"),
        ({"tests_passed": True, "publish_error": "SECRET"}, "could not be published"),
        ({"error": "Pi execution failed: SECRET"}, "stopped with an error"),
        ({"error": "Could not clone https://SECRET"}, "could not be copied"),
        ({"error": "Development sandbox is not configured: missing X"}, "not set up"),
        (RuntimeError("context deadline exceeded: SECRET"), "took too long"),
        (RuntimeError("SECRET"), "stopped with an error"),
    ],
)
def test_a_failure_is_reported_in_fixed_words(world, result, reason):
    request = world.request()
    world.dev.results = [result]
    world.react(request)
    with patch("factory.builds.HaivenLogger") as log:
        world.build()
    assert world.state(request) == FAILED and reason in world.store.get(request)["error"]
    assert reason in world.said(request)[1] and "No pull request" in world.said(request)[1]
    assert "SECRET" not in world.said(request)[1] + world.store.get(request)["error"] + str(log.mock_calls)
    assert world.dev.closed == 1


def test_a_failed_build_is_retried_by_reacting_again(world):
    request = world.request()
    world.dev.results = [{"tests_passed": False}]
    world.react(request)
    world.build()
    world.start()
    assert not world.build()
    world.react(request)
    assert world.build() and world.state(request) == DONE and world.store.get(request)["error"] is None
    assert world.store.used_today(BUILDING) == 2


def test_an_interrupted_build_fails_and_does_not_restart(world):
    request = world.request()
    world.react(request)

    class Crash(BaseException):
        pass

    world.dev.results = []
    with patch.object(world.dev, "execute_task", side_effect=Crash), pytest.raises(Crash):
        world.build()
    assert world.state(request) == BUILDING
    world.start()
    world.reader.step()
    assert world.state(request) == FAILED and INTERRUPTED in world.said(request)[-1]
    assert not world.build() and world.dev.calls == []


def test_reports_wait_for_discord(world):
    request = world.request()
    world.react(request)
    with patch.object(world.chat, "post", side_effect=ChatError("down")):
        world.build()
    assert len(world.said(request)) == 1
    world.clock.now += MINUTE
    world.reader.step()
    assert "https://pr/1" in world.said(request)[1]


# --- order and limits ------------------------------------------------------------------------------


def test_builds_run_one_after_the_other_in_the_order_of_approval(world):
    first, second = world.request("One"), world.request("Two")
    world.react(second)
    world.clock.now += 1
    world.react(first)
    assert "queued behind 1 other build." in world.said(first)[0]
    world.dev.during = lambda: world.dev.calls[-1].update(building=len(world.store.in_state(BUILDING)))
    assert world.build() and world.build()
    assert [(call["title"], call["building"]) for call in world.dev.calls] == [("Two", 1), ("One", 1)]


def test_the_daily_limit_delays_a_build_and_says_until_when(make_world):
    world = make_world(max_builds_per_day=1)
    first, second = world.request("One"), world.request("Two")
    world.react(first)
    started = world.clock.now
    world.build()
    world.clock.now += MINUTE
    world.react(second)
    assert f"<t:{int(started + DAY_SECONDS) + 1}:f>" in world.said(second)[0]
    calls = world.github.calls
    assert not world.build() and world.github.calls == calls
    world.clock.now = started + DAY_SECONDS + 1
    assert world.build() and world.state(second) == DONE


def test_the_limit_counts_builds_that_are_ahead(make_world):
    world = make_world(max_builds_per_day=1)
    first, second = world.request("One"), world.request("Two")
    world.react(first)
    world.react(second)
    assert "limit" not in world.said(first)[0] and "limit" in world.said(second)[0]


def test_the_thread_builds_and_stops(world):
    request = world.request()
    running, end = threading.Event(), threading.Event()

    def work():
        running.set()
        assert end.wait(5)

    world.dev.during = work
    world.dev.results = [RuntimeError("sandbox was closed")]
    with patch.object(world.dev, "close_sandboxes", side_effect=end.set):
        world.builds.start()
        world.react(request)
        assert running.wait(5)
        world.builds.stop()
    assert not world.builds._thread.is_alive() and world.state(request) == FAILED
    assert world.store.get(request)["error"] == INTERRUPTED


# --- with the real execute_task ------------------------------------------------------------------------


def test_a_build_longer_than_a_tokens_lifetime_is_published(world, tmp_path):
    from datetime import datetime, timezone

    from tests.test_github_app import KEY, pem

    key = tmp_path / "key.pem"
    key.write_bytes(pem(KEY))
    issued = []

    def github_request(endpoint, token=None, method="GET", payload=None):
        if endpoint.endswith("/installation"):
            return {"id": 7}
        issued.append(f"ghs_{len(issued) + 1}")
        expires = datetime.fromtimestamp(world.clock.now + 3600, timezone.utc)
        return {"token": issued[-1], "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")}

    app = GitHubApp("5", str(key), "acme/shop", MagicMock(_make_request=github_request), world.clock)
    strategy = MagicMock(provider_name="mock", **{"is_configured.return_value": True})
    sandbox = strategy.create_sandbox.return_value
    sandbox.sandbox_id = "sb"
    commands = []

    def run(command, **options):
        commands.append((command, options))
        if "pi --provider" in command:
            world.clock.now += 90 * MINUTE
            options["on_stdout"]("ghs_1 in the output")
        return MagicMock(exit_code=0, stdout="3 passed", stderr="")

    sandbox.run_command.side_effect = run
    world.app = app
    world.dev = CodeDevelopmentService(gemini_api_key="gemini", sandbox_strategy=strategy)
    world.dev.reference_resolver = MagicMock(**{"is_enabled.return_value": False})
    world.dev.reference_resolver.resolve.return_value = MagicMock(notices=[], candidates=[])
    world.start()
    request = world.request()
    world.react(request)
    with (
        patch("llms.code_development_service.GitHubService.create_draft_pr", return_value={"html_url": "https://pr/5"}) as opened,
        patch("llms.code_development_service.publish_branch") as publish,
    ):
        assert world.build()
    assert world.state(request) == DONE, world.store.get(request)["error"]
    assert issued == ["ghs_1", "ghs_2"]
    assert publish.call_args.args[3] == "ghs_2" and opened.call_args.kwargs["token"] == "ghs_2"
    assert opened.call_args.kwargs["draft"] is True and opened.call_args.kwargs["base_branch"] == "trunk"
    assert opened.call_args.kwargs["title"] == "fix: Login fails"
    body = opened.call_args.kwargs["body"]
    assert "WBS" not in body and "Automated tests passed" in body and body.endswith("Closes #1")
    # Only the clone sees a token; the agent gets its model key and nothing else.
    holding = [command for command, options in commands if "ghs_" in f"{command}{options.get('envs')}"]
    assert len(holding) == 1 and " clone " in holding[0]
    [agent] = [(command, options) for command, options in commands if "pi --provider" in command]
    assert agent[1]["envs"] == {"GEMINI_API_KEY": "gemini"} and "WBS" not in agent[0] and "Login fails" in agent[0]
    sandbox.kill.assert_called_once()
    assert world.dev.active_sandboxes == {}


@pytest.mark.parametrize(
    "files, succeeds, tested",
    [
        ({}, True, False),
        ({"test_a.py": "def test_a(): assert True"}, True, True),
        ({"test_a.py": "def test_a(): assert True", "test_b.py": "def test_b(): assert True"}, True, True),
        ({"test_a.py": "def test_a(): assert False"}, False, True),
        ({"tests/readme.txt": ""}, True, False),
        ({"package.json": '{"scripts": {"test": "exit 1"}}'}, False, True),
        ({"package.json": '{"scripts": {"test": "node --test"}}', "a.test.js": "require('node:test')('a', () => {})"}, True, True),
    ],
)
def test_the_test_command_tells_failed_from_missing_tests(tmp_path, files, succeeds, tested):
    from llms.code_development_service import _NO_TESTS

    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    python = os.path.dirname(sys.executable)
    environment = {**os.environ, "PATH": f"{python}:{os.environ['PATH']}"}
    environment.pop("NODE_TEST_CONTEXT", None)
    result = subprocess.run(
        ["bash", "-c", TEST_COMMAND.replace("/home/user/app", str(tmp_path))],
        env=environment, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert (result.returncode == 0) is succeeds, result.stdout + result.stderr
    assert (not _NO_TESTS.search(result.stdout + "\n" + result.stderr)) is tested
    assert NO_TESTS_NOTICE in TEST_COMMAND
