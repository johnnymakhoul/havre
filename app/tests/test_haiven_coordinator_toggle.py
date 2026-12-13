# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What the Haiven coordinator needs from existing code: its toggle, and
starting a workflow run with no HTTP stream attached."""
import threading
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from typing_extensions import TypedDict

from api.api_features import ApiFeatures
from api.orchestrator_runs import GraphRuns
from config_service import ConfigService


@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, False),
        ({"AGENTS_ORCHESTRATOR": "true"}, False),  # nothing to start
        ({"AGENTS_ORCHESTRATOR": "true", "AGENTS_DEFINITION": "true"}, True),
        ({"AGENTS_ORCHESTRATOR": "true", "AGENTS_DELIVERY": "true"}, True),
        ({"AGENTS_DEFINITION": "true", "AGENTS_DELIVERY": "true"}, False),
    ],
)
def test_orchestrator_toggle_and_feature_flag(env, expected):
    with patch.dict("os.environ", env, clear=True):
        with patch.object(ConfigService, "_load_yaml", return_value={}):
            config = ConfigService("tests/test_data/test_config.yaml")
            assert config.is_agents_orchestrator_enabled() is expected
        app = FastAPI()
        ApiFeatures(app)
        assert TestClient(app).get("/api/features").json()["AGENTS_ORCHESTRATOR"] is expected


class State(TypedDict, total=False):
    steps: list


def gated_graph(release: threading.Event):
    """step (waits for release) -> review (interrupt)."""

    def step(state: State):
        release.wait(5)
        return {"steps": ["step"]}

    def review(state: State):
        interrupt({"reason": "review"})
        return {}

    graph = StateGraph(State)
    graph.add_node("step", step)
    graph.add_node("review", review)
    graph.add_edge(START, "step")
    graph.add_edge("step", "review")
    graph.add_edge("review", END)
    return graph.compile(checkpointer=InMemorySaver())


def test_start_advances_a_run_in_the_background():
    release = threading.Event()
    runs = GraphRuns(gated_graph(release), name="test-run")
    runs.claim("r1")
    runs.start("r1", {"steps": []})  # returns at once

    assert runs.is_running("r1")
    with pytest.raises(HTTPException) as conflict:
        runs.claim("r1")
    assert conflict.value.status_code == 409

    release.set()
    for _ in range(100):
        if not runs.is_running("r1"):
            break
        threading.Event().wait(0.05)
    snapshot = runs.paused_snapshot("r1")
    assert snapshot.values["steps"] == ["step"]
    assert snapshot.interrupts[0].value == {"reason": "review"}
