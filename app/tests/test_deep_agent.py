# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Every Haiven agent is a deep agent: its built-in tools must work inside a turn
without changing what the user sees (only the agent's own answer is streamed)."""
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage

from llms.agent_chat import AgentChat
from llms.agent_runner import is_top_level
from tests.test_document_chat_contract import ScriptedToolModel


def agent_chat(messages):
    km = MagicMock()
    km.get_system_message.return_value = "You are Haiven."
    km.knowledge_base_markdown.aggregate_all_contexts.return_value = None
    client = MagicMock()
    client.model_config.lite_id = "gemini/test-model"
    chat = AgentChat(client, km)
    model = ScriptedToolModel(messages=iter(messages))
    chat._new_model = lambda: model
    return chat


def tool_call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def text_of(chat, message):
    return "".join(str(event) for event in chat.run(message))


def test_planning_inside_a_turn_does_not_change_the_answer():
    chat = agent_chat(
        [
            tool_call(
                "write_todos",
                {"todos": [{"content": "List options", "status": "in_progress"}]},
                "plan-1",
            ),
            AIMessage(content="Here are three options."),
        ]
    )

    text = text_of(chat, "Give me options")

    assert text == "Here are three options."
    assert chat.memory[-1].content == "Here are three options."


def test_sub_agent_output_is_not_streamed_to_the_user():
    chat = agent_chat(
        [
            tool_call(
                "task",
                {"description": "Research competitors", "subagent_type": "general-purpose"},
                "task-1",
            ),
            AIMessage(content="SUB-AGENT NOTES: Choco, Rekki."),  # the sub-agent's reply
            AIMessage(content="Main competitors are Choco and Rekki."),
        ]
    )

    text = text_of(chat, "Who are the competitors?")

    assert "SUB-AGENT NOTES" not in text
    assert text == "Main competitors are Choco and Rekki."


def test_top_level_check_uses_the_checkpoint_namespace():
    assert is_top_level({"langgraph_checkpoint_ns": "model:1"})
    assert is_top_level({})
    assert not is_top_level({"langgraph_checkpoint_ns": "tools:1|model:2"})
