# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Text chat run as an agent: a drop-in replacement for StreamingChat."""
from typing import List

from llms.agent_runner import AgentTurns, sum_token_usage  # noqa: F401 (re-export)
from llms.agent_tools import MAX_SEARCHES_PER_TURN, filter_relevant  # noqa: F401
from llms.chat_events import ChatEventFormatter, create_error_event
from llms.chats import StreamingChat

DEFAULT_REQUEST = (
    "Based on our conversation so far, what do you think is relevant to me "
    "with the CONTEXT information I gathered?"
)


class AgentChat(AgentTurns, StreamingChat):
    """Same interface and output as StreamingChat; each turn runs as an agent."""

    def __init__(self, *args, web_search: bool = False, skills=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.web_search = web_search
        self.skills = list(skills or [])

    def run(self, message: str, user_query: str = None):
        try:
            for event in self._agent_turn(message, remember_as=user_query):
                yield ChatEventFormatter.format_for_streaming(event)
        except Exception as error:
            yield ChatEventFormatter.format_for_streaming(_error_event(error))

    def run_with_document(self, knowledge_document_keys: List[str], message: str = None):
        request = message or DEFAULT_REQUEST
        try:
            for event in self._agent_turn(request, document_keys=knowledge_document_keys):
                yield ChatEventFormatter.format_for_streaming(event), None
        except Exception as error:
            yield ChatEventFormatter.format_for_streaming(_error_event(error)), ""


def _error_event(error):
    error_msg = str(error).strip() or "Error while the model was processing the input"
    print(f"[ERROR]: {error_msg}")
    return create_error_event(error_msg)
