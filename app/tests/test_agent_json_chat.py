# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Tests for cards (JSON) chat with web search.

The contract tests run against JSONChat and AgentJSONChat: cards prompts must
produce the same kind of output whichever is used. The rest cover what only the
agent does (web search, sources, search cap, token usage) and which requests
AgentChatManager sends to the agent.
"""
import json
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage

from llms.agent_json_chat import (
    MAX_WEB_SEARCHES_PER_TURN,
    WEB_SEARCH_MODEL_ID,
    AgentChatManager,
    AgentJSONChat,
    one_per_site,
)
from llms.chats import JSONChat
from llms.clients import HaivenAIMessage, HaivenHumanMessage, HaivenSystemMessage
from llms.model_config import ModelConfig
from llms.web_search import WebSearchResult
from tests.test_document_chat_contract import FailingToolModel, ScriptedToolModel

CARDS = [
    {"title": "App4Sales", "summary": "B2B order-taking app for wholesalers"},
    {"title": "SmartSales", "summary": "Field sales CRM for beverage distributors"},
]
CARDS_JSON = json.dumps(CARDS)
REQUEST = "Market research for a field sales app for food wholesale. Return JSON cards."
SOURCE = {"url": "https://redirect/app4sales", "title": "app4sales.net"}


# --- Builders ----------------------------------------------------------------


def knowledge_manager():
    km = MagicMock()
    km.get_system_message.return_value = "You are Haiven."
    km.knowledge_base_markdown.aggregate_all_contexts.return_value = None
    return km


def chat_client():
    client = MagicMock()
    client.model_config.lite_id = "gemini/test-model"
    return client


def build_json_chat(answers, model_error=None):
    client = chat_client()
    if model_error:
        client.stream.side_effect = model_error
    else:
        client.stream.side_effect = [
            iter([{"content": a[: len(a) // 2]}, {"content": a[len(a) // 2 :]}])
            for a in answers
        ]
    return JSONChat(client, knowledge_manager())


def search_call(index, query):
    return AIMessage(
        content="",
        tool_calls=[{"name": "web_search", "args": {"query": query}, "id": f"c{index}"}],
    )


def build_agent_json_chat(answers, model_error=None, searches_per_turn=1):
    messages = []
    for turn, answer in enumerate(answers):
        for i in range(searches_per_turn):
            messages.append(search_call(f"{turn}-{i}", f"competitors {turn}-{i}"))
        messages.append(AIMessage(content=answer))

    chat = AgentJSONChat(chat_client(), knowledge_manager())
    if model_error:
        model = FailingToolModel(messages=iter([]))
        object.__setattr__(model, "error", model_error)
    else:
        model = ScriptedToolModel(messages=iter(messages))
    chat._new_model = lambda: model
    chat.search_queries = []

    def fake_search(model_lite_id, query):
        chat.search_queries.append(query)
        return WebSearchResult(
            findings="App4Sales and SmartSales serve EU wholesalers.",
            sources=[SOURCE],
            usage={"input_tokens": 40, "output_tokens": 300, "total_tokens": 340},
        )

    chat._search = fake_search
    return chat


IMPLEMENTATIONS = {"json": build_json_chat, "agent": build_agent_json_chat}


@pytest.fixture(params=IMPLEMENTATIONS.keys())
def build_chat(request):
    return IMPLEMENTATIONS[request.param]


# --- Helpers -----------------------------------------------------------------


def events(chat, message=REQUEST):
    """Parse the streamed output the way the cards page does."""
    parsed = []
    for raw in chat.run(message):
        for line in str(raw).split("\n\n"):
            line = line.strip()
            if not line:
                continue
            if line.startswith("event:") or line.startswith("data:"):
                parsed.append({"raw": line})
            else:
                parsed.append(json.loads(line))
    return parsed


def streamed_text(parsed):
    return "".join(e["data"] for e in parsed if "data" in e)


# --- Contract: JSONChat and AgentJSONChat ------------------------------------


def test_streamed_data_joins_into_valid_cards(build_chat):
    chat = build_chat([CARDS_JSON])

    cards = json.loads(streamed_text(events(chat)))

    assert cards == CARDS


def test_memory_keeps_request_and_cards(build_chat):
    chat = build_chat([CARDS_JSON])

    events(chat)

    assert [type(m) for m in chat.memory] == [
        HaivenSystemMessage,
        HaivenHumanMessage,
        HaivenAIMessage,
    ]
    assert chat.memory[1].content == REQUEST
    assert json.loads(chat.memory[2].content) == CARDS


def test_generate_more_in_the_same_session_returns_cards(build_chat):
    more = [{"title": "Repsly", "summary": "Retail execution app"}]
    chat = build_chat([CARDS_JSON, json.dumps(more)])
    events(chat)

    cards = json.loads(streamed_text(events(chat, "Give me more cards.")))

    assert cards == more


def test_model_error_is_reported_and_does_not_raise(build_chat):
    chat = build_chat([CARDS_JSON], model_error=RuntimeError("model is down"))

    output = "".join(str(raw) for raw in chat.run(REQUEST))

    assert "[ERROR]: model is down" in output


# --- Agent only ----------------------------------------------------------------


def test_web_sources_are_sent_as_citations_once_each():
    chat = build_agent_json_chat([CARDS_JSON], searches_per_turn=2)

    parsed = events(chat)

    citations = [e["metadata"]["citations"] for e in parsed if "metadata" in e]
    assert citations == [[SOURCE]]
    assert chat.search_queries == ["competitors 0-0", "competitors 0-1"]


def test_citations_keep_one_link_per_site():
    sources = [
        {"url": "https://redirect/1", "title": "app4sales.net"},
        {"url": "https://redirect/2", "title": "choco.com"},
        {"url": "https://redirect/3", "title": "App4Sales.net"},
        {"url": "https://redirect/4", "title": "choco.com"},
    ]

    assert one_per_site(sources) == [sources[0], sources[1]]


def test_no_citations_event_without_searches():
    chat = build_agent_json_chat([CARDS_JSON], searches_per_turn=0)

    parsed = events(chat)

    assert not [e for e in parsed if "metadata" in e]
    assert json.loads(streamed_text(parsed)) == CARDS


def test_web_searches_are_capped_per_turn():
    chat = build_agent_json_chat([CARDS_JSON], searches_per_turn=MAX_WEB_SEARCHES_PER_TURN + 2)

    cards = json.loads(streamed_text(events(chat)))

    assert cards == CARDS
    assert len(chat.search_queries) == MAX_WEB_SEARCHES_PER_TURN


def test_token_usage_includes_web_search_calls():
    chat = build_agent_json_chat([CARDS_JSON], searches_per_turn=2)
    model_usage = {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500}
    answer = AIMessage(content=CARDS_JSON, id="answer", usage_metadata=model_usage)
    chat._new_model = lambda: ScriptedToolModel(
        messages=iter([search_call(0, "a"), search_call(1, "b"), answer])
    )

    usage_events = [e["raw"] for e in events(chat) if "raw" in e]

    usage = json.loads(usage_events[-1].split("data:", 1)[1])
    assert usage["prompt_tokens"] == 1000 + 2 * 40
    assert usage["completion_tokens"] == 500 + 2 * 300


# --- AgentChatManager ------------------------------------------------------------


def manager():
    config_service = MagicMock()
    config_service.get_default_chat_model.return_value = "gemini-test"
    config_service.get_model.return_value = ModelConfig(
        "gemini-test", "GCP", "Gemini", config={"model": "gemini-test"}
    )
    memory = MagicMock()
    memory.get_or_create_chat.side_effect = lambda create, *args: ("key", create())
    factory = MagicMock()
    factory.new_chat_client.side_effect = lambda model: MagicMock(model_config=model)
    return AgentChatManager(config_service, memory, factory, knowledge_manager())


def test_grounded_requests_get_the_agent_on_the_default_model():
    _, chat = manager().json_chat(ModelConfig(WEB_SEARCH_MODEL_ID, "perplexity", "Web search"))

    assert isinstance(chat, AgentJSONChat)
    assert chat.chat_client.model_config.lite_id == "gemini/gemini-test"


@pytest.mark.parametrize(
    "model_config",
    [
        ModelConfig("gemini-test", "GCP", "Gemini", config={"model": "gemini-test"}),
        # A configured Perplexity default model is not a grounded request.
        ModelConfig("perplexity", "perplexity", "Perplexity"),
    ],
)
def test_other_requests_keep_plain_json_chat(model_config):
    _, chat = manager().json_chat(model_config)

    assert type(chat) is JSONChat
