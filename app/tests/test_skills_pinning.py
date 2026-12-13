# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Where skills come from: installed in the pack, named by prompts, pinned by projects."""
import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.sessions import SessionMiddleware

from api.api_basics import ApiBasics
from knowledge.skills import (
    clean_skill_names,
    installed_skills,
    merge_skills,
    pinned_skills,
)
from persistence.json_data_repository import JsonDataRepository
from persistence.sqlite_data_repository import SqliteDataRepository
from prompts.prompt_request import build_prompt_request


def write_skill(skills_dir, name, description):
    folder = skills_dir / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name.split('/')[-1]}\ndescription: {description}\n---\nBody\n"
    )


@pytest.fixture
def skills_dir(tmp_path):
    skills = tmp_path / "skills"
    write_skill(skills, "method/adr-writing", "How to write ADRs.")
    write_skill(skills, "observability/langfuse", "Langfuse tracing.")
    (skills / "observability" / "langfuse" / "references").mkdir()
    (skills / "skills-lock.json").write_text(
        json.dumps({"version": 1, "skills": {"observability/langfuse": {"source": "langfuse/skills"}}})
    )
    return skills


def test_installed_skills_are_listed_by_category_and_name_with_their_source(skills_dir):
    assert installed_skills(str(skills_dir)) == [
        {"name": "method/adr-writing", "description": "How to write ADRs.", "source": "knowledge pack"},
        {"name": "observability/langfuse", "description": "Langfuse tracing.", "source": "langfuse/skills"},
    ]
    assert installed_skills(None) == []


def test_skill_names_are_cleaned_and_merged_in_order():
    assert clean_skill_names(" stack/kafka/ ") == ["stack/kafka"]
    assert clean_skill_names(["a/b", "", "a/b"]) == ["a/b"]
    assert merge_skills(["method/adr-writing"], ["stack/kafka", "method/adr-writing"]) == [
        "method/adr-writing",
        "stack/kafka",
    ]


@pytest.mark.parametrize("repository_class", [JsonDataRepository, SqliteDataRepository])
def test_projects_keep_their_pinned_skills(tmp_path, repository_class):
    repository = repository_class(str(tmp_path / "data"))

    project = repository.add_project({"name": "Field sales", "skills": ["stack/kafka", "stack/kafka"]})
    assert project["skills"] == ["stack/kafka"]

    repository.update_project(project["id"], {"skills": ["observability/langfuse"]})
    reloaded = repository_class(str(tmp_path / "data"))

    assert pinned_skills(reloaded, project["id"]) == ["observability/langfuse"]
    # Without a project id, the active project's pins apply (adding a project activates it).
    assert pinned_skills(reloaded) == ["observability/langfuse"]


def test_no_project_or_repository_means_no_pins(tmp_path):
    repository = JsonDataRepository(str(tmp_path / "data"))

    assert pinned_skills(repository, "unknown-project") == []
    assert pinned_skills(None) == []


def test_a_prompt_request_has_the_prompts_skills_then_the_projects():
    prompts = MagicMock()
    prompts.render_prompt.return_value = ("rendered", None)
    prompts.produces_json_output.return_value = True
    prompts.get.return_value = MagicMock(metadata={"skills": ["method/adr-writing"]})

    request = build_prompt_request(
        prompts, prompts, "adr-cards", "x", pinned_skills=["stack/kafka", "method/adr-writing"]
    )
    chat = build_prompt_request(prompts, prompts, None, "hi", pinned_skills=["stack/kafka"])

    assert request.skills == ["method/adr-writing", "stack/kafka"]
    assert chat.skills == ["stack/kafka"]  # free chat gets the project's pins too


def api(skills_dir, data_repository=None, chat_manager=None):
    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="test")  # as in the real app
    knowledge_manager = MagicMock()
    knowledge_manager.knowledge_pack_definition.path = str(skills_dir.parent)
    prompts = MagicMock()
    prompts.render_prompt.return_value = ("rendered", None)
    prompts.produces_json_output.return_value = False
    prompts.get.return_value = MagicMock(metadata={"grounded": False, "skills": ["method/adr-writing"]})
    ApiBasics(
        app,
        chat_manager=chat_manager or MagicMock(),
        model_config=MagicMock(),
        prompts_guided=prompts,
        knowledge_manager=knowledge_manager,
        prompts_chat=prompts,
        image_service=MagicMock(),
        config_service=MagicMock(),
        disclaimer_and_guidelines=MagicMock(),
        inspirations_manager=MagicMock(),
        data_repository=data_repository,
    )
    return TestClient(app)


def test_the_skills_endpoint_lists_what_is_installed(skills_dir):
    response = api(skills_dir).get("/api/skills")

    assert response.status_code == 200
    assert [skill["name"] for skill in response.json()["skills"]] == [
        "method/adr-writing",
        "observability/langfuse",
    ]


def test_a_prompt_runs_with_its_skills_and_the_active_projects_pins(tmp_path, skills_dir):
    repository = JsonDataRepository(str(tmp_path / "data"))
    repository.add_project({"name": "Field sales", "skills": ["observability/langfuse"]})
    chat_manager = MagicMock()
    chat = MagicMock()
    chat.run.return_value = iter(["ok"])
    chat_manager.streaming_chat.return_value = ("session-1", chat)

    response = api(skills_dir, repository, chat_manager).post(
        "/api/prompt", json={"userinput": "x", "promptid": "adr-spec"}
    )

    assert response.status_code == 200
    options = chat_manager.streaming_chat.call_args[1]["options"]
    assert options.skills == ["method/adr-writing", "observability/langfuse"]
