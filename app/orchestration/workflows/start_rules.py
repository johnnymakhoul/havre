# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What it takes to start a Definition or a Delivery run, shared by the
workflow routes and the Haiven coordinator's tools so both apply the same
rules with the same messages. Each check raises StartError; a route turns it
into a 400, a tool into its result text."""
from typing import List, Optional, Tuple

from orchestration.workflows.definition import graph as definition_graph
from orchestration.workflows.definition.stages import StageCatalogue
from orchestration.workflows.delivery import graph as delivery_graph
from orchestration.workflows.delivery.planner import plan_waves
from orchestration.workflows.delivery.task_runner import DEFAULT_AGENT_TIMEOUT_SECONDS

MAX_CONCURRENCY_LIMIT = 10
AGENT_TIMEOUT_RANGE = (300, 7200)


class StartError(ValueError):
    pass


def definition_start(
    catalogue: StageCatalogue,
    project_id: str,
    brief: str,
    stage_keys: Optional[List[str]] = None,
    auto_pilot: bool = False,
    with_specs: bool = False,
) -> dict:
    """The initial state of a Definition run, stages in workflow order."""
    if not (brief or "").strip():
        raise StartError("A project brief is required")
    keys = stage_keys if stage_keys is not None else catalogue.keys()
    unknown = catalogue.unknown(keys)
    if unknown:
        raise StartError(f"Unknown stages: {', '.join(unknown)}")
    if not keys:
        raise StartError("Select at least one stage")
    return definition_graph.initial_state(
        project_id,
        brief,
        [key for key in catalogue.keys() if key in keys],
        auto_pilot=auto_pilot,
        with_specs=with_specs,
    )


def delivery_start(
    tasks: List[dict],
    project_id: str,
    task_ids: Optional[List[str]] = None,
    max_concurrency: int = delivery_graph.DEFAULT_MAX_CONCURRENCY,
    agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS,
) -> Tuple[dict, dict]:
    """The initial state of a Delivery run and its run config, given the
    project's tasks. Refuses a plan with errors or with nothing to run."""
    if not 1 <= max_concurrency <= MAX_CONCURRENCY_LIMIT:
        raise StartError(f"max_concurrency must be between 1 and {MAX_CONCURRENCY_LIMIT}")
    low, high = AGENT_TIMEOUT_RANGE
    if not low <= agent_timeout_seconds <= high:
        raise StartError(f"agent_timeout_seconds must be between {low} and {high}")
    plan = plan_waves(tasks, task_ids)
    if not plan.ok:
        raise StartError("; ".join(plan.errors))
    if not plan.waves:
        raise StartError("There are no open tasks to deliver")
    state = delivery_graph.initial_state(project_id, task_ids, max_concurrency, agent_timeout_seconds)
    return state, {"max_concurrency": max_concurrency}
