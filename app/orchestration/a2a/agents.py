# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Haiven's Research, Definition and Delivery agents as A2A agents: one card
and one executor each. A message names a skill and carries its arguments as a
data part, {"skill": ..., "args": {...}}; Research also takes plain text.

Read-only skills answer at once with a completed task and a result artifact.
A start applies the start rules (a refusal is a rejected task) and starts the
run with the task id as its run id; the task then follows the run (runs.py).
Review gates stay on the run's page: a reply to a task does not advance it."""
import asyncio

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from a2a.helpers.proto_helpers import (
    get_data_parts,
    get_message_text,
    new_data_part,
    new_task,
    new_text_message,
    new_text_part,
)
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.tasks import TaskUpdater
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    TaskState,
)
from a2a.utils.errors import UnsupportedOperationError

from orchestration.a2a.runs import DEFINITION, DELIVERY, Workflow, read_view, run_metadata, run_state
from orchestration.workflows.delivery.graph import DEFAULT_MAX_CONCURRENCY
from orchestration.workflows.delivery.task_runner import DEFAULT_AGENT_TIMEOUT_SECONDS
from orchestration.workflows.start_rules import StartError, definition_start, delivery_start

STARTS_RUN = "starts-run"
PROTOCOL_VERSION = "1.0"
JSON = "application/json"
TEXT = "text/plain"


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    description: str
    starts_run: bool = False
    required: tuple = ()
    integers: tuple = ()  # data parts carry numbers as floats


@dataclass
class Request:
    skill: str
    args: dict = field(default_factory=dict)


class Refusal(Exception):
    pass


def card(name: str, description: str, skills: List[Skill], url: str) -> AgentCard:
    return AgentCard(
        name=name,
        description=description,
        version="1.0.0",
        supported_interfaces=[
            AgentInterface(protocol_binding="JSONRPC", url=url, protocol_version=PROTOCOL_VERSION)
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=[JSON, TEXT],
        default_output_modes=[JSON, TEXT],
        skills=[
            AgentSkill(
                id=skill.id,
                name=skill.name,
                description=skill.description,
                tags=[STARTS_RUN] if skill.starts_run else ["read-only"],
            )
            for skill in skills
        ],
    )


def parse_request(context: RequestContext, skills: Dict[str, Skill], text_skill: Optional[str]) -> Request:
    message = context.message
    data = [part for part in get_data_parts(message.parts) if isinstance(part, dict)]
    if data and data[0].get("skill"):
        request = Request(data[0]["skill"], dict(data[0].get("args") or {}))
    elif text_skill and get_message_text(message).strip():
        request = Request(text_skill, {"instruction": get_message_text(message)})
    else:
        raise Refusal(f"Name a skill: {', '.join(skills)}")
    skill = skills.get(request.skill)
    if skill is None:
        raise Refusal(f"Unknown skill {request.skill}. This agent's skills: {', '.join(skills)}")
    missing = [name for name in skill.required if not request.args.get(name)]
    if missing:
        raise Refusal(f"{skill.id} needs {', '.join(missing)}")
    for name in skill.integers:
        value = request.args.get(name)
        if isinstance(value, float) and value.is_integer():
            request.args[name] = int(value)
    return request


class HaivenExecutor(AgentExecutor):
    """Shared request handling; subclasses answer skills."""

    skills: Dict[str, Skill] = {}
    text_skill: Optional[str] = None
    workflow: Optional[Workflow] = None

    def __init__(self, data_repository=None):
        self.data_repository = data_repository

    def project_of(self, project_id: Optional[str]) -> str:
        return project_id or self.data_repository.get_active_project_id()

    async def execute(self, context: RequestContext, event_queue) -> None:
        updater = TaskUpdater(event_queue, context.task_id, context.context_id)
        if context.current_task is not None:
            await self.follow_up(context, updater)
            return
        await event_queue.enqueue_event(
            new_task(
                context.task_id,
                context.context_id,
                TaskState.TASK_STATE_SUBMITTED,
                history=[context.message],
            )
        )
        try:
            request = parse_request(context, self.skills, self.text_skill)
            await self.answer(request, context, updater)
        except (Refusal, StartError) as refusal:
            await updater.reject(self.text(updater, str(refusal)))

    async def answer(self, request: Request, context: RequestContext, updater: TaskUpdater) -> None:
        raise NotImplementedError

    async def follow_up(self, context: RequestContext, updater: TaskUpdater) -> None:
        """A message on an existing task: runs are reviewed on their page, so say
        where the run stands and change nothing."""
        view = await asyncio.to_thread(read_view, self.read_run, context.task_id) if self.workflow else None
        if view is None:
            await updater.complete(self.text(updater, "This task has finished; send a new message."))
            return
        state = run_state(self.workflow, view)
        await updater.update_status(state.state, self.text(updater, state.message))

    def read_run(self, run_id: str) -> dict:
        raise NotImplementedError

    @staticmethod
    def text(updater: TaskUpdater, text: str):
        return new_text_message(text, context_id=updater.context_id, task_id=updater.task_id)

    async def result(self, updater: TaskUpdater, name: str, data) -> None:
        part = new_text_part(data) if isinstance(data, str) else new_data_part(data)
        await updater.add_artifact([part], name=name)
        await updater.complete()

    async def start_run(self, updater: TaskUpdater, runs, state: dict, run_config, project_id: str) -> None:
        """Start the run with the task id as its run id and leave the task working."""
        run_id = updater.task_id

        def start():
            runs.claim(run_id)
            runs.start(run_id, state, run_config)

        await asyncio.to_thread(start)
        await updater.update_status(
            TaskState.TASK_STATE_WORKING,
            self.text(updater, f"Started the {self.workflow.name} run {run_id}."),
            metadata=run_metadata(self.workflow, run_id, project_id),
        )

    async def cancel(self, context: RequestContext, event_queue) -> None:
        raise UnsupportedOperationError(message="Cancelling a run is not supported")


DELIVERY_SKILLS = {
    s.id: s
    for s in (
        Skill(
            "preview-delivery",
            "Preview delivery",
            "Plan the project's open tasks into dependency waves without starting anything. "
            "args: project_id (default: active project), task_ids (default: all open tasks).",
        ),
        Skill(
            "start-delivery",
            "Start delivery",
            "Build the project's open tasks wave by wave in sandboxes, a pull request per task; "
            "pauses after each wave for review on the Tasks page. Spends sandbox time. "
            "args: project_id, task_ids, max_concurrency (1-10), agent_timeout_seconds (300-7200).",
            starts_run=True,
            integers=("max_concurrency", "agent_timeout_seconds"),
        ),
    )
}


class DeliveryExecutor(HaivenExecutor):
    skills = DELIVERY_SKILLS
    workflow = DELIVERY

    def __init__(self, data_repository, access):
        super().__init__(data_repository)
        self.access = access  # DeliveryAccess

    def read_run(self, run_id: str) -> dict:
        return self.access.read_run(run_id)

    async def answer(self, request, context, updater):
        args = request.args
        project = self.project_of(args.get("project_id"))
        task_ids = args.get("task_ids")
        if request.skill == "preview-delivery":
            plan = await asyncio.to_thread(self.access.read_plan, project, task_ids)
            await self.result(updater, "delivery plan", plan)
            return
        state, run_config = delivery_start(
            await asyncio.to_thread(self.data_repository.get_tasks, project_id=project),
            project,
            task_ids,
            args.get("max_concurrency", DEFAULT_MAX_CONCURRENCY),
            args.get("agent_timeout_seconds", DEFAULT_AGENT_TIMEOUT_SECONDS),
        )
        await self.start_run(updater, self.access.runs, state, run_config, project)


DEFINITION_SKILLS = {
    s.id: s
    for s in (
        Skill("list-stages", "List stages", "The Project Definition stages, in order (key and title)."),
        Skill(
            "start-definition",
            "Start definition",
            "Run the Project Definition stages for a brief; pauses at each stage for review on "
            "the Workflow page. args: brief (required), project_id, stage_keys (default: all).",
            starts_run=True,
        ),
    )
}


class DefinitionExecutor(HaivenExecutor):
    skills = DEFINITION_SKILLS
    workflow = DEFINITION

    def __init__(self, data_repository, access):
        super().__init__(data_repository)
        self.access = access  # DefinitionAccess

    def read_run(self, run_id: str) -> dict:
        return self.access.read_run(run_id)

    async def answer(self, request, context, updater):
        if request.skill == "list-stages":
            stages = [{"key": s.key, "title": s.title} for s in self.access.catalogue.stages]
            await self.result(updater, "definition stages", stages)
            return
        args = request.args
        project = self.project_of(args.get("project_id"))
        state = definition_start(
            self.access.catalogue, project, args.get("brief", ""), args.get("stage_keys")
        )
        await self.start_run(updater, self.access.runs, state, None, project)


RESEARCH_SKILLS = {
    "research": Skill(
        "research",
        "Research",
        "Research a question in the knowledge pack and on the web; returns a short report "
        "with sources. Read-only. args: instruction (one complete instruction).",
        required=("instruction",),
    )
}


class ResearchExecutor(HaivenExecutor):
    skills = RESEARCH_SKILLS
    text_skill = "research"

    def __init__(self, run_research: Callable[[str], str]):
        super().__init__()
        self.run_research = run_research

    async def answer(self, request, context, updater):
        await updater.start_work()
        report = await asyncio.to_thread(self.run_research, request.args["instruction"])
        await self.result(updater, "research report", report or "No findings.")


AGENT_DESCRIPTIONS = {
    "research": "Researches questions in Haiven's knowledge pack and on the web. Read-only.",
    "definition": "Runs Haiven's Project Definition workflow for a brief.",
    "delivery": "Builds a project's open tasks in dependency waves, a pull request per task.",
}

AGENT_SKILLS = {"research": RESEARCH_SKILLS, "definition": DEFINITION_SKILLS, "delivery": DELIVERY_SKILLS}


def agent_card(name: str, url: str) -> AgentCard:
    return card(name, AGENT_DESCRIPTIONS[name], list(AGENT_SKILLS[name].values()), url)


