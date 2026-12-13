# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What a delivery run remembers between steps (checkpointed after each one)."""
import operator
from typing import Annotated, Dict, List, Optional, TypedDict


class DeliveryState(TypedDict, total=False):
    project_id: str
    task_ids: Optional[List[str]]  # limit the run to these tasks (None: all open)
    max_concurrency: int
    agent_timeout_seconds: int  # each coding-agent pass of each task
    waves: List[List[str]]  # task ids per wave, from the planner
    wave_index: int
    wave_tasks: List[str]  # the current wave's tasks that run (not skipped)
    skipped: List[str]  # tasks held back because a dependency failed
    # one entry per task attempt, from every parallel run_task (fan-in)
    results: Annotated[List[dict], operator.add]


class TaskInput(TypedDict):
    """What fan-out sends to each run_task."""

    project_id: str
    wave: int
    task: dict
    agent_timeout_seconds: int
    attempt: int  # 1 + earlier attempts of the task in this run


def latest_results(results: List[dict], task_ids: List[str]) -> Dict[str, dict]:
    """The last attempt of each of these tasks."""
    wanted = set(task_ids)
    latest = {}
    for result in results or []:
        if result.get("task_id") in wanted:
            latest[result["task_id"]] = result
    return latest


def failed_ids(results: List[dict], task_ids: Optional[List[str]] = None) -> List[str]:
    """Tasks whose last attempt failed (among task_ids, or all)."""
    ids = task_ids if task_ids is not None else [r.get("task_id") for r in results or []]
    latest = latest_results(results, ids)
    return [task_id for task_id, result in latest.items() if not result.get("success")]
