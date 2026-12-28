# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
import threading

import pytest

from factory.store import (
    ASKING, BUILDING, CREATING, DAY_SECONDS, DONE, DUPLICATE, FAILED, OPEN, QUEUED, REJECTED, WAITING, WATCHED,
    FactoryStore, store_path,
)  # fmt: skip


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def path(tmp_path):
    return store_path(str(tmp_path / "data" / "haiven_data.json"))


@pytest.fixture
def store(path, clock):
    return FactoryStore(path, clock)


def request(**fields):
    return {"state": WAITING, "kind": "bug", "title": "Login fails", "summary": "It fails", **fields}


class Adder:
    last = 0


def add(store, **fields):
    Adder.last += 1
    [request_id] = store.record_evaluation("c1", Adder.last, [request(**fields)])
    return request_id


def opened(store):
    request_id = add(store)
    assert store.change_state(request_id, WAITING, CREATING)
    assert store.change_state(request_id, CREATING, OPEN, issue_number=7, message_id="900")
    return request_id


def build(store, request_id, limit=None):
    return store.change_state(request_id, QUEUED, BUILDING, daily_limit=limit)


def test_everything_survives_reopening_the_file(store, path, clock):
    first = add(store, message_urls=["m1", "m2"], thread_id="55")
    opened(store)
    before = store.newest()
    reopened = FactoryStore(path, clock)
    assert reopened.newest() == before
    assert reopened.get(first)["message_urls"] == ["m1", "m2"]
    assert reopened.covered_until("c1") == store.covered_until("c1")
    assert reopened.used_today(CREATING) == 1


def test_the_file_sits_beside_the_apps_data(path, tmp_path):
    assert path == str(tmp_path / "data" / "agent_ops.db")


def test_an_evaluated_conversation_is_not_recorded_twice(store):
    message = 1_300_000_000_000_000_001
    assert len(store.record_evaluation("t1", message, [request(), request(title="Other")])) == 2
    assert store.record_evaluation("t1", message, [request()]) is None
    assert store.record_evaluation("t1", message - 1, [request()]) is None
    assert store.record_evaluation("t1", message + 1) == []
    assert store.covered_until("t1") == message + 1
    assert store.covered_until("t2") is None
    assert len(store.newest()) == 2


def test_a_conversation_and_its_requests_are_saved_together(store):
    with pytest.raises(ValueError):
        store.record_evaluation("t1", 5, [request(), request(state=DONE)])
    assert store.newest() == [] and store.covered_until("t1") is None


def test_failed_evaluations_are_listed(store):
    store.record_evaluation("t1", 1)
    store.record_evaluation("t1", 2, error="invalid answer")
    assert [(row["last_message_id"], row["error"]) for row in store.failed_evaluations()] == [(2, "invalid answer")]


def test_a_state_changes_only_from_the_expected_one(store):
    request_id = opened(store)
    assert store.change_state(request_id, OPEN, REJECTED)
    assert store.change_state(request_id, OPEN, QUEUED) is False
    assert store.get(request_id)["state"] == REJECTED


@pytest.mark.parametrize("current, new", [(WATCHED, CREATING), (DUPLICATE, QUEUED), (BUILDING, REJECTED), (DONE, QUEUED)])
def test_impossible_changes_are_errors(store, current, new):
    with pytest.raises(ValueError):
        store.change_state("any", current, new)


def test_the_state_cannot_be_changed_as_a_detail(store):
    request_id = add(store)
    with pytest.raises(ValueError):
        store.update(request_id, state=DONE)
    store.update(request_id, error="GitHub is down")
    assert store.get(request_id)["error"] == "GitHub is down" and store.get(request_id)["state"] == WAITING


def test_of_competing_changes_exactly_one_wins(store):
    request_id = opened(store)
    results = race([lambda state=state: store.change_state(request_id, OPEN, state) for state in [QUEUED, REJECTED] * 8])
    assert results.count(True) == 1


def test_competing_builds_do_not_exceed_the_limit(store):
    ids = [opened(store) for _ in range(10)]
    for request_id in ids:
        store.change_state(request_id, OPEN, QUEUED)
    results = race([lambda request_id=request_id: build(store, request_id, 3) for request_id in ids])
    assert results.count(True) == 3 and store.used_today(BUILDING) == 3


def test_a_retried_build_counts_again(store):
    request_id = opened(store)
    store.change_state(request_id, OPEN, QUEUED)
    assert build(store, request_id, 2)
    store.change_state(request_id, BUILDING, FAILED, error="tests failed")
    store.change_state(request_id, FAILED, QUEUED, error=None)
    assert build(store, request_id, 2)
    assert store.used_today(BUILDING) == 2


def test_the_limit_covers_any_24_hours(store, clock):
    start = clock.now
    ids = [add(store) for _ in range(3)]
    assert store.change_state(ids[0], WAITING, CREATING, daily_limit=2)
    clock.now += 3600
    assert store.change_state(ids[1], WAITING, CREATING, daily_limit=2)
    assert store.change_state(ids[2], WAITING, CREATING, daily_limit=2) is False
    assert store.get(ids[2])["state"] == WAITING
    assert store.available_at(CREATING, 2) == start + DAY_SECONDS
    clock.now = start + DAY_SECONDS
    assert store.available_at(CREATING, 2) == clock.now
    assert store.change_state(ids[2], WAITING, CREATING, daily_limit=2)


def test_requests_are_found_by_message_and_listed_in_order(store, clock):
    first = opened(store)
    clock.now += 1
    second = add(store, state=ASKING)
    assert store.by_message("900")["id"] == first and store.by_message("901") is None
    assert [row["id"] for row in store.newest()] == [second, first]
    clock.now += 1
    third = opened(store)
    store.change_state(third, OPEN, QUEUED)
    clock.now += 1
    store.change_state(first, OPEN, QUEUED)
    assert [row["id"] for row in store.in_state(QUEUED)] == [third, first]


def race(actions):
    barrier = threading.Barrier(len(actions))
    results = []

    def run(action):
        barrier.wait()
        results.append(action())

    threads = [threading.Thread(target=run, args=(action,)) for action in actions]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == len(actions)
    return results
