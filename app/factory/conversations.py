# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Groups messages into conversations by who spoke when. Holds ids and times
only; the text is read from the chat service when a conversation is evaluated."""
from dataclasses import dataclass
from typing import Dict, List

MAX_SECONDS = 30 * 60
MAX_MESSAGES = 50


@dataclass
class Span:
    """Consecutive messages of a channel or thread, to be evaluated together."""

    conversation_id: str
    first_id: int
    last_id: int
    first_at: float
    last_at: float
    count: int = 1


class Conversations:
    """A quiet period ends a conversation in the channel itself. A thread is one
    conversation however long its pauses, so a pause only makes it due."""

    def __init__(self, channel_id: str, quiet_seconds: float):
        self._channel_id = channel_id
        self._quiet_seconds = quiet_seconds
        self.clear()

    def clear(self) -> None:
        self._open: Dict[str, Span] = {}
        self._ready: List[Span] = []
        self._last_ids: Dict[str, int] = {}

    def add(self, conversation_id: str, message_id: int, at: float) -> None:
        """Add a message that arrived at this time; one already added is ignored."""
        if message_id <= self._last_ids.get(conversation_id, 0):
            return
        self._last_ids[conversation_id] = message_id
        span = self._open.get(conversation_id)
        if span and conversation_id == self._channel_id and self._over(span, at):
            self._close(span)
            span = None
        if span:
            span.last_id, span.last_at, span.count = message_id, at, span.count + 1
        else:
            span = self._open[conversation_id] = Span(conversation_id, message_id, message_id, at, at)
        if span.count >= MAX_MESSAGES:
            self._close(span)

    def due(self, now: float) -> List[Span]:
        """Conversations to evaluate, in order; each stays due until it is done."""
        for span in list(self._open.values()):
            if self._over(span, now):
                self._close(span)
        return list(self._ready)

    def done(self, span: Span) -> None:
        self._ready.remove(span)

    def _over(self, span: Span, at: float) -> bool:
        return at - span.last_at >= self._quiet_seconds or at - span.first_at >= MAX_SECONDS

    def _close(self, span: Span) -> None:
        del self._open[span.conversation_id]
        self._ready.append(span)
