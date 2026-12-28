# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import os

from fastapi import FastAPI
from api.api_basics import ApiBasics
from api.api_multi_step import ApiMultiStep
from api.api_scenarios import ApiScenarios
from api.api_creative_matrix import ApiCreativeMatrix
from api.api_company_research import ApiCompanyResearch
from api.api_factory import ApiFactory
from api.api_features import ApiFeatures
from api.api_key_management import ApiKeyManagementAPI
from api.api_rules import ApiRules
from api.api_persistence import ApiPersistence
from api.api_poc import ApiPoc
from api.api_github import ApiGitHub
from api.api_development import ApiDevelopment
from api.api_orchestrator import ApiOrchestrator
from api.api_delivery import ApiDelivery, run_extra_config
from api.api_haiven_chat import ApiHaivenChat
from api.api_a2a import internal_a2a_coordinator
from llms.agent_runner import new_chat_model
from llms.web_search import search_web
from orchestration.agents.haiven.coordinator import CoordinatorFactory, ResearchBuilder
from orchestration.agents.haiven.tools import DefinitionAccess, DeliveryAccess, coordinator_tools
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
from config_service import ConfigService, reference_apps_enabled
from llms.sandbox.reference_apps import ReferenceAppResolver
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
        orchestrator_checkpointer=None,
        factory=None,
    ):
        # Injected only when AGENTS_DEFINITION is on (app.py): enables the
        # server-run Project Definition workflow (/api/orchestrator/definition).
        self.definition_checkpointer = definition_checkpointer
        # Injected only when AGENTS_DELIVERY is on: delivers WBS tasks in
        # dependency waves (/api/orchestrator/delivery).
        self.delivery_checkpointer = delivery_checkpointer
        # Injected only when AGENTS_ORCHESTRATOR is on (with a workflow toggle):
        # the Haiven coordinator chat (/api/orchestrator/chat).
        self.orchestrator_checkpointer = orchestrator_checkpointer
        # Injected only when AGENTS_FACTORY is on, also if its settings are wrong:
        # its page then says what is missing. The server starts and stops it.
        self.factory = factory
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
        # One resolver for PoC spikes and WBS tasks; reads REFERENCE_APPS_ENABLED per run.
        reference_resolver = ReferenceAppResolver(
            enabled=reference_apps_enabled,
            data_repository=self.data_repository,
            defaults_dir=self._reference_apps_dir(),
        )
        ApiPoc(
            app,
            self.config_service,
            data_repository=self.data_repository,
            reference_resolver=reference_resolver,
        )
        ApiGitHub(app, self.data_repository)
        # One service for the task endpoints and delivery runs, so both share
        # its sandboxes and its lock on the task list.
        dev_service = CodeDevelopmentService(
            config_service=self.config_service,
            data_repository=self.data_repository,
            reference_resolver=reference_resolver,
        )
        ApiDevelopment(
            app,
            self.config_service,
            dev_service=dev_service,
            data_repository=self.data_repository,
        )
        delivery_api = definition_api = None
        if self.delivery_checkpointer is not None:
            graph = build_delivery_graph(
                DeliveryTaskRunner(dev_service), self.data_repository, self.delivery_checkpointer
            )
            delivery_api = ApiDelivery(app, graph, self.data_repository)
        if self.definition_checkpointer is not None:
            definition_api = self._add_definition_workflow(app)
        if self.orchestrator_checkpointer is not None and (definition_api or delivery_api):
            self._add_coordinator(app, definition_api, delivery_api)
        self._recover_runs(definition_api, delivery_api)
        if self.factory is not None:
            ApiFactory(app, self.factory)
        # Only register API key management endpoints if API key auth is enabled
        if self.api_key_auth_service and self.config_service.is_api_key_auth_enabled():
            ApiKeyManagementAPI(app, self.api_key_auth_service, self.config_service)

    def _reference_apps_dir(self):
        """<knowledge pack>/reference-apps: Havre's default reference apps."""
        try:
            return os.path.join(self.config_service.load_knowledge_pack_path(), "reference-apps")
        except Exception:
            return None

    def _recover_runs(self, definition_api, delivery_api):
        """Runs a crash or restart cut off mid-step: logged, and continued in the
        background when AGENTS_RECOVER_ON_START is on. Startup does not wait."""
        auto = bool(self.config_service.is_recover_on_start_enabled())
        if delivery_api:
            delivery_api.runs.recover_on_start(
                self.delivery_checkpointer, auto, extra_config=run_extra_config
            )
        if definition_api:
            definition_api.runs.recover_on_start(self.definition_checkpointer, auto)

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
        return ApiOrchestrator(app, graph, catalogue, self.data_repository)

    def _add_coordinator(self, app: FastAPI, definition_api, delivery_api):
        """The coordinator starts and reads runs through the same GraphRuns as the
        workflow routes, so its runs are ordinary runs of those workflows. With
        AGENTS_A2A_INTERNAL it reaches Research, Definition and Delivery over A2A
        (/a2a/<agent>/) instead of in-process tools and a research subagent."""
        definition = (
            DefinitionAccess(definition_api.runs, definition_api.catalogue, definition_api.read_run)
            if definition_api
            else None
        )
        delivery = (
            DeliveryAccess(delivery_api.runs, delivery_api.read_run, delivery_api.read_plan)
            if delivery_api
            else None
        )
        parts = dict(
            model_factory=lambda: new_chat_model(self.model_config),
            knowledge_manager=self.knowledge_manager,
            data_repository=self.data_repository,
            model_lite_id=self.model_config.lite_id,
            search=None if os.environ.get("MOCK_AI") else search_web,
        )
        if self.config_service.is_agents_a2a_internal_enabled():
            tools, prompt_extra, _ = internal_a2a_coordinator(
                app, self.data_repository, ResearchBuilder(**parts), definition, delivery
            )
            factory = CoordinatorFactory(
                tools,
                self.orchestrator_checkpointer,
                research=False,
                prompt_extra=prompt_extra,
                **parts,
            )
        else:
            tools = coordinator_tools(self.data_repository, definition=definition, delivery=delivery)
            factory = CoordinatorFactory(tools, self.orchestrator_checkpointer, **parts)
        ApiHaivenChat(app, factory)
