# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Waves of a project's open tasks, from their dependencies (Kahn layering).

A task's dependencies name other tasks by WBS code or id. A wave only holds
tasks whose dependencies are done before the run or in an earlier wave, so
every task in a wave can run at the same time."""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

DONE_STATUSES = ("done", "needs_review")  # built already; not run again


@dataclass
class WavePlan:
    waves: List[List[dict]] = field(default_factory=list)  # task dicts, in order
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def task_ids(self) -> List[List[str]]:
        return [[task["id"] for task in wave] for wave in self.waves]


def wbs_code(task: dict) -> str:
    """The task's WBS code: wbsCode, else the code in its title
    (as extractWbsCode in ui/src/app/_local_store.js)."""
    if task.get("wbsCode"):
        return str(task["wbsCode"]).strip()
    title = task.get("title") or ""
    match = re.search(r"WBS\s*([0-9]+(?:\.[0-9]+)*)", title, re.IGNORECASE) or re.match(
        r"^([0-9]+(?:\.[0-9]+)+)", title
    )
    return match.group(1) if match else ""


def refs(task: dict) -> Set[str]:
    """The names a dependency may use for this task."""
    names = {str(task.get("id", "")).strip().lower(), wbs_code(task).lower()}
    return {name for name in names if name}


def label(task: dict) -> str:
    """How errors and the UI name a task: its title, led by its WBS code."""
    code = wbs_code(task)
    title = task.get("title") or task.get("id") or ""
    titled_code = wbs_code({"title": title})  # the code the title itself carries
    return title if not code or titled_code == code else f"{code} {title}"


def is_open(task: dict) -> bool:
    return task.get("status") not in DONE_STATUSES


def dependency_names(task: dict) -> List[str]:
    deps = task.get("dependencies") or []
    return [str(dep).strip() for dep in deps if str(dep).strip()]


def plan_waves(tasks: List[dict], only_ids: Optional[List[str]] = None) -> WavePlan:
    """Plan the open tasks (or only these ids among them) into waves."""
    plan = WavePlan()
    open_tasks = [task for task in tasks if is_open(task)]
    if only_ids is not None:
        wanted = set(only_ids)
        open_tasks = [task for task in open_tasks if task.get("id") in wanted]

    by_ref: Dict[str, dict] = {}
    for task in tasks:
        for name in refs(task):
            by_ref.setdefault(name, task)
    open_ids = {task["id"] for task in open_tasks}

    depends_on: Dict[str, Set[str]] = {task["id"]: set() for task in open_tasks}
    for task in open_tasks:
        for dep in dependency_names(task):
            target = by_ref.get(dep.lower())
            if target is None:
                plan.errors.append(f"{label(task)} depends on unknown task '{dep}'")
            elif target.get("id") == task["id"]:
                continue  # a task naming itself, as the board ignores it
            elif target["id"] in open_ids:
                depends_on[task["id"]].add(target["id"])
            elif is_open(target):
                plan.errors.append(
                    f"{label(task)} depends on {label(target)}, which is not part of this run"
                )
            elif target.get("status") == "needs_review":
                plan.warnings.append(
                    f"{label(task)} depends on {label(target)}, whose pull request may not be merged yet"
                )

    remaining = [task for task in open_tasks]
    placed: Set[str] = set()
    while remaining and not plan.errors:
        wave = [task for task in remaining if depends_on[task["id"]] <= placed]
        if not wave:
            names = ", ".join(label(task) for task in remaining)
            plan.errors.append(f"Dependency cycle among: {names}")
            break
        plan.waves.append(wave)
        placed |= {task["id"] for task in wave}
        remaining = [task for task in remaining if task["id"] not in placed]

    if plan.errors:
        plan.waves = []
    return plan


def dependents_of(tasks: List[dict], failed_ids: Set[str]) -> Set[str]:
    """Ids of the tasks that depend, directly or transitively, on failed_ids."""
    by_ref: Dict[str, str] = {}
    for task in tasks:
        for name in refs(task):
            by_ref.setdefault(name, task["id"])
    blocked = set(failed_ids)
    changed = True
    while changed:
        changed = False
        for task in tasks:
            if task["id"] in blocked:
                continue
            deps = {by_ref.get(dep.lower()) for dep in dependency_names(task)}
            if deps & blocked:
                blocked.add(task["id"])
                changed = True
    return blocked - set(failed_ids)
