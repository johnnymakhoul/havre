# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""/api/orchestrator/definition: start, resume, recover and read server-run Project
Definition workflows. Registered only when AGENTS_DEFINITION is on.

Runs stream server-sent events, `event: <type>` + `data: <json>`:
stage_started, stage_cards, stage_spec, error, interrupt (the run waits for
a review decision; the stream ends) and done."""
import uuid
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from langgraph.types import Command
from pydantic import BaseModel

from api.orchestrator_runs import ERRORED, INTERRUPTED, GraphRuns, sse  # noqa: F401 (sse re-exported)
from orchestration.workflows.definition.graph import REVIEW_ACTIONS
from orchestration.workflows.definition.stages import StageCatalogue
from orchestration.workflows.definition.workflow_record import is_finished, workflow_record
from orchestration.workflows.start_rules import StartError, definition_start

ROUTE = "/api/orchestrator/definition"


class StartRunRequest(BaseModel):
    brief: str
    project_id: Optional[str] = None  # default: the active project
    stage_keys: Optional[List[str]] = None  # default: every stage
    auto_pilot: bool = False
    with_specs: bool = False


class ResumeRunRequest(BaseModel):
    action: str
    instruction: Optional[str] = None  # refine
    cards: Optional[List[dict]] = None  # edit


class ApiOrchestrator:
    def __init__(self, app: FastAPI, definition_graph, catalogue: StageCatalogue, data_repository):
        self.graph = definition_graph
        self.catalogue = catalogue
        self.data_repository = data_repository
        self.runs = GraphRuns(
            definition_graph, name="definition-run", owns=lambda values: "stage_keys" in values
        )

        @app.get(f"{ROUTE}/stages")
        def get_stages():
            return JSONResponse({"stages": [stage.to_dict() for stage in catalogue.stages]})

        @app.post(f"{ROUTE}/runs")
        def start_run(request: StartRunRequest):
            project_id = request.project_id or data_repository.get_active_project_id()
            try:
                state = definition_start(
                    catalogue,
                    project_id,
                    request.brief,
                    request.stage_keys,
                    auto_pilot=request.auto_pilot,
                    with_specs=request.with_specs,
                )
            except StartError as error:
                raise HTTPException(status_code=400, detail=str(error))
            run_id = str(uuid.uuid4())
            self.runs.claim(run_id)
            return self.runs.stream(run_id, state)

        @app.post(f"{ROUTE}/runs/{{run_id}}/resume")
        def resume_run(run_id: str, request: ResumeRunRequest):
            if request.action not in REVIEW_ACTIONS:
                raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")
            if request.action == "refine" and not (request.instruction or "").strip():
                raise HTTPException(status_code=400, detail="refine needs an instruction")
            if request.action == "edit" and request.cards is None:
                raise HTTPException(status_code=400, detail="edit needs cards")
            self.runs.paused_snapshot(run_id)
            self.runs.claim(run_id)
            decision = request.model_dump(exclude_none=True)
            return self.runs.stream(run_id, Command(resume=decision))

        @app.post(f"{ROUTE}/runs/{{run_id}}/recover")
        def recover_run(run_id: str):
            return self.runs.recover(run_id)

        @app.get(f"{ROUTE}/runs/{{run_id}}")
        def get_run(run_id: str):
            return JSONResponse(self.read_run(run_id))

    def read_run(self, run_id: str) -> dict:
        """The run as its route returns it; 404 when there is no such run."""
        snapshot = self.runs.snapshot(run_id)
        state = snapshot.values
        review = snapshot.interrupts[0].value if snapshot.interrupts else None
        existing = self.data_repository.get_workflow(project_id=state["project_id"]) or {}
        status, error = self.runs.status(run_id, snapshot)
        return {
            "runId": run_id,
            "workflow": workflow_record(
                state, self.catalogue, run_id, project_name=existing.get("projectName")
            ),
            "paused": review is not None,
            "review": review,
            "running": self.runs.is_running(run_id),
            "done": is_finished(state),
            "interrupted": status == INTERRUPTED,
            "errored": status == ERRORED,
            "error": error,
        }
