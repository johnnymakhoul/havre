# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import os
from typing import List

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.tools import tool
from langchain_litellm import ChatLiteLLM

from llms.chat_events import (
    ChatEventFormatter,
    create_content_event,
    create_error_event,
    create_token_usage_event,
)
from llms.chats import StreamingChat
from llms.clients import HaivenAIMessage, HaivenHumanMessage

DEFAULT_REQUEST = (
    "Based on our conversation so far, what do you think is relevant to me "
    "with the CONTEXT information I gathered?"
)

MAX_SEARCHES_PER_TURN = 3

KNOWLEDGE_INSTRUCTIONS = f"""
You can search the knowledge documents the user selected with the search_knowledge tool.
Search when the user's message needs information from those documents. Use at most
{MAX_SEARCHES_PER_TURN} searches per message, and usually 1 or 2 are enough: only search again
when the results so far do not cover part of the question.
Do not search for small talk or requests that do not need the documents.
Answer questions about the documents' subject only from what the searches return, and do
not give advice outside of it. If the searches return nothing relevant, say that the selected
documents do not cover the question instead of answering from general knowledge.
"""

# Each search is two graph steps (model call + tool call). Leave room for the allowed
# searches, two attempts past the cap (which get a "limit reached" reply) and the answer.
MAX_AGENT_STEPS = 2 * (MAX_SEARCHES_PER_TURN + 2) + 1

# Relevance filter for search results. Scores are vector distances (lower is closer).
# Tuned for gemini-embedding-001 on the sample knowledge pack: unrelated queries land
# above ~0.9, and results much further away than the best hit are rarely useful.
MAX_SEARCH_DISTANCE = 0.85
MAX_DISTANCE_FROM_BEST = 0.10


def filter_relevant(results_with_scores):
    """Drop results that are far from the query or much worse than the best hit."""
    if not results_with_scores:
        return []
    best = min(score for _, score in results_with_scores)
    return [
        document
        for document, score in results_with_scores
        if score <= MAX_SEARCH_DISTANCE and score <= best + MAX_DISTANCE_FROM_BEST
    ]


def sum_token_usage(usage_by_message):
    """Add up the usage of every model call in a turn (one entry per message id)."""
    totals = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    for usage in usage_by_message.values():
        for key in totals:
            totals[key] += usage.get(key, 0) or 0
    return totals


class AgentChat(StreamingChat):
    """Chat with knowledge documents where the model decides when and what to search.

    Drop-in replacement for StreamingChat: plain chat (`run`) is inherited unchanged,
    only `run_with_document` is handled by an agent with a search tool.
    """

    def run_with_document(self, knowledge_document_keys: List[str], message: str = None):
        user_request = message or DEFAULT_REQUEST
        found_documents = []
        search_knowledge = self._search_tool(knowledge_document_keys, found_documents)

        try:
            agent = create_agent(model=self._new_model(), tools=[search_knowledge])
            history = [m.to_langchain() for m in self.memory[1:]]
            system = SystemMessage(content=self.system + "\n" + KNOWLEDGE_INSTRUCTIONS)
            self.memory.append(HaivenHumanMessage(content=user_request))

            answer = ""
            usage_by_message = {}
            for token, metadata in agent.stream(
                {"messages": [system, *history, self.memory[-1].to_langchain()]},
                stream_mode="messages",
                config={"recursion_limit": MAX_AGENT_STEPS},
            ):
                if metadata.get("langgraph_node") != "model":
                    continue
                if token.text:
                    answer += token.text
                    yield ChatEventFormatter.format_for_streaming(
                        create_content_event(token.text)
                    ), None
                if getattr(token, "usage_metadata", None):
                    # Keep the latest usage per model call, then sum across calls.
                    usage_by_message[token.id] = token.usage_metadata

            self.memory.append(HaivenAIMessage(content=answer))

            sources_markdown = (
                self._sources_markdown(found_documents) if found_documents else None
            )
            if sources_markdown:
                yield ChatEventFormatter.format_for_streaming(
                    create_content_event("\n\n" + sources_markdown)
                ), sources_markdown
            if usage_by_message:
                usage = sum_token_usage(usage_by_message)
                yield ChatEventFormatter.format_for_streaming(
                    create_token_usage_event(
                        prompt_tokens=usage.get("input_tokens", 0),
                        completion_tokens=usage.get("output_tokens", 0),
                        total_tokens=usage.get("total_tokens", 0),
                        model=self.chat_client.model_config.lite_id,
                    )
                ), sources_markdown

        except Exception as error:
            error_msg = (
                str(error).strip() or "Error while the model was processing the input"
            )
            print(f"[ERROR]: {error_msg}")
            yield ChatEventFormatter.format_for_streaming(
                create_error_event(error_msg)
            ), ""

    def _search_tool(self, document_keys: List[str], found_documents: list):
        documents = self.knowledge_manager.knowledge_base_documents
        searches_done = []

        @tool
        def search_knowledge(query: str) -> str:
            """Search the knowledge documents the user selected for this conversation.

            Args:
                query: A standalone search query with the important key words and phrases
            """
            if len(searches_done) >= MAX_SEARCHES_PER_TURN:
                print("Agent search limit reached, skipped:", query)
                return "Search limit reached. Answer with what you have already found."
            searches_done.append(query)

            results = filter_relevant(
                documents.similarity_search_on_multiple_documents_with_scores(
                    query=query, document_keys=document_keys
                )
            )
            print(f"Agent search query: {query} -> {len(results)} relevant results")
            found_documents.extend(results)
            if not results:
                return (
                    "No relevant information found in the selected documents. "
                    "Do not answer this from general knowledge."
                )
            return "\n---".join(document.page_content for document in results)

        return search_knowledge

    def _new_model(self):
        """Seam: the chat model the agent runs on. Tests replace this."""
        if os.environ.get("MOCK_AI", False):
            return _MockToolModel(
                messages=iter([AIMessage(content="[Mock response] Agent answer.")])
            )
        model_config = self.chat_client.model_config
        kwargs = {}
        if model_config.provider == "ollama":
            kwargs["api_base"] = os.environ.get("OLLAMA_HOST", "")
        return ChatLiteLLM(
            model=model_config.lite_id,
            streaming=True,
            # Without this, streamed responses carry no token usage.
            model_kwargs={"stream_options": {"include_usage": True}},
            **kwargs,
        )


class _MockToolModel(GenericFakeChatModel):
    """Fake chat model that accepts tools, for MOCK_AI mode."""

    def bind_tools(self, tools, **kwargs):
        return self
