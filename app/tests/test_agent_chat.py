# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Agent-only behaviour of AgentChat that the old pipeline has no equivalent for."""
from langchain_core.documents import Document
from langchain_core.messages import AIMessage

from llms.agent_chat import (
    MAX_SEARCHES_PER_TURN,
    filter_relevant,
    sum_token_usage,
)
from tests.test_document_chat_contract import (
    DOC_KEYS,
    LANGCHAIN_BLIP,
    QUESTION,
    ScriptedToolModel,
    knowledge_manager,  # noqa: F401 (pytest fixture)
)
from llms.agent_chat import AgentChat
from unittest.mock import MagicMock


def doc(title):
    return Document(page_content=title, metadata={"source": f"https://x/{title}", "title": title})


def search_call(index, query):
    return AIMessage(
        content="",
        tool_calls=[{"name": "search_knowledge", "args": {"query": query}, "id": f"c{index}"}],
    )


def agent_with(knowledge_manager, messages):
    chat_client = MagicMock()
    chat_client.model_config.lite_id = "gemini/test-model"
    chat = AgentChat(chat_client, knowledge_manager)
    model = ScriptedToolModel(messages=iter(messages))
    chat._new_model = lambda: model
    return chat


def run_turn(chat):
    return "".join(str(event) for event, _ in chat.run_with_document(DOC_KEYS, QUESTION))


# --- Relevance filter --------------------------------------------------------


def test_filter_keeps_results_close_to_the_best_hit():
    results = [(doc("best"), 0.33), (doc("close"), 0.40), (doc("far"), 0.51)]

    assert [d.page_content for d in filter_relevant(results)] == ["best", "close"]


def test_filter_drops_everything_when_nothing_is_relevant():
    results = [(doc("pizza"), 1.05), (doc("haiku"), 0.94)]

    assert filter_relevant(results) == []


def test_filter_handles_no_results():
    assert filter_relevant([]) == []


def test_unrelated_results_are_not_given_to_the_model_or_listed(knowledge_manager):  # noqa: F811
    knowledge_manager.knowledge_base_documents.results = [(LANGCHAIN_BLIP, 0.97)]
    chat = agent_with(knowledge_manager, [search_call(0, "pizza"), AIMessage(content="Nothing relevant.")])

    text = run_turn(chat)

    assert "Nothing relevant." in text
    assert "These articles might be relevant" not in text


# --- Search cap --------------------------------------------------------------


def test_searches_are_capped_per_turn(knowledge_manager):  # noqa: F811
    over_the_limit = MAX_SEARCHES_PER_TURN + 2
    messages = [search_call(i, f"query {i}") for i in range(over_the_limit)]
    messages.append(AIMessage(content="Done."))
    chat = agent_with(knowledge_manager, messages)

    text = run_turn(chat)

    assert "Done." in text
    assert len(knowledge_manager.knowledge_base_documents.calls) == MAX_SEARCHES_PER_TURN


def test_search_cap_resets_on_the_next_turn(knowledge_manager):  # noqa: F811
    messages = [search_call(i, f"q{i}") for i in range(MAX_SEARCHES_PER_TURN)]
    messages.append(AIMessage(content="First."))
    messages.append(search_call(99, "follow-up"))
    messages.append(AIMessage(content="Second."))
    chat = agent_with(knowledge_manager, messages)

    run_turn(chat)
    knowledge_manager.knowledge_base_documents.calls.clear()
    run_turn(chat)

    assert len(knowledge_manager.knowledge_base_documents.calls) == 1


# --- Token usage -------------------------------------------------------------


def test_token_usage_adds_up_every_model_call():
    usage = sum_token_usage(
        {
            "search-step": {"input_tokens": 500, "output_tokens": 20, "total_tokens": 520},
            "answer-step": {"input_tokens": 900, "output_tokens": 300, "total_tokens": 1200},
        }
    )

    assert usage == {"input_tokens": 1400, "output_tokens": 320, "total_tokens": 1720}


def test_turn_reports_usage_of_search_and_answer_steps(knowledge_manager):  # noqa: F811
    search_step = search_call(0, "LangChain")
    search_step.id = "step-1"
    search_step.usage_metadata = {"input_tokens": 500, "output_tokens": 20, "total_tokens": 520}
    answer_step = AIMessage(
        content="LangChain is on Hold.",
        id="step-2",
        usage_metadata={"input_tokens": 900, "output_tokens": 300, "total_tokens": 1200},
    )
    chat = agent_with(knowledge_manager, [search_step, answer_step])

    text = run_turn(chat)

    assert '"prompt_tokens":1400' in text.replace(" ", "")
    assert '"completion_tokens":320' in text.replace(" ", "")
