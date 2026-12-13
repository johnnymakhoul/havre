# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""AGENTS_A2A_INTERNAL: on only with the coordinator available."""
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_features import ApiFeatures
from config_service import ConfigService

COORDINATOR = {"AGENTS_ORCHESTRATOR": "true", "AGENTS_DELIVERY": "true"}


@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, False),
        (COORDINATOR, False),  # toggle off
        ({"AGENTS_A2A_INTERNAL": "true"}, False),  # no coordinator
        ({"AGENTS_A2A_INTERNAL": "true", "AGENTS_DELIVERY": "true"}, False),
        ({**COORDINATOR, "AGENTS_A2A_INTERNAL": "true"}, True),
    ],
)
def test_a2a_internal_toggle_and_feature_flag(env, expected):
    with patch.dict("os.environ", env, clear=True):
        with patch.object(ConfigService, "_load_yaml", return_value={}):
            config = ConfigService("tests/test_data/test_config.yaml")
            assert config.is_agents_a2a_internal_enabled() is expected
        app = FastAPI()
        ApiFeatures(app)
        assert TestClient(app).get("/api/features").json()["AGENTS_A2A_INTERNAL"] is expected
