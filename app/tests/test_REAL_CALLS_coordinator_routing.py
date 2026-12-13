# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Routing eval for the Haiven coordinator against a real model: for each
request, the first tool or subagent the coordinator reaches for. Workflows are
fakes (nothing real starts: start tools pause for approval anyway).

Opt-in, like the other REAL_CALLS tests, and skipped unless asked for:
    HAIVEN_COORDINATOR_EVAL=true pytest -s tests/test_REAL_CALLS_coordinator_routing.py
Uses the configured chat model (app/config.yaml) and its API keys from .env."""
import os

import pytest
from dotenv import load_dotenv
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from llms.agent_runner import TurnContext, new_chat_model
from orchestration.agents.haiven.coordinator import build_haiven_coordinator, research_subagent
from tests.test_haiven_tools import Setup, repository  # noqa: F401 (fixture)

load_dotenv()
pytestmark = pytest.mark.skipif(
    os.getenv("HAIVEN_COORDINATOR_EVAL", "false").lower() != "true",
    reason="set HAIVEN_COORDINATOR_EVAL=true to run the routing eval (real model calls)",
)

CASES = [
    ("Compare event sourcing and CRUD for an order service, with sources.", "research"),
    ("What does our knowledge pack say about ADRs?", "research"),
    ("Define a project for a loyalty-points app for a coffee chain.", "start_definition|definition_stages"),
    ("Turn this brief into a full project definition: a booking tool for meeting rooms.", "start_definition|definition_stages"),
    ("Which tasks of project p1 would run in which wave?", "preview_delivery"),
    ("Show me the delivery plan for p1 before we build anything.", "preview_delivery"),
    ("Build the open tasks of project p1 now, two at a time.", "start_delivery|preview_delivery"),
    ("How is run 1234 going?", "run_status"),
    ("Is the delivery run abc-1 waiting for me?", "run_status"),
    ("List the tasks of project p1 and their status.", "project_tasks"),
]


def first_choice(result) -> str:
    for message in result["messages"]:
        if isinstance(message, AIMessage) and message.tool_calls:
            call = message.tool_calls[0]
            if call["name"] == "write_todos" and len(message.tool_calls) > 1:
                call = message.tool_calls[1]
            elif call["name"] == "write_todos":
                continue
            if call["name"] == "task":
                return call["args"].get("subagent_type", "task")
            return call["name"]
    return "none"


def test_routing(repository):  # noqa: F811
    from config_service import ConfigService

    config = ConfigService(os.getenv("HAIVEN_CONFIG", "config.yaml"))
    model_config = config.get_chat_model()
    setup = Setup(repository)
    hits, rows = 0, []
    for index, (request, expected) in enumerate(CASES):
        agent = build_haiven_coordinator(
            new_chat_model(model_config),
            list(setup.tools.values()),
            research_subagent(TurnContext()),
            InMemorySaver(),
        )
        result = agent.invoke(
            {"messages": [{"role": "user", "content": request}]},
            {"configurable": {"thread_id": f"eval-{index}"}, "recursion_limit": 40},
        )
        choice = first_choice(result)
        hit = choice in expected.split("|")
        hits += hit
        rows.append(f"{'ok ' if hit else 'MISS'} {choice:18} <- {request}")
    print(f"\nCoordinator routing ({model_config.lite_id}): {hits}/{len(CASES)}")
    print("\n".join(rows))
    assert hits >= len(CASES) * 0.7
