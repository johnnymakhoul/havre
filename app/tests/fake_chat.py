# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""A chat channel in memory, for tests that need no Discord."""
from factory.chat import APPROVE, REJECT, ChatError, ChatNotFound, ChatSource, Message, Reaction, Status

CHANNEL = "100"
HAVRE = "havre"


class FakeChat(ChatSource):
    def __init__(self, clock):
        self.clock = clock
        self.online = False
        self.broken = False
        self.listener = None
        self.conversations = {CHANNEL: []}
        self.archived = set()
        self.marks = {}  # message id -> [(user, emoji)]
        self.reads = []
        self._count = 0

    channel_id = CHANNEL

    # --- what people do ---

    def connect(self):
        self.online = True
        self.listener.on_connected()

    def say(self, text, author="ann", thread=None):
        conversation_id = str(thread or CHANNEL)
        message = self._write(conversation_id, author, text)
        self.archived.discard(conversation_id)
        if self.online:
            self.listener.on_message(conversation_id, message.id)
        return message.id

    def edit(self, message_id, text):
        for messages in self.conversations.values():
            messages[:] = [
                Message(**{**vars(message), "text": text}) if message.id == message_id else message for message in messages
            ]

    def delete(self, message_id):
        for messages in self.conversations.values():
            messages[:] = [message for message in messages if message.id != message_id]

    def react(self, message_id, user, emoji=APPROVE):
        self.marks.setdefault(message_id, []).append((user, emoji))
        if self.online:
            self.listener.on_reaction(Reaction(message_id, user, emoji))

    # --- ChatSource ---

    def start(self, listener):
        self.listener = listener

    def stop(self):
        self.online = False

    def status(self):
        return Status(connected=self.online)

    def id_at(self, timestamp):
        return int(timestamp * 1000) << 22

    def history(self, conversation_id, after, until=None, latest=None):
        found = [
            message for message in self._messages(conversation_id)
            if message.author_id != HAVRE and after < message.id and (until is None or message.id <= until)
        ]  # fmt: skip
        self.reads.append(conversation_id)
        return found[-latest:] if latest else found

    def active_threads(self):
        self._check()
        return {
            thread: messages[-1].id if messages else 0
            for thread, messages in self.conversations.items()
            if thread != CHANNEL and thread not in self.archived
        }

    def reactions(self, conversation_id, message_id):
        self._messages(conversation_id)
        return [Reaction(message_id, user, emoji) for user, emoji in self.marks.get(message_id, []) if emoji in (APPROVE, REJECT)]

    def open_thread(self, message_id, name):
        self._check()
        self.conversations.setdefault(str(message_id), [])
        return str(message_id)

    def post(self, conversation_id, text):
        self._messages(conversation_id)
        return self._write(conversation_id, HAVRE, text).id

    def own_messages(self, conversation_id):
        return [message for message in self._messages(conversation_id) if message.author_id == HAVRE]

    def _check(self):
        if self.broken or not self.online:
            raise ChatError("unreachable")

    def _messages(self, conversation_id):
        self._check()
        if conversation_id not in self.conversations:
            raise ChatNotFound("gone")
        return self.conversations[conversation_id]

    def _write(self, conversation_id, author, text):
        self._count += 1
        message_id = self.id_at(self.clock()) + self._count
        message = Message(message_id, author, text, self.clock(), f"https://chat/{conversation_id}/{message_id}")
        self.conversations.setdefault(conversation_id, []).append(message)
        return message
