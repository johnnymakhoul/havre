# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Project Definition workflow: the run's stages, one after the other, each
followed by a review the user answers (unless Auto-Pilot).

    START -> run_stage -> review -> advance -> run_stage ... -> END
                 ^           |
                 +-- refine -+

Progress reaches the caller as custom stream events (stage_started,
stage_cards, stage_spec, error); a review waiting for the user is an
interrupt. After each step the project's workflow record is rewritten, so the
Workflow page and the board see the run."""
import time
from typing import Literal, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from orchestration.workflows.definition.stages import StageCatalogue
from orchestration.workflows.definition.state import DefinitionState, apply_update
from orchestration.workflows.definition.workflow_record import (
    context_before,
    is_finished,
    workflow_record,
)

MAX_ATTEMPTS = 3
NO_CARDS = "no_cards"
REVIEW_ACTIONS = ("approve", "refine", "edit", "skip")


def build_definition_graph(runner, catalogue: StageCatalogue, data_repository, checkpointer):
    """runner: a StageRunner (or a fake with the same methods)."""

    def save_record(state: DefinitionState, config: RunnableConfig):
        project_id = state["project_id"]
        existing = data_repository.get_workflow(project_id=project_id) or {}
        record = workflow_record(
            state, catalogue, run_id(config), project_name=existing.get("projectName")
        )
        data_repository.save_workflow(project_id=project_id, workflow=record)

    def run_stage(state: DefinitionState, config: RunnableConfig):
        key = state["stage_keys"][state["index"]]
        stage = catalogue[key]
        writer = get_stream_writer()
        save_record(state, config)
        writer({"type": "stage_started", "stage": key})

        context = context_before(state, catalogue, key)
        cards, spec, error = None, "", None
        for _ in range(MAX_ATTEMPTS):
            try:
                cards = runner.generate_cards(
                    stage, state["brief"], context, state.get("refine"), state["project_id"]
                )
                if cards and state.get("with_specs"):
                    spec = runner.generate_spec(stage, state["brief"], context, cards)
                error = None
                break
            except Exception as failure:  # the stage is paused, not the run lost
                error = str(failure) or type(failure).__name__

        if error:
            writer({"type": "error", "stage": key, "message": error})
            update = {
                "results": {key: {"status": "in-review", "error": error}},
                "refine": None,
                "pause_reason": f"error: {error}",
            }
        else:
            if cards:
                cards = runner.save_cards(state["project_id"], stage, cards)
            writer({"type": "stage_cards", "stage": key, "cards": cards})
            if spec:
                writer({"type": "stage_spec", "stage": key, "spec": spec})
            update = {
                "results": {
                    key: {"status": "in-review", "cards": cards, "spec": spec, "error": None}
                },
                "refine": None,
                "pause_reason": None if cards else NO_CARDS,
            }
        save_record(apply_update(state, update), config)
        return update

    def review(state: DefinitionState) -> Command[Literal["run_stage", "advance"]]:
        key = state["stage_keys"][state["index"]]
        reason = state.get("pause_reason")
        if state.get("auto_pilot") and not reason:
            return Command(goto="advance")

        decision = interrupt({"stage": key, "reason": reason or "review"})
        action = (decision or {}).get("action")
        if action == "refine":
            return Command(
                goto="run_stage",
                update={"refine": decision.get("instruction") or None, "pause_reason": None},
            )
        if action == "edit":
            cards = runner.save_cards(state["project_id"], catalogue[key], decision.get("cards") or [])
            return Command(goto="advance", update={"results": {key: {"cards": cards}}})
        if action == "skip":
            return Command(goto="advance", update={"results": {key: {"status": "skipped"}}})
        return Command(goto="advance")  # approve

    def advance(state: DefinitionState, config: RunnableConfig):
        key = state["stage_keys"][state["index"]]
        update = {"index": state["index"] + 1, "pause_reason": None, "refine": None}
        if state["results"].get(key, {}).get("status") != "skipped":
            update["results"] = {
                key: {"status": "completed", "approvedAt": int(time.time() * 1000)}
            }
        after = apply_update(state, update)
        save_record(after, config)
        if is_finished(after):
            get_stream_writer()({"type": "done"})
        return update

    graph = StateGraph(DefinitionState)
    graph.add_node("run_stage", run_stage)
    graph.add_node("review", review)
    graph.add_node("advance", advance)
    graph.add_edge(START, "run_stage")
    graph.add_edge("run_stage", "review")
    graph.add_conditional_edges(
        "advance", lambda state: END if is_finished(state) else "run_stage", ["run_stage", END]
    )
    return graph.compile(checkpointer=checkpointer)


def run_id(config: RunnableConfig) -> Optional[str]:
    return (config or {}).get("configurable", {}).get("thread_id")


def initial_state(
    project_id: str,
    brief: str,
    stage_keys,
    auto_pilot: bool = False,
    with_specs: bool = False,
) -> DefinitionState:
    return {
        "project_id": project_id,
        "brief": brief,
        "auto_pilot": auto_pilot,
        "with_specs": with_specs,
        "stage_keys": list(stage_keys),
        "index": 0,
        "results": {},
        "refine": None,
        "pause_reason": None,
    }
