# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""A run as an A2A task: state mapping and the run-backed task store."""
import asyncio

import pytest
from a2a.helpers.proto_helpers import get_data_parts, new_task
from a2a.server.context import ServerCallContext
from a2a.types import TaskState
from fastapi import HTTPException

from orchestration.a2a.runs import DEFINITION, DELIVERY, RunTaskStore, run_state

CTX = ServerCallContext()


def delivery_view(run_id="r1", running=False, paused=False, done=False, **stopped):
    return {
        "runId": run_id,
        "projectId": "p1",
        "waves": [[{"id": "t1", "wbsCode": "1.1", "title": "A", "state": "succeeded",
                    "outcome": {"pr_url": "https://pr/1", "success": True}}]],
        "currentWave": 1,
        "failed": [],
        "paused": paused,
        "running": running,
        "done": done,
        **stopped,
    }


def definition_view(run_id="r2", running=False, paused=False, done=False, **stopped):
    return {
        "runId": run_id,
        "workflow": {
            "projectId": "p1",
            "stages": [{"key": "vision", "title": "Vision", "status": "in_review", "enabled": True}],
        },
        "paused": paused,
        "running": running,
        "done": done,
        **stopped,
    }


@pytest.mark.parametrize(
    "flags, expected",
    [
        ({"running": True}, TaskState.TASK_STATE_WORKING),
        ({"paused": True}, TaskState.TASK_STATE_INPUT_REQUIRED),
        ({"done": True}, TaskState.TASK_STATE_COMPLETED),
        ({}, TaskState.TASK_STATE_FAILED),
    ],
)
@pytest.mark.parametrize("workflow, view", [(DELIVERY, delivery_view), (DEFINITION, definition_view)])
def test_run_state(flags, expected, workflow, view):
    state = run_state(workflow, view(**flags))
    assert state.state == expected
    assert state.summary["workflow"] == workflow.name
    if expected == TaskState.TASK_STATE_INPUT_REQUIRED:
        assert workflow.page in state.message


def test_paused_delivery_points_to_the_tasks_page():
    state = run_state(DELIVERY, delivery_view(paused=True))
    assert "Tasks page" in state.message
    assert state.summary["waves"][0][0]["prUrl"] == "https://pr/1"


def read_run_from(views):
    def read_run(run_id):
        if run_id not in views:
            raise HTTPException(status_code=404, detail=f"No run {run_id}")
        return views[run_id]

    return read_run


def test_store_lays_the_live_run_over_its_record():
    views = {"r1": delivery_view(running=True)}
    store = RunTaskStore(DELIVERY, read_run_from(views))

    async def scenario():
        await store.save(new_task("r1", "c1", TaskState.TASK_STATE_WORKING), CTX)
        working = await store.get("r1", CTX)
        views["r1"] = delivery_view(paused=True)
        paused = await store.get("r1", CTX)
        return working, paused

    working, paused = asyncio.run(scenario())
    assert working.status.state == TaskState.TASK_STATE_WORKING
    assert paused.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert paused.context_id == "c1"
    assert paused.metadata["runId"] == "r1"
    assert paused.metadata["link"] == "/tasks?deliveryRun=r1"
    assert get_data_parts(paused.artifacts[0].parts)[0]["currentWave"] == 1


def test_store_rebuilds_a_task_from_the_run_after_a_restart():
    store = RunTaskStore(DELIVERY, read_run_from({"r1": delivery_view(done=True)}))
    task = asyncio.run(store.get("r1", CTX))
    assert task.id == "r1"
    assert task.status.state == TaskState.TASK_STATE_COMPLETED


@pytest.mark.parametrize("workflow, view", [(DELIVERY, delivery_view), (DEFINITION, definition_view)])
def test_an_interrupted_run_waits_to_be_recovered_on_its_page(workflow, view):
    state = run_state(workflow, view(interrupted=True, errored=False, error=None))
    assert state.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "interrupted" in state.message and "recover" in state.message
    assert workflow.page in state.message
    assert state.summary["interrupted"] is True


@pytest.mark.parametrize("workflow, view", [(DELIVERY, delivery_view), (DEFINITION, definition_view)])
def test_an_errored_run_fails_with_its_error(workflow, view):
    state = run_state(workflow, view(interrupted=False, errored=True, error="disk full"))
    assert state.state == TaskState.TASK_STATE_FAILED
    assert "disk full" in state.message
    assert state.summary["errored"] is True and state.summary["error"] == "disk full"


def test_a_recovered_run_is_working_again():
    views = {"r1": delivery_view(interrupted=True, errored=False, error=None)}
    store = RunTaskStore(DELIVERY, read_run_from(views))
    interrupted = asyncio.run(store.get("r1", CTX))
    views["r1"] = delivery_view(running=True, interrupted=False, errored=False, error=None)
    recovered = asyncio.run(store.get("r1", CTX))
    assert interrupted.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert recovered.status.state == TaskState.TASK_STATE_WORKING


def test_store_unknown_task_is_none():
    store = RunTaskStore(DEFINITION, read_run_from({}))
    assert asyncio.run(store.get("nope", CTX)) is None


def test_store_keeps_a_rejected_start():
    store = RunTaskStore(DELIVERY, read_run_from({}))

    async def scenario():
        await store.save(new_task("x", "c", TaskState.TASK_STATE_REJECTED), CTX)
        return await store.get("x", CTX)

    assert asyncio.run(scenario()).status.state == TaskState.TASK_STATE_REJECTED
