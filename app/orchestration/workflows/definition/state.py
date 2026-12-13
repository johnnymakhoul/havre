# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What a definition run remembers between steps (checkpointed after each one)."""
from typing import Annotated, Dict, List, Optional, TypedDict


def merge_results(current: Optional[Dict[str, dict]], update: Optional[Dict[str, dict]]):
    """Stage results by key; an update only changes the fields it names."""
    merged = dict(current or {})
    for key, fields in (update or {}).items():
        merged[key] = {**merged.get(key, {}), **fields}
    return merged


class DefinitionState(TypedDict, total=False):
    project_id: str
    brief: str
    auto_pilot: bool
    with_specs: bool
    stage_keys: List[str]  # the stages to run, in order
    index: int  # position in stage_keys of the current stage
    # stage key -> {"status", "cards", "spec", "approvedAt", "error"}
    results: Annotated[Dict[str, dict], merge_results]
    refine: Optional[str]  # the user's instruction for the stage's next run
    pause_reason: Optional[str]  # why review must stop, even on Auto-Pilot


def apply_update(state: DefinitionState, update: dict) -> DefinitionState:
    """The state after a node's update, as LangGraph will store it."""
    after = {**state, **update}
    if "results" in update:
        after["results"] = merge_results(state.get("results"), update["results"])
    return after
