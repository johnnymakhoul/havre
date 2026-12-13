# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Haiven coordinator agent with a scripted model on a SQLite checkpointer:
starting a workflow always pauses for approval; approve, edit and reject do
what they say; reading tools never pause; MOCK_AI starts nothing."""
import json

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.types import Command

from llms.agent_runner import MockAgentModel, TurnContext
from orchestration.agents.haiven.coordinator import build_haiven_coordinator, research_subagent
from orchestration.agents.haiven.tools import started_run
from orchestration.checkpointer import sqlite_checkpointer
from tests.test_haiven_tools import Setup, repository  # noqa: F401 (fixture)


class ScriptedModel(BaseChatModel):
    """Answers each call with the next scripted message; records what it saw."""

    script: list
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen.append(list(messages))
        message = self.script.pop(0) if self.script else AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=message)])


def call(name, args, call_id="c1"):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


@pytest.fixture
def checkpointer(tmp_path):
    return sqlite_checkpointer(str(tmp_path / "checkpoints.db"))


def coordinator(setup, model, checkpointer):
    research = research_subagent(TurnContext())
    return build_haiven_coordinator(model, list(setup.tools.values()), research, checkpointer)


CONFIG = {"configurable": {"thread_id": "chat-1"}}


def ask(agent, text):
    return agent.invoke({"messages": [{"role": "user", "content": text}]}, CONFIG)


def tool_results(result, name):
    return [m for m in result["messages"] if isinstance(m, ToolMessage) and m.name == name]


def test_start_delivery_pauses_and_approve_starts_it(repository, checkpointer):  # noqa: F811
    setup = Setup(repository)
    model = ScriptedModel(script=[call("start_delivery", {"project_id": "p1"})], seen=[])
    agent = coordinator(setup, model, checkpointer)

    result = ask(agent, "Build it")
    request = result["__interrupt__"][0].value["action_requests"][0]
    assert request["name"] == "start_delivery" and request["args"] == {"project_id": "p1"}
    assert not setup.delivery_api.runs._running  # nothing started yet

    result = agent.invoke(Command(resume={"decisions": [{"type": "approve"}]}), CONFIG)
    started = started_run(tool_results(result, "start_delivery")[0].content)
    setup.wait(setup.delivery_api.runs, started["runId"])
    assert setup.delivery_api.read_run(started["runId"])["paused"]


def test_edit_starts_with_the_edited_arguments(repository, checkpointer):  # noqa: F811
    setup = Setup(repository)
    model = ScriptedModel(script=[call("start_delivery", {"project_id": "p1", "max_concurrency": 3})], seen=[])
    agent = coordinator(setup, model, checkpointer)
    ask(agent, "Build it")

    edited = {"name": "start_delivery", "args": {"project_id": "p1", "max_concurrency": 2}}
    result = agent.invoke(Command(resume={"decisions": [{"type": "edit", "edited_action": edited}]}), CONFIG)
    started = started_run(tool_results(result, "start_delivery")[0].content)
    setup.wait(setup.delivery_api.runs, started["runId"])
    assert setup.delivery_api.read_run(started["runId"])["maxConcurrency"] == 2


def test_reject_starts_nothing_and_the_model_sees_the_message(repository, checkpointer):  # noqa: F811
    setup = Setup(repository)
    model = ScriptedModel(script=[call("start_definition", {"brief": "A shop", "project_id": "p1"})], seen=[])
    agent = coordinator(setup, model, checkpointer)
    ask(agent, "Define a shop")

    agent.invoke(
        Command(resume={"decisions": [{"type": "reject", "message": "use only the first five stages"}]}),
        CONFIG,
    )
    assert not setup.definition_api.runs._running
    last_seen = model.seen[-1]
    assert any("use only the first five stages" in str(m.content) for m in last_seen)


def test_preview_does_not_pause(repository, checkpointer):  # noqa: F811
    setup = Setup(repository)
    model = ScriptedModel(script=[call("preview_delivery", {"project_id": "p1"})], seen=[])
    agent = coordinator(setup, model, checkpointer)
    result = ask(agent, "What would the waves be?")
    assert "__interrupt__" not in result
    assert json.loads(tool_results(result, "preview_delivery")[0].content)["waves"]


def test_follow_up_keeps_the_thread(repository, checkpointer):  # noqa: F811
    setup = Setup(repository)
    model = ScriptedModel(script=[AIMessage(content="Hello"), AIMessage(content="Again")], seen=[])
    agent = coordinator(setup, model, checkpointer)
    ask(agent, "first")
    ask(agent, "second")
    assert [m.content for m in model.seen[-1] if m.type == "human"] == ["first", "second"]


def test_mock_model_answers_and_starts_nothing(repository, checkpointer):  # noqa: F811
    setup = Setup(repository)
    agent = coordinator(setup, MockAgentModel(), checkpointer)
    result = ask(agent, "Build everything")
    assert "__interrupt__" not in result
    assert result["messages"][-1].content
    assert not setup.delivery_api.runs._running and not setup.definition_api.runs._running


def test_research_subagent_has_only_search_tools_and_skills():
    class Base:
        pass

    plain = research_subagent(TurnContext())
    assert plain["tools"] == [] and "skills" not in plain

    full = research_subagent(
        TurnContext(), knowledge_base=Base(), document_keys=["doc"], model_lite_id="gemini/x",
        search=lambda *a: None, with_skills=True,
    )
    assert [t.name for t in full["tools"]] == ["search_knowledge", "web_search"]
    assert full["skills"] == ["/skills/"]
