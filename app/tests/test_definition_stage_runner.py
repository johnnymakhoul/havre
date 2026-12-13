# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""StageRunner runs a stage's prompts the way the API routes run them."""
import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api.api_basics import ApiBasics
from api.api_multi_step import ApiMultiStep
from llms.clients import HaivenAIMessage, HaivenHumanMessage, HaivenSystemMessage
from orchestration.workflows.definition.stage_runner import StageError, StageRunner
from orchestration.workflows.definition.stages import Stage
from persistence.sqlite_data_repository import SqliteDataRepository

STAGE = Stage(
    key="adr",
    sectionKey="architecture",
    title="ADRs",
    promptId="adr-cards",
    followUpId="adr-spec",
)


class FakeSession:
    """A chat session that answers with a fixed text, or fails."""

    def __init__(self, answer="", chunks=None):
        self.answer = answer
        self.chunks = chunks
        self.memory = [HaivenSystemMessage(content="system")]
        self.prompts = []
        self.logged = None

    def log_run(self, extra):
        self.logged = extra

    def run(self, message):
        self.prompts.append(message)
        self.memory.append(HaivenHumanMessage(content=message))
        if self.answer:
            self.memory.append(HaivenAIMessage(content=self.answer))
        yield from self.chunks if self.chunks is not None else [json.dumps({"data": self.answer})]


class FakeChatManager:
    def __init__(self, session):
        self.session = session
        self.calls = []
        self.chat_session_memory = MagicMock()

    def json_chat(self, **kwargs):
        self.calls.append(("json", kwargs))
        return "session-1", self.session

    def streaming_chat(self, **kwargs):
        self.calls.append(("streaming", kwargs))
        return "session-2", self.session


def fake_prompts(grounded=False, skills=None, framing="Framing:"):
    prompts = MagicMock()
    prompts.render_prompt.side_effect = lambda prompt_choice, user_input, **_: (
        f"<{prompt_choice}>{user_input}",
        None,
    )
    metadata = {"grounded": grounded, "output_framing": framing}
    if skills:
        metadata["skills"] = skills
    prompts.get.return_value = MagicMock(metadata=metadata)
    prompts.produces_json_output.return_value = True
    return prompts


def repository_with_pinned_skill(tmp_path):
    repository = SqliteDataRepository(str(tmp_path / "haiven.db"))
    project = repository.add_project({"name": "P", "skills": ["stack/kafka"]})
    return repository, project["id"]


def api_app():
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test")
    return app


def runner_for(session, repository, prompts=None):
    manager = FakeChatManager(session)
    prompts = prompts or fake_prompts(grounded=True, skills=["method/adr-writing"])
    runner = StageRunner(manager, prompts, MagicMock(), MagicMock(lite_id="model"), repository)
    return runner, manager


def test_cards_are_generated_like_api_prompt(tmp_path):
    repository, project_id = repository_with_pinned_skill(tmp_path)
    session = FakeSession(answer='[{"title": "Use Kafka"}]')
    runner, manager = runner_for(session, repository)

    cards = runner.generate_cards(STAGE, "Build a shop", "CONTEXT", project_id=project_id)

    assert cards == [{"title": "Use Kafka"}]
    kind, kwargs = manager.calls[0]
    assert kind == "json"
    assert kwargs["user_context"] == "CONTEXT"
    options = kwargs["options"]
    assert options.prompt_id == "adr-cards"
    assert options.web_search is True
    assert options.skills == ["method/adr-writing", "stack/kafka"]  # prompt's, then pinned
    assert session.prompts == ["<adr-cards>Build a shop"]
    assert session.logged["prompt_id"] == "adr-cards"
    manager.chat_session_memory._persist_session.assert_called_once_with("session-1")


def test_cards_prompt_matches_what_the_api_sends(tmp_path):
    """Same prompt, user context and options as POST /api/prompt with json."""
    repository, project_id = repository_with_pinned_skill(tmp_path)
    prompts = fake_prompts(grounded=True, skills=["method/adr-writing"])

    api_session = FakeSession(answer="[]")
    api_manager = FakeChatManager(api_session)
    app = api_app()
    ApiBasics(
        app, api_manager, MagicMock(lite_id="model"), MagicMock(), MagicMock(), prompts,
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), data_repository=repository,
    )
    TestClient(app).post(
        "/api/prompt",
        json={
            "userinput": "Build a shop\n\nRefinement Request: mobile",
            "promptid": "adr-cards",
            "userContext": "CONTEXT",
            "json": True,
            "projectId": project_id,
        },
    )

    runner_session = FakeSession(answer="[]")
    runner, runner_manager = runner_for(runner_session, repository, prompts)
    runner.generate_cards(STAGE, "Build a shop", "CONTEXT", refine="mobile", project_id=project_id)

    assert runner_session.prompts == api_session.prompts
    api_kwargs, runner_kwargs = api_manager.calls[0][1], runner_manager.calls[0][1]
    assert runner_kwargs["user_context"] == api_kwargs["user_context"]
    for field in ("prompt_id", "web_search", "skills", "in_chunks"):
        assert getattr(runner_kwargs["options"], field) == getattr(api_kwargs["options"], field)


def test_refinement_is_added_to_the_brief(tmp_path):
    repository, project_id = repository_with_pinned_skill(tmp_path)
    session = FakeSession(answer="[]")
    runner, _ = runner_for(session, repository)
    runner.generate_cards(STAGE, "Brief", "", refine="focus on mobile", project_id=project_id)
    assert session.prompts == ["<adr-cards>Brief\n\nRefinement Request: focus on mobile"]


def test_model_errors_raise_and_unparsable_answers_give_no_cards(tmp_path):
    repository, project_id = repository_with_pinned_skill(tmp_path)
    failing = FakeSession(chunks=["data: {'data': '[ERROR]: rate limited'}\n\n"])
    runner, _ = runner_for(failing, repository)
    with pytest.raises(StageError, match="rate limited"):
        runner.generate_cards(STAGE, "Brief", "", project_id=project_id)

    runner, _ = runner_for(FakeSession(answer="Sorry, I cannot help"), repository)
    assert runner.generate_cards(STAGE, "Brief", "", project_id=project_id) == []


def test_spec_is_rendered_like_api_follow_up(tmp_path):
    repository, _ = repository_with_pinned_skill(tmp_path)
    prompts = fake_prompts()
    cards = [{"title": "Use Kafka", "content": "Events", "summary": "ignored"}]

    api_session = FakeSession(answer="spec")
    app = api_app()
    ApiMultiStep(app, FakeChatManager(api_session), MagicMock(), prompts)
    TestClient(app).post(
        "/api/prompt/follow-up",
        json={
            "userinput": "Build a shop",
            "promptid": "adr-spec",
            "previous_promptid": "adr-cards",
            "scenarios": cards,
            "userContext": "CONTEXT",
        },
    )

    runner_session = FakeSession(answer="spec")
    runner, manager = runner_for(runner_session, repository, prompts)
    assert runner.generate_spec(STAGE, "Build a shop", "CONTEXT", cards) == "spec"

    assert runner_session.prompts == api_session.prompts
    assert "**Use Kafka**\\n**REVISED BY ME:** Events" in runner_session.prompts[0]
    kind, kwargs = manager.calls[0]
    assert kind == "streaming" and kwargs["user_context"] == "CONTEXT"


def test_empty_spec_is_an_error(tmp_path):
    repository, _ = repository_with_pinned_skill(tmp_path)
    runner, _ = runner_for(FakeSession(answer="", chunks=["Model unavailable"]), repository, fake_prompts())
    with pytest.raises(StageError, match="No specification"):
        runner.generate_spec(STAGE, "Brief", "", [])


def test_cards_are_saved_for_the_stage_prompt(tmp_path):
    repository, project_id = repository_with_pinned_skill(tmp_path)
    runner, _ = runner_for(FakeSession(), repository)
    saved = runner.save_cards(project_id, STAGE, [{"title": "A"}])
    assert saved[0]["id"]
    assert repository.get_cards(project_id, "adr-cards") == saved


def test_a_stage_turn_runs_outside_the_workflow_graph(tmp_path):
    """Inside a graph node, LangChain's context would make the stage's agent a
    nested subgraph, and its answer would not count as top-level (no cards)."""
    from typing import TypedDict

    from langchain_core.runnables.config import var_child_runnable_config
    from langgraph.graph import END, START, StateGraph

    seen = {}

    class ContextCheckingSession(FakeSession):
        def run(self, message):
            seen["parent_config"] = var_child_runnable_config.get()
            yield from super().run(message)

    repository, project_id = repository_with_pinned_skill(tmp_path)
    runner, _ = runner_for(ContextCheckingSession(answer='[{"title": "A"}]'), repository)

    class State(TypedDict):
        cards: list

    def node(state):
        return {"cards": runner.generate_cards(STAGE, "Brief", "", project_id=project_id)}

    graph = StateGraph(State)
    graph.add_node("stage", node)
    graph.add_edge(START, "stage")
    graph.add_edge("stage", END)
    result = graph.compile().invoke({"cards": []})

    assert result["cards"] == [{"title": "A"}]
    assert seen["parent_config"] is None
