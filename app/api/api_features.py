# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
from fastapi import FastAPI
from fastapi.responses import JSONResponse
import os

from config_service import (
    agents_a2a_internal_enabled,
    agents_orchestrator_enabled,
    recover_on_start_enabled,
    reference_apps_enabled,
)
from factory.settings import factory_enabled


class ApiFeatures:
    def __init__(self, app: FastAPI):
        self.app = app
        self.register_endpoints()

    def register_endpoints(self):
        @self.app.get("/api/features")
        async def get_features():
            # Server-side feature toggles
            features = {
                "THOUGHTWORKS": os.getenv("THOUGHTWORKS_INSTANCE", "false").lower()
                == "true",
                "API_KEY_AUTH": os.getenv("API_KEY_AUTH_ENABLED", "false").lower()
                == "true",
                "API_KEY_AUTH_UI": os.getenv("API_KEY_AUTH_UI", "false").lower()
                == "true",
                "AGENTS_DEFINITION": os.getenv("AGENTS_DEFINITION", "false").lower()
                == "true",
                "AGENTS_DELIVERY": os.getenv("AGENTS_DELIVERY", "false").lower()
                == "true",
                "AGENTS_ORCHESTRATOR": agents_orchestrator_enabled(),
                "AGENTS_A2A_INTERNAL": agents_a2a_internal_enabled(),
                "AGENTS_RECOVER_ON_START": recover_on_start_enabled(),
                # On even when misconfigured: the Factory page then says what is missing.
                "AGENTS_FACTORY": factory_enabled(),
                "REFERENCE_APPS_ENABLED": reference_apps_enabled(),
            }

            return JSONResponse(content=features)
