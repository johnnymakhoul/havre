# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Delivery in waves: each wave's tasks fan out in parallel, fan back in, and the
user reviews (and merges) the wave before the next one starts.

    START -> plan -> start_wave =Send=> run_task x N -> join -+-> END (last wave, all passed)
                         ^                                    |
                         +-------- continue -- gate <---------+
                                   retry: Send(failed) again; stop: END

Progress reaches the caller as custom stream events (wave_started,
task_started, task_log, task_finished, task_skipped, done, error); a wave
waiting for review is an interrupt. Run with config["max_concurrency"] to cap
how many tasks run at once."""
from typing import List

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt

from orchestration.workflows.delivery.planner import dependents_of, plan_waves
from orchestration.workflows.delivery.task_runner import DEFAULT_AGENT_TIMEOUT_SECONDS
from orchestration.workflows.delivery.state import (
    DeliveryState,
    TaskInput,
    failed_ids,
    latest_results,
)

GATE_ACTIONS = ("continue", "retry", "stop")
DEFAULT_MAX_CONCURRENCY = 3


def build_delivery_graph(runner, data_repository, checkpointer):
    """runner: a DeliveryTaskRunner (or a fake with run(project_id, task, on_log))."""

    def tasks_by_id(project_id: str) -> dict:
        return {task["id"]: task for task in data_repository.get_tasks(project_id=project_id)}

    def plan(state: DeliveryState):
        tasks = data_repository.get_tasks(project_id=state["project_id"])
        wave_plan = plan_waves(tasks, state.get("task_ids"))
        if not wave_plan.ok:
            get_stream_writer()({"type": "error", "message": "; ".join(wave_plan.errors)})
        return {"waves": wave_plan.task_ids(), "wave_index": 0, "skipped": []}

    def start_wave(state: DeliveryState):
        """Decide which of the wave's tasks run: not those depending on a failure."""
        index = state["wave_index"]
        wave = state["waves"][index]
        tasks = list(tasks_by_id(state["project_id"]).values())
        held = set(state.get("skipped") or [])
        held |= dependents_of(tasks, set(failed_ids(state.get("results"))) | held)
        runnable = [task_id for task_id in wave if task_id not in held]
        newly_skipped = [task_id for task_id in wave if task_id in held]

        writer = get_stream_writer()
        writer({"type": "wave_started", "wave": index + 1, "task_ids": runnable})
        for task_id in newly_skipped:
            writer({"type": "task_skipped", "task_id": task_id, "reason": "a dependency failed"})
        return {
            "wave_tasks": runnable,
            "skipped": list(state.get("skipped") or []) + newly_skipped,
        }

    def sends(state: DeliveryState, task_ids: List[str]):
        tasks = tasks_by_id(state["project_id"])
        wave = state["wave_index"] + 1
        results = state.get("results") or []
        return [
            Send(
                "run_task",
                {
                    "project_id": state["project_id"],
                    "wave": wave,
                    "task": tasks[task_id],
                    # runs started before the option existed get the default
                    "agent_timeout_seconds": state.get("agent_timeout_seconds")
                    or DEFAULT_AGENT_TIMEOUT_SECONDS,
                    # the task's attempt in this run: a gate retry is the next one;
                    # a recovered run reruns a cut-off attempt with its number
                    "attempt": 1 + sum(1 for r in results if r.get("task_id") == task_id),
                },
            )
            for task_id in task_ids
            if task_id in tasks
        ]

    def fan_out(state: DeliveryState):
        return sends(state, state["wave_tasks"]) or "join"

    def run_task(task_input: TaskInput, config: RunnableConfig):
        task = task_input["task"]
        run_id = (config or {}).get("configurable", {}).get("thread_id")
        attempt_key = f"{run_id}:{task['id']}:{task_input.get('attempt') or 1}" if run_id else None
        writer = get_stream_writer()
        writer({"type": "task_started", "task_id": task["id"]})

        def on_log(line: str):
            writer({"type": "task_log", "task_id": task["id"], "line": line})

        try:
            outcome = runner.run(
                task_input["project_id"],
                task,
                on_log=on_log,
                agent_timeout_seconds=task_input.get("agent_timeout_seconds")
                or DEFAULT_AGENT_TIMEOUT_SECONDS,
                attempt_key=attempt_key,
            )
        except Exception as error:  # one task failing must not stop its siblings
            outcome = {"success": False, "status": "failed", "error": str(error) or type(error).__name__}
        result = {"task_id": task["id"], "wave": task_input["wave"], **outcome}
        writer({"type": "task_finished", "task_id": task["id"], "outcome": result})
        return {"results": [result]}

    def join(state: DeliveryState) -> Command:
        """Fan-in: every task of the wave has finished."""
        index = state["wave_index"]
        more_waves = index + 1 < len(state["waves"])
        ran = state.get("wave_tasks") or []
        failed = failed_ids(state.get("results"), ran)
        if not ran:  # every task of this wave was skipped
            return next_wave(index, more_waves)
        if not failed and not more_waves:
            get_stream_writer()({"type": "done"})
            return Command(goto=END)
        return Command(goto="gate")

    def next_wave(index: int, more_waves: bool) -> Command:
        if more_waves:
            return Command(goto="start_wave", update={"wave_index": index + 1})
        get_stream_writer()({"type": "done"})
        return Command(goto=END)

    def gate(state: DeliveryState) -> Command:
        index = state["wave_index"]
        ran = state.get("wave_tasks") or []
        latest = latest_results(state.get("results"), ran)
        failed = failed_ids(state.get("results"), ran)
        more_waves = index + 1 < len(state["waves"])
        decision = interrupt(
            {
                "wave": index + 1,
                "waves": len(state["waves"]),
                "results": [latest[task_id] for task_id in ran if task_id in latest],
                "pull_requests": [latest[t]["pr_url"] for t in ran if latest.get(t, {}).get("pr_url")],
                "failed": failed,
                "more_waves": more_waves,
            }
        )
        action = (decision or {}).get("action")
        if action == "stop":
            return Command(goto=END)
        if action == "retry" and failed:
            return Command(goto=sends(state, failed))
        return next_wave(index, more_waves)  # continue

    graph = StateGraph(DeliveryState)
    graph.add_node("plan", plan)
    graph.add_node("start_wave", start_wave)
    graph.add_node("run_task", run_task, input_schema=TaskInput)
    graph.add_node("join", join, destinations=("gate", "start_wave", END))
    graph.add_node("gate", gate, destinations=("start_wave", "run_task", END))
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", lambda s: "start_wave" if s["waves"] else END, ["start_wave", END])
    graph.add_conditional_edges("start_wave", fan_out, ["run_task", "join"])
    graph.add_edge("run_task", "join")
    return graph.compile(checkpointer=checkpointer)


def initial_state(
    project_id: str,
    task_ids=None,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS,
) -> DeliveryState:
    return {
        "project_id": project_id,
        "task_ids": list(task_ids) if task_ids is not None else None,
        "max_concurrency": max_concurrency,
        "agent_timeout_seconds": agent_timeout_seconds,
        "waves": [],
        "wave_index": 0,
        "wave_tasks": [],
        "skipped": [],
        "results": [],
    }
