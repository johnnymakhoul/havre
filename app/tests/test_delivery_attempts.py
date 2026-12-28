# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Delivery task attempts: each attempt of a task in a run has a key, and a run
recovered after a crash reruns a cut-off attempt without repeating its side
effects (outcome, pull request, issue)."""
import uuid
from unittest.mock import MagicMock, patch

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from llms.code_development_service import CodeDevelopmentService
from llms.github_service import GitHubService
from orchestration.workflows.delivery.graph import build_delivery_graph, initial_state
from orchestration.workflows.delivery.task_runner import DeliveryTaskRunner, attempt_branch
from persistence.sqlite_data_repository import SqliteDataRepository
from tests.test_delivery_graph import FakeRunner, resume, run, task

GITHUB = {"repoUrl": "https://github.com/org/repo", "token": "t", "defaultBranch": "main"}


@pytest.fixture
def repository(tmp_path):
    return SqliteDataRepository(str(tmp_path / "haiven.db"))


# --- attempt numbers ----------------------------------------------------------


def test_a_gate_retry_is_the_next_attempt(repository):
    repository.save_tasks(project_id="p1", tasks=[task("1"), task("2", ["1"])])
    runner = FakeRunner(failing={"t-1"})
    graph = build_delivery_graph(runner, repository, InMemorySaver())
    run_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": run_id}, "max_concurrency": 3}
    run(graph, initial_state("p1"), config)
    runner.failing.clear()
    resume(graph, config, "retry")
    assert runner.attempt_keys == [f"{run_id}:t-1:1", f"{run_id}:t-1:2"]


def test_a_recovered_run_reruns_the_cut_off_attempt_under_its_key(repository, tmp_path):
    from tests.test_run_recovery import HangingRunner, delivery_server, wait_for
    from tests.test_delivery_graph import DIAMOND
    from langgraph.types import Command

    repository.save_tasks(project_id="p1", tasks=DIAMOND)
    path = str(tmp_path / "checkpoints.db")
    hanging = HangingRunner(hanging=("t-3",))
    first, client = delivery_server(repository, path, hanging)
    run_id = client.post("/api/orchestrator/delivery/runs", json={"project_id": "p1"}).headers["X-Run-Id"]
    first.runs.claim(run_id)
    first.runs.start(run_id, Command(resume={"action": "continue"}), {"max_concurrency": 3})
    wait_for(lambda: "t-3" in hanging.started and any(k and k.endswith(":t-2:1") for k in hanging.attempt_keys))
    try:
        runner = FakeRunner()
        _, restarted = delivery_server(repository, path, runner)
        restarted.post(f"/api/orchestrator/delivery/runs/{run_id}/recover")
        assert runner.attempt_keys == [f"{run_id}:t-3:1"]
    finally:
        hanging.release.set()
        wait_for(lambda: not first.runs.is_running(run_id))


def test_attempt_branches_are_stable_per_attempt():
    item = {"id": "t-1", "wbsCode": "1.2", "title": "Build the API"}
    first = attempt_branch(item, "run:t-1:1")
    assert first == attempt_branch(item, "run:t-1:1")
    assert first.startswith("haiven/wbs-1-2-build-the-api-")
    assert first != attempt_branch(item, "run:t-1:2")


# --- GitHub -------------------------------------------------------------------


def test_find_pull_request_matches_the_exact_head():
    service = GitHubService()
    pulls = [
        {"number": 3, "html_url": "p3", "head": {"ref": "haiven/wbs-1-other"}, "base": {"ref": "main"}},
        {"number": 4, "html_url": "p4", "head": {"ref": "haiven/wbs-1-x"}, "base": {"ref": "main"}, "state": "open"},
    ]
    with patch.object(GitHubService, "_make_request", return_value=pulls) as request:
        found = service.find_pull_request("https://github.com/org/repo", "t", "haiven/wbs-1-x")
    assert found["number"] == 4 and found["html_url"] == "p4" and found["base"] == "main"
    endpoint = request.call_args.args[0]
    assert endpoint == "/repos/org/repo/pulls?state=open&head=org%3Ahaiven%2Fwbs-1-x"
    with patch.object(GitHubService, "_make_request", return_value=[]):
        assert service.find_pull_request("org/repo", "t", "haiven/none") is None


# --- execute_task options -----------------------------------------------------


def execute(repository=None, **options):
    """execute_task with a fake sandbox and GitHub; the server-side push and the GitHub mock."""
    strategy = MagicMock(provider_name="mock", **{"is_configured.return_value": True})
    sandbox = strategy.create_sandbox.return_value
    sandbox.sandbox_id = "sb-1"
    sandbox.run_command.return_value = MagicMock(exit_code=0, stdout="", stderr="")
    service = CodeDevelopmentService(gemini_api_key="key", sandbox_strategy=strategy, data_repository=repository)
    with (
        patch("llms.code_development_service.GitHubService") as github,
        patch("llms.code_development_service.publish_branch") as publish,
    ):
        github.parse_repo_url.return_value = ("org", "repo")
        github.return_value.create_issue.return_value = {"number": 1, "html_url": "issue-1"}
        github.return_value.create_draft_pr.return_value = {"number": 2, "html_url": "pr-2"}
        result = service.execute_task(
            wbs_code="1.2", title="API", task_id="t-1", project_id="p1", github_config=GITHUB, **options
        )
    assert not any("git push" in call.args[0] for call in sandbox.run_command.call_args_list)
    return result, publish, github


def test_default_callers_get_a_timestamped_branch_and_a_new_issue():
    result, publish, github = execute()
    assert github.return_value.create_issue.call_count == 1
    assert result["feature_branch"].startswith("haiven/issue-1-wbs-1-2-api-")
    assert publish.call_args.args[4] == result["feature_branch"]
    assert publish.call_args.kwargs["force"] is False


def test_an_attempt_uses_its_branch_reuses_its_issue_and_records_its_key(repository):
    repository.save_tasks(project_id="p1", tasks=[{"id": "t-1", "wbsCode": "1.2", "title": "API"}])
    issue = {"number": 9, "html_url": "issue-9"}
    result, publish, github = execute(
        repository, branch_name="haiven/wbs-1-2-api-abc", attempt_key="r:t-1:1", existing_issue=issue
    )
    github.return_value.create_issue.assert_not_called()
    assert result["feature_branch"] == "haiven/wbs-1-2-api-abc" and result["issue_info"] == issue
    assert publish.call_args.args[4] == "haiven/wbs-1-2-api-abc"
    assert publish.call_args.kwargs["force"] is True
    assert "Closes #9" in github.return_value.create_draft_pr.call_args.kwargs["body"]
    [stored] = repository.get_tasks(project_id="p1")
    assert stored["execution"]["attempt_key"] == "r:t-1:1"
    assert stored["execution"]["issue_number"] == 9


def test_a_created_issue_is_reported():
    seen = []
    execute(branch_name="haiven/b", attempt_key="r:t-1:1", on_issue=seen.append)
    assert seen == [{"number": 1, "html_url": "issue-1"}]


# --- the runner: one scenario per requirement -----------------------------------


def runner_with(repository, task_record, pull_request=None):
    repository.save_tasks(project_id="p1", tasks=[task_record])
    service = CodeDevelopmentService(gemini_api_key="key", sandbox_strategy=MagicMock(), data_repository=repository)
    service.execute_task = MagicMock(
        return_value={"success": True, "status": "success", "pr_info": {"html_url": "pr-new"}, "feature_branch": "b"}
    )
    service.find_open_pull_request = MagicMock(return_value=pull_request)
    return DeliveryTaskRunner(service), service


ITEM = {"id": "t-1", "wbsCode": "1.2", "title": "API", "status": "backlog"}


def test_an_outcome_recorded_before_the_crash_is_reused(repository):
    recorded = {**ITEM, "execution": {"status": "success", "pr_url": "pr-old", "feature_branch": "b-old", "attempt_key": "r:t-1:1"}}
    runner, service = runner_with(repository, recorded)
    outcome = runner.run("p1", ITEM, attempt_key="r:t-1:1")
    assert outcome == {"success": True, "status": "success", "pr_url": "pr-old", "branch": "b-old", "error": None}
    service.execute_task.assert_not_called()
    service.find_open_pull_request.assert_not_called()


def test_an_outcome_of_another_attempt_is_not_reused(repository):
    recorded = {**ITEM, "execution": {"status": "failed", "attempt_key": "r:t-1:1"}}
    runner, service = runner_with(repository, recorded)
    assert runner.run("p1", ITEM, attempt_key="r:t-1:2")["pr_url"] == "pr-new"
    assert service.execute_task.call_count == 1


def test_a_pull_request_opened_before_the_crash_is_reused(repository):
    started = {**ITEM, "deliveryAttempt": {"key": "r:t-1:1", "issue": {"number": 9, "html_url": "issue-9"}}}
    pull_request = {"number": 5, "html_url": "pr-5", "base": "main"}
    runner, service = runner_with(repository, started, pull_request)
    outcome = runner.run("p1", ITEM, attempt_key="r:t-1:1")
    assert outcome["success"] is True and outcome["pr_url"] == "pr-5"
    assert outcome["branch"] == attempt_branch(ITEM, "r:t-1:1")
    service.find_open_pull_request.assert_called_once_with("p1", attempt_branch(ITEM, "r:t-1:1"))
    service.execute_task.assert_not_called()
    [stored] = repository.get_tasks(project_id="p1")
    assert stored["status"] == "needs_review"
    assert stored["execution"]["attempt_key"] == "r:t-1:1" and stored["execution"]["issue_number"] == 9


def test_a_crash_mid_sandbox_reruns_on_the_same_branch_and_issue(repository):
    issue = {"number": 9, "html_url": "issue-9"}
    started = {**ITEM, "deliveryAttempt": {"key": "r:t-1:1", "issue": issue}}
    runner, service = runner_with(repository, started)
    runner.run("p1", ITEM, attempt_key="r:t-1:1")
    kwargs = service.execute_task.call_args.kwargs
    assert kwargs["branch_name"] == attempt_branch(ITEM, "r:t-1:1")
    assert kwargs["existing_issue"] == issue and kwargs["attempt_key"] == "r:t-1:1"


def test_a_new_attempt_records_its_issue_as_it_is_created(repository):
    runner, service = runner_with(repository, ITEM)

    def execute_task(**kwargs):
        assert kwargs["existing_issue"] is None
        [stored] = repository.get_tasks(project_id="p1")
        assert stored["status"] == "in_progress" and stored["deliveryAttempt"]["key"] == "r:t-1:2"
        kwargs["on_issue"]({"number": 11, "html_url": "issue-11"})
        return {"success": False, "status": "failed"}

    service.execute_task = MagicMock(side_effect=execute_task)
    runner.run("p1", ITEM, attempt_key="r:t-1:2")
    [stored] = repository.get_tasks(project_id="p1")
    assert stored["deliveryAttempt"] == {"key": "r:t-1:2", "issue": {"number": 11, "html_url": "issue-11"}}


def test_the_issue_of_another_attempt_is_not_reused(repository):
    started = {**ITEM, "deliveryAttempt": {"key": "r:t-1:1", "issue": {"number": 9}}}
    runner, service = runner_with(repository, started)
    runner.run("p1", ITEM, attempt_key="r:t-1:2")
    assert service.execute_task.call_args.kwargs["existing_issue"] is None
