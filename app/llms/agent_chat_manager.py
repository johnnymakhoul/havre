# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Enabling point for running chats as agents.

AgentChatManager is created once in app.py and handed to every API, so it decides
for every chat endpoint (/api/prompt, follow-up, explore, iterate, ...) whether a
new chat session is an agent (AgentChat / AgentJSONChat) or the legacy chat
(StreamingChat / JSONChat). The choice is made when a session starts and stays
for its follow-up turns.

Agents are used when AGENT_CHAT_ENABLED is on, except for sessions that ask for a
Perplexity model explicitly (company research), which grounds itself.
"""
from llms.agent_chat import AgentChat
from llms.agent_json_chat import AgentJSONChat
from llms.chats import ChatManager


class AgentChatManager(ChatManager):
    def _uses_agents(self, model_config) -> bool:
        return (
            self.config_service.is_agent_chat_enabled()
            and model_config.provider.lower() != "perplexity"
        )

    def streaming_chat(
        self, model_config, session_id=None, options=None, contexts=None, user_context=None
    ):
        if not self._uses_agents(model_config):
            return super().streaming_chat(
                model_config, session_id, options, contexts, user_context
            )

        def create_chat():
            return AgentChat(
                self.llm_chat_factory.new_chat_client(model_config),
                self.knowledge_manager,
                stream_in_chunks=options.in_chunks if options else False,
                contexts=contexts,
                user_context=user_context,
                web_search=bool(options and options.web_search),
                skills=options.skills if options else [],
            )

        return self._session(create_chat, session_id, options, "streaming")

    def json_chat(
        self, model_config, session_id=None, options=None, contexts=None, user_context=None
    ):
        if not self._uses_agents(model_config):
            return super().json_chat(
                model_config, session_id, options, contexts, user_context
            )

        def create_chat():
            return AgentJSONChat(
                self.llm_chat_factory.new_chat_client(model_config),
                self.knowledge_manager,
                contexts=contexts,
                user_context=user_context,
                web_search=bool(options and options.web_search),
                skills=options.skills if options else [],
            )

        return self._session(create_chat, session_id, options, "json")

    def _session(self, create_chat, session_id, options, default_category):
        return self.chat_session_memory.get_or_create_chat(
            create_chat,
            session_id,
            options.category if options else default_category,
            options.user_identifier if options else "unknown",
        )
