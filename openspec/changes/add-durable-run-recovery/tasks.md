## 1. Durability and run status

- [x] 1.1 Pass `durability="sync"` in `GraphRuns._advance` (design D1); verify a test on a temp SQLite checkpointer where a fake Delivery runner finishes task A, then task B's runner kills the stream (raises `SystemExit`/simulated crash), and a new graph on the same file reads A's result
- [x] 1.2 Add `GraphRuns.status(run_id, snapshot)` returning `running | paused | done | interrupted | errored` plus the error message (design D2); verify unit tests for each state, including an errored state from a node that raises and an interrupted state from a run built fresh on a checkpoint left mid-step
- [x] 1.3 Add `interrupted`, `errored`, `error` to the Delivery and Definition run views from `status`, keeping existing fields; verify `test_api_delivery.py` / `test_api_orchestrator.py` pass and new assertions cover the three fields

## 2. Recover route

- [x] 2.1 Add `GraphRuns.recover(run_id, extra_config)` (claim, 409 unless interrupted/errored, stream with `None` input) (design D3); verify unit tests: recovers an interrupted run, 409 for paused/running/done, 404 unknown, concurrent recover gets 409
- [x] 2.2 Add `POST /api/orchestrator/delivery/runs/{run_id}/recover` (passing stored `max_concurrency`) and `POST /api/orchestrator/definition/runs/{run_id}/recover`; verify with `TestClient`: an interrupted Delivery wave with A finished and B cut off reruns only B and reaches the gate; an errored Definition stage reruns and reaches review

## 3. Startup recovery

- [x] 3.1 Add `run_ids()` to the checkpointer module (distinct root thread ids) and an `owns(values)` predicate per `GraphRuns` (design D4); verify a test that coordinator chat threads are not picked up by either workflow
- [x] 3.2 Add `ConfigService.is_recover_on_start_enabled()` (`AGENTS_RECOVER_ON_START`, default false) and its flag in `/api/features`; verify unit tests for unset / true and the features response
- [x] 3.3 In `app.py`, after the APIs are built, scan owned runs, log interrupted ones, and with the toggle on `claim` + `start(None)` each in the background; errored runs are left alone; verify a test that builds the app on a checkpoint file with one interrupted and one errored run: toggle off → both stay; toggle on → the interrupted one reports running/progresses, the errored one stays errored, and startup does not block

## 4. Idempotent delivery tasks

- [x] 4.1 Add `attempt` to `TaskInput` in `sends()` (1 + recorded results for the task) and pass `attempt_key = run_id:task_id:attempt` from `run_task` to the runner (design D5); verify tests: recovered `run_task` gets the same attempt, gate `retry` gets the next
- [x] 4.2 Add `GitHubService.find_pull_request(repo_url, token, head_branch)` (open PR with that exact head, or None); verify with a mocked `_make_request`
- [x] 4.3 Add opt-in `branch_name`, `attempt_key` and `existing_issue` parameters to `execute_task`: use the given branch, reuse the issue instead of creating one, store the created issue number on `task.deliveryAttempt`, force-push the branch, and write `attempt_key` into the execution record; verify with a fake sandbox/GitHub that default callers are unchanged and the new parameters are honoured
- [x] 4.4 Make `DeliveryTaskRunner.run` idempotent per design D6 (recorded outcome → reuse; open PR on the deterministic branch → succeed with it; else run with branch, key and existing issue); verify one test per scenario of the "Recovered delivery tasks do not repeat their side effects" requirement, asserting no sandbox / no second PR / same issue

## 5. A2A

- [x] 5.1 Map `interrupted` → `input-required` and `errored` → `failed` with the error in `a2a/runs.py` `run_state` (design D7); verify `test_a2a_runs.py` cases for both, and that a recovered run's task returns to `working`

## 6. UI

- [x] 6.1 Extend `useOrchestratorRun` with `interrupted` / `errored` / `error` from the run read and a `recover()` that posts to the recover route and consumes the stream like resume; verify hook tests with a mocked fetch stream
- [x] 6.2 Show the interrupted / errored state and a Recover button on the Deliver-in-waves panel and the Workflow page; verify component tests that the button appears only for those states and calls `recover()`

## 7. Verification

- [ ] 7.1 With `MOCK_AI` set, run a Definition and a Delivery run, kill the server mid-step, restart with and without `AGENTS_RECOVER_ON_START`, and confirm on the pages that the runs are shown interrupted, recover, and reach their next review with no duplicate PRs
- [x] 7.2 Run the full backend suite and the UI suite; verify no new failures beyond the known ones
