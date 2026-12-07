# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
from fastapi import FastAPI
from api.api_basics import ApiBasics
from api.api_multi_step import ApiMultiStep
from api.api_scenarios import ApiScenarios
from api.api_creative_matrix import ApiCreativeMatrix
from api.api_company_research import ApiCompanyResearch
from api.api_features import ApiFeatures
from api.api_key_management import ApiKeyManagementAPI
from api.api_rules import ApiRules
from api.api_persistence import ApiPersistence
from api.api_poc import ApiPoc
from api.api_github import ApiGitHub
from api.api_development import ApiDevelopment
from api.api_orchestrator import ApiOrchestrator
from api.api_delivery import ApiDelivery
from llms.code_development_service import CodeDevelopmentService
from orchestration.workflows.delivery.graph import build_delivery_graph
from orchestration.workflows.delivery.task_runner import DeliveryTaskRunner
from persistence.data_repository import DataRepository
from llms.chats import (
    ChatManager,
)
from knowledge_manager import KnowledgeManager
from llms.image_description_service import ImageDescriptionService
from prompts.prompts_factory import PromptsFactory
from config_service import ConfigService
from disclaimer_and_guidelines import DisclaimerAndGuidelinesService
from prompts.inspirations import InspirationsManager
from auth.api_key_auth_service import ApiKeyAuthService
from orchestration.workflows.definition.graph import build_definition_graph
from orchestration.workflows.definition.stage_runner import StageRunner
from orchestration.workflows.definition.stages import load_stages


class BobaApi:
    def __init__(
        self,
        prompts_factory: PromptsFactory,
        knowledge_manager: KnowledgeManager,
        chat_manager: ChatManager,
        config_service: ConfigService,
        image_service: ImageDescriptionService,
        disclaimer_and_guidelines: DisclaimerAndGuidelinesService,
        api_key_auth_service: ApiKeyAuthService = None,
        data_repository: DataRepository = None,
        definition_checkpointer=None,
        delivery_checkpointer=None,
    ):
        # Injected only when AGENTS_DEFINITION is on (app.py): enables the
        # server-run Project Definition workflow (/api/orchestrator/definition).
        self.definition_checkpointer = definition_checkpointer
        # Injected only when AGENTS_DELIVERY is on: delivers WBS tasks in
        # dependency waves (/api/orchestrator/delivery).
        self.delivery_checkpointer = delivery_checkpointer
        self.knowledge_manager = knowledge_manager
        self.chat_manager = chat_manager
        self.config_service = config_service
        self.inspirations_manager = InspirationsManager()
        self.api_key_auth_service = api_key_auth_service
        self.data_repository = data_repository or DataRepository(
            self.config_service.load_data_persistence_path()
            if hasattr(self.config_service, "load_data_persistence_path")
            else None
        )
        self.prompts_chat = prompts_factory.create_chat_prompt_list(
            self.knowledge_manager.knowledge_base_markdown, self.knowledge_manager
        )
        prompts_factory_guided = PromptsFactory("./resources/prompts_guided")
        self.prompts_guided = prompts_factory_guided.create_guided_prompt_list(
            self.knowledge_manager.knowledge_base_markdown, self.knowledge_manager
        )
        self.model_config = self.config_service.get_chat_model()
        self.image_service = image_service
        self.disclaimer_and_guidelines = disclaimer_and_guidelines
        print(f"Model used for guided mode: {self.model_config.id}")

    def add_endpoints(self, app: FastAPI):
        ApiBasics(
            app,
            self.chat_manager,
            self.model_config,
            self.prompts_guided,
            self.knowledge_manager,
            self.prompts_chat,
            self.image_service,
            self.config_service,
            self.disclaimer_and_guidelines,
            self.inspirations_manager,
            data_repository=self.data_repository,
        )
        ApiMultiStep(
            app,
            self.chat_manager,
            self.model_config,
            self.prompts_chat,
        )
        ApiScenarios(
            app,
            self.chat_manager,
            self.model_config,
            self.prompts_guided,
        )
        ApiCreativeMatrix(
            app,
            self.chat_manager,
            self.model_config,
            self.prompts_guided,
        )
        ApiCompanyResearch(
            app,
            self.chat_manager,
            self.model_config,
            self.prompts_chat,
        )
        ApiFeatures(app)
        ApiRules(app, self.config_service)
        ApiPersistence(app, self.data_repository)
        ApiPoc(app, self.config_service, data_repository=self.data_repository)
        ApiGitHub(app, self.data_repository)
        # One service for the task endpoints and delivery runs, so both share
        # its sandboxes and its lock on the task list.
        dev_service = CodeDevelopmentService(
            config_service=self.config_service, data_repository=self.data_repository
        )
        ApiDevelopment(
            app,
            self.config_service,
            dev_service=dev_service,
            data_repository=self.data_repository,
        )
        if self.delivery_checkpointer is not None:
            graph = build_delivery_graph(
                DeliveryTaskRunner(dev_service), self.data_repository, self.delivery_checkpointer
            )
            ApiDelivery(app, graph, self.data_repository)
        if self.definition_checkpointer is not None:
            self._add_definition_workflow(app)
        # Only register API key management endpoints if API key auth is enabled
        if self.api_key_auth_service and self.config_service.is_api_key_auth_enabled():
            ApiKeyManagementAPI(app, self.api_key_auth_service, self.config_service)

    def _add_definition_workflow(self, app: FastAPI):
        catalogue = load_stages()
        runner = StageRunner(
            self.chat_manager,
            self.prompts_chat,
            self.prompts_guided,
            self.model_config,
            self.data_repository,
        )
        graph = build_definition_graph(
            runner, catalogue, self.data_repository, self.definition_checkpointer
        )
        ApiOrchestrator(app, graph, catalogue, self.data_repository)
