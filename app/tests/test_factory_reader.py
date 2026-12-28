# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import subprocess
import sys
from unittest.mock import patch

import pytest

from factory.chat import APPROVE, Reaction
from factory.conversations import MAX_MESSAGES, Conversations
from factory.reader import ChannelReader, ChatHandler, TryLater
from factory.store import ASKING, CREATING, OPEN, WAITING, FactoryStore
from tests.fake_chat import CHANNEL, FakeChat

MINUTE = 60
HOUR = 60 * MINUTE


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Handler(ChatHandler):
    """Records what it is told; answers each conversation with these requests."""

    def __init__(self):
        self.store = None
        self.evaluated, self.replies, self.reactions, self.requests = [], [], [], []
        self.error = None
        self.worked = 0

    def evaluate(self, conversation):
        if self.error:
            raise self.error
        self.evaluated.append((conversation.id, [message.text for message in conversation.messages]))
        self.store.record_evaluation(conversation.id, conversation.last_message_id, self.requests)

    def reply(self, thread_id):
        self.replies.append(thread_id)

    def reaction(self, reaction):
        self.reactions.append(reaction)

    def work(self):
        self.worked += 1


class World:
    def __init__(self, path):
        self.path = path
        self.clock = Clock()
        self.chat = FakeChat(self.clock)
        self.handler = Handler()
        self.start()

    def start(self):
        """A server start: nothing but the store's file and the chat remains."""
        self.store = self.handler.store = FactoryStore(self.path, self.clock)
        self.reader = ChannelReader(self.chat, self.store, self.handler, 5, self.clock)
        self.chat.start(self.reader)

    def connect(self):
        self.chat.connect()
        self.reader.step()

    def crash(self):
        self.chat.online = False
        self.reader = None

    def wait(self, seconds):
        self.clock.now += seconds
        if self.reader:
            self.reader.step()

    def say(self, *texts, **options):
        ids = []
        for text in texts:
            ids.append(self.chat.say(text, **options))
            self.wait(10)
        return ids[-1]

    @property
    def evaluated(self):
        return self.handler.evaluated

    def request(self, state=WAITING, **fields):
        details = {"state": state, "kind": "bug", "title": "T", "summary": "S", **fields}
        self._requests = getattr(self, "_requests", 0) + 1
        [request_id] = self.store.record_evaluation("elsewhere", self._requests, [details])
        return request_id


@pytest.fixture
def world(tmp_path):
    created = World(str(tmp_path / "agent_ops.db"))
    created.connect()
    return created


# --- grouping -------------------------------------------------------------------


def test_messages_are_evaluated_together_once_the_channel_is_quiet(world):
    world.say("a", "b", "c", "d", "e", "f")
    world.wait(4 * MINUTE)
    assert world.evaluated == []
    world.wait(MINUTE)
    assert world.evaluated == [(CHANNEL, ["a", "b", "c", "d", "e", "f"])]
    world.wait(HOUR)
    assert len(world.evaluated) == 1


def test_a_pause_separates_conversations_in_the_channel(world):
    world.say("a")
    world.wait(6 * MINUTE)
    world.say("b")
    world.wait(6 * MINUTE)
    assert world.evaluated == [(CHANNEL, ["a"]), (CHANNEL, ["b"])]


def test_continuous_talk_is_evaluated_after_thirty_minutes(world):
    for number in range(16):
        world.chat.say(str(number))
        world.wait(2 * MINUTE)
    [(_, messages)] = world.evaluated
    assert messages == [str(number) for number in range(15)]


def test_continuous_talk_is_evaluated_after_fifty_messages(world):
    for number in range(MAX_MESSAGES + 1):
        world.chat.say(str(number))
    world.wait(1)
    [(_, messages)] = world.evaluated
    assert len(messages) == MAX_MESSAGES
    world.wait(5 * MINUTE)
    assert world.evaluated[1] == (CHANNEL, ["50"])


def test_an_edited_message_is_read_in_its_latest_form(world):
    first = world.say("it crashs", "really")
    world.chat.edit(first, "never mind")
    world.wait(5 * MINUTE)
    assert world.evaluated == [(CHANNEL, ["it crashs", "never mind"])]


def test_a_deleted_message_is_not_read(world):
    world.say("a")
    secret = world.say("secret")
    world.chat.delete(secret)
    world.wait(5 * MINUTE)
    assert world.evaluated == [(CHANNEL, ["a"])]


def test_a_conversation_deleted_completely_is_not_evaluated(world):
    secret = world.say("secret")
    world.chat.delete(secret)
    world.wait(5 * MINUTE)
    assert world.evaluated == []
    assert world.store.covered_until(CHANNEL) == secret


def test_a_thread_and_the_channel_are_separate_conversations(world):
    world.say("in the channel")
    world.say("in the thread", thread=7)
    world.wait(5 * MINUTE)
    assert sorted(world.evaluated) == [(CHANNEL, ["in the channel"]), ("7", ["in the thread"])]


def test_a_thread_without_a_request_is_evaluated_again_as_a_whole(world):
    world.say("a", thread=7)
    world.wait(HOUR)
    world.say("b", thread=7)
    world.wait(5 * MINUTE)
    assert world.evaluated == [("7", ["a"]), ("7", ["a", "b"])]


def test_later_messages_in_a_requests_thread_are_replies(world):
    world.handler.requests = [{"state": ASKING, "kind": "bug", "title": "T", "summary": "S", "thread_id": "7"}]
    world.say("a", thread=7)
    world.wait(5 * MINUTE)
    world.say("the answer", thread=7)
    world.wait(HOUR)
    assert len(world.evaluated) == 1 and world.handler.replies == ["7"]


def test_grouping_counts_a_repeated_message_once():
    conversations = Conversations(CHANNEL, 300)
    conversations.add(CHANNEL, 5, 0)
    conversations.add(CHANNEL, 5, 100)
    [span] = conversations.due(300)
    assert (span.first_id, span.last_id, span.count) == (5, 5, 1)


# --- reactions -------------------------------------------------------------------


def test_reactions_are_passed_on(world):
    world.chat.react(900, "ann")
    world.reader.step()
    assert world.handler.reactions == [Reaction(900, "ann", APPROVE)]


@pytest.fixture
def open_request(world):
    """A request with Havre's message in a thread; that message's id."""
    thread = world.chat.open_thread(world.chat.id_at(world.clock()), "T")
    message = world.chat.post(thread, "React to approve")
    request_id = world.request(thread_id=thread)
    world.store.change_state(request_id, WAITING, CREATING)
    world.store.change_state(request_id, CREATING, OPEN, message_id=message)
    return message


def test_a_reaction_during_downtime_is_found(world, open_request):
    world.crash()
    world.chat.react(open_request, "ann")
    world.start()
    world.connect()
    assert world.handler.reactions == [Reaction(open_request, "ann", APPROVE)]


def test_a_deleted_thread_does_not_stop_catching_up(world, open_request):
    world.crash()
    world.chat.conversations.popitem()
    world.say("a bug")
    world.start()
    world.connect()
    world.wait(5 * MINUTE)
    assert world.evaluated == [(CHANNEL, ["a bug"])]


# --- catching up --------------------------------------------------------------------


def test_on_the_first_start_earlier_messages_are_ignored(tmp_path):
    world = World(str(tmp_path / "new.db"))
    world.say("old")
    world.say("old in a thread", thread=7)
    world.connect()
    world.wait(HOUR)
    assert world.evaluated == []
    world.say("new")
    world.say("new in the thread", thread=7)
    world.wait(5 * MINUTE)
    assert sorted(world.evaluated) == [(CHANNEL, ["new"]), ("7", ["new in the thread"])]


def test_a_conversation_during_an_hours_outage_is_evaluated_once(world):
    world.crash()
    world.say("it crashes", "on login")
    world.say("in a thread", thread=7)
    world.wait(HOUR)
    world.start()
    world.connect()
    assert sorted(world.evaluated) == [(CHANNEL, ["it crashes", "on login"]), ("7", ["in a thread"])]
    world.crash()
    world.start()
    world.connect()
    world.wait(HOUR)
    assert len(world.evaluated) == 2


def test_after_two_days_only_the_last_day_is_read(world):
    world.crash()
    world.say("first day")
    world.wait(30 * HOUR)
    world.say("second day")
    world.wait(18 * HOUR)
    world.start()
    world.connect()
    assert world.evaluated == [(CHANNEL, ["second day"])]


def test_an_evaluated_conversation_is_not_evaluated_again(world):
    world.say("done")
    world.wait(5 * MINUTE)
    world.say("cut off")
    world.crash()
    world.wait(HOUR)
    world.start()
    world.connect()
    assert world.evaluated == [(CHANNEL, ["done"]), (CHANNEL, ["cut off"])]


def test_conversations_missed_during_an_outage_stay_separate(world):
    world.crash()
    world.say("a")
    world.wait(HOUR)
    world.say("b")
    world.wait(HOUR)
    world.start()
    world.connect()
    assert world.evaluated == [(CHANNEL, ["a"]), (CHANNEL, ["b"])]


def test_a_lost_connection_neither_loses_nor_repeats_messages(world):
    before = world.say("before", "deleted while away")
    world.chat.online = False
    world.chat.delete(before)
    world.say("during")
    world.connect()
    world.say("after")
    world.wait(5 * MINUTE)
    assert world.evaluated == [(CHANNEL, ["before", "during", "after"])]


def test_nothing_is_evaluated_until_catching_up_worked(world):
    world.chat.online = False
    covered = world.store.covered_until(CHANNEL)
    world.say("missed")
    world.chat.broken = True
    world.connect()
    world.say("later")
    world.wait(10 * MINUTE)
    assert world.evaluated == [] and world.store.covered_until(CHANNEL) == covered
    world.chat.broken = False
    world.wait(MINUTE)
    assert [text for _, texts in world.evaluated for text in texts] == ["missed", "later"]


def test_unanswered_questions_are_looked_at_again(world):
    world.request(ASKING, thread_id="7")
    world.crash()
    world.start()
    world.connect()
    assert world.handler.replies == ["7"]


# --- failures ------------------------------------------------------------------------


def test_a_conversation_that_cannot_be_read_is_tried_again_in_order(world):
    world.say("a")
    world.chat.broken = True
    world.wait(5 * MINUTE)
    world.say("b")
    world.wait(5 * MINUTE)
    assert world.evaluated == []
    world.chat.broken = False
    world.wait(MINUTE)
    assert world.evaluated == [(CHANNEL, ["a"]), (CHANNEL, ["b"])]


def test_a_failing_evaluation_is_recorded_without_its_text(world):
    world.handler.error = ValueError("the secret text")
    world.say("the secret text")
    with patch("factory.reader.HaivenLogger") as logger:
        world.wait(5 * MINUTE)
    [failure] = world.store.failed_evaluations()
    assert failure["error"] == "Internal error (ValueError)"
    assert "ValueError" in str(logger.mock_calls) and "secret" not in str(logger.mock_calls)
    world.handler.error = None
    world.say("next")
    world.wait(5 * MINUTE)
    assert world.evaluated == [(CHANNEL, ["next"])]


def test_a_conversation_waits_when_the_handler_says_so(world):
    world.handler.error = TryLater("GitHub is down")
    world.say("a")
    world.wait(5 * MINUTE)
    assert world.evaluated == [] and world.store.failed_evaluations() == []
    world.handler.error = None
    world.wait(MINUTE)
    assert world.evaluated == [(CHANNEL, ["a"])]


def test_unfinished_work_is_continued_only_once_caught_up(world):
    before = world.handler.worked
    world.wait(1)
    assert world.handler.worked == before + 1
    world.chat.broken = True
    world.connect()
    assert world.handler.worked == before + 1


def test_the_worker_starts_and_stops(world):
    world.reader.start()
    thread = world.reader._thread
    world.chat.react(900, "ann")
    world.reader.stop()
    assert not thread.is_alive()


def test_reading_needs_no_discord_library():
    code = "import sys, factory.reader, tests.fake_chat; sys.exit('discord' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
