# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Haiven's internal A2A agents over fake workflow graphs, called the way the
coordinator calls them (in process, through the registry and its tools):
cards and skills, read-only answers, start rules as rejected tasks, a task
that is its run, unsupported cancel, unknown tasks, and the HTTP mounts."""
import asyncio
import json

import pytest
from a2a.helpers.proto_helpers import new_data_message, new_text_message
from a2a.types import CancelTaskRequest, GetTaskRequest, Role, SendMessageRequest, TaskState
from a2a.utils.errors import TaskNotFoundError, UnsupportedOperationError
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_a2a import ApiA2A
from llms.agent_runner import MockAgentModel
from orchestration.a2a.client_tools import a2a_tools, agents_prompt
from orchestration.a2a.registry import AgentRegistry
from orchestration.agents.haiven.coordinator import ResearchBuilder
from orchestration.agents.haiven.tools import DefinitionAccess, DeliveryAccess
from tests.test_definition_graph import CATALOGUE
from tests.test_haiven_tools import Setup, repository  # noqa: F401 (fixture)


class FakeResearch:
    def __init__(self):
        self.instructions = []

    def run(self, instruction):
        self.instructions.append(instruction)
        return f"Report on: {instruction}"


class World:
    def __init__(self, repository, definition_on=True, delivery_on=True, research=None):
        self.setup = Setup(repository, definition_on=definition_on, delivery_on=delivery_on)
        self.research = research or FakeResearch()
        app = FastAPI()
        self.api = ApiA2A(
            app,
            repository,
            self.research,
            definition=DefinitionAccess(
                self.setup.definition_api.runs, CATALOGUE, self.setup.definition_api.read_run
            )
            if definition_on
            else None,
            delivery=DeliveryAccess(
                self.setup.delivery_api.runs,
                self.setup.delivery_api.read_run,
                self.setup.delivery_api.read_plan,
            )
            if delivery_on
            else None,
        )
        self.http = TestClient(app)
        self.registry = AgentRegistry(self.api.local_apps, urls={})
        self.tools = {t.name: t for t in a2a_tools(self.registry)}

    def call(self, name, **args):
        return json.loads(self.tools[name].invoke(args))

    def send(self, agent, message):
        async def use(client):
            task = None
            async for response in client.send_message(SendMessageRequest(message=message)):
                task = response.task
            return task

        return self.registry.with_client(agent, use)

    def wait(self, agent, run_id):
        runs = getattr(self.setup, f"{agent}_api").runs
        self.setup.wait(runs, run_id)


@pytest.fixture
def world(repository):  # noqa: F811
    world = World(repository)
    yield world
    world.registry.close()


def test_cards_list_skills_and_starts_run_tags(world):
    cards = world.registry.cards()
    assert set(cards) == {"research", "definition", "delivery"}
    skills = {s.id: list(s.tags) for s in cards["definition"].skills}
    assert set(skills) == {"list-stages", "start-definition"}
    assert "starts-run" in skills["start-definition"]
    assert "starts-run" not in skills["list-stages"]
    assert cards["definition"].supported_interfaces[0].protocol_version == "1.0"
    prompt = agents_prompt(world.registry)
    assert "`start-delivery` [starts-run]" in prompt and "`research`:" in prompt


def test_preview_delivery_answers_and_starts_nothing(world):
    answer = world.call("ask_agent", agent="delivery", skill="preview-delivery", arguments={"project_id": "p1"})
    assert answer["state"] == "completed"
    assert [[t["id"] for t in wave] for wave in answer["result"]["waves"]] == [["t-1"], ["t-2", "t-3"], ["t-4"]]
    assert not world.setup.delivery_api.runs._running


def test_list_stages_and_research(world):
    stages = world.call("ask_agent", agent="definition", skill="list-stages")
    assert stages["result"][0]["key"] == CATALOGUE.stages[0].key
    report = world.call("ask_agent", agent="research", skill="research", arguments={"instruction": "Compare A and B"})
    assert report["state"] == "completed"
    assert report["result"] == "Report on: Compare A and B"


def test_research_takes_plain_text(world):
    task = world.send("research", new_text_message("What is X?", role=Role.ROLE_USER))
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert world.research.instructions == ["What is X?"]


def test_unknown_skill_is_rejected(world):
    task = world.send("delivery", new_data_message({"skill": "deploy"}, role=Role.ROLE_USER))
    assert task.status.state == TaskState.TASK_STATE_REJECTED
    text = task.status.message.parts[0].text
    assert "preview-delivery" in text and "start-delivery" in text


def test_start_rules_reject_with_their_messages(world):
    nothing = world.call("start_agent_task", agent="delivery", skill="start-delivery", arguments={"project_id": "empty"})
    assert nothing == {"error": "There are no open tasks to deliver"}
    no_brief = world.call("start_agent_task", agent="definition", skill="start-definition", arguments={"brief": " "})
    assert no_brief == {"error": "A project brief is required"}
    assert not world.setup.delivery_api.runs._running and not world.setup.definition_api.runs._running


def test_wrong_tool_for_a_skill(world):
    assert "use start_agent_task" in world.call("ask_agent", agent="delivery", skill="start-delivery")["error"]
    assert "use ask_agent" in world.call("start_agent_task", agent="delivery", skill="preview-delivery")["error"]
    assert "No agent" in world.call("ask_agent", agent="ops", skill="x")["error"]


def test_a_delivery_task_is_its_run(world):
    started = world.call(
        "start_agent_task", agent="delivery", skill="start-delivery", arguments={"project_id": "p1", "max_concurrency": 2}
    )
    assert started["workflow"] == "delivery" and started["projectId"] == "p1"
    run_id = started["runId"]
    world.wait("delivery", run_id)

    status = world.call("agent_task_status", agent="delivery", task_id=run_id)
    assert status["state"] == "input-required"
    assert "Tasks page" in status["message"]
    assert status["result"]["currentWave"] == 1
    # an ordinary run of its workflow
    run = world.setup.client.get(f"/api/orchestrator/delivery/runs/{run_id}").json()
    assert run["paused"] and run["maxConcurrency"] == 2


def test_a_reply_does_not_advance_a_paused_run(world):
    started = world.call("start_agent_task", agent="delivery", skill="start-delivery", arguments={"project_id": "p1"})
    run_id = started["runId"]
    world.wait("delivery", run_id)

    async def get(client):
        return await client.get_task(GetTaskRequest(id=run_id))

    context_id = world.registry.with_client("delivery", get).context_id
    reply = world.send(
        "delivery", new_text_message("go on", role=Role.ROLE_USER, task_id=run_id, context_id=context_id)
    )
    assert reply.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    assert "Tasks page" in reply.status.message.parts[0].text
    run = world.setup.client.get(f"/api/orchestrator/delivery/runs/{run_id}").json()
    assert run["paused"] and run["currentWave"] == 1


def test_a_definition_task_waits_at_its_stage_gate(world):
    started = world.call(
        "start_agent_task", agent="definition", skill="start-definition", arguments={"brief": "A to-do app", "project_id": "p1"}
    )
    world.wait("definition", started["runId"])
    status = world.call("agent_task_status", agent="definition", task_id=started["runId"])
    assert status["state"] == "input-required" and "Workflow page" in status["message"]


def test_cancel_is_unsupported_and_unknown_tasks_are_not_found(world):
    started = world.call("start_agent_task", agent="delivery", skill="start-delivery", arguments={"project_id": "p1"})
    world.wait("delivery", started["runId"])

    async def cancel(client):
        await client.cancel_task(CancelTaskRequest(id=started["runId"]))

    with pytest.raises(UnsupportedOperationError):
        world.registry.with_client("delivery", cancel)

    async def unknown(client):
        await client.get_task(GetTaskRequest(id="nope"))

    with pytest.raises(TaskNotFoundError):
        world.registry.with_client("definition", unknown)
    assert "error" in world.call("agent_task_status", agent="definition", task_id="nope")


def test_tools_work_from_a_worker_thread_while_a_loop_runs(world):
    async def main():
        return await asyncio.to_thread(
            world.tools["ask_agent"].invoke, {"agent": "definition", "skill": "list-stages"}
        )

    assert json.loads(asyncio.run(main()))["state"] == "completed"


def test_mounted_routes(world, repository):  # noqa: F811
    card = world.http.get("/a2a/delivery/.well-known/agent-card.json")
    assert card.status_code == 200 and card.json()["name"] == "delivery"
    assert card.json()["supportedInterfaces"][0]["url"].endswith("/a2a/delivery/")
    only_delivery = World(repository, definition_on=False)
    assert only_delivery.http.get("/a2a/definition/.well-known/agent-card.json").status_code == 404
    assert only_delivery.registry.names == ["research", "delivery"]
    only_delivery.registry.close()


def test_json_rpc_round_trip_over_http(world):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "SendMessage",
        "params": {
            "message": {
                "messageId": "m1",
                "role": "ROLE_USER",
                "parts": [{"data": {"skill": "start-delivery", "args": {"project_id": "p1"}}}],
            }
        },
    }
    headers = {"A2A-Version": "1.0"}
    sent = world.http.post("/a2a/delivery/", json=body, headers=headers).json()
    task = sent["result"]["task"]
    assert task["metadata"]["runId"] == task["id"] and task["metadata"]["projectId"] == "p1"
    world.wait("delivery", task["id"])
    got = world.http.post(
        "/a2a/delivery/",
        json={"jsonrpc": "2.0", "id": 2, "method": "GetTask", "params": {"id": task["id"]}},
        headers=headers,
    ).json()
    assert got["result"]["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"


def test_research_with_the_mock_model(repository):  # noqa: F811
    research = ResearchBuilder(lambda: MockAgentModel(), data_repository=repository)
    world = World(repository, research=research)
    report = world.call("ask_agent", agent="research", skill="research", arguments={"instruction": "Explain X"})
    world.registry.close()
    assert report["state"] == "completed" and report["result"]


def test_mounted_agents_need_a_signed_in_user(repository, monkeypatch, tmp_path):  # noqa: F811
    from unittest.mock import MagicMock

    from server import Server

    monkeypatch.delenv("AUTH_SWITCHED_OFF", raising=False)
    config_service = MagicMock()
    config_service.is_api_key_auth_enabled.return_value = False
    config_service.load_data_persistence_path.return_value = str(tmp_path / "data.json")
    server = Server(MagicMock(), config_service, None, MagicMock())
    app = FastAPI()
    server.user_endpoints(app)
    world = World(repository)
    for name, sub_app in world.api.apps.items():
        app.mount(f"/a2a/{name}", sub_app)

    response = TestClient(app).get(
        "/a2a/delivery/.well-known/agent-card.json", follow_redirects=False
    )
    world.registry.close()
    assert response.status_code in (302, 307)
    assert response.headers["location"].endswith("/login")


def test_default_registry_opens_no_socket(world, monkeypatch):
    import socket

    def no_network(*args, **kwargs):
        raise AssertionError("opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    assert world.call("ask_agent", agent="definition", skill="list-stages")["state"] == "completed"


def test_configured_url_reaches_the_agent_there(world, monkeypatch):
    import httpx

    monkeypatch.setenv("A2A_AGENT_URL_DELIVERY", "http://delivery.internal/a2a/delivery/")
    monkeypatch.setenv("A2A_AGENT_API_KEY", "test-key")
    registry = AgentRegistry(world.api.local_apps)
    assert registry.urls == {"delivery": "http://delivery.internal/a2a/delivery"}
    seen = []
    served = httpx.ASGITransport(app=world.http.app)  # the mounted agents, as another service would serve them

    class Recording(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            seen.append((str(request.url), request.headers.get("X-API-Key")))
            return await served.handle_async_request(request)

    real_client = httpx.AsyncClient

    def client_with_recording(*args, **kwargs):
        kwargs.setdefault("transport", Recording())
        return real_client(*args, **kwargs)

    monkeypatch.setattr("orchestration.a2a.registry.httpx.AsyncClient", client_with_recording)
    tools = {t.name: t for t in a2a_tools(registry)}
    answer = json.loads(
        tools["ask_agent"].invoke({"agent": "delivery", "skill": "preview-delivery", "arguments": {"project_id": "p1"}})
    )
    registry.close()
    assert answer["state"] == "completed", answer
    urls = [url for url, _ in seen]
    assert "http://delivery.internal/a2a/delivery/.well-known/agent-card.json" in urls
    assert any(url.startswith("http://delivery.internal/a2a/delivery") and "well-known" not in url for url in urls)
    assert all(key == "test-key" for _, key in seen)
