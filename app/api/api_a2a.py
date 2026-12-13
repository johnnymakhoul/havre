# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Haiven's internal A2A agents, one sub-app each, mounted at /a2a/<agent>:
its card at /a2a/<agent>/.well-known/agent-card.json and its JSON-RPC
endpoint at /a2a/<agent>/. Registered only when AGENTS_A2A_INTERNAL is on
(with the coordinator); Definition and Delivery only with their toggles.

The mounts sit behind the app's authentication middleware. The coordinator
calls the sub-apps directly in process (orchestration/a2a/registry.py), from
inside its already authenticated chat turn."""
import os
from typing import Dict, Optional

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.utils.errors import UnsupportedOperationError
from fastapi import FastAPI

from orchestration.a2a.agents import (
    DefinitionExecutor,
    DeliveryExecutor,
    ResearchExecutor,
    agent_card,
)
from orchestration.a2a.runs import DEFINITION, DELIVERY, RunTaskStore

ROUTE = "/a2a"
# A task waiting for input keeps an active task (and its asyncio tasks) in the
# SDK's handler until a reply; release it after this long. A reply recreates it.
IDLE_TASK_SECONDS = 120


def public_base_url() -> str:
    return os.environ.get("A2A_PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/")


class RunRequestHandler(DefaultRequestHandler):
    async def on_cancel_task(self, params, context):
        raise UnsupportedOperationError(message="Cancelling a run is not supported")


def agent_app(card, executor, task_store) -> FastAPI:
    handler = RunRequestHandler(
        agent_executor=executor,
        task_store=task_store,
        agent_card=card,
        interrupted_task_timeout=IDLE_TASK_SECONDS,
    )
    app = FastAPI()
    app.router.routes.extend(create_agent_card_routes(card))
    app.router.routes.extend(create_jsonrpc_routes(handler, rpc_url="/"))
    return app


class ApiA2A:
    def __init__(
        self,
        app: Optional[FastAPI],
        data_repository,
        research,  # ResearchBuilder
        definition=None,  # DefinitionAccess, None when AGENTS_DEFINITION is off
        delivery=None,  # DeliveryAccess, None when AGENTS_DELIVERY is off
    ):
        base = public_base_url() + ROUTE
        self.cards = {}
        executors = {"research": (ResearchExecutor(research.run), None)}
        if definition is not None:
            executors["definition"] = (DefinitionExecutor(data_repository, definition), definition.read_run)
        if delivery is not None:
            executors["delivery"] = (DeliveryExecutor(data_repository, delivery), delivery.read_run)
        workflows = {"definition": DEFINITION, "delivery": DELIVERY}

        def build_apps() -> Dict[str, FastAPI]:
            apps = {}
            for name, (executor, read_run) in executors.items():
                store = RunTaskStore(workflows[name], read_run) if read_run else InMemoryTaskStore()
                apps[name] = agent_app(self.cards[name], executor, store)
            return apps

        for name in executors:
            self.cards[name] = agent_card(name, f"{base}/{name}/")
        # Served over HTTP on the server's event loop.
        self.apps = build_apps()
        # Called by the coordinator in process, on the registry's own loop: the
        # SDK's handler keeps asyncio tasks between calls, so one loop per set.
        self.local_apps = build_apps()
        if app is not None:
            for name, sub_app in self.apps.items():
                app.mount(f"{ROUTE}/{name}", sub_app)


def internal_a2a_coordinator(app, data_repository, research, definition=None, delivery=None):
    """Mount the agents and return what the coordinator needs to reach them:
    (tools, prompt addition, AgentRegistry). The tools are the A2A tools plus the
    in-process project_tasks, which reads the project and is no agent."""
    from orchestration.a2a.client_tools import a2a_tools, agents_prompt
    from orchestration.a2a.registry import AgentRegistry
    from orchestration.agents.haiven.tools import coordinator_tools

    api = ApiA2A(app, data_repository, research, definition=definition, delivery=delivery)
    registry = AgentRegistry(api.local_apps)
    project_tasks = [t for t in coordinator_tools(data_repository) if t.name == "project_tasks"]
    return a2a_tools(registry) + project_tasks, agents_prompt(registry), registry
