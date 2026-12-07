# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""/api/orchestrator/delivery: preview, start, resume and read server-run
delivery of a project's WBS tasks in dependency waves. Registered only when
AGENTS_DELIVERY is on.

Runs stream server-sent events, `event: <type>` + `data: <json>`:
wave_started, task_started, task_log, task_finished, task_skipped, error,
interrupt (a wave waits for review; the stream ends) and done."""
import uuid
from typing import List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from langgraph.types import Command
from pydantic import BaseModel

from api.orchestrator_runs import GraphRuns
from orchestration.workflows.delivery.graph import (
    DEFAULT_MAX_CONCURRENCY,
    GATE_ACTIONS,
    initial_state,
)
from orchestration.workflows.delivery.planner import label, plan_waves, wbs_code
from orchestration.workflows.delivery.task_runner import DEFAULT_AGENT_TIMEOUT_SECONDS
from orchestration.workflows.delivery.state import failed_ids, latest_results

ROUTE = "/api/orchestrator/delivery"
MAX_CONCURRENCY_LIMIT = 10
AGENT_TIMEOUT_RANGE = (300, 7200)


class StartDeliveryRequest(BaseModel):
    project_id: Optional[str] = None  # default: the active project
    task_ids: Optional[List[str]] = None  # default: every open task
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS


class ResumeDeliveryRequest(BaseModel):
    action: str


def task_summary(task: dict) -> dict:
    return {
        "id": task.get("id"),
        "wbsCode": wbs_code(task),
        "title": task.get("title", ""),
        "label": label(task),
        "dependencies": task.get("dependencies") or [],
        "status": task.get("status"),
    }


class ApiDelivery:
    def __init__(self, app: FastAPI, delivery_graph, data_repository):
        self.graph = delivery_graph
        self.data_repository = data_repository
        self.runs = GraphRuns(delivery_graph, name="delivery-run")

        def project_of(project_id: Optional[str]) -> str:
            return project_id or data_repository.get_active_project_id()

        @app.get(f"{ROUTE}/plan")
        def get_plan(project_id: Optional[str] = None):
            tasks = data_repository.get_tasks(project_id=project_of(project_id))
            plan = plan_waves(tasks)
            return JSONResponse(
                {
                    "projectId": project_of(project_id),
                    "waves": [[task_summary(task) for task in wave] for wave in plan.waves],
                    "errors": plan.errors,
                    "warnings": plan.warnings,
                }
            )

        @app.post(f"{ROUTE}/runs")
        def start_run(request: StartDeliveryRequest):
            if not 1 <= request.max_concurrency <= MAX_CONCURRENCY_LIMIT:
                raise HTTPException(
                    status_code=400,
                    detail=f"max_concurrency must be between 1 and {MAX_CONCURRENCY_LIMIT}",
                )
            low, high = AGENT_TIMEOUT_RANGE
            if not low <= request.agent_timeout_seconds <= high:
                raise HTTPException(
                    status_code=400,
                    detail=f"agent_timeout_seconds must be between {low} and {high}",
                )
            project_id = project_of(request.project_id)
            plan = plan_waves(data_repository.get_tasks(project_id=project_id), request.task_ids)
            if not plan.ok:
                raise HTTPException(status_code=400, detail="; ".join(plan.errors))
            if not plan.waves:
                raise HTTPException(status_code=400, detail="There are no open tasks to deliver")
            run_id = str(uuid.uuid4())
            self.runs.claim(run_id)
            state = initial_state(
                project_id,
                request.task_ids,
                request.max_concurrency,
                request.agent_timeout_seconds,
            )
            return self.runs.stream(run_id, state, {"max_concurrency": request.max_concurrency})

        @app.post(f"{ROUTE}/runs/{{run_id}}/resume")
        def resume_run(run_id: str, request: ResumeDeliveryRequest):
            if request.action not in GATE_ACTIONS:
                raise HTTPException(status_code=400, detail=f"Unknown action: {request.action}")
            snapshot = self.runs.paused_snapshot(run_id)
            if request.action == "retry" and not snapshot.interrupts[0].value.get("failed"):
                raise HTTPException(status_code=400, detail="No failed tasks to retry")
            self.runs.claim(run_id)
            max_concurrency = snapshot.values.get("max_concurrency") or DEFAULT_MAX_CONCURRENCY
            return self.runs.stream(
                run_id,
                Command(resume={"action": request.action}),
                {"max_concurrency": max_concurrency},
            )

        @app.get(f"{ROUTE}/runs/{{run_id}}")
        def get_run(run_id: str):
            snapshot = self.runs.snapshot(run_id)
            return JSONResponse(self.run_view(run_id, snapshot))

    def run_view(self, run_id: str, snapshot) -> dict:
        """The run's waves with each task's latest outcome."""
        state = snapshot.values
        tasks = {
            task["id"]: task
            for task in self.data_repository.get_tasks(project_id=state["project_id"])
        }
        results = state.get("results") or []
        skipped = set(state.get("skipped") or [])
        running = self.runs.is_running(run_id)
        index = state.get("wave_index", 0)
        review = snapshot.interrupts[0].value if snapshot.interrupts else None
        waves = []
        for number, wave in enumerate(state.get("waves") or []):
            latest = latest_results(results, wave)
            rows = []
            for task_id in wave:
                if task_id in latest:
                    outcome = latest[task_id]
                    state_name = "succeeded" if outcome.get("success") else "failed"
                elif task_id in skipped:
                    outcome, state_name = None, "skipped"
                elif running and number == index:
                    outcome, state_name = None, "running"
                else:
                    outcome, state_name = None, "pending"
                rows.append(
                    {
                        **task_summary(tasks.get(task_id, {"id": task_id})),
                        "state": state_name,
                        "outcome": outcome,
                    }
                )
            waves.append(rows)
        done = not snapshot.next and not running and not review
        return {
            "runId": run_id,
            "projectId": state["project_id"],
            "maxConcurrency": state.get("max_concurrency"),
            "agentTimeoutSeconds": state.get("agent_timeout_seconds")
            or DEFAULT_AGENT_TIMEOUT_SECONDS,
            "waves": waves,
            "currentWave": index + 1 if waves else 0,
            "failed": failed_ids(results),
            "paused": review is not None,
            "review": review,
            "running": running,
            "done": done,
        }

