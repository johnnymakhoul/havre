# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Langfuse traces of agent turns, checked against an in-memory exporter."""
import contextvars
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage
from langfuse import Langfuse
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import llms.tracing as tracing
import llms.web_search as web_search
from llms.agent_chat import AgentChat
from llms.agent_json_chat import AgentJSONChat
from llms.web_search import WebSearchResult
from tests.test_document_chat_contract import FakeKnowledgeBase, ScriptedToolModel

EXPORTER = InMemorySpanExporter()
CLIENT = Langfuse(
    public_key="pk-lf-haiven-test",
    secret_key="sk-lf-haiven-test",
    base_url="http://localhost:9",
    span_exporter=EXPORTER,
    **tracing.client_options(),
)
GOOGLE_KEY = "AIza" + "S" * 35


@pytest.fixture(autouse=True)
def langfuse():
    tracing.use_client(CLIENT, "pk-lf-haiven-test")
    EXPORTER.clear()
    yield
    tracing.use_client(None)


def spans():
    CLIENT.flush()
    finished = EXPORTER.get_finished_spans()
    by_id = {span.context.span_id: span for span in finished}

    def parent_of(span):
        parent = by_id.get(span.parent.span_id) if span.parent else None
        return parent.name if parent else None

    return {
        span.name: SimpleNamespace(
            parent=parent_of(span),
            type=span.attributes.get("langfuse.observation.type"),
            attributes=dict(span.attributes),
            trace_id=span.context.trace_id,
        )
        for span in finished
    }


def tool_call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def new_chat(chat_class, messages, **kwargs):
    km = MagicMock()
    km.get_system_message.return_value = "You are Haiven."
    km.knowledge_base_markdown.aggregate_all_contexts.return_value = None
    km.knowledge_base_documents = FakeKnowledgeBase()
    client = MagicMock()
    client.model_config.lite_id = "gemini/gemini-3.8-flash"
    chat = chat_class(client, km, **kwargs)
    chat._new_model = lambda: ScriptedToolModel(messages=iter(messages))
    chat._skills_dir = lambda: None
    chat.log_run({"session": "session-1", "user_id": "hashed-user", "prompt_id": "p-1"})
    return chat


def test_a_document_turn_is_one_trace_with_the_search_nested():
    chat = new_chat(
        AgentChat,
        [tool_call("search_knowledge", {"query": "kafka"}, "c1"), AIMessage(content="A log.")],
    )

    list(chat.run_with_document(["doc"], "What is Kafka?"))

    traced = spans()
    root = traced["answer-from-documents"]
    assert root.parent is None and root.type == "agent"
    assert root.attributes["langfuse.observation.input"] == "What is Kafka?"
    assert root.attributes["langfuse.observation.output"] == "A log."
    assert root.attributes["langfuse.trace.name"] == "answer-from-documents"
    assert root.attributes["session.id"] == "session-1"
    assert root.attributes["user.id"] == "hashed-user"
    assert "knowledge-search" in root.attributes["langfuse.trace.tags"]

    assert traced["search_knowledge"].type == "tool"
    assert traced["retrieve-documents"].parent == "search_knowledge"
    assert traced["retrieve-documents"].type == "retriever"
    assert len({span.trace_id for span in traced.values()}) == 1


def test_each_model_call_is_its_own_generation_and_middleware_is_dropped():
    chat = new_chat(
        AgentChat,
        [tool_call("search_knowledge", {"query": "kafka"}, "c1"), AIMessage(content="A log.")],
    )

    list(chat.run_with_document(["doc"], "What is Kafka?"))

    CLIENT.flush()
    finished = EXPORTER.get_finished_spans()
    generations = [
        s for s in finished if s.attributes.get("langfuse.observation.type") == "generation"
    ]
    assert len(generations) == 2
    assert not [s for s in finished if "Middleware." in s.name]


def test_cards_turns_have_their_own_name_and_web_search_tag():
    chat = new_chat(AgentJSONChat, [AIMessage(content="[]")], web_search=True)

    list(chat.run("Market research"))

    root = spans()["generate-cards"]
    assert root.attributes["langfuse.trace.name"] == "generate-cards"
    assert "web-search" in root.attributes["langfuse.trace.tags"]


def test_secrets_are_masked():
    chat = new_chat(AgentChat, [AIMessage(content="Ok.")])

    list(chat.run(f"my key is {GOOGLE_KEY}"))

    root = spans()["chat-response"]
    assert GOOGLE_KEY not in root.attributes["langfuse.observation.input"]
    assert "[REDACTED]" in root.attributes["langfuse.observation.input"]


def test_the_grounded_search_call_is_a_generation_with_usage(monkeypatch):
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="Choco, Rekki."))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=5, total_tokens=17),
        vertex_ai_grounding_metadata=[
            {"groundingChunks": [{"web": {"uri": "https://x.test", "title": "x.test"}}]}
        ],
    )
    monkeypatch.setattr(web_search, "llmCompletion", lambda **kwargs: response)

    with tracing.trace_turn("generate-cards", input="research"):
        result = web_search.search_web("gemini/gemini-3.8-flash", "food wholesale apps")

    assert isinstance(result, WebSearchResult)
    search = spans()["search-web"]
    assert search.parent == "generate-cards"
    assert search.type == "generation"
    assert search.attributes["langfuse.observation.model.name"] == "gemini-3.8-flash"
    assert '"input": 12' in search.attributes["langfuse.observation.usage_details"]


def test_agent_model_is_named_as_langfuse_prices_it():
    from llms.agent_runner import HaivenChatLiteLLM

    model = HaivenChatLiteLLM(model="gemini/gemini-3.8-flash")

    assert model._get_ls_params()["ls_model_name"] == "gemini-3.8-flash"
    assert tracing.model_for_pricing("gpt-4o") == "gpt-4o"


def test_agent_model_calls_are_named_call_model(monkeypatch):
    from llms.agent_runner import new_chat_model

    monkeypatch.delenv("MOCK_AI", raising=False)
    model = new_chat_model(
        SimpleNamespace(lite_id="gemini/gemini-3.8-flash", provider="gemini")
    )
    model.model_kwargs["mock_response"] = "Hi."  # litellm answers without a network call

    with tracing.trace_turn("chat-response", input="Hello") as trace:
        model.invoke("Hello", config={"callbacks": trace.callbacks})

    generation = spans()["call-model"]
    assert generation.type == "generation"
    assert generation.attributes["langfuse.observation.model.name"] == "gemini-3.8-flash"


def test_without_keys_nothing_is_traced_and_the_answer_is_the_same():
    tracing.use_client(None)
    chat = new_chat(AgentChat, [AIMessage(content="Ok.")])

    text = "".join(str(event) for event in chat.run("Hello"))

    assert text.startswith("Ok.")
    assert spans() == {}


def test_a_turn_resumed_from_other_threads_keeps_its_context():
    marker = contextvars.ContextVar("marker", default=None)

    def steps():
        marker.set("inside the turn")
        yield 1
        yield marker.get()

    turn = tracing.in_own_context(steps())
    first = next(turn)
    second = []
    # Resume like FastAPI does: another thread, a fresh copy of the context.
    thread = threading.Thread(
        target=lambda: second.append(contextvars.copy_context().run(next, turn))
    )
    thread.start()
    thread.join()

    assert (first, second) == (1, ["inside the turn"])
