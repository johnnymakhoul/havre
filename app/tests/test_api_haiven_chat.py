# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The coordinator chat API with a scripted model: turns stream events, threads
keep their history, approvals pause and resume, runs started from the chat are
readable through the workflow routes, and bad requests get the right status."""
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
