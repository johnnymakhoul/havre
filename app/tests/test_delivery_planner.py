# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""plan_waves: tasks layered by their dependencies."""
from orchestration.workflows.delivery.planner import dependents_of, plan_waves, wbs_code


def task(code, deps=(), status="backlog", **extra):
    return {"id": f"t-{code}", "wbsCode": code, "title": f"Task {code}", "status": status, "dependencies": list(deps), **extra}


def ids(plan):
    return plan.task_ids()


def test_chain():
    plan = plan_waves([task("1"), task("2", ["1"]), task("3", ["2"])])
    assert plan.ok and ids(plan) == [["t-1"], ["t-2"], ["t-3"]]


def test_diamond():
    plan = plan_waves([task("1"), task("2", ["1"]), task("3", ["1"]), task("4", ["2", "3"])])
    assert ids(plan) == [["t-1"], ["t-2", "t-3"], ["t-4"]]


def test_independent_tasks_share_the_first_wave_in_list_order():
    plan = plan_waves([task("3"), task("1"), task("2")])
    assert ids(plan) == [["t-3", "t-1", "t-2"]]


def test_done_dependencies_are_satisfied_and_not_run():
    plan = plan_waves([task("1", status="done"), task("2", ["1"])])
    assert ids(plan) == [["t-2"]]
    assert plan.warnings == []


def test_needs_review_dependency_is_a_warning():
    plan = plan_waves([task("1", status="needs_review"), task("2", ["1"])])
    assert ids(plan) == [["t-2"]]
    assert "may not be merged" in plan.warnings[0]


def test_dependencies_match_codes_in_titles_and_ids_case_insensitively():
    tasks = [
        {"id": "A", "title": "WBS 1.1: Database", "status": "backlog"},
        {"id": "B", "title": "1.2.3 API", "status": "backlog", "dependencies": ["1.1"]},
        {"id": "C", "title": "UI", "status": "backlog", "dependencies": ["b"]},
    ]
    assert wbs_code(tasks[0]) == "1.1" and wbs_code(tasks[1]) == "1.2.3"
    assert ids(plan_waves(tasks)) == [["A"], ["B"], ["C"]]


def test_a_task_naming_itself_is_ignored():
    assert ids(plan_waves([task("1", ["1"])])) == [["t-1"]]


def test_cycle_is_an_error_with_no_waves():
    plan = plan_waves([task("1", ["2"]), task("2", ["1"]), task("3")])
    assert not plan.ok and plan.waves == []
    assert "cycle" in plan.errors[0] and "1 Task 1" in plan.errors[0] and "2 Task 2" in plan.errors[0]


def test_unknown_dependency_is_an_error():
    plan = plan_waves([task("1", ["9.9"])])
    assert plan.waves == [] and "unknown task '9.9'" in plan.errors[0]


def test_a_run_limited_to_some_tasks_needs_their_open_dependencies():
    tasks = [task("1"), task("2", ["1"]), task("3")]
    assert ids(plan_waves(tasks, only_ids=["t-3"])) == [["t-3"]]
    plan = plan_waves(tasks, only_ids=["t-2"])
    assert "not part of this run" in plan.errors[0]


def test_dependents_of_failed_tasks_are_found_transitively():
    tasks = [task("1"), task("2", ["1"]), task("3", ["2"]), task("4")]
    assert dependents_of(tasks, {"t-1"}) == {"t-2", "t-3"}


def test_labels_do_not_repeat_a_code_already_in_the_title():
    from orchestration.workflows.delivery.planner import label

    assert label({"id": "a", "wbsCode": "1.1", "title": "WBS 1.1: Database"}) == "WBS 1.1: Database"
    assert label({"id": "b", "wbsCode": "1.2", "title": "API"}) == "1.2 API"
