# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The coordinator's A2A tools, used instead of its research subagent and
workflow tools when AGENTS_A2A_INTERNAL is on:

- ask_agent: a read-only skill (research, list-stages, preview-delivery);
- start_agent_task: a skill that starts a run; always approved first (its
  name is in START_TOOLS), and its result has the same shape as the in-process
  start tools, {"workflow", "runId", "projectId"}, so the chat's run events and
  run cards work unchanged;
- agent_task_status: a task's state and run summary.

Which tool a skill needs comes from the agent card's starts-run tag. Every
tool returns JSON text; problems come back as {"error": ...}."""
import json
from typing import List, Optional

from a2a.helpers.proto_helpers import get_data_parts, get_text_parts, new_data_message
from a2a.types import GetTaskRequest, Role, SendMessageRequest, Task, TaskState
from a2a.utils.errors import A2AError
from langchain_core.tools import StructuredTool

from orchestration.a2a.registry import AgentRegistry
from orchestration.agents.haiven.tools import START_AGENT_TASK

ASK_AGENT = "ask_agent"
AGENT_TASK_STATUS = "agent_task_status"


def as_json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def state_name(state: int) -> str:
    # TASK_STATE_INPUT_REQUIRED -> input-required
    return TaskState.Name(state).removeprefix("TASK_STATE_").lower().replace("_", "-")


def status_text(task: Task) -> str:
    return " ".join(get_text_parts(task.status.message.parts)) if task.status.HasField("message") else ""


def artifact_result(task: Task):
    results = []
    for artifact in task.artifacts:
        data = get_data_parts(artifact.parts)
        results.extend(data if data else get_text_parts(artifact.parts))
    return results[0] if len(results) == 1 else results or None


def task_view(agent: str, task: Task) -> dict:
    return {
        "agent": agent,
        "taskId": task.id,
        "state": state_name(task.status.state),
        "message": status_text(task),
        "result": artifact_result(task),
    }


def agents_prompt(registry: AgentRegistry) -> str:
    """The coordinator's list of agents and skills, from their cards."""
    lines = [
        "\n\n## Haiven agents (A2A)\n",
        "The research subagent and the workflow tools above are reached through Haiven's "
        "agents instead. Use ask_agent for read-only skills and start_agent_task for skills "
        "tagged starts-run (the user approves each call), and agent_task_status where the "
        "rules say run_status:\n"
        "- research -> ask_agent(research, research, {instruction})\n"
        "- preview_delivery -> ask_agent(delivery, preview-delivery, {project_id, task_ids})\n"
        "- start_delivery -> start_agent_task(delivery, start-delivery, {...})\n"
        "- start_definition -> start_agent_task(definition, start-definition, {brief, ...})\n"
        "- run_status -> agent_task_status(agent, run id)\n"
        "\nAgents and skills:",
    ]
    for name, card in registry.cards().items():
        lines.append(f"\n- **{name}**: {card.description}")
        for skill in card.skills:
            tag = " [starts-run]" if "starts-run" in skill.tags else ""
            lines.append(f"\n  - `{skill.id}`{tag}: {skill.description}")
    return "".join(lines) + "\n"


def a2a_tools(registry: AgentRegistry) -> List[StructuredTool]:
    def send(agent: str, skill: str, args: Optional[dict]) -> Task:
        message = new_data_message({"skill": skill, "args": args or {}}, role=Role.ROLE_USER)

        async def use(client):
            task = None
            async for response in client.send_message(SendMessageRequest(message=message)):
                if response.HasField("task"):
                    task = response.task
            return task

        task = registry.with_client(agent, use)
        if task is None:
            raise A2AError("The agent answered without a task")
        return task

    def check(agent: str, skill: str, starts_run: bool) -> Optional[str]:
        if agent not in registry.names:
            return f"No agent {agent}. Agents: {', '.join(registry.names)}"
        tagged = registry.skill_starts_run(agent, skill)
        if tagged is None:
            skills = [s.id for s in registry.cards()[agent].skills]
            return f"{agent} has no skill {skill}. Its skills: {', '.join(skills)}"
        if tagged and not starts_run:
            return f"{skill} starts a run: use start_agent_task"
        if starts_run and not tagged:
            return f"{skill} does not start a run: use ask_agent"
        return None

    def ask_agent(agent: str, skill: str, arguments: Optional[dict] = None) -> str:
        """Ask a Haiven agent for a read-only skill and return its answer:
        research (arguments: instruction), list-stages, preview-delivery (arguments:
        project_id, task_ids). Never starts anything."""
        problem = check(agent, skill, starts_run=False)
        if problem:
            return as_json({"error": problem})
        try:
            return as_json(task_view(agent, send(agent, skill, arguments)))
        except A2AError as error:
            return as_json({"error": str(error)})

    def start_agent_task(agent: str, skill: str, arguments: Optional[dict] = None) -> str:
        """Start a run with a Haiven agent skill tagged starts-run:
        definition/start-definition (arguments: brief, project_id, stage_keys) or
        delivery/start-delivery (arguments: project_id, task_ids, max_concurrency,
        agent_timeout_seconds). Needs the user's approval. Returns the run id."""
        problem = check(agent, skill, starts_run=True)
        if problem:
            return as_json({"error": problem})
        try:
            task = send(agent, skill, arguments)
        except A2AError as error:
            return as_json({"error": str(error)})
        if task.status.state == TaskState.TASK_STATE_REJECTED:
            return as_json({"error": status_text(task)})
        metadata = dict(task.metadata)
        return as_json(
            {
                "workflow": metadata.get("workflow", agent),
                "runId": task.id,
                "projectId": metadata.get("projectId"),
                "agent": agent,
                "state": state_name(task.status.state),
            }
        )

    def agent_task_status(agent: str, task_id: str) -> str:
        """A Haiven agent task's state (working, input-required = waiting for
        review on its page, completed, failed) with the run summary: stage or
        wave, task outcomes and pull requests."""
        if agent not in registry.names:
            return as_json({"error": f"No agent {agent}"})

        async def use(client):
            return await client.get_task(GetTaskRequest(id=task_id))

        try:
            return as_json(task_view(agent, registry.with_client(agent, use)))
        except A2AError as error:
            return as_json({"error": str(error) or type(error).__name__})

    return [StructuredTool.from_function(f) for f in (ask_agent, start_agent_task, agent_task_status)]
