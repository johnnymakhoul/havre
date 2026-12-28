# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Discord channel. The only file that knows discord.py: its event loop runs
in a thread of its own, and other threads hand it work and wait for the result."""
import asyncio
import threading
from datetime import datetime, timezone
from typing import Callable, Coroutine, Dict, List, Optional

import discord

from factory.chat import (
    APPROVE,
    REJECT,
    ChatError,
    ChatListener,
    ChatNotFound,
    ChatSource,
    Message,
    Reaction,
    Status,
)
from logger import HaivenLogger

MAX_POST_LENGTH = 2000
MAX_THREAD_NAME_LENGTH = 100
THREAD_ARCHIVE_MINUTES = 7 * 24 * 60
CALL_SECONDS = 120
RETRY_SECONDS = 30
_THREAD_ALREADY_EXISTS = 160004

_READING = {"view_channel": "View Channel", "read_message_history": "Read Message History"}
_WRITING = {
    "send_messages": "Send Messages",
    "send_messages_in_threads": "Send Messages in Threads",
    "create_public_threads": "Create Public Threads",
}


class FactoryClient(discord.Client):
    """Passes events on to the source."""

    def __init__(self, source: "DiscordSource"):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.guild_reactions = True
        intents.message_content = True
        super().__init__(
            intents=intents,
            # Keep no messages: the library would hold the text of the last thousand.
            max_messages=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self._source = source

    async def on_ready(self):
        await self._source._ready(self)

    async def on_resumed(self):
        # Discord replays what was missed, so there is nothing to catch up on.
        self._source._set_connected(True)

    async def on_disconnect(self):
        self._source._set_connected(False)

    async def on_message(self, message: discord.Message):
        await self._source._message(self, message)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        self._source._reaction(self, payload)

    async def on_error(self, event_method, *args, **kwargs):
        HaivenLogger.get().error(f"Factory: handling Discord's {event_method} failed")


class DiscordSource(ChatSource):
    def __init__(
        self,
        token: str,
        channel_id: str,
        may_write: bool,
        client_factory: Callable[["DiscordSource"], discord.Client] = FactoryClient,
    ):
        self._token = token
        self._channel_id = int(channel_id)
        self._may_write = may_write
        self._client_factory = client_factory
        self._listener: Optional[ChatListener] = None
        self._status = Status()
        self._client: Optional[discord.Client] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._started = threading.Event()

    @property
    def channel_id(self) -> str:
        return str(self._channel_id)

    def status(self) -> Status:
        return self._status

    def id_at(self, timestamp: float) -> int:
        return discord.utils.time_snowflake(datetime.fromtimestamp(timestamp, timezone.utc))

    # --- the connection -------------------------------------------------------------

    def start(self, listener: ChatListener) -> None:
        self._listener = listener
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="factory-discord", daemon=True)
        self._thread.start()
        self._started.wait(timeout=10)

    def stop(self) -> None:
        if not self._thread:
            return
        try:
            self._loop.call_soon_threadsafe(self._stopping.set)
        except RuntimeError:
            pass  # it has already ended
        self._thread.join(timeout=15)
        self._set_connected(False)

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stopping = asyncio.Event()
        self._started.set()
        stopping = asyncio.create_task(self._stopping.wait())
        while not stopping.done() and not self._status.problem:
            running = asyncio.create_task(self._connect())
            await asyncio.wait([running, stopping], return_when=asyncio.FIRST_COMPLETED)
            if stopping.done() and not running.done():
                running.cancel()
                await asyncio.wait([running])
            self._set_connected(False)
            if not self._status.problem:
                await asyncio.wait([stopping], timeout=RETRY_SECONDS)
        stopping.cancel()

    async def _connect(self) -> None:
        """Stay connected until something ends it for good. The library reconnects
        by itself after ordinary interruptions."""
        try:
            async with self._client_factory(self) as client:
                self._client = client
                await client.start(self._token)
        except discord.LoginFailure:
            self._give_up("Discord rejected DISCORD_BOT_TOKEN")
        except discord.PrivilegedIntentsRequired:
            self._give_up(
                "The bot's Message Content Intent is off: switch it on in the Discord developer portal, under Bot"
            )
        except Exception as error:
            HaivenLogger.get().error(f"Factory: the Discord connection ended ({type(error).__name__}); trying again")
        finally:
            self._client = None

    def _give_up(self, problem: str) -> None:
        self._status = Status(connected=False, problem=problem)
        HaivenLogger.get().error(f"Factory: {problem}")

    def _set_connected(self, connected: bool) -> None:
        self._status = Status(connected=connected and not self._status.problem, problem=self._status.problem)

    async def _ready(self, client: discord.Client) -> None:
        problem = await self._channel_problem(client)
        if problem:
            self._give_up(problem)
            await client.close()
            return
        self._set_connected(True)
        self._listener.on_connected()

    async def _channel_problem(self, client: discord.Client) -> Optional[str]:
        channel = client.get_channel(self._channel_id)
        if channel is None:
            return "The bot cannot see the channel in DISCORD_CHANNEL_ID: invite it to the server and the channel"
        if not isinstance(channel, discord.TextChannel):
            return "DISCORD_CHANNEL_ID must be a normal text channel"
        me = channel.guild.me or await channel.guild.fetch_member(client.user.id)
        granted = channel.permissions_for(me)
        needed = {**_READING, **(_WRITING if self._may_write else {})}
        missing = [label for name, label in needed.items() if not getattr(granted, name)]
        return f"The bot lacks permissions in the channel: {', '.join(missing)}" if missing else None

    # --- events, on Discord's thread --------------------------------------------------

    async def _message(self, client: discord.Client, message: discord.Message) -> None:
        if message.guild is None or not _by_a_person(message):
            return
        channel = message.channel
        if isinstance(channel, discord.PartialMessageable):
            channel = await client.fetch_channel(channel.id)
        if self._is_ours(channel):
            self._listener.on_message(str(channel.id), message.id)

    def _reaction(self, client: discord.Client, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id is not None and payload.user_id != client.user.id:
            self._listener.on_reaction(Reaction(payload.message_id, str(payload.user_id), str(payload.emoji)))

    def _is_ours(self, channel) -> bool:
        if isinstance(channel, discord.Thread):
            return channel.parent_id == self._channel_id and channel.type is discord.ChannelType.public_thread
        return channel.id == self._channel_id

    # --- requests, from other threads ---------------------------------------------------

    def history(
        self, conversation_id: str, after: int, until: Optional[int] = None, latest: Optional[int] = None
    ) -> List[Message]:
        async def read() -> List[Message]:
            channel = await self._conversation(conversation_id)
            found: List[Message] = []
            async for message in channel.history(
                limit=None,
                after=discord.Object(after),
                before=discord.Object(until + 1) if until is not None else None,
                oldest_first=latest is None,
            ):
                if _by_a_person(message):
                    found.append(_message(message))
                    if len(found) == latest:
                        break
            return found if latest is None else found[::-1]

        return self._call(read)

    def active_threads(self) -> Dict[str, int]:
        async def read() -> Dict[str, int]:
            channel = await self._conversation(self.channel_id)
            threads = await channel.guild.active_threads()
            return {str(thread.id): thread.last_message_id or 0 for thread in threads if self._is_ours(thread)}

        return self._call(read)

    def reactions(self, conversation_id: str, message_id: int) -> List[Reaction]:
        async def read() -> List[Reaction]:
            message = await (await self._conversation(conversation_id)).fetch_message(message_id)
            return [
                Reaction(message_id, str(user.id), str(reaction.emoji))
                for reaction in message.reactions
                if str(reaction.emoji) in (APPROVE, REJECT)
                async for user in reaction.users()
                if user.id != self._client.user.id
            ]

        return self._call(read)

    def open_thread(self, message_id: int, name: str) -> str:
        async def create() -> str:
            channel = await self._conversation(self.channel_id)
            try:
                thread = await channel.get_partial_message(message_id).create_thread(
                    name=name[:MAX_THREAD_NAME_LENGTH], auto_archive_duration=THREAD_ARCHIVE_MINUTES
                )
                return str(thread.id)
            except discord.HTTPException as error:
                if error.code == _THREAD_ALREADY_EXISTS:
                    return str(message_id)  # a message and its thread share their id
                raise

        return self._call(create, writes=True)

    def post(self, conversation_id: str, text: str) -> int:
        if len(text) > MAX_POST_LENGTH:
            text = text[: MAX_POST_LENGTH - 1] + "…"

        async def send() -> int:
            channel = await self._conversation(conversation_id)
            return (await channel.send(text, silent=True, suppress_embeds=True)).id

        return self._call(send, writes=True)

    def own_messages(self, conversation_id: str) -> List[Message]:
        async def read() -> List[Message]:
            channel = await self._conversation(conversation_id)
            return [
                _message(message)
                async for message in channel.history(limit=None, oldest_first=True)
                if message.author.id == self._client.user.id and message.type in _WRITTEN
            ]

        return self._call(read)

    async def _conversation(self, conversation_id: str):
        """The channel or one of its public threads, never anything else."""
        client = self._client
        channel = client.get_channel(int(conversation_id)) or await client.fetch_channel(int(conversation_id))
        if not self._is_ours(channel):
            raise ChatNotFound("That is not the configured channel or one of its public threads")
        return channel

    def _call(self, action: Callable[[], Coroutine], writes: bool = False):
        if writes and not self._may_write:
            raise ChatError("Havre is only watching and does not write to Discord")
        if threading.current_thread() is self._thread:
            raise RuntimeError("This would block Discord's own thread")
        if not self._status.connected or self._client is None:
            raise ChatError("Discord is not connected")
        future = asyncio.run_coroutine_threadsafe(action(), self._loop)
        try:
            return future.result(timeout=CALL_SECONDS)
        except TimeoutError:
            future.cancel()
            raise ChatError("Discord took too long") from None
        except ChatError:
            raise
        except (discord.NotFound, discord.Forbidden) as error:
            raise ChatNotFound(f"Discord refused: {type(error).__name__} ({error.code})") from None
        except discord.HTTPException as error:
            raise ChatError(f"Discord answered with an error ({error.status}, {error.code})") from None
        except Exception as error:
            raise ChatError(f"Discord could not be reached ({type(error).__name__})") from None


_WRITTEN = (discord.MessageType.default, discord.MessageType.reply)


def _by_a_person(message: discord.Message) -> bool:
    return message.type in _WRITTEN and not message.author.bot and message.webhook_id is None


def _message(message: discord.Message) -> Message:
    return Message(
        id=message.id,
        author_id=str(message.author.id),
        text=message.content,
        sent_at=message.created_at.timestamp(),
        url=message.jump_url,
        attachments=len(message.attachments),
    )
