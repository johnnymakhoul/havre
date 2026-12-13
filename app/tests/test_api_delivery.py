# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""/api/orchestrator/delivery with a fake task runner."""
import json
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from api.api_delivery import ApiDelivery
from orchestration.workflows.delivery.graph import build_delivery_graph
from persistence.sqlite_data_repository import SqliteDataRepository
from tests.test_delivery_graph import DIAMOND, FakeRunner, task

ROUTE = "/api/orchestrator/delivery"


def parse_sse(text):
    events = []
    for block in text.strip().split("\n\n"):
        if not block.strip():
            continue
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


@pytest.fixture
def repository(tmp_path):
    repository = SqliteDataRepository(str(tmp_path / "haiven.db"))
    repository.save_tasks(project_id="p1", tasks=DIAMOND)
    return repository


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def client(repository, runner):
    app = FastAPI()
    ApiDelivery(app, build_delivery_graph(runner, repository, InMemorySaver()), repository)
    return TestClient(app)


def start(client, **body):
    response = client.post(f"{ROUTE}/runs", json={"project_id": "p1", **body})
    return response, parse_sse(response.text) if response.status_code == 200 else []


def resume(client, run_id, action):
    response = client.post(f"{ROUTE}/runs/{run_id}/resume", json={"action": action})
    return response, parse_sse(response.text) if response.status_code == 200 else []


def test_plan_preview_lists_waves_without_running_anything(client, runner):
    plan = client.get(f"{ROUTE}/plan", params={"project_id": "p1"}).json()
    assert [[t["id"] for t in wave] for wave in plan["waves"]] == [["t-1"], ["t-2", "t-3"], ["t-4"]]
    assert plan["waves"][2][0] == {
        "id": "t-4", "wbsCode": "4", "title": "Task 4", "label": "4 Task 4",
        "dependencies": ["2", "3"], "status": "backlog",
    }
    assert plan["errors"] == [] and plan["warnings"] == []
    assert runner.started == []


def test_start_streams_the_first_wave_then_pauses(client):
    response, events = start(client)
    run_id = response.headers["X-Run-Id"]
    assert [kind for kind, _ in events] == ["wave_started", "task_started", "task_log", "task_finished", "interrupt"]
    gate = events[-1][1]
    assert gate["wave"] == 1 and gate["waves"] == 3 and gate["runId"] == run_id
    assert gate["pull_requests"] == ["https://pr/t-1"]

    run = client.get(f"{ROUTE}/runs/{run_id}").json()
    assert run["paused"] is True and run["running"] is False and run["done"] is False
    assert run["currentWave"] == 1 and run["maxConcurrency"] == 3
    assert run["agentTimeoutSeconds"] == 2700
    assert [[t["state"] for t in wave] for wave in run["waves"]] == [["succeeded"], ["pending", "pending"], ["pending"]]
    assert run["waves"][0][0]["outcome"]["pr_url"] == "https://pr/t-1"


def test_continue_through_every_wave_to_done(client):
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]
    _, events = resume(client, run_id, "continue")
    assert events[-1][1]["wave"] == 2
    _, events = resume(client, run_id, "continue")
    assert events[-1][0] == "done"
    run = client.get(f"{ROUTE}/runs/{run_id}").json()
    assert run["done"] is True and run["paused"] is False
    assert all(t["state"] == "succeeded" for wave in run["waves"] for t in wave)


def test_failed_tasks_are_retried_and_dependents_skipped(client, runner):
    runner.failing.add("t-2")
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]
    _, events = resume(client, run_id, "continue")
    assert events[-1][1]["failed"] == ["t-2"]

    _, events = resume(client, run_id, "continue")
    assert ("task_skipped", {"type": "task_skipped", "task_id": "t-4", "reason": "a dependency failed", "runId": run_id}) in events
    run = client.get(f"{ROUTE}/runs/{run_id}").json()
    assert run["waves"][2][0]["state"] == "skipped"
    assert run["failed"] == ["t-2"]


def test_retry_runs_the_failed_task_again(client, runner):
    runner.failing.add("t-1")
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]
    runner.failing.clear()
    _, events = resume(client, run_id, "retry")
    assert [d["task_id"] for k, d in events if k == "task_started"] == ["t-1"]
    assert events[-1][1]["failed"] == [] and events[-1][1]["wave"] == 1


@pytest.mark.parametrize(
    "tasks, body, detail",
    [
        ([task("1", ["9"])], {}, "unknown task"),
        ([task("1", ["2"]), task("2", ["1"])], {}, "cycle"),
        ([task("1", status="done")], {}, "no open tasks"),
        (DIAMOND, {"max_concurrency": 0}, "between 1 and 10"),
        (DIAMOND, {"max_concurrency": 11}, "between 1 and 10"),
        (DIAMOND, {"agent_timeout_seconds": 299}, "between 300 and 7200"),
        (DIAMOND, {"agent_timeout_seconds": 7201}, "between 300 and 7200"),
    ],
)
def test_invalid_starts_are_rejected(client, repository, tasks, body, detail):
    repository.save_tasks(project_id="p1", tasks=tasks)
    response = client.post(f"{ROUTE}/runs", json={"project_id": "p1", **body})
    assert response.status_code == 400 and detail in response.json()["detail"]


def test_invalid_resumes_are_rejected(client):
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]
    assert resume(client, run_id, "dance")[0].status_code == 400
    assert resume(client, run_id, "retry")[0].status_code == 400  # nothing failed
    assert resume(client, "nope", "continue")[0].status_code == 404
    assert client.get(f"{ROUTE}/runs/nope").status_code == 404
    resume(client, run_id, "stop")
    assert resume(client, run_id, "continue")[0].status_code == 409


def test_a_run_is_resumed_once_at_a_time(client, runner):
    response, _ = start(client)
    run_id = response.headers["X-Run-Id"]
    entered, release = threading.Event(), threading.Event()
    original = runner.run

    def slow_run(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original(*args, **kwargs)

    runner.run = slow_run
    first = {}
    thread = threading.Thread(target=lambda: first.update(r=resume(client, run_id, "continue")[0]))
    thread.start()
    assert entered.wait(5)
    assert client.get(f"{ROUTE}/runs/{run_id}").json()["waves"][1][0]["state"] == "running"
    second = resume(client, run_id, "continue")[0]
    release.set()
    thread.join(5)
    assert second.status_code == 409 and first["r"].status_code == 200


def test_a_wave_finishes_when_the_client_disconnects(client, runner):
    entered, release = threading.Event(), threading.Event()
    original = runner.run

    def slow_run(*args, **kwargs):
        entered.set()
        release.wait(5)
        return original(*args, **kwargs)

    runner.run = slow_run
    with client.stream("POST", f"{ROUTE}/runs", json={"project_id": "p1"}) as response:
        run_id = response.headers["X-Run-Id"]
        assert entered.wait(5)
    release.set()

    for _ in range(50):
        run = client.get(f"{ROUTE}/runs/{run_id}").json()
        if run["paused"]:
            break
        threading.Event().wait(0.1)
    assert run["paused"] is True and run["waves"][0][0]["state"] == "succeeded"


# --- toggle: the routes exist only when a checkpointer is injected --------


def boba_client(repository, a2a=False, **checkpointers):
    from unittest.mock import MagicMock

    from api.boba_api import BobaApi

    prompts_factory = MagicMock()
    config_service = MagicMock()
    config_service.load_sandbox_provider.return_value = "e2b"
    config_service.is_api_key_auth_enabled.return_value = False
    config_service.is_agents_a2a_internal_enabled.return_value = a2a
    boba = BobaApi(
        prompts_factory, MagicMock(), MagicMock(), config_service, MagicMock(), MagicMock(),
        data_repository=repository, **checkpointers,
    )
    app = FastAPI()
    boba.add_endpoints(app)
    return TestClient(app)


def test_delivery_routes_follow_their_toggle(repository):
    off = boba_client(repository, definition_checkpointer=InMemorySaver())
    assert off.get(f"{ROUTE}/plan", params={"project_id": "p1"}).status_code == 404
    assert off.get("/api/orchestrator/definition/stages").status_code == 200

    on = boba_client(repository, delivery_checkpointer=InMemorySaver())
    assert on.get(f"{ROUTE}/plan", params={"project_id": "p1"}).status_code == 200
    assert on.get("/api/orchestrator/definition/stages").status_code == 404
