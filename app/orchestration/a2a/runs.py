# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""An A2A task is the Definition or Delivery run it started: the task id is the
run id, and the task's state and artifact are read from the run's view (the
GET run route's body) each time the task is read.

    running                          -> working
    paused at a review gate          -> input-required (review on its page)
    finished                         -> completed
    interrupted (cut off mid-step)   -> input-required (recover on its page)
    errored (a step raised)          -> failed, with the error

RunTaskStore keeps the SDK's own task record (history, first status) in memory
and lays the run's live state over it on every read. After a restart the
record is gone but the run is not, so the task is rebuilt from the run alone."""
import asyncio
from dataclasses import dataclass
from typing import Callable, Optional

from a2a.helpers.proto_helpers import new_data_part, new_text_message
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import Artifact, Task, TaskState, TaskStatus
from fastapi import HTTPException

from orchestration.a2a.summaries import definition_summary, delivery_summary

SUMMARY_ARTIFACT = "run-summary"


@dataclass(frozen=True)
class Workflow:
    name: str  # definition | delivery
    page: str  # where its review gates are passed
    summary: Callable[[dict], dict]
    run_link: str  # UI link, run id appended


DEFINITION = Workflow("definition", "Workflow page", definition_summary, "/workflow?definitionRun=")
DELIVERY = Workflow(
    "delivery", "Tasks page (Deliver in waves panel)", delivery_summary, "/tasks?deliveryRun="
)


@dataclass(frozen=True)
class RunState:
    state: int  # a TaskState value
    message: str
    summary: dict


def run_state(workflow: Workflow, view: dict) -> RunState:
    summary = workflow.summary(view)
    if view["running"]:
        return RunState(TaskState.TASK_STATE_WORKING, f"The {workflow.name} run is in progress.", summary)
    if view["paused"]:
        return RunState(
            TaskState.TASK_STATE_INPUT_REQUIRED,
            f"The {workflow.name} run is waiting for review on the {workflow.page}.",
            summary,
        )
    if view["done"]:
        return RunState(TaskState.TASK_STATE_COMPLETED, f"The {workflow.name} run has finished.", summary)
    if view.get("interrupted"):
        return RunState(
            TaskState.TASK_STATE_INPUT_REQUIRED,
            f"The {workflow.name} run was interrupted by a server restart; recover it on the {workflow.page}.",
            summary,
        )
    if view.get("error"):
        return RunState(
            TaskState.TASK_STATE_FAILED,
            f"The {workflow.name} run stopped on an error: {view['error']}. Recover it on the {workflow.page}.",
            summary,
        )
    return RunState(
        TaskState.TASK_STATE_FAILED,
        f"The {workflow.name} run stopped on an error. See the {workflow.page}.",
        summary,
    )


def run_metadata(workflow: Workflow, run_id: str, project_id: Optional[str]) -> dict:
    return {
        "workflow": workflow.name,
        "runId": run_id,
        "projectId": project_id,
        "link": workflow.run_link + run_id,
    }


def apply_run_state(task: Task, workflow: Workflow, state: RunState) -> Task:
    """The task with the run's live status and summary artifact."""
    task.status.CopyFrom(
        TaskStatus(
            state=state.state,
            message=new_text_message(state.message, context_id=task.context_id, task_id=task.id),
        )
    )
    del task.artifacts[:]
    task.artifacts.append(
        Artifact(
            artifact_id=SUMMARY_ARTIFACT,
            name=f"{workflow.name} run summary",
            parts=[new_data_part(state.summary)],
        )
    )
    task.metadata.update(
        run_metadata(workflow, task.id, state.summary.get("projectId"))
    )
    return task


def read_view(read_run: Callable[[str], dict], run_id: str) -> Optional[dict]:
    """The run view, or None when there is no such run."""
    try:
        return read_run(run_id)
    except HTTPException as error:
        if error.status_code == 404:
            return None
        raise


class RunTaskStore(InMemoryTaskStore):
    def __init__(self, workflow: Workflow, read_run: Callable[[str], dict]):
        super().__init__()
        self.workflow = workflow
        self.read_run = read_run

    async def get(self, task_id: str, context) -> Optional[Task]:
        record = await super().get(task_id, context)
        if record is not None and record.status.state == TaskState.TASK_STATE_REJECTED:
            return record  # a refused start: there is no run
        view = await asyncio.to_thread(read_view, self.read_run, task_id)
        if view is None:
            return record  # a read-only request's task, or unknown (None)
        task = Task()
        if record is not None:
            task.CopyFrom(record)
        else:
            task.id = task_id
            task.context_id = task_id
        return apply_run_state(task, self.workflow, run_state(self.workflow, view))
