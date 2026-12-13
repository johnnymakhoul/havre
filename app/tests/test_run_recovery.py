# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Runs that stop mid-step (a crash) or on an error: how they read back, how
they are recovered, and recovery on startup. A "restart" is a new graph and
API on the same checkpoint file, as after a server restart."""
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from api.api_delivery import ApiDelivery
from api.api_orchestrator import ApiOrchestrator
from api.orchestrator_runs import DONE, ERRORED, INTERRUPTED, PAUSED, RUNNING, GraphRuns, error_message
from orchestration.checkpointer import sqlite_checkpointer, thread_ids
from orchestration.workflows.definition.graph import build_definition_graph
from orchestration.workflows.delivery.graph import build_delivery_graph
from persistence.sqlite_data_repository import SqliteDataRepository
from tests.test_api_delivery import parse_sse
from tests.test_definition_graph import CATALOGUE
from tests.test_definition_graph import FakeRunner as FakeStageRunner
from tests.test_delivery_graph import DIAMOND, FakeRunner

DELIVERY = "/api/orchestrator/delivery"
DEFINITION = "/api/orchestrator/definition"


class Abandoned(Exception):
    """Ends a step held by HangingRunner once its test is over."""


class HangingRunner(FakeRunner):
    """Holds the given tasks until released, as a step cut off by a crash: the
    process is gone, so the step neither finished nor raised."""

    def __init__(self, hanging=(), **options):
        super().__init__(**options)
        self.hanging = set(hanging)
        self.release = threading.Event()

    def run(self, project_id, task, on_log=None, agent_timeout_seconds=None, attempt_key=None):
        if task["id"] in self.hanging:
            with self.lock:
                self.started.append(task["id"])
                self.attempt_keys.append(attempt_key)
            self.release.wait(30)
            raise Abandoned()
        return super().run(project_id, task, on_log, agent_timeout_seconds, attempt_key)


@pytest.fixture
def repository(tmp_path):
    repository = SqliteDataRepository(str(tmp_path / "haiven.db"))
    repository.save_tasks(project_id="p1", tasks=DIAMOND)
    return repository


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "checkpoints.db")


def delivery_server(repository, path, runner):
    app = FastAPI()
    api = ApiDelivery(app, build_delivery_graph(runner, repository, sqlite_checkpointer(path)), repository)
    return api, TestClient(app)


def wait_for(condition, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture
def crashed_in_wave_2(repository, path):
    """A delivery run whose second wave had t-2 finished and t-3 running when
    the server went away; yields the run id. t-1 ran in wave 1."""
    runner = HangingRunner(hanging=("t-3",))
    api, client = delivery_server(repository, path, runner)
    run_id = client.post(f"{DELIVERY}/runs", json={"project_id": "p1"}).headers["X-Run-Id"]
    api.runs.claim(run_id)
    api.runs.start(run_id, Command(resume={"action": "continue"}), {"max_concurrency": 3})
    reader = build_delivery_graph(FakeRunner(), repository, sqlite_checkpointer(path))
    config = {"configurable": {"thread_id": run_id}}

    def t2_saved():
        results = reader.get_state(config).values.get("results") or []
        return "t-3" in runner.started and any(r["task_id"] == "t-2" for r in results)

    wait_for(t2_saved)
    yield run_id
    runner.release.set()
    wait_for(lambda: not api.runs.is_running(run_id))


# --- durability and status --------------------------------------------------


def test_a_finished_sibling_survives_a_crash_mid_wave(repository, path, crashed_in_wave_2):
    restarted = build_delivery_graph(FakeRunner(), repository, sqlite_checkpointer(path))
    results = restarted.get_state({"configurable": {"thread_id": crashed_in_wave_2}}).values["results"]
    assert sorted(r["task_id"] for r in results) == ["t-1", "t-2"]


def test_runs_advance_with_synchronous_checkpoints():
    calls = []

    class Graph:
        def stream(self, graph_input, config, **options):
            calls.append(options)
            return iter(())

    runs = GraphRuns(Graph())
    runs.claim("r")
    runs.start("r", {})
    wait_for(lambda: not runs.is_running("r"))
    assert calls[0]["durability"] == "sync"


def test_a_run_cut_off_mid_step_reads_back_interrupted(repository, path, crashed_in_wave_2):
    _, client = delivery_server(repository, path, FakeRunner())
    run = client.get(f"{DELIVERY}/runs/{crashed_in_wave_2}").json()
    assert run["interrupted"] is True and run["errored"] is False and run["error"] is None
    assert run["running"] is False and run["paused"] is False and run["done"] is False


def test_status_of_each_kind_of_run(repository, path, crashed_in_wave_2):
    api, client = delivery_server(repository, path, FakeRunner())
    snapshot = api.runs.snapshot(crashed_in_wave_2)
    assert api.runs.status(crashed_in_wave_2, snapshot) == (INTERRUPTED, None)
    api.runs.claim(crashed_in_wave_2)
    assert api.runs.status(crashed_in_wave_2, snapshot) == (RUNNING, None)
    api.runs.release(crashed_in_wave_2)

    paused_id = client.post(f"{DELIVERY}/runs", json={"project_id": "p1"}).headers["X-Run-Id"]
    assert api.runs.status(paused_id, api.runs.snapshot(paused_id)) == (PAUSED, None)
    for action in ("continue", "continue"):
        client.post(f"{DELIVERY}/runs/{paused_id}/resume", json={"action": action})
    assert api.runs.status(paused_id, api.runs.snapshot(paused_id)) == (DONE, None)
    run = client.get(f"{DELIVERY}/runs/{paused_id}").json()
    assert run["done"] is True and run["interrupted"] is False and run["errored"] is False


class SavingFails(FakeStageRunner):
    """generate_cards works, but saving the cards raises (not handled by the stage)."""

    def __init__(self, repository, failures=1):
        super().__init__(repository)
        self.failures = failures

    def save_cards(self, project_id, stage, cards):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("disk full")
        return super().save_cards(project_id, stage, cards)


def definition_server(repository, checkpointer, runner):
    app = FastAPI()
    graph = build_definition_graph(runner, CATALOGUE, repository, checkpointer)
    api = ApiOrchestrator(app, graph, CATALOGUE, repository)
    return api, TestClient(app)


def test_a_step_that_raises_reads_back_errored(repository):
    _, client = definition_server(repository, InMemorySaver(), SavingFails(repository))
    response = client.post(f"{DEFINITION}/runs", json={"brief": "Build a shop", "project_id": "p1"})
    assert parse_sse(response.text)[-1][0] == "error"
    run = client.get(f"{DEFINITION}/runs/{response.headers['X-Run-Id']}").json()
    assert run["errored"] is True and run["error"] == "disk full"
    assert run["interrupted"] is False and run["running"] is False and run["paused"] is False


def test_error_messages_read_back_from_a_checkpoint():
    assert error_message("RuntimeError('boom')") == "boom"
    assert error_message('ValueError("it\'s")') == "it's"
    assert error_message("Crash()") == "Crash"
    assert error_message(RuntimeError("live")) == "live"


# --- recover ------------------------------------------------------------------


def test_recover_reruns_only_the_unfinished_task(repository, path, crashed_in_wave_2):
    runner = FakeRunner()
    _, client = delivery_server(repository, path, runner)
    response = client.post(f"{DELIVERY}/runs/{crashed_in_wave_2}/recover")
    assert response.status_code == 200 and response.headers["X-Run-Id"] == crashed_in_wave_2
    events = parse_sse(response.text)
    assert runner.started == ["t-3"]
    assert events[-1][0] == "interrupt" and events[-1][1]["wave"] == 2
    run = client.get(f"{DELIVERY}/runs/{crashed_in_wave_2}").json()
    assert run["paused"] is True and run["interrupted"] is False
    assert [row["state"] for row in run["waves"][1]] == ["succeeded", "succeeded"]


def test_recover_reruns_an_errored_stage(repository):
    runner = SavingFails(repository)
    _, client = definition_server(repository, InMemorySaver(), runner)
    run_id = client.post(f"{DEFINITION}/runs", json={"brief": "Build a shop", "project_id": "p1"}).headers[
        "X-Run-Id"
    ]
    events = parse_sse(client.post(f"{DEFINITION}/runs/{run_id}/recover").text)
    assert [kind for kind, _ in events] == ["stage_started", "stage_cards", "interrupt"]
    run = client.get(f"{DEFINITION}/runs/{run_id}").json()
    assert run["paused"] is True and run["errored"] is False
    assert run["review"]["stage"] == "objectives"


def test_recover_refuses_runs_that_are_not_stopped(repository, path):
    _, client = delivery_server(repository, path, FakeRunner())
    assert client.post(f"{DELIVERY}/runs/nope/recover").status_code == 404
    run_id = client.post(f"{DELIVERY}/runs", json={"project_id": "p1"}).headers["X-Run-Id"]
    response = client.post(f"{DELIVERY}/runs/{run_id}/recover")
    assert response.status_code == 409
    assert client.get(f"{DELIVERY}/runs/{run_id}").json()["paused"] is True


def test_only_one_of_two_concurrent_recovers_runs(repository, path, crashed_in_wave_2):
    gate = threading.Barrier(2)
    runner = FakeRunner(delay=0.5)
    api, client = delivery_server(repository, path, runner)
    statuses = []

    def recover():
        gate.wait()
        statuses.append(client.post(f"{DELIVERY}/runs/{crashed_in_wave_2}/recover").status_code)

    threads = [threading.Thread(target=recover) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(statuses) == [200, 409]
    assert runner.started == ["t-3"]


# --- startup ------------------------------------------------------------------


def test_thread_ids_lists_every_root_thread(path):
    checkpointer = sqlite_checkpointer(path)
    assert thread_ids(checkpointer) == []
    memory = InMemorySaver()
    assert thread_ids(memory) == []


def test_each_workflow_owns_only_its_runs(repository, path):
    checkpointer = sqlite_checkpointer(path)
    delivery_app, definition_app = FastAPI(), FastAPI()
    delivery = ApiDelivery(delivery_app, build_delivery_graph(FakeRunner(), repository, checkpointer), repository)
    definition = ApiOrchestrator(
        definition_app,
        build_definition_graph(FakeStageRunner(repository), CATALOGUE, repository, checkpointer),
        CATALOGUE,
        repository,
    )
    delivery_id = TestClient(delivery_app).post(f"{DELIVERY}/runs", json={"project_id": "p1"}).headers["X-Run-Id"]
    definition_id = TestClient(definition_app).post(
        f"{DEFINITION}/runs", json={"brief": "Build a shop", "project_id": "p1"}
    ).headers["X-Run-Id"]
    # a coordinator chat thread in the same store
    from langgraph.graph import END, START, MessagesState, StateGraph

    chat = StateGraph(MessagesState)
    chat.add_node("reply", lambda state: {"messages": [("ai", "hi")]})
    chat.add_edge(START, "reply")
    chat.add_edge("reply", END)
    chat.compile(checkpointer=checkpointer).invoke(
        {"messages": [("user", "hello")]}, {"configurable": {"thread_id": "chat-1"}}
    )

    assert sorted(thread_ids(checkpointer)) == sorted([delivery_id, definition_id, "chat-1"])
    assert delivery.runs.run_ids(checkpointer) == [delivery_id]
    assert definition.runs.run_ids(checkpointer) == [definition_id]


def boba_server(repository, path, recover_on_start):
    from unittest.mock import MagicMock, patch

    from api.boba_api import BobaApi

    config_service = MagicMock()
    config_service.load_sandbox_provider.return_value = "e2b"
    config_service.is_api_key_auth_enabled.return_value = False
    config_service.is_agents_a2a_internal_enabled.return_value = False
    config_service.is_recover_on_start_enabled.return_value = recover_on_start
    boba = BobaApi(
        MagicMock(), MagicMock(), MagicMock(), config_service, MagicMock(), MagicMock(),
        data_repository=repository, delivery_checkpointer=sqlite_checkpointer(path),
    )
    runner = FakeRunner(delay=0.3)
    app = FastAPI()
    with patch("api.boba_api.DeliveryTaskRunner", return_value=runner):
        boba.add_endpoints(app)
    return runner, TestClient(app)


def errored_delivery_run(repository, path):
    """A delivery run stopped by an error outside its tasks (planning raised)."""

    class PlanFails:
        def __init__(self, repository):
            self.repository = repository
            self.failures = 1

        def get_tasks(self, project_id):
            if self.failures:
                self.failures -= 1
                raise RuntimeError("tasks unreadable")
            return self.repository.get_tasks(project_id=project_id)

    app = FastAPI()
    ApiDelivery(app, build_delivery_graph(FakeRunner(), PlanFails(repository), sqlite_checkpointer(path)), repository)
    response = TestClient(app).post(f"{DELIVERY}/runs", json={"project_id": "p1"})
    assert parse_sse(response.text)[-1][0] == "error"
    return response.headers["X-Run-Id"]


def test_without_the_toggle_stopped_runs_wait_for_a_user(repository, path, crashed_in_wave_2):
    errored_id = errored_delivery_run(repository, path)
    runner, client = boba_server(repository, path, recover_on_start=False)
    time.sleep(0.2)
    assert runner.started == []
    assert client.get(f"{DELIVERY}/runs/{crashed_in_wave_2}").json()["interrupted"] is True
    assert client.get(f"{DELIVERY}/runs/{errored_id}").json()["errored"] is True


def test_with_the_toggle_interrupted_runs_continue_and_errored_ones_wait(repository, path, crashed_in_wave_2):
    errored_id = errored_delivery_run(repository, path)
    started = time.time()
    runner, client = boba_server(repository, path, recover_on_start=True)
    assert time.time() - started < 0.3  # startup did not wait for the 0.3 s task
    assert client.get(f"{DELIVERY}/runs/{crashed_in_wave_2}").json()["running"] is True
    wait_for(lambda: client.get(f"{DELIVERY}/runs/{crashed_in_wave_2}").json()["paused"])
    assert runner.started == ["t-3"]
    run = client.get(f"{DELIVERY}/runs/{errored_id}").json()
    assert run["errored"] is True and run["error"] == "tasks unreadable"


@pytest.mark.parametrize("env, expected", [({}, False), ({"AGENTS_RECOVER_ON_START": "true"}, True)])
def test_recover_on_start_toggle_and_feature_flag(env, expected):
    from unittest.mock import patch

    from api.api_features import ApiFeatures
    from config_service import ConfigService

    with patch.dict("os.environ", env, clear=True):
        with patch.object(ConfigService, "_load_yaml", return_value={}):
            config = ConfigService("tests/test_data/test_config.yaml")
            assert config.is_recover_on_start_enabled() is expected
        app = FastAPI()
        ApiFeatures(app)
        assert TestClient(app).get("/api/features").json()["AGENTS_RECOVER_ON_START"] is expected
