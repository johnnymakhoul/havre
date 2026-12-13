# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""One definition stage, run the way the Workflow page runs it through the API:
the cards prompt as /api/prompt runs it (JSON), and the follow-up specification
as /api/prompt/follow-up runs it. Going through the chat manager keeps the
agent / legacy switch, skills, web search, tracing and MOCK_AI as they are."""
import threading
from typing import List, Optional

from knowledge.skills import pinned_skills
from llms.chats import ChatOptions
from llms.clients import HaivenAIMessage
from orchestration.workflows.definition.cards import parse_cards
from orchestration.workflows.definition.stages import Stage
from prompts.prompt_request import build_prompt_request, follow_up_user_input

CHAT_CATEGORY = "definition-workflow"
ERROR_MARKER = "[ERROR]:"


class StageError(Exception):
    """The model call behind a stage failed."""


def stage_user_input(brief: str, refine: Optional[str] = None) -> str:
    """The brief, plus the user's refinement when a stage is rerun."""
    return f"{brief}\n\nRefinement Request: {refine}" if refine else brief


class StageRunner:
    def __init__(
        self,
        chat_manager,
        prompts_chat,
        prompts_guided,
        model_config,
        data_repository,
    ):
        self.chat_manager = chat_manager
        self.prompts_chat = prompts_chat
        self.prompts_guided = prompts_guided
        self.model_config = model_config
        self.data_repository = data_repository

    def generate_cards(
        self,
        stage: Stage,
        brief: str,
        context: str,
        refine: Optional[str] = None,
        project_id: Optional[str] = None,
    ) -> List[dict]:
        """The stage's cards; [] when the answer holds no cards. Raises StageError."""
        request = build_prompt_request(
            self.prompts_chat,
            self.prompts_guided,
            prompt_id=stage.promptId,
            user_input=stage_user_input(brief, refine),
            json=True,
            pinned_skills=pinned_skills(self.data_repository, project_id),
        )
        session_id, session = self.chat_manager.json_chat(
            model_config=self.model_config,
            options=ChatOptions(
                in_chunks=True,
                category=CHAT_CATEGORY,
                prompt_id=request.prompt_id,
                web_search=request.web_search,
                skills=request.skills,
            ),
            contexts=[],
            user_context=context or None,
        )
        answer = self._run(session_id, session, request.prompt, request.prompt_id)
        return parse_cards(answer)

    def generate_spec(
        self,
        stage: Stage,
        brief: str,
        context: str,
        cards: List[dict],
    ) -> str:
        """The stage's follow-up specification (text). Raises StageError."""
        if not stage.followUpId:
            return ""
        user_input = follow_up_user_input(
            self.prompts_chat,
            stage.promptId,
            brief,
            [(card.get("title"), card.get("content")) for card in cards],
        )
        prompt, _ = self.prompts_chat.render_prompt(
            prompt_choice=stage.followUpId, user_input=user_input
        )
        session_id, session = self.chat_manager.streaming_chat(
            model_config=self.model_config,
            options=ChatOptions(in_chunks=True, category=CHAT_CATEGORY),
            contexts=[],
            user_context=context or None,
        )
        spec = self._run(session_id, session, prompt, stage.followUpId)
        if not spec.strip():
            # Text chats stream errors as plain text and keep no answer.
            raise StageError(f"No specification was generated for {stage.title}")
        return spec

    def save_cards(self, project_id: str, stage: Stage, cards: List[dict]) -> List[dict]:
        """Save the stage's cards as the project's cards for its prompt (as the
        Workflow page does); returns them with the ids the repository gave them."""
        return self.data_repository.save_cards(project_id, stage.promptId, cards)

    def _run(self, session_id, session, prompt: str, prompt_id: Optional[str]) -> str:
        """Run one turn to the end; the answer, as kept in the session's memory."""
        session.log_run({"session": session_id, "prompt_id": prompt_id, "url": None})
        errors = []
        try:
            for chunk in _outside_this_context(lambda: list(session.run(prompt))):
                text = chunk if isinstance(chunk, str) else str(chunk)
                if ERROR_MARKER in text:
                    errors.append(text)
        finally:
            persist = getattr(
                getattr(self.chat_manager, "chat_session_memory", None),
                "_persist_session",
                None,
            )
            if persist:
                persist(session_id)
        if errors:
            raise StageError(_error_message(errors[0]))
        last = session.memory[-1] if session.memory else None
        return last.content if isinstance(last, HaivenAIMessage) else ""


def _outside_this_context(work):
    """Run work on a thread of its own, which starts with empty context variables.

    A stage runs inside a node of the definition graph. There, LangChain's
    context (the parent run's config) would make the stage's agent a nested
    subgraph: the agent loop then counts none of its answer as top-level and
    keeps no answer. On a fresh thread the turn runs as /api/prompt runs it."""
    outcome = {}

    def target():
        try:
            outcome["result"] = work()
        except BaseException as error:  # re-raised on the caller's thread
            outcome["error"] = error

    worker = threading.Thread(target=target, name="definition-stage-turn")
    worker.start()
    worker.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]


def _error_message(chunk: str) -> str:
    return chunk.split(ERROR_MARKER, 1)[1].strip().strip("'\"}").strip() or "Model error"
