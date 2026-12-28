# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import os
from api.boba_api import BobaApi
from knowledge_manager import KnowledgeManager
from llms.agent_chat_manager import AgentChatManager
from llms.chats import ServerChatSessionMemory
from llms.image_description_service import ImageDescriptionService
from llms.clients import ChatClientFactory
from llms.model_config import ModelConfig
from prompts.prompts_factory import PromptsFactory
from server import Server
from config_service import ConfigService
from disclaimer_and_guidelines import DisclaimerAndGuidelinesService
from auth.api_key_repository_factory import ApiKeyRepositoryFactory
from auth.api_key_auth_service import ApiKeyAuthService
from persistence.data_repository import DataRepository
from factory.service import create_factory
from orchestration.checkpointer import checkpoints_path, sqlite_checkpointer


class App:
    def create_image_service(self, config_service):
        model: ModelConfig = config_service.get_image_model()

        return ImageDescriptionService(model)

    def _create_api_key_repository(self, config_service):
        return ApiKeyRepositoryFactory.get_repository(config_service)

    def __init__(self, config_path: str):
        config_service = ConfigService(config_path)

        knowledge_pack_path = config_service.load_knowledge_pack_path()
        knowledge_manager = KnowledgeManager(config_service=config_service)

        prompts_factory = PromptsFactory(knowledge_pack_path)
        disclaimer_and_guidelines = DisclaimerAndGuidelinesService(knowledge_pack_path)
        data_repository = DataRepository(
            config_service.load_data_persistence_path()
            if hasattr(config_service, "load_data_persistence_path")
            else None
        )
        chat_session_memory = ServerChatSessionMemory(data_repository=data_repository)
        llm_chat_factory = ChatClientFactory(config_service)
        chat_manager = AgentChatManager(
            config_service, chat_session_memory, llm_chat_factory, knowledge_manager
        )

        image_service = self.create_image_service(config_service)

        # Orchestrated workflows, each on only with its toggle: the Project
        # Definition workflow (AGENTS_DEFINITION) and delivery in waves
        # (AGENTS_DELIVERY). They share one checkpoint store.
        definition_on = config_service.is_agents_definition_enabled()
        delivery_on = config_service.is_agents_delivery_enabled()
        # The Haiven coordinator (AGENTS_ORCHESTRATOR) starts those workflows, so
        # it needs at least one of them.
        orchestrator_on = config_service.is_agents_orchestrator_enabled()
        if os.getenv("AGENTS_ORCHESTRATOR", "false").lower() == "true" and not orchestrator_on:
            print(
                "WARNING: AGENTS_ORCHESTRATOR is on but neither AGENTS_DEFINITION nor "
                "AGENTS_DELIVERY is: the Haiven coordinator is off."
            )
        if os.getenv("AGENTS_A2A_INTERNAL", "false").lower() == "true" and not orchestrator_on:
            print(
                "WARNING: AGENTS_A2A_INTERNAL is on but the Haiven coordinator is off: "
                "the internal A2A agents are off."
            )
        checkpointer = None
        if definition_on or delivery_on:
            checkpointer = sqlite_checkpointer(
                checkpoints_path(config_service.load_data_persistence_path())
            )

        # Conditionally initialize API key authentication based on feature toggle
        api_key_auth_service = None
        if config_service.is_api_key_auth_enabled():
            api_key_repository = self._create_api_key_repository(config_service)
            api_key_auth_service = ApiKeyAuthService(config_service, api_key_repository)

        self.server = Server(
            chat_manager,
            config_service,
            api_key_auth_service,
            BobaApi(
                prompts_factory,
                knowledge_manager,
                chat_manager,
                config_service,
                image_service,
                disclaimer_and_guidelines,
                api_key_auth_service,
                data_repository=data_repository,
                definition_checkpointer=checkpointer if definition_on else None,
                delivery_checkpointer=checkpointer if delivery_on else None,
                orchestrator_checkpointer=checkpointer if orchestrator_on else None,
                factory=create_factory(config_service),
            ),
        ).create()

    def launch_via_fastapi_wrapper(self):
        return self.server
