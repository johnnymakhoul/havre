# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Contract for plain text chat (/api/prompt without documents, follow-up, explore).

Runs against StreamingChat and AgentChat: whichever the chat manager picks, a
text turn must stream the same answer and leave the same memory behind.
"""

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage

from llms.agent_chat import AgentChat
from llms.agent_runner import MockAgentModel
from llms.chats import StreamingChat
from llms.clients import (
    HaivenAIMessage,
    HaivenHumanMessage,
    HaivenSystemMessage,
    MockModelClient,
)
from llms.web_search import WebSearchResult
from prompts.prompt_request import build_prompt_request
from tests.test_document_chat_contract import FailingToolModel, ScriptedToolModel


def knowledge_manager():
    km = MagicMock()
    km.get_system_message.return_value = "You are Haiven."
    km.knowledge_base_markdown.aggregate_all_contexts.return_value = None
    return km


def chat_client():
    client = MagicMock()
    client.model_config.lite_id = "gemini/test-model"
    return client


def build_streaming_chat(answers, model_error=None):
    client = chat_client()
    if model_error:
        client.stream.side_effect = model_error
    else:
        client.stream.side_effect = [
            iter([{"content": a[: len(a) // 2]}, {"content": a[len(a) // 2 :]}]) for a in answers
        ]
    return StreamingChat(client, knowledge_manager())


def build_agent_chat(answers, model_error=None):
    chat = AgentChat(chat_client(), knowledge_manager())
    if model_error:
        model = FailingToolModel(messages=iter([]))
        object.__setattr__(model, "error", model_error)
    else:
        model = ScriptedToolModel(messages=iter([AIMessage(content=a) for a in answers]))
    chat._new_model = lambda: model
    return chat


@pytest.fixture(params=["legacy", "agent"])
def build_chat(request):
    return {"legacy": build_streaming_chat, "agent": build_agent_chat}[request.param]


def text_of(chat, message, user_query=None):
    return "".join(str(event) for event in chat.run(message, user_query))


# --- Contract ----------------------------------------------------------------------


def test_streams_the_answer(build_chat):
    chat = build_chat(["Paris is the capital of France."])

    assert text_of(chat, "What is the capital of France?") == "Paris is the capital of France."


def test_memory_after_one_turn(build_chat):
    chat = build_chat(["Paris."])

    text_of(chat, "Capital of France?")

    assert [type(m) for m in chat.memory] == [
        HaivenSystemMessage,
        HaivenHumanMessage,
        HaivenAIMessage,
    ]
    assert [m.content for m in chat.memory[1:]] == ["Capital of France?", "Paris."]


def test_memory_keeps_the_users_words_when_the_prompt_was_rendered(build_chat):
    chat = build_chat(["Here are your stories."])

    text_of(chat, "<long rendered prompt template>", user_query="Write user stories")

    assert chat.memory[1].content == "Write user stories"


def test_follow_up_turns_continue_the_conversation(build_chat):
    chat = build_chat(["Paris.", "About 2 million."])
    text_of(chat, "Capital of France?")

    second = text_of(chat, "How many people live there?")

    assert second == "About 2 million."
    assert [m.content for m in chat.memory[1:]] == [
        "Capital of France?",
        "Paris.",
        "How many people live there?",
        "About 2 million.",
    ]


def test_model_error_is_reported_and_does_not_raise(build_chat):
    chat = build_chat([], model_error=RuntimeError("model is down"))

    assert "model is down" in text_of(chat, "Hello")


# --- Agent only --------------------------------------------------------------------


def test_grounded_text_prompt_searches_the_web_and_sends_sources():
    chat = AgentChat(chat_client(), knowledge_manager(), web_search=True)
    search_step = AIMessage(
        content="",
        tool_calls=[{"name": "web_search", "args": {"query": "EU AI Act"}, "id": "c1"}],
    )
    chat._new_model = lambda: ScriptedToolModel(
        messages=iter([search_step, AIMessage(content="The EU AI Act applies from 2026.")])
    )
    chat._search = lambda model, query: WebSearchResult(
        findings="Applies from August 2026.",
        sources=[{"url": "https://redirect/1", "title": "europa.eu"}],
        usage={},
    )

    text = text_of(chat, "When does the EU AI Act apply?")

    assert "The EU AI Act applies from 2026." in text
    assert "europa.eu" in text


def test_mock_mode_answers_with_the_mock_content():
    model = MockAgentModel()

    reply = model.invoke("Write user stories")

    assert reply.content.startswith("[Mock response]")


def test_mock_mode_returns_the_legacy_mock_json_for_json_requests():
    message = "Return the scenarios as JSON"
    legacy = "".join(
        r.choices[0].delta.content for r in MockModelClient().completion([{"content": message}])
    )

    assert MockAgentModel().invoke(message).content == legacy
    assert "Mock scenario 1" in legacy


# --- Request building (shared by /api/prompt and, later, the pipeline) --------------


def prompt_lists(json_output=False, grounded=False, **frontmatter):
    prompts = MagicMock()
    prompts.render_prompt.return_value = ("rendered prompt", None)
    prompts.produces_json_output.return_value = json_output
    prompts.get.return_value = MagicMock(metadata={"grounded": grounded, **frontmatter})
    return prompts


@pytest.mark.parametrize(
    "frontmatter, skills",
    [
        ({}, []),
        ({"skills": ["method/adr-writing", "stack/kafka"]}, ["method/adr-writing", "stack/kafka"]),
        ({"skills": "method/adr-writing"}, ["method/adr-writing"]),
    ],
)
def test_request_carries_the_prompts_skills(frontmatter, skills):
    request = build_prompt_request(prompt_lists(**frontmatter), prompt_lists(), "adr-cards", "x")

    assert request.skills == skills


def test_request_without_prompt_has_no_skills():
    assert build_prompt_request(prompt_lists(), prompt_lists(), None, "hello").skills == []


def test_request_without_prompt_sends_the_user_input_as_text():
    request = build_prompt_request(prompt_lists(), prompt_lists(), None, "hello")

    assert (request.prompt, request.json_output, request.web_search) == ("hello", False, False)


def test_request_renders_cards_prompts_and_marks_grounded_ones():
    chat_prompts = prompt_lists(json_output=True, grounded=True)

    request = build_prompt_request(chat_prompts, prompt_lists(), "market-research", "idea")

    assert request.prompt == "rendered prompt"
    assert request.json_output and request.web_search
    assert request.prompt_id == "market-research"


def test_guided_prompts_come_from_the_guided_list():
    guided = prompt_lists()

    build_prompt_request(prompt_lists(), guided, "guided-onboarding", "hi")

    guided.render_prompt.assert_called_once_with(prompt_choice="guided-onboarding", user_input="hi")


def test_json_flag_forces_json_output():
    request = build_prompt_request(prompt_lists(), prompt_lists(), "text-prompt", "x", json=True)

    assert request.json_output
