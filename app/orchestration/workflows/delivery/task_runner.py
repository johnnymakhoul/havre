# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""One task of a delivery run: the existing sandbox execution (code, tests,
branch, pull request), started from the project's default branch."""
from typing import Callable, Optional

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
    ) -> dict:
        """Run the task; its outcome. execute_task also records it on the task."""
        self.dev_service.set_task_status(project_id, task["id"], "in_progress")
        result = self.dev_service.execute_task(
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
        return {
            "success": bool(result.get("success")),
            "status": result.get("status") or ("success" if result.get("success") else "failed"),
            "pr_url": (result.get("pr_info") or {}).get("html_url"),
            "branch": result.get("feature_branch"),
            "error": result.get("error"),
        }
