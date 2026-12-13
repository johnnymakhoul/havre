# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Haiven coordinator's tools over fake workflow graphs: starts return a
run id readable through the workflow's own route, refused starts come back as
errors with no run, and status reads trim the run views."""
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from api.api_delivery import ApiDelivery
from api.api_orchestrator import ApiOrchestrator
from orchestration.agents.haiven.tools import (
    DefinitionAccess,
    DeliveryAccess,
    coordinator_tools,
)
from orchestration.workflows.definition.graph import build_definition_graph
from orchestration.workflows.delivery.graph import build_delivery_graph
from persistence.sqlite_data_repository import SqliteDataRepository
from tests.test_definition_graph import CATALOGUE
from tests.test_definition_graph import FakeRunner as FakeStageRunner
from tests.test_delivery_graph import DIAMOND, FakeRunner, task


class Setup:
    def __init__(self, repository, definition_on=True, delivery_on=True):
        app = FastAPI()
        self.definition_api = self.delivery_api = None
        if definition_on:
            graph = build_definition_graph(FakeStageRunner(repository), CATALOGUE, repository, InMemorySaver())
            self.definition_api = ApiOrchestrator(app, graph, CATALOGUE, repository)
        if delivery_on:
            graph = build_delivery_graph(FakeRunner(), repository, InMemorySaver())
            self.delivery_api = ApiDelivery(app, graph, repository)
        self.client = TestClient(app)
        self.tools = {
            t.name: t
            for t in coordinator_tools(
                repository,
                definition=DefinitionAccess(
                    self.definition_api.runs, CATALOGUE, self.definition_api.read_run
                )
                if definition_on
                else None,
                delivery=DeliveryAccess(
                    self.delivery_api.runs, self.delivery_api.read_run, self.delivery_api.read_plan
                )
                if delivery_on
                else None,
            )
        }

    def call(self, name, **args):
        return json.loads(self.tools[name].invoke(args))

    def wait(self, runs, run_id):
        for _ in range(200):
            if not runs.is_running(run_id):
                return
            time.sleep(0.02)
        raise AssertionError("run did not pause")


@pytest.fixture
def repository(tmp_path):
    repository = SqliteDataRepository(str(tmp_path / "haiven.db"))
    repository.save_tasks(project_id="p1", tasks=DIAMOND)
    return repository


def test_start_delivery_returns_a_run_readable_through_its_route(repository):
    setup = Setup(repository)
    started = setup.call("start_delivery", project_id="p1")
    assert started["workflow"] == "delivery" and started["projectId"] == "p1"
    setup.wait(setup.delivery_api.runs, started["runId"])

    run = setup.client.get(f"/api/orchestrator/delivery/runs/{started['runId']}").json()
    assert run["paused"] and run["currentWave"] == 1

    status = setup.call("run_status", run_id=started["runId"])
    assert status["workflow"] == "delivery" and status["pausedAtGate"]
    assert status["waves"][0] == [
        {"id": "t-1", "wbsCode": "1", "title": "Task 1", "state": "succeeded", "prUrl": status["waves"][0][0]["prUrl"], "error": None}
    ]
    assert [t["state"] for t in status["waves"][1]] == ["pending", "pending"]


def test_start_definition_returns_a_run_readable_through_its_route(repository):
    setup = Setup(repository)
    started = setup.call("start_definition", brief="Build a shop", project_id="p1", stage_keys=["objectives", "wbs"])
    setup.wait(setup.definition_api.runs, started["runId"])

    run = setup.client.get(f"/api/orchestrator/definition/runs/{started['runId']}").json()
    assert run["paused"]

    status = setup.call("run_status", run_id=started["runId"])
    assert status["workflow"] == "definition"
    assert [s["key"] for s in status["stages"]] == ["objectives", "wbs"]
    assert status["currentStage"] == "objectives" and status["pausedForReview"]


@pytest.mark.parametrize(
    "tasks, args, error",
    [
        ([task("1", ["2"]), task("2", ["1"])], {}, "cycle"),
        ([task("1", status="done")], {}, "no open tasks"),
        (DIAMOND, {"max_concurrency": 0}, "max_concurrency"),
        (DIAMOND, {"agent_timeout_seconds": 10}, "agent_timeout_seconds"),
    ],
)
def test_refused_delivery_starts_come_back_as_errors(repository, tasks, args, error):
    repository.save_tasks(project_id="p1", tasks=tasks)
    setup = Setup(repository)
    result = setup.call("start_delivery", project_id="p1", **args)
    assert error in result["error"].lower()
    assert not setup.delivery_api.runs._running


def test_empty_brief_is_refused(repository):
    setup = Setup(repository)
    assert "brief" in setup.call("start_definition", brief="  ", project_id="p1")["error"]
    assert not setup.definition_api.runs._running


def test_preview_and_tasks(repository):
    setup = Setup(repository)
    plan = setup.call("preview_delivery", project_id="p1")
    assert [[t["id"] for t in wave] for wave in plan["waves"]] == [["t-1"], ["t-2", "t-3"], ["t-4"]]
    tasks = setup.call("project_tasks", project_id="p1")["tasks"]
    assert [t["id"] for t in tasks] == ["t-1", "t-2", "t-3", "t-4"]
    assert setup.call("run_status", run_id="nope") == {"error": "No run nope"}


def test_only_the_tools_of_workflows_that_are_on(repository):
    delivery_only = Setup(repository, definition_on=False)
    assert "start_definition" not in delivery_only.tools
    assert {"start_delivery", "preview_delivery", "run_status"} <= set(delivery_only.tools)
    definition_only = Setup(repository, delivery_on=False)
    assert "start_delivery" not in definition_only.tools
    assert "start_definition" in definition_only.tools
