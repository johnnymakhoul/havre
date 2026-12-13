# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Haiven coordinator (Level 4): a deep agent that plans with to-dos,
delegates research to a read-only subagent, and starts and watches the
Definition and Delivery workflows through tools (see tools.py). Starting a
workflow always pauses the turn for the user's approve / edit / reject.

Built per turn (the research tools carry the turn's context); the chat thread
lives in the shared checkpointer under its thread id."""
import os
from typing import List, Optional, Sequence

from deepagents import create_deep_agent
from deepagents.middleware.filesystem import FilesystemPermission
from langchain.agents.middleware import TodoListMiddleware

from llms.agent_runner import SKILLS_ROUTE, TurnContext
from llms.agent_tools import (
    KNOWLEDGE_INSTRUCTIONS,
    WEB_SEARCH_INSTRUCTIONS,
    knowledge_search_tool,
    web_search_tool,
)
from orchestration.agents.haiven.tools import START_TOOLS

PROMPT_FILE = os.path.join(os.path.dirname(__file__), "prompt.md")
READ_ONLY_SKILLS = [
    FilesystemPermission(operations=["write"], paths=[SKILLS_ROUTE + "**"], mode="deny")
]
RESEARCH_PROMPT = (
    "You research for Haiven's coordinator. Answer the instruction you are given "
    "with findings, key facts and sources, in a short report. You can read skills "
    "under /skills/ when one fits the task. You cannot change anything."
)


def coordinator_prompt() -> str:
    with open(PROMPT_FILE, encoding="utf-8") as file:
        return file.read()


def research_subagent(
    context: TurnContext,
    knowledge_base=None,
    document_keys: Sequence[str] = (),
    model_lite_id: Optional[str] = None,
    search=None,
    with_skills: bool = False,
) -> dict:
    """The read-only research subagent: knowledge search over the given
    documents, web search when a search function is given, the skills."""
    tools, instructions = [], [RESEARCH_PROMPT]
    if knowledge_base is not None and document_keys:
        tools.append(knowledge_search_tool(context, knowledge_base, list(document_keys)))
        instructions.append(KNOWLEDGE_INSTRUCTIONS)
    if search is not None and model_lite_id:
        tools.append(web_search_tool(context, model_lite_id, search))
        instructions.append(WEB_SEARCH_INSTRUCTIONS)
    subagent = {
        "name": "research",
        "description": (
            "Researches a question in the knowledge pack and on the web and returns "
            "a short report with sources. Read-only. Give one complete instruction."
        ),
        "system_prompt": "\n".join(instructions),
        "tools": tools,
    }
    if with_skills:
        subagent["skills"] = [SKILLS_ROUTE]
        subagent["permissions"] = READ_ONLY_SKILLS
    return subagent


def build_haiven_coordinator(
    model,
    tools: List,
    research: Optional[dict],
    checkpointer,
    with_skills: bool = False,
    prompt_extra: str = "",
):
    tool_names = {tool.name for tool in tools}
    skills = {"skills": [SKILLS_ROUTE], "permissions": READ_ONLY_SKILLS} if with_skills else {}
    return create_deep_agent(
        model=model,
        tools=tools,
        system_prompt=coordinator_prompt() + prompt_extra,
        middleware=[TodoListMiddleware()],  # write_todos: not a deepagents default here
        subagents=[research] if research else [],
        interrupt_on={name: True for name in START_TOOLS if name in tool_names},
        checkpointer=checkpointer,
        name="haiven-coordinator",
        **skills,
    )


class ResearchBuilder:
    """The research agent's parts: the knowledge pack's documents, web search
    and the active project's pinned skills. Used for the coordinator's research
    subagent and for the Research A2A agent."""

    def __init__(
        self,
        model_factory,  # () -> chat model
        knowledge_manager=None,
        data_repository=None,
        model_lite_id: Optional[str] = None,
        search=None,  # web search function; None turns web search off
    ):
        self.model_factory = model_factory
        self.knowledge_manager = knowledge_manager
        self.data_repository = data_repository
        self.model_lite_id = model_lite_id
        self.search = search

    def skill_dirs(self) -> List[str]:
        from knowledge.skills import pinned_skills, skills_dir_of
        from llms.agent_runner import skill_folders

        pack = getattr(self.knowledge_manager, "knowledge_pack_definition", None)
        skills_dir = skills_dir_of(getattr(pack, "path", None))
        return skill_folders(skills_dir, pinned_skills(self.data_repository))

    def subagent(self, context: TurnContext, skill_dirs: Sequence[str]) -> dict:
        knowledge_base = getattr(self.knowledge_manager, "knowledge_base_documents", None)
        document_keys = (
            [document.key for document in knowledge_base.get_documents()] if knowledge_base else []
        )
        return research_subagent(
            context,
            knowledge_base=knowledge_base,
            document_keys=document_keys,
            model_lite_id=self.model_lite_id,
            search=self.search,
            with_skills=bool(skill_dirs),
        )

    def run(self, instruction: str) -> str:
        """Answer one research instruction with the research agent (blocking)."""
        from llms.agent_runner import (
            MAX_SEARCHES_PER_TURN,
            build_agent,
            recursion_limit,
            run_agent,
            skill_files,
        )

        context = TurnContext()
        skill_dirs = self.skill_dirs()
        research = self.subagent(context, skill_dirs)
        agent = build_agent(
            self.model_factory(), research["tools"], research["system_prompt"], skill_dirs
        )
        messages = [{"role": "user", "content": instruction}]
        for _ in run_agent(
            agent,
            messages,
            context,
            recursion_limit(2 * MAX_SEARCHES_PER_TURN),
            files=skill_files(skill_dirs),
        ):
            pass
        return context.answer


class CoordinatorFactory:
    """Builds the coordinator for one turn from the app's parts: the chat model,
    the workflow tools, the knowledge pack (documents, web search, the active
    project's pinned skills) and the shared checkpointer.

    With research=False the coordinator has no research subagent: Research is
    reached over A2A like the workflows (tools then holds the A2A tools)."""

    def __init__(
        self,
        tools: List,
        checkpointer,
        model_factory,  # () -> chat model
        knowledge_manager=None,
        data_repository=None,
        model_lite_id: Optional[str] = None,
        search=None,  # web search function; None turns web search off
        research: bool = True,
        prompt_extra: str = "",
    ):
        self.tools = tools
        self.checkpointer = checkpointer
        self.model_factory = model_factory
        self.research = (
            ResearchBuilder(model_factory, knowledge_manager, data_repository, model_lite_id, search)
            if research
            else None
        )
        self.prompt_extra = prompt_extra
        self._skills = ResearchBuilder(model_factory, knowledge_manager, data_repository)

    def skill_dirs(self) -> List[str]:
        return self._skills.skill_dirs()

    def build(self, context: TurnContext):
        """(agent, starting files) for one turn."""
        from llms.agent_runner import skill_files

        skill_dirs = self.skill_dirs()
        research = self.research.subagent(context, skill_dirs) if self.research else None
        agent = build_haiven_coordinator(
            self.model_factory(),
            self.tools,
            research,
            self.checkpointer,
            with_skills=bool(skill_dirs),
            prompt_extra=self.prompt_extra,
        )
        return agent, skill_files(skill_dirs)
