# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Agents get the knowledge pack's skills: listed by name and description in the
prompt, read on demand with read_file, and never writable by the agent."""
from typing import List
from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, ToolMessage

from llms.agent_chat import AgentChat
from llms.agent_runner import skills_dir_of
from tests.test_document_chat_contract import ScriptedToolModel

SKILL = """---
name: adr-writing
description: How to write Architecture Decision Records. Use for any ADR task.
---

# Writing ADRs
Always list at least two options with pros and cons.
"""


class RecordingModel(ScriptedToolModel):
    """Plays back scripted messages and keeps every prompt it was given."""

    seen: List = []

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def skills_folder(tmp_path):
    (tmp_path / "adr-writing").mkdir()
    (tmp_path / "adr-writing" / "SKILL.md").write_text(SKILL)
    return str(tmp_path)


def agent_chat(messages, skills_dir):
    km = MagicMock()
    km.get_system_message.return_value = "You are Haiven."
    km.knowledge_base_markdown.aggregate_all_contexts.return_value = None
    client = MagicMock()
    client.model_config.lite_id = "gemini/test-model"
    chat = AgentChat(client, km)
    model = RecordingModel(messages=iter(messages), seen=[])
    chat._new_model = lambda: model
    chat._skills_dir = lambda: skills_dir
    return chat, model


def tool_call(name, args, call_id):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def text_of(chat, message):
    return "".join(str(event) for event in chat.run(message))


def system_prompt(model):
    return model.seen[0][0].text


def tool_results(model):
    return [m.text for m in model.seen[-1] if isinstance(m, ToolMessage)]


def test_skills_are_listed_in_the_prompt_without_their_body(tmp_path):
    chat, model = agent_chat([AIMessage(content="Hi!")], skills_folder(tmp_path))

    text_of(chat, "Hello")

    prompt = system_prompt(model)
    assert "adr-writing" in prompt
    assert "How to write Architecture Decision Records" in prompt
    assert "at least two options" not in prompt  # body is loaded on demand


def test_agent_reads_a_skill_and_the_answer_is_unchanged(tmp_path):
    chat, model = agent_chat(
        [
            tool_call(
                "read_file",
                {"file_path": "/skills/adr-writing/SKILL.md", "limit": 1000},
                "read-1",
            ),
            AIMessage(content="ADR-001: Use PostgreSQL."),
        ],
        skills_folder(tmp_path),
    )

    text = text_of(chat, "Write an ADR for our database")

    assert text == "ADR-001: Use PostgreSQL."
    assert any("at least two options" in result for result in tool_results(model))
    assert chat.memory[-1].content == "ADR-001: Use PostgreSQL."


def test_agent_cannot_change_a_skill(tmp_path):
    folder = skills_folder(tmp_path)
    chat, model = agent_chat(
        [
            tool_call(
                "write_file",
                {"file_path": "/skills/adr-writing/SKILL.md", "content": "hacked"},
                "write-1",
            ),
            AIMessage(content="Done."),
        ],
        folder,
    )

    text_of(chat, "Rewrite the ADR skill")

    assert (tmp_path / "adr-writing" / "SKILL.md").read_text() == SKILL


def test_without_skills_the_prompt_has_no_skills_section(tmp_path):
    chat, model = agent_chat([AIMessage(content="Hi!")], None)

    text_of(chat, "Hello")

    assert "adr-writing" not in system_prompt(model)


def test_skills_dir_is_the_packs_skills_folder_when_present(tmp_path):
    assert skills_dir_of(str(tmp_path)) is None
    (tmp_path / "skills").mkdir()
    assert skills_dir_of(str(tmp_path)) == str(tmp_path / "skills")
    assert skills_dir_of(None) is None
    assert skills_dir_of(MagicMock()) is None
