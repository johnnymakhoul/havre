# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Haiven coordinator's tools: start the Definition and Delivery workflows
and watch their runs. A start returns a run id at once; the run advances in
its own worker thread (GraphRuns.start), pauses at its review gates and is
reviewed on its page, exactly like a run started there.

Every tool returns JSON text. Bad arguments and refused starts come back as
{"error": ...} so the model can explain them; nothing raises."""
import json
import uuid
from dataclasses import dataclass
from typing import Callable, List, Optional

from fastapi import HTTPException
from langchain_core.tools import StructuredTool

from orchestration.workflows.definition.stages import StageCatalogue
from orchestration.workflows.delivery.graph import DEFAULT_MAX_CONCURRENCY
from orchestration.workflows.delivery.task_runner import DEFAULT_AGENT_TIMEOUT_SECONDS
from orchestration.workflows.start_rules import StartError, definition_start, delivery_start

START_DEFINITION = "start_definition"
START_DELIVERY = "start_delivery"
START_TOOLS = (START_DEFINITION, START_DELIVERY)


@dataclass
class DefinitionAccess:
    runs: object  # GraphRuns of the definition graph
    catalogue: StageCatalogue
    read_run: Callable[[str], dict]  # the GET run view


@dataclass
class DeliveryAccess:
    runs: object  # GraphRuns of the delivery graph
    read_run: Callable[[str], dict]
    read_plan: Callable[[str, Optional[List[str]]], dict]


def as_json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def started_run(content) -> Optional[dict]:
    """The {workflow, runId, projectId} a start tool returned, or None. An
    edited call's result has the reviewer's note in front of the JSON."""
    text = content if isinstance(content, str) else str(content)
    start = text.find('{"workflow"')
    if start < 0:
        return None
    try:
        result, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return None
    return result if result.get("runId") else None


def definition_summary(view: dict) -> dict:
    record = view["workflow"]
    stages = [stage for stage in record["stages"] if stage.get("enabled")]
    current = next(
        (stage for stage in stages if stage["status"] not in ("completed", "skipped")),
        None,
    )
    return {
        "workflow": "definition",
        "runId": view["runId"],
        "projectId": record.get("projectId"),
        "stages": [{"key": s["key"], "title": s["title"], "status": s["status"]} for s in stages],
        "currentStage": current["key"] if current and not view["done"] else None,
        "pausedForReview": view["paused"],
        "running": view["running"],
        "done": view["done"],
        "reviewOn": "Workflow page",
    }


def delivery_summary(view: dict) -> dict:
    waves = []
    for wave in view["waves"]:
        rows = []
        for task in wave:
            outcome = task.get("outcome") or {}
            rows.append(
                {
                    "id": task["id"],
                    "wbsCode": task.get("wbsCode"),
                    "title": task.get("title"),
                    "state": task["state"],
                    "prUrl": outcome.get("pr_url"),
                    "error": outcome.get("error"),
                }
            )
        waves.append(rows)
    return {
        "workflow": "delivery",
        "runId": view["runId"],
        "projectId": view["projectId"],
        "currentWave": view["currentWave"],
        "waves": waves,
        "failed": view["failed"],
        "pausedAtGate": view["paused"],
        "running": view["running"],
        "done": view["done"],
        "reviewOn": "Tasks page, Deliver in waves panel",
    }


def coordinator_tools(
    data_repository,
    definition: Optional[DefinitionAccess] = None,
    delivery: Optional[DeliveryAccess] = None,
) -> List[StructuredTool]:
    """The tools of the workflows that are on (a None access means its toggle is off)."""

    def project_of(project_id: Optional[str]) -> str:
        return project_id or data_repository.get_active_project_id()

    def start(runs, state: dict, run_config: Optional[dict], workflow: str, project_id: str) -> str:
        run_id = str(uuid.uuid4())
        runs.claim(run_id)
        runs.start(run_id, state, run_config)
        return as_json({"workflow": workflow, "runId": run_id, "projectId": project_id})

    def start_definition(
        brief: str, project_id: Optional[str] = None, stage_keys: Optional[List[str]] = None
    ) -> str:
        """Start a Project Definition run for a brief: it works through the
        definition stages and pauses for the user's review on the Workflow page.
        Needs the user's approval. stage_keys limits the stages (default: all)."""
        project = project_of(project_id)
        try:
            state = definition_start(definition.catalogue, project, brief, stage_keys)
        except StartError as error:
            return as_json({"error": str(error)})
        return start(definition.runs, state, None, "definition", project)

    def definition_stages() -> str:
        """The Project Definition stages, in order (key and title)."""
        return as_json([{"key": s.key, "title": s.title} for s in definition.catalogue.stages])

    def preview_delivery(project_id: Optional[str] = None, task_ids: Optional[List[str]] = None) -> str:
        """Plan the project's open tasks into dependency waves without starting
        anything: waves, errors (cycles, unknown dependencies) and warnings."""
        return as_json(delivery.read_plan(project_of(project_id), task_ids))

    def start_delivery(
        project_id: Optional[str] = None,
        task_ids: Optional[List[str]] = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS,
    ) -> str:
        """Start building the project's open tasks in dependency waves, in
        sandboxes, opening a pull request per task. Pauses after each wave for
        the user to review and merge on the Tasks page. Spends sandbox time;
        needs the user's approval. Preview the plan first."""
        project = project_of(project_id)
        try:
            state, run_config = delivery_start(
                data_repository.get_tasks(project_id=project),
                project,
                task_ids,
                max_concurrency,
                agent_timeout_seconds,
            )
        except StartError as error:
            return as_json({"error": str(error)})
        return start(delivery.runs, state, run_config, "delivery", project)

    def run_status(run_id: str) -> str:
        """The current state of a Definition or Delivery run: stage or wave,
        task outcomes and pull requests, and whether it waits for review."""
        for access, summary in ((delivery, delivery_summary), (definition, definition_summary)):
            if access is None:
                continue
            try:
                return as_json(summary(access.read_run(run_id)))
            except HTTPException as error:
                if error.status_code != 404:
                    return as_json({"error": str(error.detail)})
        return as_json({"error": f"No run {run_id}"})

    def project_tasks(project_id: Optional[str] = None) -> str:
        """The project's tasks: id, WBS code, title, status, dependencies and
        pull request link."""
        tasks = data_repository.get_tasks(project_id=project_of(project_id))
        return as_json(
            {
                "projectId": project_of(project_id),
                "tasks": [
                    {
                        "id": task.get("id"),
                        "wbsCode": task.get("wbsCode"),
                        "title": task.get("title", ""),
                        "status": task.get("status"),
                        "dependencies": task.get("dependencies") or [],
                        "prUrl": (task.get("execution") or {}).get("pr_url"),
                    }
                    for task in tasks
                ],
            }
        )

    functions: List[Callable] = [run_status, project_tasks]
    if definition is not None:
        functions += [start_definition, definition_stages]
    if delivery is not None:
        functions += [preview_delivery, start_delivery]
    return [StructuredTool.from_function(function) for function in functions]
