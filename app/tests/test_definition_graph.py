# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The definition graph with a fake stage runner: order, reviews, Auto-Pilot,
failures, specs, the workflow record and resuming after a restart."""
import uuid

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from orchestration.checkpointer import checkpoints_path, sqlite_checkpointer
from orchestration.workflows.definition.graph import build_definition_graph, initial_state
from orchestration.workflows.definition.stages import Stage, StageCatalogue
from orchestration.workflows.definition.state import merge_results
from persistence.sqlite_data_repository import SqliteDataRepository

CATALOGUE = StageCatalogue(
    [
        Stage(key="objectives", sectionKey="analysis", title="Objectives", promptId="p-objectives", followUpId="f-objectives"),
        Stage(key="requirements", sectionKey="specification", title="Requirements", promptId="p-requirements", followUpId="f-requirements"),
        Stage(key="wbs", sectionKey="project-management", title="WBS", promptId="p-wbs", followUpId="f-wbs"),
    ]
)


class FakeRunner:
    """Answers each stage with one card named after it; can return no cards or fail."""

    def __init__(self, repository, empty=(), failing=()):
        self.repository = repository
        self.empty = set(empty)
        self.failing = set(failing)
        self.calls = []

    def generate_cards(self, stage, brief, context, refine=None, project_id=None):
        self.calls.append({"stage": stage.key, "brief": brief, "context": context, "refine": refine})
        if stage.key in self.failing:
            raise RuntimeError(f"{stage.key} failed")
        if stage.key in self.empty:
            return []
        suffix = f" ({refine})" if refine else ""
        return [{"title": f"{stage.title} card{suffix}", "summary": f"About {stage.key}"}]

    def generate_spec(self, stage, brief, context, cards):
        self.calls.append({"spec": stage.key, "context": context})
        return f"Spec for {stage.key}"

    def save_cards(self, project_id, stage, cards):
        return self.repository.save_cards(project_id, stage.promptId, cards)


@pytest.fixture
def repository(tmp_path):
    return SqliteDataRepository(str(tmp_path / "haiven.db"))


def make_graph(runner, repository, checkpointer=None):
    return build_definition_graph(runner, CATALOGUE, repository, checkpointer or InMemorySaver())


def start(graph, keys=("objectives", "requirements", "wbs"), **options):
    config = {"configurable": {"thread_id": str(uuid.uuid4())}}
    events = run(graph, initial_state("project-1", "Build a shop", keys, **options), config)
    return config, events


def run(graph, graph_input, config):
    """Custom events, plus ('interrupt', payload) when the run stops for review."""
    events = []
    for mode, chunk in graph.stream(graph_input, config, stream_mode=["custom", "updates"]):
        if mode == "custom":
            events.append((chunk["type"], chunk.get("stage")))
        elif "__interrupt__" in chunk:
            events.append(("interrupt", chunk["__interrupt__"][0].value))
    return events


def resume(graph, config, **decision):
    return run(graph, Command(resume=decision), config)


def test_results_merge_per_stage_field():
    assert merge_results({"a": {"cards": [1], "status": "in-review"}}, {"a": {"status": "completed"}}) == {
        "a": {"cards": [1], "status": "completed"}
    }


def test_stages_run_in_order_and_each_stops_for_review(repository):
    runner = FakeRunner(repository)
    graph = make_graph(runner, repository)

    config, events = start(graph)
    assert events == [
        ("stage_started", "objectives"),
        ("stage_cards", "objectives"),
        ("interrupt", {"stage": "objectives", "reason": "review"}),
    ]

    events = resume(graph, config, action="approve")
    assert events[:2] == [("stage_started", "requirements"), ("stage_cards", "requirements")]
    assert events[-1][0] == "interrupt"
    assert "Objectives card" in runner.calls[1]["context"]
    assert runner.calls[0]["context"] == ""


def test_refine_reruns_the_same_stage_with_the_instruction(repository):
    runner = FakeRunner(repository)
    graph = make_graph(runner, repository)
    config, _ = start(graph)

    events = resume(graph, config, action="refine", instruction="focus on mobile")

    assert events[0] == ("stage_started", "objectives")
    assert events[-1] == ("interrupt", {"stage": "objectives", "reason": "review"})
    assert runner.calls[-1]["refine"] == "focus on mobile"
    cards = graph.get_state(config).values["results"]["objectives"]["cards"]
    assert cards[0]["title"] == "Objectives card (focus on mobile)"


def test_edit_keeps_the_users_cards_and_continues(repository):
    runner = FakeRunner(repository)
    graph = make_graph(runner, repository)
    config, _ = start(graph)

    resume(graph, config, action="edit", cards=[{"title": "Mine", "summary": "Edited"}])

    assert repository.get_cards("project-1", "p-objectives")[0]["title"] == "Mine"
    assert "Mine" in runner.calls[-1]["context"]
    state = graph.get_state(config).values
    assert state["results"]["objectives"]["status"] == "completed"
    assert state["index"] == 1


def test_skip_marks_the_stage_skipped(repository):
    runner = FakeRunner(repository)
    graph = make_graph(runner, repository)
    config, _ = start(graph)

    resume(graph, config, action="skip")

    record = repository.get_workflow("project-1")
    assert [s["status"] for s in record["stages"]] == ["skipped", "in-review", "pending"]


def test_auto_pilot_runs_straight_through(repository):
    graph = make_graph(FakeRunner(repository), repository)
    _, events = start(graph, auto_pilot=True)
    assert [kind for kind, _ in events].count("interrupt") == 0
    assert events[-1] == ("done", None)
    record = repository.get_workflow("project-1")
    assert record["status"] == "completed"
    assert all(stage["status"] == "completed" for stage in record["stages"])


def test_auto_pilot_pauses_on_a_stage_without_cards(repository):
    graph = make_graph(FakeRunner(repository, empty={"requirements"}), repository)
    _, events = start(graph, auto_pilot=True)
    assert events[-1] == ("interrupt", {"stage": "requirements", "reason": "no_cards"})


def test_a_failing_stage_is_retried_then_paused(repository):
    runner = FakeRunner(repository, failing={"objectives"})
    graph = make_graph(runner, repository)
    config, events = start(graph, auto_pilot=True)

    assert len(runner.calls) == 3  # retried
    assert ("error", "objectives") in events
    assert events[-1] == ("interrupt", {"stage": "objectives", "reason": "error: objectives failed"})

    runner.failing.clear()
    events = resume(graph, config, action="refine", instruction="try again")
    assert ("stage_cards", "objectives") in events


def test_specs_only_when_asked_for(repository):
    runner = FakeRunner(repository)
    graph = make_graph(runner, repository)
    start(graph, auto_pilot=True)
    assert not any("spec" in call for call in runner.calls)

    runner = FakeRunner(repository)
    graph = make_graph(runner, repository)
    _, events = start(graph, auto_pilot=True, with_specs=True)
    assert ("stage_spec", "objectives") in events
    assert "Spec for objectives" in runner.calls[2]["context"]  # requirements' cards call


def test_workflow_record_has_the_page_shape(repository):
    repository.save_workflow("project-1", {"projectName": "Shop"})
    graph = make_graph(FakeRunner(repository), repository)
    config, _ = start(graph, keys=("objectives", "wbs"))

    record = repository.get_workflow("project-1")
    assert record["runId"] == config["configurable"]["thread_id"]
    assert record["projectName"] == "Shop"
    assert record["initialInput"] == "Build a shop"
    assert record["status"] == "in-progress"
    assert record["activeStepIndex"] == 0
    assert [s["enabled"] for s in record["stages"]] == [True, False, True]
    first = record["stages"][0]
    assert first["status"] == "in-review"
    assert first["cards"][0]["title"] == "Objectives card"
    assert set(first) >= {
        "key", "sectionKey", "title", "description", "promptId", "followUpId",
        "promptType", "status", "cards", "followUpContent", "approvedAt", "enabled",
    }
    assert repository.get_cards("project-1", "p-objectives") == first["cards"]

    resume(graph, config, action="approve")
    record = repository.get_workflow("project-1")
    assert record["activeStepIndex"] == 2
    assert record["stages"][0]["approvedAt"]


def test_a_paused_run_resumes_after_a_restart(tmp_path, repository):
    path = checkpoints_path(str(tmp_path / "haiven.db"))
    graph = make_graph(FakeRunner(repository), repository, sqlite_checkpointer(path))
    config, _ = start(graph)

    restarted_runner = FakeRunner(repository)
    restarted = make_graph(restarted_runner, repository, sqlite_checkpointer(path))
    events = resume(restarted, config, action="approve")

    assert events[0] == ("stage_started", "requirements")
    assert "Objectives card" in restarted_runner.calls[0]["context"]
    assert restarted.get_state(config).values["results"]["objectives"]["status"] == "completed"
