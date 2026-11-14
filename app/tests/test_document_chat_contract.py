# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Characterization tests for chatting with knowledge documents.

They pin down what callers of `run_with_document` can observe (streamed text,
sources block, memory, which documents are searched, error handling), not how
the answer is produced. Every test runs against each implementation in
IMPLEMENTATIONS, so a new implementation must behave the same way to pass.
"""
from unittest.mock import MagicMock

import pytest
from langchain_core.documents import Document
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from llms.agent_chat import AgentChat
from llms.chats import StreamingChat
from llms.clients import HaivenAIMessage, HaivenHumanMessage, HaivenSystemMessage

SOURCES_HEADER = "**These articles might be relevant:**"
DOC_KEYS = ["radar-doc"]
QUESTION = "What does the radar say about LangChain?"
DEFAULT_REQUEST = (
    "Based on our conversation so far, what do you think is relevant to me "
    "with the CONTEXT information I gathered?"
)

LANGCHAIN_BLIP = Document(
    page_content="LangChain is on Hold because of churn and abstraction overhead.",
    metadata={
        "source": "https://thoughtworks.com/radar/languages-and-frameworks/langchain",
        "title": "LangChain | Hold | languages-and-frameworks",
    },
)


class Turn:
    """What the model does in one user turn: optionally search, then answer."""

    def __init__(self, answer, search_query=None):
        self.answer = answer
        self.search_query = search_query


# --- One builder per implementation ------------------------------------------


def build_pipeline_chat(knowledge_manager, turns, model_error=None):
    """Today's StreamingChat: a query-rewrite call (from turn 2 on), then the answer call."""
    responses = []
    for index, turn in enumerate(turns):
        if index > 0:
            rewrite = turn.search_query if turn.search_query else "NONE"
            responses.append([{"content": rewrite}])
        responses.append([{"content": part} for part in _split(turn.answer)])

    chat_client = MagicMock()
    if model_error:
        chat_client.stream.side_effect = model_error
    else:
        chat_client.stream.side_effect = [iter(r) for r in responses]
    return StreamingChat(chat_client, knowledge_manager)


class ScriptedToolModel(GenericFakeChatModel):
    """Fake chat model that plays back scripted messages and accepts tools.

    Streaming is off because the fake cannot stream tool-call messages; the agent
    then receives each message whole, which the contract does not distinguish.
    """

    disable_streaming: bool = True

    def bind_tools(self, tools, **kwargs):
        return self


class FailingToolModel(ScriptedToolModel):
    def _generate(self, *args, **kwargs):
        raise self.error

    def _stream(self, *args, **kwargs):
        raise self.error


def build_agent_chat(knowledge_manager, turns, model_error=None):
    """AgentChat: the model calls search_knowledge when it wants to, then answers."""
    messages = []
    for index, turn in enumerate(turns):
        if turn.search_query:
            messages.append(
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "search_knowledge",
                            "args": {"query": turn.search_query},
                            "id": f"call-{index}",
                        }
                    ],
                )
            )
        messages.append(AIMessage(content=turn.answer))

    chat = AgentChat(MagicMock(), knowledge_manager)
    if model_error:
        model = FailingToolModel(messages=iter([]))
        object.__setattr__(model, "error", model_error)
    else:
        model = ScriptedToolModel(messages=iter(messages))
    chat._new_model = lambda: model
    return chat


IMPLEMENTATIONS = {
    "pipeline": build_pipeline_chat,
    "agent": build_agent_chat,
}


# --- Fixtures ----------------------------------------------------------------


class FakeKnowledgeBase:
    """Stands in for KnowledgeBaseDocuments and records every search."""

    def __init__(self):
        self.results = [(LANGCHAIN_BLIP, 0.3)]
        self.calls = []

    def similarity_search_on_multiple_documents(self, query, document_keys, **kwargs):
        self.calls.append({"query": query, "document_keys": document_keys})
        return [document for document, _ in self.results]

    def similarity_search_on_multiple_documents_with_scores(
        self, query, document_keys, **kwargs
    ):
        self.calls.append({"query": query, "document_keys": document_keys})
        return list(self.results)


@pytest.fixture
def knowledge_manager():
    km = MagicMock()
    km.get_system_message.return_value = "You are Haiven."
    km.knowledge_base_markdown.aggregate_all_contexts.return_value = None
    km.knowledge_base_documents = FakeKnowledgeBase()
    return km


@pytest.fixture(params=IMPLEMENTATIONS.keys())
def build_chat(request, knowledge_manager):
    builder = IMPLEMENTATIONS[request.param]
    return lambda turns, **kwargs: builder(knowledge_manager, turns, **kwargs)


# --- Helpers -----------------------------------------------------------------


def _split(text):
    middle = len(text) // 2
    return [text[:middle], text[middle:]]


def send(chat, message=QUESTION):
    """Run one turn and return the text a caller would stream to the user."""
    return "".join(
        str(event) for event, _ in chat.run_with_document(DOC_KEYS, message)
    )


def searches(knowledge_manager):
    return knowledge_manager.knowledge_base_documents.calls


# --- Contract ----------------------------------------------------------------


def test_streams_answer_then_sources(build_chat):
    chat = build_chat([Turn("LangChain is on Hold.", search_query=QUESTION)])

    text = send(chat)

    assert text.startswith("LangChain is on Hold.")
    assert SOURCES_HEADER in text
    assert text.index("LangChain is on Hold.") < text.index(SOURCES_HEADER)
    assert "LangChain | Hold | languages-and-frameworks" in text
    assert LANGCHAIN_BLIP.metadata["source"] in text


def test_search_is_limited_to_selected_documents(build_chat, knowledge_manager):
    chat = build_chat([Turn("LangChain is on Hold.", search_query=QUESTION)])

    send(chat)

    assert searches(knowledge_manager)
    for call in searches(knowledge_manager):
        assert call["document_keys"] == DOC_KEYS
        assert call["query"]


def test_memory_keeps_the_users_words_not_the_context_filled_prompt(build_chat):
    chat = build_chat([Turn("LangChain is on Hold.", search_query=QUESTION)])

    send(chat)

    assert [type(m) for m in chat.memory] == [
        HaivenSystemMessage,
        HaivenHumanMessage,
        HaivenAIMessage,
    ]
    assert chat.memory[1].content == QUESTION
    assert chat.memory[2].content == "LangChain is on Hold."


def test_no_source_links_when_search_finds_nothing(build_chat, knowledge_manager):
    # Quirk of the pipeline: it still prints an empty sources header here.
    # Only the absence of links is part of the contract.
    knowledge_manager.knowledge_base_documents.results = []
    chat = build_chat([Turn("I could not find anything.", search_query=QUESTION)])

    text = send(chat)

    assert "I could not find anything." in text
    assert "](" not in text


def test_follow_up_that_needs_no_documents_skips_search(build_chat, knowledge_manager):
    chat = build_chat(
        [
            Turn("LangChain is on Hold.", search_query=QUESTION),
            Turn("Monday again, sigh."),
        ]
    )
    send(chat)
    searches(knowledge_manager).clear()

    text = send(chat, "Thanks! Now write me a haiku about Mondays.")

    assert searches(knowledge_manager) == []
    assert "Monday again, sigh." in text
    assert SOURCES_HEADER not in text
    assert len(chat.memory) == 5
    assert chat.memory[3].content == "Thanks! Now write me a haiku about Mondays."
    assert chat.memory[4].content == "Monday again, sigh."


def test_follow_up_searches_again(build_chat, knowledge_manager):
    chat = build_chat(
        [
            Turn("LangChain is on Hold.", search_query=QUESTION),
            Turn("Use thin wrappers instead.", search_query="LangChain alternatives"),
        ]
    )
    send(chat)
    searches(knowledge_manager).clear()

    text = send(chat, "Why is that, and what should I use instead?")

    assert searches(knowledge_manager)
    assert "Use thin wrappers instead." in text
    assert SOURCES_HEADER in text


def test_default_request_when_message_is_missing(build_chat):
    chat = build_chat([Turn("Here is what is relevant.", search_query="relevant")])

    text = send(chat, message=None)

    assert "Here is what is relevant." in text
    assert chat.memory[1].content == DEFAULT_REQUEST


def test_model_error_becomes_an_error_event(build_chat):
    chat = build_chat(
        [Turn("unused", search_query=QUESTION)],
        model_error=RuntimeError("model is down"),
    )

    text = send(chat)

    assert "model is down" in text
