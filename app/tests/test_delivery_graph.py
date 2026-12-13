# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The delivery graph with a fake task runner: waves, parallel fan-out, fan-in,
the review gate, skipped dependents and resuming after a restart."""
import threading
import time
import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from orchestration.checkpointer import sqlite_checkpointer
from orchestration.workflows.delivery.graph import build_delivery_graph, initial_state
from persistence.sqlite_data_repository import SqliteDataRepository


def task(code, deps=(), status="backlog"):
    return {"id": f"t-{code}", "wbsCode": code, "title": f"Task {code}", "status": status, "dependencies": list(deps)}


class FakeRunner:
    """Succeeds unless told to fail; can hold every task until all of a wave have started."""

    def __init__(self, failing=(), raising=(), barrier=None, delay=0.0):
        self.failing = set(failing)
        self.raising = set(raising)
        self.barrier = barrier
        self.delay = delay
        self.started = []
        self.agent_timeouts = []
        self.attempt_keys = []
        self.running = 0
        self.max_running = 0
        self.lock = threading.Lock()

    def run(self, project_id, task, on_log=None, agent_timeout_seconds=None, attempt_key=None):
        with self.lock:
            self.started.append(task["id"])
            self.agent_timeouts.append(agent_timeout_seconds)
            self.attempt_keys.append(attempt_key)
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        try:
            on_log and on_log(f"building {task['id']}")
            if self.barrier:
                self.barrier.wait(timeout=5)  # raises if the wave's tasks don't overlap
            time.sleep(self.delay)
            if task["id"] in self.raising:
                raise RuntimeError("sandbox crashed")
            ok = task["id"] not in self.failing
            return {"success": ok, "status": "success" if ok else "failed", "pr_url": f"https://pr/{task['id']}" if ok else None}
        finally:
            with self.lock:
                self.running -= 1


@pytest.fixture
def repository(tmp_path):
    return SqliteDataRepository(str(tmp_path / "haiven.db"))


def make(repository, tasks, runner, checkpointer=None):
    repository.save_tasks(project_id="p1", tasks=tasks)
    return build_delivery_graph(runner, repository, checkpointer or InMemorySaver())


def run(graph, graph_input, config):
    events = []
    for mode, chunk in graph.stream(graph_input, config, stream_mode=["custom", "updates"]):
        if mode == "custom":
            events.append(chunk)
        elif "__interrupt__" in chunk:
            events.append({"type": "interrupt", **chunk["__interrupt__"][0].value})
    return events


def start(graph, max_concurrency=3, **options):
    config = {"configurable": {"thread_id": str(uuid.uuid4())}, "max_concurrency": max_concurrency}
    return config, run(graph, initial_state("p1", max_concurrency=max_concurrency, **options), config)


def resume(graph, config, action):
    return run(graph, Command(resume={"action": action}), config)


def kinds(events):
    return [event["type"] for event in events]


DIAMOND = [task("1"), task("2", ["1"]), task("3", ["1"]), task("4", ["2", "3"])]


def test_waves_run_in_order_with_a_gate_between_them(repository):
    runner = FakeRunner()
    graph = make(repository, DIAMOND, runner)

    config, events = start(graph)
    assert kinds(events) == ["wave_started", "task_started", "task_log", "task_finished", "interrupt"]
    gate = events[-1]
    assert gate["wave"] == 1 and gate["more_waves"] is True and gate["failed"] == []
    assert gate["pull_requests"] == ["https://pr/t-1"]

    events = resume(graph, config, "continue")
    assert events[0] == {"type": "wave_started", "wave": 2, "task_ids": ["t-2", "t-3"]}
    assert events[-1]["type"] == "interrupt" and events[-1]["wave"] == 2

    events = resume(graph, config, "continue")
    assert events[0]["task_ids"] == ["t-4"]
    assert events[-1] == {"type": "done"}  # clean last wave: no gate
    assert runner.started[0] == "t-1" and set(runner.started[1:3]) == {"t-2", "t-3"}
    assert runner.started[3] == "t-4"


def test_tasks_of_a_wave_run_at_the_same_time(repository):
    tasks = [task("1"), task("2"), task("3")]
    runner = FakeRunner(barrier=threading.Barrier(3))  # only passes if all 3 are running
    graph = make(repository, tasks, runner)
    _, events = start(graph)
    assert runner.max_running == 3
    assert kinds(events)[-1] == "done"


def test_no_more_than_max_concurrency_run_at_once(repository):
    tasks = [task(str(i)) for i in range(1, 6)]
    runner = FakeRunner(delay=0.05)
    graph = make(repository, tasks, runner)
    start(graph, max_concurrency=2)
    assert runner.max_running == 2
    assert sorted(runner.started) == [f"t-{i}" for i in range(1, 6)]


def test_one_failure_does_not_stop_its_siblings(repository):
    tasks = [task("1"), task("2"), task("3")]
    runner = FakeRunner(failing={"t-2"}, raising={"t-3"}, barrier=threading.Barrier(3))
    graph = make(repository, tasks, runner)
    _, events = start(graph)
    finished = {e["task_id"]: e["outcome"] for e in events if e["type"] == "task_finished"}
    assert finished["t-1"]["success"] is True
    assert finished["t-2"]["success"] is False
    assert finished["t-3"]["error"] == "sandbox crashed"
    gate = events[-1]
    assert gate["type"] == "interrupt" and sorted(gate["failed"]) == ["t-2", "t-3"]
    assert gate["more_waves"] is False  # a failed last wave still stops for review


def test_retry_reruns_only_the_failed_tasks(repository):
    tasks = [task("1"), task("2")]
    runner = FakeRunner(failing={"t-2"})
    graph = make(repository, tasks, runner)
    config, _ = start(graph)

    runner.failing.clear()
    events = resume(graph, config, "retry")
    assert [e["task_id"] for e in events if e["type"] == "task_started"] == ["t-2"]
    assert kinds(events)[-1] == "done"


def test_continue_skips_dependents_of_failed_tasks(repository):
    tasks = [task("1"), task("2", ["1"]), task("3"), task("4", ["2"]), task("5", ["3"])]
    runner = FakeRunner(failing={"t-1"})
    graph = make(repository, tasks, runner)
    config, events = start(graph)
    assert events[0]["task_ids"] == ["t-1", "t-3"]

    events = resume(graph, config, "continue")
    assert {"type": "task_skipped", "task_id": "t-2", "reason": "a dependency failed"} in events
    assert events[0] == {"type": "wave_started", "wave": 2, "task_ids": ["t-5"]}

    events = resume(graph, config, "continue")
    # wave 3 holds only t-4, which depends on skipped t-2: nothing runs, the run ends
    assert {"type": "task_skipped", "task_id": "t-4", "reason": "a dependency failed"} in events
    assert kinds(events)[-1] == "done"
    assert "t-2" not in runner.started and "t-4" not in runner.started


def test_stop_ends_the_run(repository):
    runner = FakeRunner()
    graph = make(repository, DIAMOND, runner)
    config, _ = start(graph)
    assert resume(graph, config, "stop") == []
    assert runner.started == ["t-1"]
    assert graph.get_state(config).next == ()


def test_a_plan_with_errors_runs_nothing(repository):
    runner = FakeRunner()
    graph = make(repository, [task("1", ["9"])], runner)
    _, events = start(graph)
    assert events[0]["type"] == "error" and "unknown task" in events[0]["message"]
    assert runner.started == []


def test_a_run_paused_at_a_gate_resumes_after_a_restart(tmp_path, repository):
    path = str(tmp_path / "checkpoints.db")
    graph = make(repository, DIAMOND, FakeRunner(), sqlite_checkpointer(path))
    config, _ = start(graph)

    restarted_runner = FakeRunner()
    restarted = build_delivery_graph(restarted_runner, repository, sqlite_checkpointer(path))
    events = resume(restarted, config, "continue")
    assert events[0]["task_ids"] == ["t-2", "t-3"]
    assert sorted(restarted_runner.started) == ["t-2", "t-3"]
    results = restarted.get_state(config).values["results"]
    assert [r["task_id"] for r in results][0] == "t-1"


def test_task_runner_starts_the_task_and_builds_on_the_default_branch():
    from unittest.mock import MagicMock

    from orchestration.workflows.delivery.task_runner import DeliveryTaskRunner

    dev_service = MagicMock()
    dev_service.execute_task.return_value = {
        "success": True,
        "status": "success",
        "pr_info": {"html_url": "https://github.com/o/r/pull/7"},
        "feature_branch": "haiven/wbs-1-2",
    }
    item = {"id": "t-1", "wbsCode": "1.2", "title": "API", "summary": "S", "dependencies": ["1.1"], "pbsDeliverableRef": "P", "pdpStageRef": "D"}
    log = MagicMock()

    outcome = DeliveryTaskRunner(dev_service).run("p1", item, on_log=log)

    dev_service.set_task_status.assert_called_once_with("p1", "t-1", "in_progress")
    dev_service.execute_task.assert_called_once_with(
        wbs_code="1.2", title="API", task_id="t-1", summary="S", pbs_ref="P", pdp_ref="D",
        dependencies=["1.1"], project_id="p1", on_log=log, agent_timeout_seconds=2700,
        timeout_seconds=3600, base_on_predecessors=False,
    )
    assert outcome == {"success": True, "status": "success", "pr_url": "https://github.com/o/r/pull/7", "branch": "haiven/wbs-1-2", "error": None}


def test_long_agent_limits_keep_the_sandbox_alive_longer():
    from unittest.mock import MagicMock

    from orchestration.workflows.delivery.task_runner import DeliveryTaskRunner

    dev_service = MagicMock()
    dev_service.execute_task.return_value = {"success": False}
    DeliveryTaskRunner(dev_service).run("p1", {"id": "t-1"}, agent_timeout_seconds=7200)
    kwargs = dev_service.execute_task.call_args.kwargs
    assert kwargs["agent_timeout_seconds"] == 7200 and kwargs["timeout_seconds"] == 8100


def test_each_task_gets_the_runs_agent_limit(repository):
    runner = FakeRunner()
    graph = make(repository, [task("1"), task("2")], runner)
    start(graph, agent_timeout_seconds=1200)
    assert runner.agent_timeouts == [1200, 1200]


def test_a_run_saved_without_an_agent_limit_gets_the_default(repository):
    runner = FakeRunner(failing={"t-1"})
    graph = make(repository, [task("1")], runner)
    config = {"configurable": {"thread_id": "old-run"}, "max_concurrency": 3}
    old_state = initial_state("p1")
    del old_state["agent_timeout_seconds"]  # as runs started before the option
    run(graph, old_state, config)

    runner.failing.clear()
    resume(graph, config, "retry")
    assert runner.agent_timeouts == [2700, 2700]
