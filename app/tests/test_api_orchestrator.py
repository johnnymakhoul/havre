# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""/api/orchestrator/definition with a fake stage runner, and its toggle."""
import json
import threading
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from api.api_orchestrator import ApiOrchestrator
from api.boba_api import BobaApi
from orchestration.workflows.definition.graph import build_definition_graph
from persistence.sqlite_data_repository import SqliteDataRepository
from tests.test_definition_graph import CATALOGUE, FakeRunner

ROUTE = "/api/orchestrator/definition"


def parse_sse(text):
    events = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


@pytest.fixture
def repository(tmp_path):
    return SqliteDataRepository(str(tmp_path / "haiven.db"))


@pytest.fixture
def runner(repository):
    return FakeRunner(repository)


@pytest.fixture
def client(repository, runner):
    app = FastAPI()
    graph = build_definition_graph(runner, CATALOGUE, repository, InMemorySaver())
    ApiOrchestrator(app, graph, CATALOGUE, repository)
    return TestClient(app)


def start(client, **body):
    response = client.post(f"{ROUTE}/runs", json={"brief": "Build a shop", "project_id": "p1", **body})
    return response, parse_sse(response.text) if response.status_code == 200 else []


def test_stages_are_listed(client):
    stages = client.get(f"{ROUTE}/stages").json()["stages"]
    assert [stage["key"] for stage in stages] == ["objectives", "requirements", "wbs"]
    assert stages[0]["promptId"] == "p-objectives"


def test_start_streams_until_the_first_review(client):
    response, events = start(client)
    run_id = response.headers["X-Run-Id"]
    assert "X-Run-Id" in response.headers["Access-Control-Expose-Headers"]
    assert response.headers["content-type"].startswith("text/event-stream")
    assert [kind for kind, _ in events] == ["stage_started", "stage_cards", "interrupt"]
    assert events[1][1]["cards"][0]["title"] == "Objectives card"
    assert events[2][1] == {"stage": "objectives", "reason": "review", "runId": run_id}

    run = client.get(f"{ROUTE}/runs/{run_id}").json()
    assert run["paused"] is True and run["done"] is False and run["running"] is False
    assert run["review"]["stage"] == "objectives"
    assert run["workflow"]["stages"][0]["status"] == "in-review"


def test_resume_continues_and_the_run_finishes(client):
    response, _ = start(client, stage_keys=["wbs", "objectives"])  # put in workflow order
    run_id = response.headers["X-Run-Id"]

    events = parse_sse(client.post(f"{ROUTE}/runs/{run_id}/resume", json={"action": "approve"}).text)
    assert events[0] == ("stage_started", {"type": "stage_started", "stage": "wbs", "runId": run_id})

    events = parse_sse(client.post(f"{ROUTE}/runs/{run_id}/resume", json={"action": "approve"}).text)
    assert events[-1][0] == "done"
    run = client.get(f"{ROUTE}/runs/{run_id}").json()
    assert run["done"] is True and run["paused"] is False
    assert run["workflow"]["status"] == "completed"


def test_auto_pilot_and_specs_options(client):
    _, events = start(client, auto_pilot=True, with_specs=True)
    kinds = [kind for kind, _ in events]
    assert "interrupt" not in kinds and kinds[-1] == "done"
    assert kinds.count("stage_spec") == 3


def test_run_uses_the_active_project_by_default(client, repository):
    response = client.post(f"{ROUTE}/runs", json={"brief": "Build a shop", "stage_keys": ["objectives"]})
    project_id = repository.get_active_project_id()
    assert repository.get_workflow(project_id)["runId"] == response.headers["X-Run-Id"]


@pytest.mark.parametrize(
    "body, detail",
    [
        ({"brief": "   "}, "brief"),
        ({"brief": "x", "stage_keys": ["objectives", "nope"]}, "nope"),
        ({"brief": "x", "stage_keys": []}, "at least one"),
    ],
)
def test_invalid_starts_are_rejected(client, body, detail):
    response = client.post(f"{ROUTE}/runs", json=body)
    assert response.status_code == 400
    assert detail in response.json()["detail"]


def test_invalid_resumes_are_rejected(client):
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]
    resume = lambda body: client.post(f"{ROUTE}/runs/{run_id}/resume", json=body)  # noqa: E731

    assert resume({"action": "dance"}).status_code == 400
    assert resume({"action": "refine"}).status_code == 400
    assert resume({"action": "edit"}).status_code == 400
    assert client.post(f"{ROUTE}/runs/nope/resume", json={"action": "approve"}).status_code == 404
    assert client.get(f"{ROUTE}/runs/nope").status_code == 404

    _, events = start(client, auto_pilot=True)
    finished = events[-1][1]["runId"]
    assert client.post(f"{ROUTE}/runs/{finished}/resume", json={"action": "approve"}).status_code == 409


def test_a_run_is_resumed_once_at_a_time(client, runner):
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]

    entered, release = threading.Event(), threading.Event()
    original = runner.generate_cards

    def slow_generate(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original(*args, **kwargs)

    runner.generate_cards = slow_generate
    first = {}
    thread = threading.Thread(
        target=lambda: first.update(
            response=client.post(f"{ROUTE}/runs/{run_id}/resume", json={"action": "approve"})
        )
    )
    thread.start()
    assert entered.wait(5)
    second = client.post(f"{ROUTE}/runs/{run_id}/resume", json={"action": "approve"})
    release.set()
    thread.join(5)

    assert second.status_code == 409
    assert first["response"].status_code == 200


def test_a_graph_failure_is_streamed_as_an_error(repository):
    graph = MagicMock()
    graph.stream.side_effect = RuntimeError("checkpoint store unavailable")
    app = FastAPI()
    ApiOrchestrator(app, graph, CATALOGUE, repository)
    response = TestClient(app).post(f"{ROUTE}/runs", json={"brief": "x", "project_id": "p1"})
    assert parse_sse(response.text)[-1][0] == "error"


# --- toggle: the routes exist only when a checkpointer is injected --------


def boba_app(repository, checkpointer):
    prompts_factory = MagicMock()
    prompts_factory.create_chat_prompt_list.return_value = MagicMock()
    config_service = MagicMock()
    config_service.load_sandbox_provider.return_value = "e2b"
    config_service.is_api_key_auth_enabled.return_value = False
    boba = BobaApi(
        prompts_factory,
        MagicMock(),
        MagicMock(),
        config_service,
        MagicMock(),
        MagicMock(),
        data_repository=repository,
        definition_checkpointer=checkpointer,
    )
    app = FastAPI()
    boba.add_endpoints(app)
    return TestClient(app)


def test_routes_are_absent_when_the_toggle_is_off(repository):
    assert boba_app(repository, None).get(f"{ROUTE}/stages").status_code == 404


def test_routes_are_present_when_the_toggle_is_on(repository):
    response = boba_app(repository, InMemorySaver()).get(f"{ROUTE}/stages")
    assert response.status_code == 200
    assert len(response.json()["stages"]) == 15


def test_a_run_keeps_going_when_the_client_disconnects(client, runner):
    """A page reload mid-stage must not lose the stage: the run reaches its review."""
    entered, release = threading.Event(), threading.Event()
    original = runner.generate_cards

    def slow_generate(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original(*args, **kwargs)

    runner.generate_cards = slow_generate
    with client.stream("POST", f"{ROUTE}/runs", json={"brief": "Build a shop", "project_id": "p1"}) as response:
        run_id = response.headers["X-Run-Id"]
        assert entered.wait(5)
    # the client has gone; the stage finishes anyway
    release.set()

    for _ in range(50):
        run = client.get(f"{ROUTE}/runs/{run_id}").json()
        if run["paused"]:
            break
        threading.Event().wait(0.1)
    assert run["paused"] is True and run["running"] is False
    assert run["workflow"]["stages"][0]["cards"][0]["title"] == "Objectives card"
