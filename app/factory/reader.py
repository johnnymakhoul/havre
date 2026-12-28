# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Reads the channel: hands each finished conversation to the intake once, and
finds what was missed while Havre was away (design D2 of
openspec/changes/add-discord-factory-loop).

One worker thread does all of it. Conversations are therefore evaluated in
order, which the store relies on: evaluated up to a message means evaluated
completely up to there."""
import queue
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from factory.chat import APPROVE, ChatError, ChatListener, ChatNotFound, ChatSource, Message, Reaction
from factory.conversations import MAX_MESSAGES, Conversations, Span
from factory.store import ASKING, DAY_SECONDS, OPEN, QUEUED, FactoryStore
from logger import HaivenLogger

STEP_SECONDS = 5
RETRY_SECONDS = 60


@dataclass(frozen=True)
class Conversation:
    id: str
    is_thread: bool
    messages: List[Message]
    # What to record as evaluated; later than the last message if that was deleted.
    last_message_id: int


class TryLater(Exception):
    """A conversation cannot be evaluated now, for a reason that will pass."""


class ChatHandler(ABC):
    """What to do with what was read. Called from the reader's worker thread."""

    @abstractmethod
    def evaluate(self, conversation: Conversation) -> None:
        """Evaluate the conversation and record that in the store, or raise TryLater."""

    @abstractmethod
    def reply(self, thread_id: str) -> None:
        """There may be new messages in a request's thread."""

    @abstractmethod
    def reaction(self, reaction: Reaction) -> None:
        """Someone reacted; may be repeated, and may concern any message."""

    @abstractmethod
    def work(self) -> None:
        """Called regularly while connected, for everything that is unfinished."""


class ChannelReader(ChatListener):
    def __init__(
        self,
        source: ChatSource,
        store: FactoryStore,
        handler: ChatHandler,
        quiet_minutes: float = 5,
        clock: Callable[[], float] = time.time,
    ):
        self._source = source
        self._store = store
        self._handler = handler
        self._clock = clock
        self._conversations = Conversations(source.channel_id, quiet_minutes * 60)
        self._events: "queue.Queue[Tuple]" = queue.Queue()
        self._behind = True  # until caught up, what is buffered may have gaps
        self._retry_at = 0.0
        self._stopping = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="factory-reader", daemon=True)
        self._thread.start()
        self._source.start(self)

    def stop(self) -> None:
        self._stopping.set()
        self._events.put(("wake",))
        self._source.stop()
        if self._thread:
            self._thread.join(timeout=10)

    # --- called by the chat service ------------------------------------------------

    def on_connected(self) -> None:
        self._events.put(("connected",))

    def on_message(self, conversation_id: str, message_id: int) -> None:
        self._events.put(("message", conversation_id, message_id, self._clock()))

    def on_reaction(self, reaction: Reaction) -> None:
        self._events.put(("reaction", reaction))

    # --- the worker ------------------------------------------------------------------

    def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                self.step(wait_seconds=STEP_SECONDS)
            except Exception as error:
                _log_failure("Reading the channel", error)
                self._stopping.wait(STEP_SECONDS)

    def step(self, wait_seconds: float = 0) -> None:
        """Handle the events that arrived, then whatever is due."""
        try:
            event = self._events.get(timeout=wait_seconds) if wait_seconds else self._events.get_nowait()
            while True:
                self._handle(*event)
                event = self._events.get_nowait()
        except queue.Empty:
            pass
        if not self._source.status().connected or self._clock() < self._retry_at:
            return
        try:
            if self._behind:
                self._catch_up()
            for span in self._conversations.due(self._clock()):
                if self._stopping.is_set():
                    return
                self._evaluate(span)
                self._conversations.done(span)
        except (ChatError, TryLater) as error:
            # Going on with the next conversation would mark this one as evaluated.
            _log_failure("Reading from chat", error)
            self._retry_at = self._clock() + RETRY_SECONDS
        if not self._behind:
            self._tell(self._handler.work)

    def _handle(self, kind: str, *details) -> None:
        if kind == "connected":
            self._behind = True
            self._retry_at = 0.0
        elif kind == "reaction":
            self._tell(self._handler.reaction, *details)
        elif kind == "message":
            conversation_id, message_id, at = details
            if self._store.by_thread(conversation_id):
                self._tell(self._handler.reply, conversation_id)
            elif message_id > (self._store.covered_until(conversation_id) or 0):
                self._conversations.add(conversation_id, message_id, at)

    def _evaluate(self, span: Span) -> None:
        is_thread = span.conversation_id != self._source.channel_id
        if is_thread and self._store.by_thread(span.conversation_id):
            return
        if is_thread:
            # All of it: a reply makes little sense without what it answers.
            messages = self._thread_history(
                span.conversation_id, self._started(), until=span.last_id, latest=MAX_MESSAGES
            )
        else:
            messages = self._source.history(span.conversation_id, span.first_id - 1, until=span.last_id)
        error = None
        if messages:
            conversation = Conversation(span.conversation_id, is_thread, messages, span.last_id)
            error = self._tell(self._handler.evaluate, conversation)
        # Nothing if the handler did it: everything was deleted, or it failed.
        self._store.record_evaluation(span.conversation_id, span.last_id, error=error)

    def _catch_up(self) -> None:
        """Start over from what Discord has: that also covers messages that were
        edited or deleted while Havre was away."""
        now = self._clock()
        channel_id = self._source.channel_id
        if self._store.covered_until(channel_id) is None:
            # Turned on for the first time: what was said before stays unread.
            self._store.record_evaluation(channel_id, self._source.id_at(now))
        oldest = max(self._started(), self._source.id_at(now - DAY_SECONDS))

        missed = [
            (channel_id, message)
            for message in self._source.history(channel_id, max(oldest, self._store.covered_until(channel_id)))
        ]
        for thread_id, last_id in self._source.active_threads().items():
            after = max(oldest, self._store.covered_until(thread_id) or 0)
            if last_id > after and not self._store.by_thread(thread_id):
                missed += [(thread_id, message) for message in self._thread_history(thread_id, after)]
        reactions = []
        for request in self._store.in_state(OPEN, QUEUED):
            if request["message_id"]:
                try:
                    reactions += self._source.reactions(request["thread_id"], int(request["message_id"]))
                except ChatNotFound:
                    pass

        self._conversations.clear()
        for conversation_id, message in missed:
            self._conversations.add(conversation_id, message.id, message.sent_at)
        self._behind = False
        for thread_id in {request["thread_id"] for request in self._store.in_state(ASKING)} - {None}:
            self._tell(self._handler.reply, thread_id)
        # Nobody can tell which came first, so a rejection wins.
        for reaction in sorted(reactions, key=lambda reaction: reaction.emoji == APPROVE):
            self._tell(self._handler.reaction, reaction)

    def _started(self) -> int:
        return self._store.first_covered(self._source.channel_id) or 0

    def _thread_history(self, thread_id: str, after: int, **limits) -> List[Message]:
        try:
            return self._source.history(thread_id, after, **limits)
        except ChatNotFound:
            return []

    def _tell(self, action: Callable, *details) -> Optional[str]:
        """Run the handler; what went wrong, if anything. One bad event must not
        stop the reading, nor bring chat text into the log."""
        try:
            action(*details)
            return None
        except TryLater:
            raise
        except Exception as error:
            _log_failure("Handling what was read", error)
            return f"Internal error ({type(error).__name__})"


def _log_failure(what: str, error: Exception) -> None:
    detail = f": {error}" if isinstance(error, (ChatError, TryLater)) else ""
    HaivenLogger.get().error(f"Factory: {what} failed ({type(error).__name__}{detail})")
