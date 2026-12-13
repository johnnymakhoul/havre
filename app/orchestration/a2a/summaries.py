# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Short summaries of a Definition or Delivery run view (the GET run route's
body), shared by the coordinator's in-process tools and the A2A agents."""


def definition_summary(view: dict) -> dict:
    record = view["workflow"]
    stages = [stage for stage in record["stages"] if stage.get("enabled")]
    current = next(
        (stage for stage in stages if stage["status"] not in ("completed", "skipped")),
        None,
    )
    return {
        "workflow": "definition",
        "runId": view["runId"],
        "projectId": record.get("projectId"),
        "stages": [{"key": s["key"], "title": s["title"], "status": s["status"]} for s in stages],
        "currentStage": current["key"] if current and not view["done"] else None,
        "pausedForReview": view["paused"],
        "running": view["running"],
        "done": view["done"],
        "interrupted": view.get("interrupted", False),
        "errored": view.get("errored", False),
        "error": view.get("error"),
        "reviewOn": "Workflow page",
    }


def delivery_summary(view: dict) -> dict:
    waves = []
    for wave in view["waves"]:
        rows = []
        for task in wave:
            outcome = task.get("outcome") or {}
            rows.append(
                {
                    "id": task["id"],
                    "wbsCode": task.get("wbsCode"),
                    "title": task.get("title"),
                    "state": task["state"],
                    "prUrl": outcome.get("pr_url"),
                    "error": outcome.get("error"),
                }
            )
        waves.append(rows)
    return {
        "workflow": "delivery",
        "runId": view["runId"],
        "projectId": view["projectId"],
        "currentWave": view["currentWave"],
        "waves": waves,
        "failed": view["failed"],
        "pausedAtGate": view["paused"],
        "running": view["running"],
        "done": view["done"],
        "interrupted": view.get("interrupted", False),
        "errored": view.get("errored", False),
        "error": view.get("error"),
        "reviewOn": "Tasks page, Deliver in waves panel",
    }
