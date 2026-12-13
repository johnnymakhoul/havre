# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What delivery waves need from existing code: the toggle, branching off the
default branch, and task-list updates that survive parallel tasks."""
import threading
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.api_features import ApiFeatures
from config_service import ConfigService
from llms.code_development_service import CodeDevelopmentService
from persistence.sqlite_data_repository import SqliteDataRepository


@pytest.mark.parametrize("env, expected", [({}, False), ({"AGENTS_DELIVERY": "true"}, True)])
def test_delivery_toggle_and_feature_flag(env, expected):
    with patch.dict("os.environ", env, clear=True):
        with patch.object(ConfigService, "_load_yaml", return_value={}):
            config = ConfigService("tests/test_data/test_config.yaml")
            assert config.is_agents_delivery_enabled() is expected
        app = FastAPI()
        ApiFeatures(app)
        assert TestClient(app).get("/api/features").json()["AGENTS_DELIVERY"] is expected


def run_task_with_dependency(base_on_predecessors):
    """execute_task for a task depending on 1.1, whose haiven/ branch exists."""
    strategy = MagicMock(provider_name="mock", **{"is_configured.return_value": True})
    sandbox = strategy.create_sandbox.return_value
    sandbox.sandbox_id = "sb-1"
    commands = []

    def fake_run(cmd, *args, **kwargs):
        commands.append(cmd)
        result = MagicMock(exit_code=0, stdout="", stderr="")
        if "git branch -r" in cmd:
            result.stdout = "  origin/main\n  origin/haiven/wbs-1-1-init-db-2026\n"
        return result

    sandbox.run_command.side_effect = fake_run
    service = CodeDevelopmentService(gemini_api_key="key", sandbox_strategy=strategy)
    with patch("llms.code_development_service.GitHubService") as github:
        github.parse_repo_url.return_value = ("org", "repo")
        github.return_value.create_issue.return_value = {"number": 1, "html_url": "u"}
        github.return_value.create_draft_pr.return_value = {"number": 2, "html_url": "p"}
        service.execute_task(
            wbs_code="1.2",
            title="API",
            dependencies=["1.1"],
            github_config={"repoUrl": "https://github.com/org/repo", "token": "t", "defaultBranch": "main"},
            base_on_predecessors=base_on_predecessors,
        )
    return [cmd for cmd in commands if "git checkout" in cmd and "-b haiven/" in cmd]


def test_tasks_branch_off_a_predecessor_by_default():
    [checkout] = run_task_with_dependency(True)
    assert "git checkout haiven/wbs-1-1-init-db-2026 && git checkout -b" in checkout


def test_delivery_tasks_branch_off_the_default_branch():
    [checkout] = run_task_with_dependency(False)
    assert "haiven/wbs-1-1" not in checkout


def test_parallel_task_updates_are_not_lost(tmp_path):
    repository = SqliteDataRepository(str(tmp_path / "haiven.db"))
    tasks = [{"id": f"t{i}", "wbsCode": f"1.{i}", "title": f"T{i}", "status": "backlog"} for i in range(8)]
    repository.save_tasks(project_id="p1", tasks=tasks)
    service = CodeDevelopmentService(
        gemini_api_key="key", sandbox_strategy=MagicMock(), data_repository=repository
    )

    # Widen the race window between reading and saving the task list.
    original_get = repository.get_tasks

    def slow_get(*args, **kwargs):
        result = original_get(*args, **kwargs)
        threading.Event().wait(0.01)
        return result

    repository.get_tasks = slow_get
    threads = [
        threading.Thread(
            target=service._update_task_in_repo,
            args=("p1", f"t{i}", {"status": "success", "wbs_code": f"1.{i}"}),
        )
        for i in range(4)
    ] + [
        threading.Thread(target=service.set_task_status, args=("p1", f"t{i}", "in_progress"))
        for i in range(4, 8)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    statuses = {t["id"]: t["status"] for t in original_get(project_id="p1")}
    assert [statuses[f"t{i}"] for i in range(4)] == ["needs_review"] * 4
    assert [statuses[f"t{i}"] for i in range(4, 8)] == ["in_progress"] * 4
