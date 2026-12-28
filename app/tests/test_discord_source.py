# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Discord connection with the library's real objects; only its network
calls are replaced, by a small Discord in memory."""
import asyncio
import threading
import time
from unittest.mock import MagicMock, patch

import discord
import pytest

from factory import discord_source
from factory.chat import APPROVE, REJECT, ChatError, ChatListener, ChatNotFound, Reaction
from factory.discord_source import DiscordSource, FactoryClient

GUILD, CHANNEL, OTHER, THREAD, PRIVATE_THREAD, BOT = 1, 100, 200, 300, 400, 999
TEXT = 0
VIEW, SEND, HISTORY, REACT, PUBLIC_THREADS, IN_THREADS = 1 << 10, 1 << 11, 1 << 16, 1 << 6, 1 << 35, 1 << 38
READ_ONLY = VIEW | HISTORY
ALL = READ_ONLY | SEND | REACT | PUBLIC_THREADS | IN_THREADS


def http_error(kind, status, code=0):
    return kind(MagicMock(status=status, reason="x"), {"code": code, "message": "secret text"})


class FakeDiscord:
    def __init__(self):
        self.permissions = ALL
        self.channel_type = TEXT
        self.messages = {CHANNEL: [], OTHER: [], THREAD: [], PRIVATE_THREAD: []}
        self.threads = {THREAD: (CHANNEL, 11), PRIVATE_THREAD: (CHANNEL, 12)}
        self.reaction_users = {}
        self.sent = []
        self.created = []
        self.failure = None
        self.login_error = None
        self.connect_error = None
        self.logins = 0
        self.client = None

    def message(self, message_id, channel=CHANNEL, text=None, author=5, **fields):
        data = {
            "id": str(message_id), "channel_id": str(channel), "guild_id": str(GUILD), "type": 0,
            "author": {"id": str(author), "username": "u", "discriminator": "0", "avatar": None, **fields.pop("author_data", {})},
            "content": text if text is not None else f"m{message_id}", "timestamp": "2026-12-01T00:00:00+00:00",
            "edited_timestamp": None, "tts": False, "mention_everyone": False, "mentions": [], "mention_roles": [],
            "attachments": [], "embeds": [], "pinned": False, **fields,
        }  # fmt: skip
        self.messages.setdefault(channel, []).append(data)
        return data

    def thread(self, thread_id):
        parent, kind = self.threads[thread_id]
        messages = self.messages[thread_id]
        return {
            "id": str(thread_id), "guild_id": str(GUILD), "parent_id": str(parent), "owner_id": "5", "name": "t",
            "type": kind, "last_message_id": messages[-1]["id"] if messages else None, "message_count": 0, "member_count": 1,
            "rate_limit_per_user": 0,
            "thread_metadata": {"archived": False, "auto_archive_duration": 60, "archive_timestamp": "2026-12-01T00:00:00+00:00"},
        }  # fmt: skip

    def guild(self):
        def channel(channel_id, kind):
            return {"id": str(channel_id), "type": kind, "name": "c", "position": 0, "permission_overwrites": [],
                    "parent_id": None, "bitrate": 64000, "user_limit": 0}  # fmt: skip

        return {
            "id": str(GUILD), "name": "g", "owner_id": "5", "member_count": 2,
            "roles": [{"id": str(GUILD), "name": "@everyone", "permissions": str(self.permissions), "position": 0,
                       "color": 0, "colors": {"primary_color": 0}, "hoist": False, "managed": False, "mentionable": False}],
            "members": [{"user": {"id": str(BOT), "username": "havre", "discriminator": "0", "avatar": None, "bot": True},
                         "roles": [], "joined_at": "2026-12-01T00:00:00+00:00", "deaf": False, "mute": False, "flags": 0}],
            "channels": [channel(CHANNEL, self.channel_type), channel(OTHER, TEXT)],
        }  # fmt: skip

    # --- the library's HTTP calls ---

    def _fail(self):
        if self.failure:
            raise self.failure

    async def logs_from(self, channel_id, limit, before=None, after=None, around=None):
        self._fail()
        found = sorted(self.messages[channel_id], key=lambda message: int(message["id"]))
        if after is not None:
            return [m for m in found if int(m["id"]) > after][:limit][::-1]
        return [m for m in found if before is None or int(m["id"]) < before][-limit:][::-1]

    async def get_channel(self, channel_id):
        self._fail()
        if channel_id not in self.threads:
            raise http_error(discord.NotFound, 404, 10003)
        return self.thread(channel_id)

    async def get_active_threads(self, guild_id):
        self._fail()
        return {"threads": [self.thread(thread) for thread in self.threads], "members": []}

    async def get_message(self, channel_id, message_id):
        self._fail()
        found = [message for message in self.messages[channel_id] if message["id"] == str(message_id)]
        if not found:
            raise http_error(discord.NotFound, 404, 10008)
        return found[0]

    async def get_reaction_users(self, channel_id, message_id, emoji, limit, after=None, type=None):
        return [
            {"id": str(user), "username": "u", "discriminator": "0", "avatar": None}
            for user in self.reaction_users[emoji] if after is None or user > after
        ]  # fmt: skip

    async def start_thread_with_message(self, channel_id, message_id, *, name, auto_archive_duration, **_):
        self._fail()
        if message_id in self.threads:
            raise http_error(discord.HTTPException, 400, 160004)
        self.created.append((channel_id, message_id, name, auto_archive_duration))
        self.threads[message_id] = (CHANNEL, 11)
        self.messages[message_id] = []
        return self.thread(message_id)

    async def send_message(self, channel_id, *, params):
        self._fail()
        self.sent.append((channel_id, params.payload))
        return self.message(5000 + len(self.sent), channel_id, params.payload["content"], author=BOT)


@pytest.fixture
def fake():
    return FakeDiscord()


@pytest.fixture
def log(caplog):
    """Everything logged: by Havre, and by the library."""
    with patch("factory.discord_source.HaivenLogger") as logger:
        yield lambda: f"{logger.mock_calls} {caplog.text}"


class Listener(ChatListener):
    def __init__(self):
        self.connections = threading.Semaphore(0)
        self.messages, self.reactions = [], []

    def on_connected(self):
        self.connections.release()

    def on_message(self, conversation_id, message_id):
        self.messages.append((conversation_id, message_id))

    def on_reaction(self, reaction):
        self.reactions.append(reaction)


@pytest.fixture
def make_source(fake, monkeypatch):
    monkeypatch.setattr(discord_source, "RETRY_SECONDS", 0.01)
    sources = []

    class OfflineClient(FactoryClient):
        async def login(self, token):
            fake.logins += 1
            if fake.login_error:
                raise fake.login_error
            state = self._connection
            state.user = discord.ClientUser(state=state, data={"id": str(BOT), "username": "h", "discriminator": "0", "avatar": None})
            for name in (
                "logs_from", "get_channel", "get_active_threads", "get_message", "get_reaction_users",
                "start_thread_with_message", "send_message",
            ):  # fmt: skip
                setattr(self.http, name, getattr(fake, name))

        async def connect(self, *, reconnect=True):
            if fake.connect_error:
                raise fake.connect_error
            self.ended = asyncio.Event()
            self._connection._add_guild_from_data(fake.guild())
            fake.client = self
            self.dispatch("ready")
            await self.ended.wait()

        async def close(self):
            if getattr(self, "ended", None):
                self.ended.set()
            await super().close()

    def make(may_write=True):
        source = DiscordSource("bot-secret", str(CHANNEL), may_write, OfflineClient)
        source.listener = Listener()
        sources.append(source)
        source.start(source.listener)
        return source

    yield make
    for source in sources:
        source.stop()
        assert not source._thread.is_alive()


@pytest.fixture
def source(make_source):
    created = make_source()
    assert created.listener.connections.acquire(timeout=5)
    return created


def wait_for(condition):
    deadline = time.time() + 5
    while not condition():
        assert time.time() < deadline, "waited too long"
        time.sleep(0.005)


def receive(source, fake, *events):
    """Deliver gateway events, and wait until all were handled."""

    async def deliver():
        for name, data in events:
            getattr(fake.client._connection, f"parse_{name}")(data)
        for _ in range(20):
            await asyncio.sleep(0)

    asyncio.run_coroutine_threadsafe(deliver(), source._loop).result(5)


# --- connecting ------------------------------------------------------------------


def test_only_the_needed_events_are_requested_and_no_messages_kept(source, fake):
    enabled = {name for name, value in fake.client.intents if value}
    assert enabled == {"guilds", "guild_messages", "guild_reactions", "message_content"}
    assert fake.client._connection._messages is None
    assert source.status().connected


def test_a_missing_message_content_intent_is_explained(make_source, fake):
    fake.connect_error = discord.PrivilegedIntentsRequired(None)
    source = make_source()
    wait_for(lambda: source.status().problem)
    assert "Message Content Intent" in source.status().problem
    source._thread.join(5)
    assert not source._thread.is_alive() and fake.logins == 1


def test_a_rejected_token_is_explained_without_showing_it(make_source, fake, log):
    fake.login_error = discord.LoginFailure("bot-secret")
    source = make_source()
    wait_for(lambda: source.status().problem)
    source._thread.join(5)
    assert "DISCORD_BOT_TOKEN" in source.status().problem and fake.logins == 1
    assert "bot-secret" not in source.status().problem + log()


@pytest.mark.parametrize("error", [OSError("x"), http_error(discord.HTTPException, 500), KeyError("unexpected")])
def test_a_failed_connection_is_logged_and_tried_again(make_source, fake, log, error):
    fake.login_error = error
    source = make_source()
    wait_for(lambda: fake.logins >= 3)
    assert source.status().problem is None and not source.status().connected
    assert f"({type(error).__name__}); trying again" in log()
    fake.login_error = None
    assert source.listener.connections.acquire(timeout=5)


@pytest.mark.parametrize(
    "change, problem",
    [
        ({"permissions": VIEW}, "Read Message History"),
        ({"permissions": READ_ONLY}, "Create Public Threads"),
        ({"channel_type": 2}, "text channel"),
    ],
)
def test_an_unusable_channel_is_explained(make_source, fake, change, problem):
    vars(fake).update(change)
    source = make_source()
    wait_for(lambda: source.status().problem)
    assert problem in source.status().problem and not source.status().connected


def test_watching_needs_no_permission_to_write(make_source, fake):
    fake.permissions = READ_ONLY
    source = make_source(may_write=False)
    assert source.listener.connections.acquire(timeout=5)
    for write in (lambda: source.post(str(CHANNEL), "x"), lambda: source.open_thread(1, "x")):
        with pytest.raises(ChatError, match="only watching"):
            write()
    assert fake.sent == [] and fake.created == []


def test_interruptions_are_noticed(source, fake):
    fake.client.loop.call_soon_threadsafe(fake.client.dispatch, "disconnect")
    wait_for(lambda: not source.status().connected)
    with pytest.raises(ChatError, match="not connected"):
        source.history(str(CHANNEL), 0)
    fake.client.loop.call_soon_threadsafe(fake.client.dispatch, "ready")
    assert source.listener.connections.acquire(timeout=5)


def test_stopping_before_starting_is_harmless():
    DiscordSource("t", "1", True).stop()


# --- events ------------------------------------------------------------------------


def test_only_people_in_the_channel_and_its_public_threads_are_heard(source, fake):
    direct = fake.message(16, 555)
    del direct["guild_id"]
    receive(
        source, fake,
        ("message_create", fake.message(1)),
        ("message_create", fake.message(2, type=19)),
        ("message_create", fake.message(3, THREAD)),
        ("message_create", fake.message(10, OTHER)),
        ("message_create", fake.message(11, PRIVATE_THREAD)),
        ("message_create", fake.message(12, author_data={"bot": True})),
        ("message_create", fake.message(13, webhook_id="77")),
        ("message_create", fake.message(14, type=7)),
        ("message_create", fake.message(15, author=BOT, author_data={"bot": True})),
        ("message_create", direct),
    )  # fmt: skip
    wait_for(lambda: len(source.listener.messages) >= 3)
    assert sorted(source.listener.messages) == [("100", 1), ("100", 2), ("300", 3)]


def test_reactions_are_passed_on_except_havres_own(source, fake):
    def reaction(user, emoji=APPROVE):
        return {
            "user_id": str(user), "channel_id": str(THREAD), "message_id": "3", "guild_id": str(GUILD),
            "emoji": {"id": None, "name": emoji}, "type": 0, "burst": False,
        }  # fmt: skip

    receive(source, fake, *(("message_reaction_add", data) for data in [reaction(5), reaction(BOT), reaction(6, REJECT)]))
    assert source.listener.reactions == [Reaction(3, "5", APPROVE), Reaction(3, "6", REJECT)]


# --- reading ------------------------------------------------------------------------


def ids(messages):
    return [message.id for message in messages]


def test_history_is_complete_over_several_pages(source, fake):
    for number in range(1, 351):
        fake.message(number)
    assert ids(source.history(str(CHANNEL), 0)) == list(range(1, 351))
    assert ids(source.history(str(CHANNEL), 20, until=250)) == list(range(21, 251))
    assert ids(source.history(str(CHANNEL), 20, until=250, latest=3)) == [248, 249, 250]
    assert ids(source.history(str(CHANNEL), 248, until=250, latest=50)) == [249, 250]


def test_history_leaves_out_bots(source, fake):
    fake.message(1, text="hello", attachments=[{"id": "9", "filename": "f", "size": 1, "url": "u", "proxy_url": "u"}])
    fake.message(2, author_data={"bot": True})
    [message] = source.history(str(CHANNEL), 0)
    assert (message.text, message.author_id, message.attachments) == ("hello", "5", 1)
    assert message.url == f"https://discord.com/channels/{GUILD}/{CHANNEL}/1"


@pytest.mark.parametrize("conversation", [OTHER, PRIVATE_THREAD, 12345])
def test_other_places_cannot_be_read_or_written(source, fake, conversation):
    with pytest.raises(ChatNotFound):
        source.history(str(conversation), 0)
    with pytest.raises(ChatNotFound):
        source.post(str(conversation), "x")
    assert fake.sent == []


def test_active_threads_are_the_channels_public_ones(source, fake):
    fake.message(30, THREAD)
    assert source.active_threads() == {str(THREAD): 30}


def test_reactions_are_read_from_the_message(source, fake):
    def count(emoji):
        return {"emoji": {"id": None, "name": emoji}, "count": 2, "me": False, "me_burst": False, "burst_colors": [],
                "count_details": {"burst": 0, "normal": 2}}  # fmt: skip

    fake.message(3, THREAD, reactions=[count(APPROVE), count("🎉"), count(REJECT)])
    fake.reaction_users = {APPROVE: [5, BOT], REJECT: [6]}
    assert source.reactions(str(THREAD), 3) == [Reaction(3, "5", APPROVE), Reaction(3, "6", REJECT)]
    with pytest.raises(ChatNotFound):
        source.reactions(str(THREAD), 4)


def test_ids_grow_with_time(source):
    assert source.id_at(1_420_070_401) == 1000 << 22
    assert source.id_at(1_800_000_000) < source.id_at(1_800_000_001)


# --- writing -------------------------------------------------------------------------


def test_a_post_notifies_nobody_and_fits(source, fake):
    assert source.post(str(THREAD), "@everyone " + "x" * 3000) == 5001
    [(channel, payload)] = fake.sent
    assert channel == THREAD and len(payload["content"]) == 2000 and payload["content"].endswith("…")
    assert payload["allowed_mentions"] == {"parse": []}
    flags = discord.MessageFlags._from_value(payload["flags"])
    assert flags.suppress_notifications and flags.suppress_embeds


def test_a_thread_is_opened_once(source, fake):
    assert source.open_thread(42, "n" * 200) == "42"
    assert source.open_thread(42, "again") == "42"
    [(channel, message, name, archive)] = fake.created
    assert (channel, message, len(name), archive) == (CHANNEL, 42, 100, 10080)


def test_own_messages(source, fake):
    fake.message(3, THREAD)
    source.post(str(THREAD), "https://github.com/acme/shop/issues/7")
    assert [message.text for message in source.own_messages(str(THREAD))] == ["https://github.com/acme/shop/issues/7"]


# --- failures ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure, expected",
    [
        (http_error(discord.Forbidden, 403, 50001), ChatNotFound),
        (http_error(discord.DiscordServerError, 503), ChatError),
        (OSError("secret text"), ChatError),
    ],
)
def test_failures_are_chat_errors_without_details_from_discord(source, fake, failure, expected):
    fake.failure = failure
    with pytest.raises(ChatError) as error:
        source.history(str(CHANNEL), 0)
    assert type(error.value) is expected and "secret" not in str(error.value)


def test_a_call_that_hangs_is_given_up(source, fake, monkeypatch):
    monkeypatch.setattr(discord_source, "CALL_SECONDS", 0.05)

    async def hang(*args, **kwargs):
        await asyncio.sleep(60)

    with patch.object(fake.client.http, "logs_from", hang), pytest.raises(ChatError, match="too long"):
        source.history(str(CHANNEL), 0)


def test_a_failing_event_logs_no_text(source, fake, log):
    source.listener.on_message = MagicMock(side_effect=ValueError("secret text"))
    receive(source, fake, ("message_create", fake.message(1, text="secret text")))
    wait_for(lambda: source.listener.on_message.called)
    receive(source, fake)
    assert "on_message failed" in log() and "secret" not in log()
