# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Agent for JSON (cards) prompts that need current facts from the web.

AgentChatManager is the enabling point: it is created once in app.py and handed to
every API. For grounded prompts (the route passes the WEB_SEARCH_MODEL_ID config)
json_chat builds an AgentJSONChat on the default model; everything else falls
through to ChatManager unchanged.
"""
import os

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.tools import tool
from langchain_litellm import ChatLiteLLM

from llms.agent_chat import _MockToolModel, sum_token_usage
from llms.chat_events import (
    ChatEventFormatter,
    create_content_event,
    create_error_event,
    create_metadata_event,
    create_token_usage_event,
)
from llms.chats import ChatManager, JSONChat
from llms.clients import HaivenAIMessage, HaivenHumanMessage
from llms.web_search import search_web

# Model config id the /api/prompt route uses to mark a grounded (web search) prompt.
WEB_SEARCH_MODEL_ID = "web-search"

# Enough for a prompt that asks for one search per research area (market research
# has four), with one spare.
MAX_WEB_SEARCHES_PER_TURN = 5

WEB_SEARCH_INSTRUCTIONS = f"""
You can search the web with the web_search tool. Use it for facts that may have changed or
that you are not sure about: users and markets, existing products and solutions,
competitors, companies, pricing, market data and recent developments. When the user's
message lists areas to research, search each of them. Combine what the searches find
with the user's own description of their idea. Use at most {MAX_WEB_SEARCHES_PER_TURN}
searches per message.
Base facts about the market on the search results and do not invent companies, products
or numbers.
Follow the output format the user asks for exactly. When asked for JSON, respond with only
the JSON: no text before or after it and no citation markers inside it.
"""

MAX_AGENT_STEPS = 2 * (MAX_WEB_SEARCHES_PER_TURN + 2) + 1


def one_per_site(sources):
    """Keep the first source for each site. Google Search links are per-page
    redirects, while the title is the site (e.g. "app4sales.net")."""
    seen, unique = set(), []
    for source in sources:
        site = (source.get("title") or source["url"]).lower()
        if site not in seen:
            seen.add(site)
            unique.append(source)
    return unique


class AgentJSONChat(JSONChat):
    """JSONChat where the model can search the web before answering."""

    def run(self, message: str):
        sources = []
        usage_by_call = {}
        web_search = self._web_search_tool(sources, usage_by_call)

        try:
            agent = create_agent(model=self._new_model(), tools=[web_search])
            history = [m.to_langchain() for m in self.memory[1:]]
            system = SystemMessage(content=self.system + "\n" + WEB_SEARCH_INSTRUCTIONS)
            self.memory.append(HaivenHumanMessage(content=message))

            answer = ""
            for token, metadata in agent.stream(
                {"messages": [system, *history, self.memory[-1].to_langchain()]},
                stream_mode="messages",
                config={"recursion_limit": MAX_AGENT_STEPS},
            ):
                if metadata.get("langgraph_node") != "model":
                    continue
                if token.text:
                    answer += token.text
                    yield ChatEventFormatter.format_for_json(
                        create_content_event(token.text)
                    )
                if getattr(token, "usage_metadata", None):
                    usage_by_call[token.id] = token.usage_metadata

            self.memory.append(HaivenAIMessage(content=answer))

            unique_sources = one_per_site(sources)
            if unique_sources:
                yield ChatEventFormatter.format_for_json(
                    create_metadata_event(citations=unique_sources)
                )
            if usage_by_call:
                usage = sum_token_usage(usage_by_call)
                yield ChatEventFormatter.format_for_json(
                    create_token_usage_event(
                        prompt_tokens=usage["input_tokens"],
                        completion_tokens=usage["output_tokens"],
                        total_tokens=usage["total_tokens"],
                        model=self.chat_client.model_config.lite_id,
                    )
                )

        except Exception as error:
            error_msg = (
                str(error).strip() or "Error while the model was processing the input"
            )
            print(f"[ERROR]: {error_msg}")
            yield ChatEventFormatter.format_for_json(create_error_event(error_msg)) + "\n\n"

    def _web_search_tool(self, sources: list, usage_by_call: dict):
        model_lite_id = self.chat_client.model_config.lite_id
        searches_done = []

        @tool
        def web_search(query: str) -> str:
            """Search the web for current information: companies, products, competitors,
            pricing, market data and recent news.

            Args:
                query: A focused search query, e.g. "field sales apps for food wholesale Europe"
            """
            if len(searches_done) >= MAX_WEB_SEARCHES_PER_TURN:
                print("Web search limit reached, skipped:", query)
                return "Search limit reached. Answer with what you have already found."
            searches_done.append(query)

            result = self._search(model_lite_id, query)
            sources.extend(result.sources)
            usage_by_call[f"web_search-{len(searches_done)}"] = result.usage
            print(f"Web search query: {query} -> {len(result.sources)} sources")
            return result.findings or "No results found."

        return web_search

    def _search(self, model_lite_id, query):
        """Seam: the web search provider. Tests replace this."""
        return search_web(model_lite_id, query)

    def _new_model(self):
        """Seam: the chat model the agent runs on. Tests replace this."""
        if os.environ.get("MOCK_AI", False):
            return _MockToolModel(
                messages=iter([AIMessage(content='[{"title": "Mock card", "summary": "Mock"}]')])
            )
        model_config = self.chat_client.model_config
        kwargs = {}
        if model_config.provider == "ollama":
            kwargs["api_base"] = os.environ.get("OLLAMA_HOST", "")
        return ChatLiteLLM(
            model=model_config.lite_id,
            streaming=True,
            model_kwargs={"stream_options": {"include_usage": True}},
            **kwargs,
        )


class AgentChatManager(ChatManager):
    """ChatManager that sends grounded JSON prompts to AgentJSONChat."""

    def json_chat(
        self,
        model_config,
        session_id: str = None,
        options=None,
        contexts=None,
        user_context: str = None,
    ):
        if model_config.id != WEB_SEARCH_MODEL_ID:
            return super().json_chat(
                model_config, session_id, options, contexts, user_context
            )

        default_model = self.config_service.get_model(
            self.config_service.get_default_chat_model()
        )

        def create_chat():
            return AgentJSONChat(
                self.llm_chat_factory.new_chat_client(default_model),
                self.knowledge_manager,
                contexts=contexts,
                user_context=user_context,
            )

        return self.chat_session_memory.get_or_create_chat(
            create_chat,
            session_id,
            options.category if options else "json",
            options.user_identifier if options else "unknown",
        )
