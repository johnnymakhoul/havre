# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The one agent loop shared by every Haiven agent.

Layers (callers only differ in the last one):
  1. what the agent gets   -> AgentTurns._agent_turn: instructions + tools for this turn
  2. the agent and model   -> build_agent(...) (a deep agent with the prompt's skills),
                              new_chat_model(model_config)
  3. the loop              -> run_agent(...): streams ChatEvents, collects usage
  4. delivery              -> adapters (AgentChat, AgentJSONChat, later the pipeline)
                              format the events and keep session memory
"""
import os
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Sequence

from deepagents import create_deep_agent
from deepagents.backends.utils import create_file_data
from deepagents.middleware.filesystem import FilesystemPermission
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_litellm import ChatLiteLLM

from llms.agent_tools import (
    KNOWLEDGE_INSTRUCTIONS,
    MAX_SEARCHES_PER_TURN,
    MAX_WEB_SEARCHES_PER_TURN,
    WEB_SEARCH_INSTRUCTIONS,
    knowledge_search_tool,
    one_per_site,
    web_search_tool,
)
from llms.chat_events import (
    ChatEvent,
    create_content_event,
    create_metadata_event,
    create_token_usage_event,
)
from llms.clients import HaivenAIMessage, HaivenHumanMessage, MockModelClient
from llms.tracing import in_own_context, model_for_pricing, trace_turn
from llms.web_search import search_web


@dataclass
class TurnContext:
    """What one agent turn produced, filled in by the loop and the tools."""

    answer: str = ""
    usage: Dict[str, dict] = field(default_factory=dict)  # per model or tool call
    documents: List = field(default_factory=list)  # knowledge search results
    web_sources: List[dict] = field(default_factory=list)  # [{"url", "title"}]


def sum_token_usage(usage_by_call):
    """Add up the usage of every model and tool call in a turn."""
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    for usage in usage_by_call.values():
        for key in totals:
            totals[key] += usage.get(key, 0) or 0
    return totals


# Room for a deep agent's own steps on top of the searches: planning (write_todos),
# file tools and sub-agent calls, each a model call plus a tool call.
DEEP_AGENT_EXTRA_STEPS = 20


def recursion_limit(searches_allowed: int) -> int:
    # Each search is two graph steps (model call + tool call). Leave room for the
    # allowed searches, two attempts past the caps, the deep agent's own steps
    # and the final answer.
    return 2 * (searches_allowed + 2) + 1 + DEEP_AGENT_EXTRA_STEPS


def is_top_level(metadata) -> bool:
    """True for steps of the agent itself, not of a sub-agent started by its task tool."""
    return "|" not in (metadata.get("langgraph_checkpoint_ns") or "")


def run_agent(
    agent, messages, context: TurnContext, limit: int, callbacks=None, files=None
) -> Iterator[ChatEvent]:
    """Stream the agent's final answer as content events; record usage in context.
    callbacks (e.g. the tracing handler) see every model and tool call; files
    (e.g. skill_files(...)) are the agent's files at the start of the turn."""
    for token, metadata in agent.stream(
        {"messages": messages, **({"files": files} if files else {})},
        stream_mode="messages",
        config={
            "recursion_limit": limit,
            "callbacks": callbacks or [],
            "run_name": "run-deep-agent",
        },
    ):
        if metadata.get("langgraph_node") != "model":
            continue
        if getattr(token, "usage_metadata", None):
            # Keep the latest usage per model call (sub-agents included); summed
            # at the end of the turn.
            context.usage[token.id] = token.usage_metadata
        if token.text and is_top_level(metadata):
            # Only the agent's own answer is streamed; sub-agent output reaches
            # it as a tool result.
            context.answer += token.text
            yield create_content_event(token.text)


SKILLS_ROUTE = "/skills/"
MAX_SKILL_FILE_BYTES = 1_000_000


def build_agent(model, tools, system_prompt: str, skill_dirs: Sequence[str] = ()):
    """Every Haiven agent is a deep agent: Haiven's tools and instructions on top of
    the built-in planning, file and sub-agent tools. Files live in the agent's state
    for the turn, so nothing is written to disk.

    With skill_dirs, the agent is offered those skills and no others: only their
    names and descriptions go in the prompt, and the agent reads a skill with
    read_file when the task needs it. Run the agent with
    files=skill_files(skill_dirs) so the skills are there; /skills/ is read-only."""
    if not skill_dirs:
        return create_deep_agent(model=model, tools=tools, system_prompt=system_prompt)
    return create_deep_agent(
        model=model,
        tools=tools,
        system_prompt=system_prompt,
        skills=[SKILLS_ROUTE],
        permissions=[
            FilesystemPermission(
                operations=["write"], paths=[SKILLS_ROUTE + "**"], mode="deny"
            )
        ],
    )


def skill_files(skill_dirs: Sequence[str]) -> Dict[str, dict]:
    """The agent's starting files for these skills: each skill folder (SKILL.md and
    its text files) at /skills/<folder name>/."""
    files = {}
    for skill_dir in skill_dirs:
        name = os.path.basename(os.path.normpath(skill_dir))
        for folder, _, filenames in os.walk(skill_dir):
            for filename in filenames:
                path = os.path.join(folder, filename)
                if os.path.getsize(path) > MAX_SKILL_FILE_BYTES:
                    continue
                try:
                    with open(path, encoding="utf-8") as file:
                        content = file.read()
                except (UnicodeDecodeError, OSError):
                    continue  # binary or unreadable: not for the agent
                relative = os.path.relpath(path, skill_dir).replace(os.sep, "/")
                files[f"{SKILLS_ROUTE}{name}/{relative}"] = create_file_data(content)
    return files


def skill_folders(skills_dir: Optional[str], names: Sequence[str]) -> List[str]:
    """Resolve skill names (relative to the pack's skills/, e.g. method/adr-writing)
    to folders. Names outside skills/ or without a SKILL.md are skipped."""
    if not skills_dir:
        return []
    root = os.path.realpath(skills_dir)
    folders = []
    for name in names:
        folder = os.path.realpath(os.path.join(root, name))
        inside = folder.startswith(root + os.sep)
        if inside and os.path.isfile(os.path.join(folder, "SKILL.md")):
            folders.append(folder)
        else:
            print(f"Skill not found in the knowledge pack, skipped: {name}")
    return folders


def skills_dir_of(knowledge_pack_path) -> Optional[str]:
    """The knowledge pack's skills folder, if it has one."""
    if not isinstance(knowledge_pack_path, str):
        return None
    path = os.path.join(knowledge_pack_path, "skills")
    return path if os.path.isdir(path) else None


def new_chat_model(model_config):
    """The chat model agents run on: the configured model through litellm."""
    if os.environ.get("MOCK_AI", False):
        return MockAgentModel()
    kwargs = {}
    if model_config.provider == "ollama":
        kwargs["api_base"] = os.environ.get("OLLAMA_HOST", "")
    return HaivenChatLiteLLM(
        model=model_config.lite_id,
        name="call-model",  # stable trace name for every agent model call
        streaming=True,
        # Without this, streamed responses carry no token usage.
        model_kwargs={"stream_options": {"include_usage": True}},
        **kwargs,
    )


class HaivenChatLiteLLM(ChatLiteLLM):
    """ChatLiteLLM that reports its model by the name tracing tools price it
    under (LangChain's ls_model_name, which Langfuse reads)."""

    def _get_ls_params(self, stop=None, **kwargs):
        params = super()._get_ls_params(stop=stop, **kwargs)
        params["ls_model_name"] = model_for_pricing(self.model)
        return params


class MockAgentModel(BaseChatModel):
    """MOCK_AI mode: answers with the same mock content as MockModelClient, no tools."""

    @property
    def _llm_type(self) -> str:
        return "haiven-mock-agent"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        last = messages[-1].content if messages else ""
        text = "".join(
            result.choices[0].delta.content
            for result in MockModelClient().completion([{"content": last}])
        )
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


class AgentTurns:
    """Runs a chat turn as an agent. Mixed into HaivenBaseChat subclasses.

    Tools are chosen per turn: knowledge search when documents are selected,
    web search when the session was created for a grounded prompt. Without
    tools the agent makes exactly one model call, like the plain chat classes.
    """

    web_search: bool = False
    skills: List[str] = []  # the prompt's skills (frontmatter `skills:`)
    trace_name: str = "chat-response"  # stable Langfuse name; adapters override
    _trace_attributes: dict = {}

    def log_run(self, extra={}):
        """Every chat route calls this before running a turn, with the chat
        session, the (hashed) user and the prompt: keep them for the trace."""
        self._trace_attributes = {
            "session_id": extra.get("session"),
            "user_id": extra.get("user_id"),
            "prompt_id": extra.get("prompt_id"),
            "url": extra.get("url"),
        }
        return super().log_run(extra)

    def _agent_turn(self, message: str, remember_as: str = None, document_keys=None):
        """Yield the turn's ChatEvents; raises on errors (adapters format them)."""
        return in_own_context(self._traced_turn(message, remember_as, document_keys))

    def _traced_turn(self, message: str, remember_as: str = None, document_keys=None):
        context = TurnContext()
        tools, instructions, searches_allowed = [], [], 0
        if document_keys:
            knowledge_base = self.knowledge_manager.knowledge_base_documents
            tools.append(knowledge_search_tool(context, knowledge_base, document_keys))
            instructions.append(KNOWLEDGE_INSTRUCTIONS)
            searches_allowed += MAX_SEARCHES_PER_TURN
        if self.web_search:
            lite_id = self.chat_client.model_config.lite_id
            tools.append(web_search_tool(context, lite_id, self._search))
            instructions.append(WEB_SEARCH_INSTRUCTIONS)
            searches_allowed += MAX_WEB_SEARCHES_PER_TURN

        system_prompt = "\n".join([self.system, *instructions])
        history = [m.to_langchain() for m in self.memory[1:]]
        self.memory.append(HaivenHumanMessage(content=remember_as or message))

        skill_dirs = skill_folders(self._skills_dir(), self.skills)
        with trace_turn(
            "answer-from-documents" if document_keys else self.trace_name,
            input=remember_as or message,
            session_id=self._trace_attributes.get("session_id"),
            user_id=self._trace_attributes.get("user_id"),
            tags=self._trace_tags(document_keys),
            metadata={
                "prompt_id": self._trace_attributes.get("prompt_id"),
                "document_keys": document_keys or [],
                "skills": list(self.skills),
                "model": self.chat_client.model_config.lite_id,
            },
        ) as trace:
            agent = build_agent(
                self._new_model(), tools, system_prompt, skill_dirs=skill_dirs
            )
            yield from run_agent(
                agent,
                [*history, HumanMessage(content=message)],
                context,
                recursion_limit(searches_allowed),
                callbacks=trace.callbacks,
                files=skill_files(skill_dirs),
            )
            trace.finish(context.answer)
        self.memory.append(HaivenAIMessage(content=context.answer))
        yield from self._closing_events(context)

    def _trace_tags(self, document_keys) -> List[str]:
        """Feature tags, known when the turn starts (Langfuse tags are immutable)."""
        tags = ["agent", self.trace_name]
        if document_keys:
            tags.append("knowledge-search")
        if self.web_search:
            tags.append("web-search")
        return tags

    def _closing_events(self, context: TurnContext):
        if context.documents:
            yield create_content_event("\n\n" + self._sources_markdown(context.documents))
        web_sources = one_per_site(context.web_sources)
        if web_sources:
            yield create_metadata_event(citations=web_sources)
        if context.usage:
            usage = sum_token_usage(context.usage)
            yield create_token_usage_event(
                prompt_tokens=usage["input_tokens"],
                completion_tokens=usage["output_tokens"],
                total_tokens=usage["total_tokens"],
                model=self.chat_client.model_config.lite_id,
            )

    def _new_model(self):
        """Seam: the chat model this chat's agent runs on. Tests replace it."""
        return new_chat_model(self.chat_client.model_config)

    def _skills_dir(self) -> Optional[str]:
        """Seam: the knowledge pack's skills folder. Tests replace it."""
        pack = getattr(self.knowledge_manager, "knowledge_pack_definition", None)
        return skills_dir_of(getattr(pack, "path", None))

    def _search(self, model_lite_id, query):
        """Seam: the web search provider. Tests replace it."""
        return search_web(model_lite_id, query)
