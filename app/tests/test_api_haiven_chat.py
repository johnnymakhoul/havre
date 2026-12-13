# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The coordinator chat API with a scripted model: turns stream events, threads
keep their history, approvals pause and resume, runs started from the chat are
readable through the workflow routes, and bad requests get the right status."""
import json
import threading

import pytest
from fastapi import FastAPI
from langchain_core.messages import AIMessage

from api.api_haiven_chat import ApiHaivenChat
from orchestration.agents.haiven.coordinator import CoordinatorFactory
from orchestration.checkpointer import sqlite_checkpointer
from tests.test_api_delivery import parse_sse
from tests.test_haiven_coordinator import ScriptedModel, call
from tests.test_haiven_tools import Setup, repository  # noqa: F401 (fixture)

ROUTE = "/api/orchestrator/chat"


@pytest.fixture
def world(repository, tmp_path):  # noqa: F811
    setup = Setup(repository)
    model = ScriptedModel(script=[], seen=[])
    factory = CoordinatorFactory(
        list(setup.tools.values()),
        sqlite_checkpointer(str(tmp_path / "chat.db")),
        model_factory=lambda: model,
    )
    app = FastAPI()
    ApiHaivenChat(app, factory)
    # the workflow routes, for reading runs back
    setup.client.app.router.routes.extend(app.router.routes)
    return setup, model, setup.client


def say(client, message, thread_id=None):
    body = {"message": message, **({"thread_id": thread_id} if thread_id else {})}
    response = client.post(ROUTE, json=body)
    return response, parse_sse(response.text) if response.status_code == 200 else []


def kinds(events):
    return [kind for kind, _ in events]


def test_a_new_thread_streams_content_and_ends(world):
    setup, model, client = world
    model.script.append(AIMessage(content="Hello there"))
    response, events = say(client, "hi")
    assert response.status_code == 200
    thread_id = response.headers["X-Thread-Id"]
    assert thread_id.startswith("chat-")
    assert kinds(events)[-1] == "end"
    assert "".join(data["text"] for kind, data in events if kind == "content") == "Hello there"


def test_a_follow_up_keeps_the_history(world):
    setup, model, client = world
    model.script += [AIMessage(content="one"), AIMessage(content="two")]
    response, _ = say(client, "first")
    say(client, "second", response.headers["X-Thread-Id"])
    assert [m.content for m in model.seen[-1] if m.type == "human"] == ["first", "second"]


def test_approval_resume_and_run_visible_on_its_route(world):
    setup, model, client = world
    model.script += [call("preview_delivery", {"project_id": "p1"}), call("start_delivery", {"project_id": "p1"}, "c2")]
    response, events = say(client, "build it")
    thread_id = response.headers["X-Thread-Id"]
    assert "step" in kinds(events) and kinds(events)[-2:] == ["approval", "end"]
    approval = next(data for kind, data in events if kind == "approval")
    assert approval["action_requests"][0]["name"] == "start_delivery"

    thread = client.get(f"{ROUTE}/{thread_id}").json()
    assert thread["approval"] and thread["messages"][0] == {"role": "user", "content": "build it"}
    assert client.post(ROUTE, json={"message": "more", "thread_id": thread_id}).status_code == 409

    response = client.post(f"{ROUTE}/{thread_id}/resume", json={"type": "approve"})
    events = parse_sse(response.text)
    run = next(data for kind, data in events if kind == "run")
    assert run["workflow"] == "delivery" and run["projectId"] == "p1"
    setup.wait(setup.delivery_api.runs, run["runId"])
    assert client.get(f"/api/orchestrator/delivery/runs/{run['runId']}").json()["paused"]

    thread = client.get(f"{ROUTE}/{thread_id}").json()
    assert thread["approval"] is None and thread["runs"][0]["runId"] == run["runId"]
    assert client.post(f"{ROUTE}/{thread_id}/resume", json={"type": "approve"}).status_code == 409


def test_edit_and_reject_bodies(world):
    setup, model, client = world
    model.script.append(call("start_delivery", {"project_id": "p1"}))
    response, _ = say(client, "build")
    thread_id = response.headers["X-Thread-Id"]
    assert client.post(f"{ROUTE}/{thread_id}/resume", json={"type": "edit"}).status_code == 400
    response = client.post(f"{ROUTE}/{thread_id}/resume", json={"type": "reject", "message": "not yet"})
    assert response.status_code == 200
    assert not setup.delivery_api.runs._running
    assert any("not yet" in str(m.content) for m in model.seen[-1])


def test_todos_are_streamed(world):
    setup, model, client = world
    todos = [{"content": "Preview the plan", "status": "in_progress"}]
    model.script.append(call("write_todos", {"todos": todos}))
    response, events = say(client, "plan it")
    assert next(data for kind, data in events if kind == "todos")["todos"] == todos
    assert client.get(f"{ROUTE}/{response.headers['X-Thread-Id']}").json()["todos"] == todos


@pytest.mark.parametrize(
    "method, path, body, status",
    [
        ("post", ROUTE, {"message": "  "}, 400),
        ("post", f"{ROUTE}/chat-nope/resume", {"type": "approve"}, 404),
        ("post", f"{ROUTE}/chat-nope/resume", {"type": "maybe"}, 400),
        ("get", f"{ROUTE}/chat-nope", None, 404),
    ],
)
def test_bad_requests(world, method, path, body, status):
    _, _, client = world
    response = getattr(client, method)(path, **({"json": body} if body is not None else {}))
    assert response.status_code == status


def test_a_thread_answers_once_at_a_time(world):
    setup, model, client = world
    release = threading.Event()
    original = model._generate

    def slow(*args, **kwargs):
        release.wait(5)
        return original(*args, **kwargs)

    object.__setattr__(model, "_generate", slow)
    model.script.append(AIMessage(content="ok"))
    results = {}
    worker = threading.Thread(target=lambda: results.update(first=say(client, "a", "chat-x")))
    worker.start()
    for _ in range(100):
        if client.get(f"{ROUTE}/chat-x").status_code == 200 or results:
            break
        threading.Event().wait(0.02)
    assert client.post(ROUTE, json={"message": "b", "thread_id": "chat-x"}).status_code == 409
    release.set()
    worker.join(5)
    assert results["first"][0].status_code == 200


# --- wiring: the chat routes exist only with the toggle and a workflow -------


def test_chat_routes_follow_their_toggle(repository):  # noqa: F811
    from langgraph.checkpoint.memory import InMemorySaver

    from tests.test_api_delivery import boba_client

    def status(client):
        return client.post(ROUTE, json={"message": " "}).status_code  # 400 when present

    assert status(boba_client(repository, delivery_checkpointer=InMemorySaver())) == 404
    assert status(boba_client(repository, orchestrator_checkpointer=InMemorySaver())) == 404
    both = boba_client(
        repository, delivery_checkpointer=InMemorySaver(), orchestrator_checkpointer=InMemorySaver()
    )
    assert status(both) == 400
    assert both.get("/api/orchestrator/delivery/plan", params={"project_id": "p1"}).status_code == 200


# --- the same chat with AGENTS_A2A_INTERNAL: agents reached over A2A ---------


@pytest.fixture
def a2a_world(repository, tmp_path):  # noqa: F811
    from api.api_a2a import internal_a2a_coordinator
    from orchestration.agents.haiven.tools import DefinitionAccess, DeliveryAccess
    from tests.test_a2a_agents import FakeResearch
    from tests.test_definition_graph import CATALOGUE

    setup = Setup(repository)
    model = ScriptedModel(script=[], seen=[])
    app = FastAPI()
    tools, prompt_extra, registry = internal_a2a_coordinator(
        app,
        repository,
        FakeResearch(),
        DefinitionAccess(setup.definition_api.runs, CATALOGUE, setup.definition_api.read_run),
        DeliveryAccess(setup.delivery_api.runs, setup.delivery_api.read_run, setup.delivery_api.read_plan),
    )
    factory = CoordinatorFactory(
        tools,
        sqlite_checkpointer(str(tmp_path / "chat.db")),
        model_factory=lambda: model,
        research=False,
        prompt_extra=prompt_extra,
    )
    ApiHaivenChat(app, factory)
    setup.client.app.router.routes.extend(app.router.routes)
    yield setup, model, setup.client, tools
    registry.close()


def test_a2a_approved_start_emits_a_run_event(a2a_world):
    setup, model, client, _ = a2a_world
    model.script += [
        call("ask_agent", {"agent": "delivery", "skill": "preview-delivery", "arguments": {"project_id": "p1"}}),
        call("start_agent_task", {"agent": "delivery", "skill": "start-delivery", "arguments": {"project_id": "p1"}}, "c2"),
    ]
    response, events = say(client, "build it")
    thread_id = response.headers["X-Thread-Id"]
    approval = next(data for kind, data in events if kind == "approval")
    assert approval["action_requests"][0]["name"] == "start_agent_task"
    assert not setup.delivery_api.runs._running  # nothing sent before approval

    events = parse_sse(client.post(f"{ROUTE}/{thread_id}/resume", json={"type": "approve"}).text)
    run = next(data for kind, data in events if kind == "run")
    assert run["workflow"] == "delivery" and run["projectId"] == "p1"
    setup.wait(setup.delivery_api.runs, run["runId"])
    assert client.get(f"/api/orchestrator/delivery/runs/{run['runId']}").json()["paused"]
    assert client.get(f"{ROUTE}/{thread_id}").json()["runs"][0]["runId"] == run["runId"]


def test_a2a_reject_sends_nothing(a2a_world):
    setup, model, client, _ = a2a_world
    model.script.append(
        call("start_agent_task", {"agent": "delivery", "skill": "start-delivery", "arguments": {"project_id": "p1"}})
    )
    response, _ = say(client, "build")
    thread_id = response.headers["X-Thread-Id"]
    events = parse_sse(
        client.post(f"{ROUTE}/{thread_id}/resume", json={"type": "reject", "message": "not yet"}).text
    )
    assert "run" not in kinds(events)
    assert not setup.delivery_api.runs._running


def test_a2a_refused_start_has_no_run_event(a2a_world):
    setup, model, client, _ = a2a_world
    model.script.append(
        call("start_agent_task", {"agent": "delivery", "skill": "start-delivery", "arguments": {"project_id": "empty"}})
    )
    response, _ = say(client, "build")
    events = parse_sse(
        client.post(f"{ROUTE}/{response.headers['X-Thread-Id']}/resume", json={"type": "approve"}).text
    )
    assert "run" not in kinds(events)
    assert any("There are no open tasks to deliver" in str(m.content) for m in model.seen[-1])


def test_a2a_research_shows_as_a_tool_step(a2a_world):
    setup, model, client, _ = a2a_world
    model.script += [
        call("ask_agent", {"agent": "research", "skill": "research", "arguments": {"instruction": "Compare A and B"}}),
        AIMessage(content="Here is the comparison."),
    ]
    _, events = say(client, "compare A and B")
    steps = [data for kind, data in events if kind == "step"]
    assert any("ask_agent" in json.dumps(step) for step in steps)
    assert any("Report on: Compare A and B" in str(m.content) for m in model.seen[-1])


def test_a2a_mounts_follow_their_toggle(repository):  # noqa: F811
    from langgraph.checkpoint.memory import InMemorySaver

    from tests.test_api_delivery import boba_client

    card = "/a2a/delivery/.well-known/agent-card.json"
    checkpointers = dict(delivery_checkpointer=InMemorySaver(), orchestrator_checkpointer=InMemorySaver())
    assert boba_client(repository, **checkpointers).get(card).status_code == 404
    on = boba_client(repository, a2a=True, **checkpointers)
    assert on.get(card).status_code == 200
    assert on.get("/a2a/definition/.well-known/agent-card.json").status_code == 404
