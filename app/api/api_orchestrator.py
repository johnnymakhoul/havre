# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""/api/orchestrator/definition: start, resume and read server-run Project
Definition workflows. Registered only when AGENTS_DEFINITION is on.

Runs stream server-sent events, `event: <type>` + `data: <json>`:
stage_started, stage_cards, stage_spec, error, interrupt (the run waits for
a review decision; the stream ends) and done."""
import json
import queue
import threading
import uuid
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from langgraph.types import Command
from pydantic import BaseModel

from api.api_basics import streaming_media_type
from orchestration.workflows.definition.graph import REVIEW_ACTIONS, initial_state
from orchestration.workflows.definition.stages import StageCatalogue
from orchestration.workflows.definition.workflow_record import is_finished, workflow_record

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


def sse(event_type: str, data: dict) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


class ApiOrchestrator:
    def __init__(self, app: FastAPI, definition_graph, catalogue: StageCatalogue, data_repository):
        self.graph = definition_graph
        self.catalogue = catalogue
        self.data_repository = data_repository
        self._running = set()  # run ids being streamed right now
        self._running_lock = threading.Lock()

        @app.get(f"{ROUTE}/stages")
        def get_stages():
            return JSONResponse({"stages": [stage.to_dict() for stage in catalogue.stages]})

        @app.post(f"{ROUTE}/runs")
        def start_run(request: StartRunRequest):
            if not request.brief.strip():
                raise HTTPException(status_code=400, detail="A project brief is required")
            keys = request.stage_keys if request.stage_keys is not None else catalogue.keys()
            unknown = catalogue.unknown(keys)
            if unknown:
                raise HTTPException(status_code=400, detail=f"Unknown stages: {', '.join(unknown)}")
            if not keys:
                raise HTTPException(status_code=400, detail="Select at least one stage")
            project_id = request.project_id or data_repository.get_active_project_id()
            run_id = str(uuid.uuid4())
            self._claim(run_id)
            state = initial_state(
                project_id,
                request.brief,
                [key for key in catalogue.keys() if key in keys],  # workflow order
                auto_pilot=request.auto_pilot,
                with_specs=request.with_specs,
            )
            return self._stream(run_id, state)

        @app.post(f"{ROUTE}/runs/{{run_id}}/resume")
        def resume_run(run_id: str, request: ResumeRunRequest):
            if request.action not in REVIEW_ACTIONS:
                raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")
            if request.action == "refine" and not (request.instruction or "").strip():
                raise HTTPException(status_code=400, detail="refine needs an instruction")
            if request.action == "edit" and request.cards is None:
                raise HTTPException(status_code=400, detail="edit needs cards")
            snapshot = self._snapshot(run_id)
            if not snapshot.interrupts:
                raise HTTPException(status_code=409, detail="The run is not waiting for a review")
            self._claim(run_id)
            decision = request.model_dump(exclude_none=True)
            return self._stream(run_id, Command(resume=decision))

        @app.get(f"{ROUTE}/runs/{{run_id}}")
        def get_run(run_id: str):
            snapshot = self._snapshot(run_id)
            state = snapshot.values
            review = snapshot.interrupts[0].value if snapshot.interrupts else None
            existing = data_repository.get_workflow(project_id=state["project_id"]) or {}
            return JSONResponse(
                {
                    "runId": run_id,
                    "workflow": workflow_record(
                        state, catalogue, run_id, project_name=existing.get("projectName")
                    ),
                    "paused": review is not None,
                    "review": review,
                    "running": run_id in self._running,
                    "done": is_finished(state),
                }
            )

    def _config(self, run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}}

    def _snapshot(self, run_id: str):
        snapshot = self.graph.get_state(self._config(run_id))
        if not snapshot.values:
            raise HTTPException(status_code=404, detail=f"No run {run_id}")
        return snapshot

    def _claim(self, run_id: str):
        """One stream per run at a time: a second resume while one runs is a conflict."""
        with self._running_lock:
            if run_id in self._running:
                raise HTTPException(status_code=409, detail="The run is already running")
            self._running.add(run_id)

    def _release(self, run_id: str):
        with self._running_lock:
            self._running.discard(run_id)

    def _stream(self, run_id: str, graph_input):
        """Advance the run in a worker thread and relay its events. The run goes
        on to its next review even if the client disconnects (a page reload):
        the page reads it back with GET and sees it running, then paused."""
        events = queue.Queue()

        def work():
            try:
                for mode, chunk in self.graph.stream(
                    graph_input, self._config(run_id), stream_mode=["custom", "updates"]
                ):
                    if mode == "custom":
                        events.put(sse(chunk["type"], {**chunk, "runId": run_id}))
                    elif "__interrupt__" in chunk:
                        review = chunk["__interrupt__"][0].value
                        events.put(sse("interrupt", {**review, "runId": run_id}))
            except Exception as error:
                events.put(
                    sse("error", {"message": str(error) or type(error).__name__, "runId": run_id})
                )
            finally:
                self._release(run_id)
                events.put(None)

        threading.Thread(target=work, name=f"definition-run-{run_id}", daemon=True).start()

        def relay():
            while True:
                event = events.get()
                if event is None:
                    return
                yield event

        return StreamingResponse(
            relay(),
            media_type=streaming_media_type(),
            headers={
                "Connection": "keep-alive",
                "Content-Encoding": "none",
                "Access-Control-Expose-Headers": "X-Run-Id",
                "X-Run-Id": run_id,
            },
        )
