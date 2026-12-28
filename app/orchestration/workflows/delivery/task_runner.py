# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""One task of a delivery run: the existing sandbox execution (code, tests,
branch, pull request), started from the project's default branch.

Each attempt of a task in a run has a key (run:task:attempt). A run recovered
after a crash reruns the cut-off attempt under the same key, so the attempt
repeats no side effect: an outcome already recorded for it is reused, a pull
request already open from its branch is reported, and its issue is reused."""
import hashlib
from typing import Callable, Optional

from llms.code_development_service import CodeDevelopmentService

DEFAULT_AGENT_TIMEOUT_SECONDS = 2700  # 45 minutes per coding-agent pass
MIN_SANDBOX_SECONDS = 3600
SANDBOX_MARGIN_SECONDS = 900  # setup, tests and PR around the agent


class DeliveryTaskRunner:
    def __init__(self, dev_service):
        self.dev_service = dev_service

    def run(
        self,
        project_id: str,
        task: dict,
        on_log: Optional[Callable[[str], None]] = None,
        agent_timeout_seconds: int = DEFAULT_AGENT_TIMEOUT_SECONDS,
        attempt_key: Optional[str] = None,
    ) -> dict:
        """Run the task; its outcome. execute_task also records it on the task."""
        if attempt_key:
            return self._run_attempt(project_id, task, on_log, agent_timeout_seconds, attempt_key)
        self.dev_service.set_task_status(project_id, task["id"], "in_progress")
        return outcome_of(self.dev_service.execute_task(**self._task_arguments(
            project_id, task, on_log, agent_timeout_seconds
        )))

    def _run_attempt(self, project_id, task, on_log, agent_timeout_seconds, attempt_key) -> dict:
        def log(line: str):
            on_log and on_log(line)

        task_id = task["id"]
        current = self.dev_service.get_task(project_id, task_id) or task
        execution = current.get("execution") or {}
        if execution.get("attempt_key") == attempt_key:
            log("This attempt already finished before the run stopped; reusing its outcome.")
            return outcome_of_record(execution)

        attempt = current.get("deliveryAttempt") or {}
        issue = attempt.get("issue") if attempt.get("key") == attempt_key else None
        branch = attempt_branch(task, attempt_key)
        pull_request = self.dev_service.find_open_pull_request(project_id, branch)
        if pull_request:
            log(f"This attempt already opened {pull_request.get('html_url')}; reusing it.")
            record = {
                "status": "success",
                "wbs_code": task.get("wbsCode") or task.get("wbs_code", ""),
                "title": task.get("title", ""),
                "feature_branch": branch,
                "base_branch": pull_request.get("base"),
                "issue_url": (issue or {}).get("html_url"),
                "issue_number": (issue or {}).get("number"),
                "pr_url": pull_request.get("html_url"),
                "pr_number": pull_request.get("number"),
                "tests_passed": True,
                "attempt_key": attempt_key,
            }
            self.dev_service.record_execution(project_id, task_id, record)
            return outcome_of_record(record)

        self.dev_service.update_task(
            project_id, task_id, status="in_progress", deliveryAttempt={"key": attempt_key, "issue": issue}
        )

        def on_issue(info: dict):
            self.dev_service.update_task(
                project_id,
                task_id,
                deliveryAttempt={
                    "key": attempt_key,
                    "issue": {"number": info.get("number"), "html_url": info.get("html_url")},
                },
            )

        return outcome_of(self.dev_service.execute_task(
            **self._task_arguments(project_id, task, on_log, agent_timeout_seconds),
            branch_name=branch,
            attempt_key=attempt_key,
            existing_issue=issue,
            on_issue=on_issue,
        ))

    def _task_arguments(self, project_id, task, on_log, agent_timeout_seconds) -> dict:
        return dict(
            wbs_code=task.get("wbsCode") or task.get("wbs_code", ""),
            title=task.get("title", ""),
            task_id=task["id"],
            summary=task.get("summary", ""),
            pbs_ref=task.get("pbsDeliverableRef", ""),
            pdp_ref=task.get("pdpStageRef", ""),
            dependencies=task.get("dependencies", []),
            project_id=project_id,
            on_log=on_log,
            agent_timeout_seconds=agent_timeout_seconds,
            timeout_seconds=max(MIN_SANDBOX_SECONDS, agent_timeout_seconds + SANDBOX_MARGIN_SECONDS),
            # Earlier waves are merged into the default branch at each gate.
            base_on_predecessors=False,
        )


def outcome_of(result: dict) -> dict:
    """A task's outcome from execute_task's result."""
    return {
        "success": bool(result.get("success")),
        "status": result.get("status") or ("success" if result.get("success") else "failed"),
        "pr_url": (result.get("pr_info") or {}).get("html_url"),
        "branch": result.get("feature_branch"),
        "error": result.get("error") or result.get("publish_error"),
    }


def outcome_of_record(record: dict) -> dict:
    """A task's outcome from the execution record stored on the task."""
    success = record.get("status") == "success"
    return {
        "success": success,
        "status": record.get("status") or "failed",
        "pr_url": record.get("pr_url"),
        "branch": record.get("feature_branch"),
        "error": record.get("error") or record.get("publish_error"),
    }


def attempt_branch(task: dict, attempt_key: str) -> str:
    """The attempt's branch: the same name every time the attempt runs."""
    slug = CodeDevelopmentService.slugify
    code = task.get("wbsCode") or task.get("wbs_code")
    clean_wbs = slug(code, max_len=10) if code else "item"
    clean_title = slug(task.get("title", ""), max_len=20)
    digest = hashlib.sha1(attempt_key.encode("utf-8")).hexdigest()[:8]
    return f"haiven/wbs-{clean_wbs}-{clean_title}-{digest}"
