# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""JSON (cards) chat run as an agent: a drop-in replacement for JSONChat."""
from llms.agent_chat import _error_event
from llms.agent_runner import AgentTurns
from llms.agent_tools import MAX_WEB_SEARCHES_PER_TURN, one_per_site  # noqa: F401
from llms.chat_events import ChatEventFormatter
from llms.chats import JSONChat


class AgentJSONChat(AgentTurns, JSONChat):
    """Same interface and output as JSONChat; each turn runs as an agent."""

    trace_name = "generate-cards"

    def __init__(self, *args, web_search: bool = False, skills=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.web_search = web_search
        self.skills = list(skills or [])

    def run(self, message: str):
        try:
            for event in self._agent_turn(message):
                yield ChatEventFormatter.format_for_json(event)
        except Exception as error:
            yield ChatEventFormatter.format_for_json(_error_event(error)) + "\n\n"
