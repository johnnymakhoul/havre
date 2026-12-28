# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What the factory needs from a chat service. Discord is the only one so far;
nothing outside its implementation knows about it.

Message ids are numbers that grow with time, across a channel and its threads."""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Dict, List, Optional

APPROVE = "✅"
REJECT = "❌"


class ChatError(RuntimeError):
    """The chat service did not do what was asked. The message holds no chat text."""


class ChatNotFound(ChatError):
    """The channel, thread or message is gone, or closed to Havre."""


@dataclass(frozen=True)
class Message:
    id: int
    author_id: str
    text: str
    sent_at: float
    url: str
    attachments: int = 0


@dataclass(frozen=True)
class Reaction:
    message_id: int
    user_id: str
    emoji: str


@dataclass(frozen=True)
class Status:
    connected: bool = False
    # Why the factory cannot work until someone changes a setting.
    problem: Optional[str] = None


class ChatListener(ABC):
    """Called from the chat service's own thread, so these must return at once."""

    @abstractmethod
    def on_connected(self) -> None:
        """Connected, for the first time or again: events may have been missed."""

    @abstractmethod
    def on_message(self, conversation_id: str, message_id: int) -> None:
        """A person wrote in the channel or one of its public threads."""

    @abstractmethod
    def on_reaction(self, reaction: Reaction) -> None:
        """Someone reacted to a message, possibly outside the channel."""


class ChatSource(ABC):
    """One channel and its public threads. A conversation id names the channel
    itself or a thread. Everything but start, stop and status raises ChatError."""

    @property
    @abstractmethod
    def channel_id(self) -> str: ...

    @abstractmethod
    def start(self, listener: ChatListener) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def status(self) -> Status: ...

    @abstractmethod
    def id_at(self, timestamp: float) -> int:
        """The smallest id a message sent at this time can have."""

    @abstractmethod
    def history(
        self, conversation_id: str, after: int, until: Optional[int] = None, latest: Optional[int] = None
    ) -> List[Message]:
        """People's messages as they are now, oldest first: those with an id above
        after, up to and including until, and only the latest ones if limited."""

    @abstractmethod
    def active_threads(self) -> Dict[str, int]:
        """The channel's public threads that are not archived, with their last message id."""

    @abstractmethod
    def reactions(self, conversation_id: str, message_id: int) -> List[Reaction]:
        """The approving and rejecting reactions a message has now."""

    @abstractmethod
    def open_thread(self, message_id: int, name: str) -> str:
        """Start a thread on a channel message, or find the one it has; its id."""

    @abstractmethod
    def post(self, conversation_id: str, text: str) -> int:
        """Write as Havre, notifying nobody; the message's id."""

    @abstractmethod
    def own_messages(self, conversation_id: str) -> List[Message]:
        """What Havre wrote there, oldest first."""
