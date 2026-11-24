# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Definition workflow building blocks: toggle, stage list, card parsing, context."""
import json
import os
from unittest.mock import patch

import frontmatter
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_features import ApiFeatures
from config_service import ConfigService
from orchestration.workflows.definition.cards import (
    extract_top_level_json_array,
    parse_cards,
)
from orchestration.workflows.definition.context import build_cumulative_context
from orchestration.workflows.definition.stages import load_stages

TEST_DATA = os.path.join(os.path.dirname(__file__), "test_data", "definition")
APP_DIR = os.path.join(os.path.dirname(__file__), "..")


def knowledge_pack_chat_prompts():
    """The chat prompts of the configured pack if it is here, else the sample
    pack next to the repo (.env may point at a container path)."""
    sample = os.path.join(APP_DIR, "..", "..", "haiven-sample-knowledge-pack")
    configured = os.path.join(os.environ.get("KNOWLEDGE_PACK_PATH") or sample, "prompts", "chat")
    return configured if os.path.isdir(configured) else os.path.join(sample, "prompts", "chat")

UI_ORDER = [
    "project-objectives",
    "sdlc-methodology",
    "requirements-breakdown",
    "requirements-constraints",
    "baseline-architecture",
    "adr",
    "candidate-architectures",
    "schedule-estimation",
    "cost-analysis",
    "legal-contracts",
    "software-specifications",
    "non-functional-requirements",
    "pbs",
    "pdp",
    "wbs",
]


# --- toggle ---------------------------------------------------------------


@pytest.mark.parametrize(
    "env, expected", [({}, False), ({"AGENTS_DEFINITION": "true"}, True), ({"AGENTS_DEFINITION": "false"}, False)]
)
def test_agents_definition_toggle(env, expected):
    with patch.dict("os.environ", env, clear=True):
        with patch.object(ConfigService, "_load_yaml", return_value={}):
            config = ConfigService("tests/test_data/test_config.yaml")
            assert config.is_agents_definition_enabled() is expected


@pytest.mark.parametrize("env, expected", [({}, False), ({"AGENTS_DEFINITION": "true"}, True)])
def test_features_report_the_definition_toggle(env, expected):
    app = FastAPI()
    ApiFeatures(app)
    with patch.dict("os.environ", env, clear=True):
        assert TestClient(app).get("/api/features").json()["AGENTS_DEFINITION"] is expected


# --- stages ---------------------------------------------------------------


def test_stages_are_the_fifteen_ui_stages_in_order():
    catalogue = load_stages()
    assert catalogue.keys() == UI_ORDER
    assert catalogue["adr"].promptId == "adr-cards-4f8a1c6e"
    assert catalogue["wbs"].followUpId == "work-breakdown-structure-spec-8a2b6f4d"
    assert catalogue.unknown(["adr", "nope"]) == ["nope"]


def test_every_stage_prompt_exists_in_the_knowledge_pack():
    prompts_dir = knowledge_pack_chat_prompts()
    if not os.path.isdir(prompts_dir):
        pytest.skip(f"No knowledge pack at {prompts_dir}; set KNOWLEDGE_PACK_PATH")
    identifiers = {
        frontmatter.load(os.path.join(prompts_dir, name)).metadata.get("identifier")
        for name in os.listdir(prompts_dir)
        if name.endswith(".md")
    }
    for stage in load_stages().stages:
        assert stage.promptId in identifiers, stage.key
        assert stage.followUpId in identifiers, stage.key


def test_stage_file_is_checked(tmp_path):
    duplicate = tmp_path / "stages.yaml"
    duplicate.write_text(
        "stages:\n"
        "  - {key: a, sectionKey: s, title: A, promptId: p}\n"
        "  - {key: a, sectionKey: s, title: B, promptId: q}\n"
    )
    with pytest.raises(ValueError, match="Duplicate"):
        load_stages(str(duplicate))

    missing = tmp_path / "missing.yaml"
    missing.write_text("stages:\n  - {key: a, title: A}\n")
    with pytest.raises(ValueError, match="sectionKey, promptId"):
        load_stages(str(missing))


# --- cards ----------------------------------------------------------------


def test_array_is_found_inside_prose_and_fences():
    answer = 'Here you go:\n```json\n[{"title": "A"}]\n```\nDone.'
    assert extract_top_level_json_array(answer) == '[{"title": "A"}]'
    assert parse_cards(answer) == [{"title": "A"}]


def test_brackets_and_escaped_quotes_inside_strings_do_not_end_the_array():
    answer = '[{"title": "a ] b", "summary": "say \\"[x]\\""}] trailing ]'
    assert parse_cards(answer) == [{"title": "a ] b", "summary": 'say "[x]"'}]


def test_nested_arrays_stay_inside_the_card():
    assert parse_cards('[{"title": "A", "tags": ["x", ["y"]]}]') == [
        {"title": "A", "tags": ["x", ["y"]]}
    ]


def test_no_cards_when_there_is_no_complete_array():
    assert extract_top_level_json_array("  no json here  ") == "no json here"
    assert parse_cards("no json here") == []
    assert parse_cards('[{"title": "A"}, {"title": "B"') == []  # truncated
    assert parse_cards('{"data": []}') == []
    assert parse_cards("[1, 2]") == []


# --- cumulative context ---------------------------------------------------


def test_context_matches_the_browser_output():
    with open(os.path.join(TEST_DATA, "cumulative_context.json")) as file:
        fixture = json.load(file)
    assert build_cumulative_context(fixture["stages"], fixture["upTo"]) == fixture["expected"]
    assert build_cumulative_context(fixture["stages"]) == fixture["expectedAll"]


def test_no_context_without_earlier_stages():
    assert build_cumulative_context([]) == ""
    assert build_cumulative_context([{"title": "A", "status": "pending", "cards": []}]) == ""
    assert build_cumulative_context([{"title": "A", "status": "completed"}], 0) == ""
