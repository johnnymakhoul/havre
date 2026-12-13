# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""A run as the project's workflow record: the object the Workflow page keeps
(initWorkflowState in ui/src/app/utils/_workflow_engine.js), plus its runId."""
from typing import List, Optional

from orchestration.workflows.definition.context import build_cumulative_context
from orchestration.workflows.definition.stages import StageCatalogue
from orchestration.workflows.definition.state import DefinitionState


def is_finished(state: DefinitionState) -> bool:
    return state.get("index", 0) >= len(state.get("stage_keys") or [])


def record_stages(state: DefinitionState, catalogue: StageCatalogue) -> List[dict]:
    """Every catalogue stage, in order; the ones not in the run are disabled."""
    keys = state.get("stage_keys") or []
    results = state.get("results") or {}
    current = None if is_finished(state) else keys[state.get("index", 0)]
    stages = []
    for stage in catalogue.stages:
        result = results.get(stage.key, {})
        if result.get("status"):
            status = result["status"]
        elif stage.key == current:
            status = "in-review"
        else:
            status = "pending"
        stages.append(
            {
                **stage.to_dict(),
                "status": status,
                "cards": result.get("cards") or [],
                "followUpContent": result.get("spec") or "",
                "approvedAt": result.get("approvedAt"),
                "enabled": stage.key in keys,
            }
        )
    return stages


def context_before(state: DefinitionState, catalogue: StageCatalogue, key: str) -> str:
    """The cumulative context for a stage: the run's stages before it."""
    stages = record_stages(state, catalogue)
    position = next(i for i, stage in enumerate(stages) if stage["key"] == key)
    return build_cumulative_context(stages, position)


def workflow_record(
    state: DefinitionState,
    catalogue: StageCatalogue,
    run_id: str,
    project_name: Optional[str] = None,
) -> dict:
    keys = state.get("stage_keys") or []
    finished = is_finished(state)
    active_key = keys[-1] if finished else keys[state.get("index", 0)]
    return {
        "projectId": state.get("project_id"),
        "projectName": project_name,
        "initialInput": state.get("brief", ""),
        "activeStepIndex": catalogue.keys().index(active_key),
        "status": "completed" if finished else "in-progress",
        "autoPilot": bool(state.get("auto_pilot")),
        "cumulativeContext": "",
        "stages": record_stages(state, catalogue),
        "runId": run_id,
    }
