## 1. Toggle and service changes

- [x] 1.1 Add `ConfigService.is_agents_delivery_enabled()` (`AGENTS_DELIVERY`, default false) and the `AGENTS_DELIVERY` flag in `/api/features`; verify with unit tests for unset / true and the features response
- [x] 1.2 Add `base_on_predecessors: bool = True` to `execute_task`; when false, branch off the default branch even if dependency branches exist; verify with a test using a fake sandbox that the checkout command uses the default branch, and that the default path is unchanged
- [x] 1.3 Add a lock around `_update_task_in_repo` and a `set_task_status(project_id, task_id, status)` under the same lock; verify with a test that two concurrent updates to different tasks both persist

## 2. Planner

- [x] 2.1 Implement `plan_waves(tasks)` in `delivery/planner.py` (design D2) returning waves, errors and warnings; verify tests: chain, diamond, independent tasks, satisfied (`done`) dependency, `needs_review` dependency warning, WBS code from title, id references, self-dependency ignored, cycle error, unknown dependency error, stable order within a wave

## 3. Task runner and graph

- [x] 3.1 Implement `DeliveryTaskRunner` (design D5); verify with a fake dev service that it marks the task `in_progress`, maps fields like `execute_wave`, passes `base_on_predecessors=False`, and returns `success`/`status`/`pr_url`/`error`
- [x] 3.2 Implement `DeliveryState` and `build_delivery_graph` with `plan`, `Send` fan-out, `run_task`, `join`, `gate`, `next_wave` (design D3); verify with a fake runner: waves run in order, tasks of a wave overlap (barrier), `max_concurrency` is never exceeded, an exception in one task does not stop its siblings
- [x] 3.3 Implement gate decisions `continue` / `retry` / `stop`, the no-pause end after a clean last wave, and skipping dependents of failed tasks; verify one test per behaviour, including transitive skips and an all-skipped wave
- [x] 3.4 Verify the restart test: pause after wave 1 on a temp SQLite checkpointer, build a new graph on the same file, `continue`, wave 2 runs with wave 1's results intact

## 4. API

- [x] 4.1 Extract `GraphRuns` from `ApiOrchestrator` into `api/orchestrator_runs.py` and move `ApiOrchestrator` onto it; verify `test_api_orchestrator.py` passes unchanged
- [x] 4.2 Implement `ApiDelivery` routes (design D6) with SSE events per the spec; verify with `TestClient` + fake runner: preview, start → events → interrupt, resume `continue` to `done`, `GET` run shape, 400 (plan errors / no open tasks / bad max / unknown action), 404, 409 (not paused, concurrent resume), client disconnect still reaches the gate

## 5. Wiring

- [x] 5.1 Wire in `app.py` / `BobaApi`: one checkpointer when either toggle is on, one shared `CodeDevelopmentService`, `ApiDelivery` registered only with `delivery_checkpointer`; verify a test that `/api/orchestrator/delivery/plan` is 404 off and 200 on, and the definition toggle tests still pass
- [x] 5.2 Run the full backend suite; verify no new failures beyond the 9 known ones

## 6. UI

- [x] 6.1 Extract `useOrchestratorRun` and make `useDefinitionRun` a wrapper; verify existing hook and workflow tests pass unchanged
- [x] 6.2 Add `_delivery_run_panel.js` and mount it on the Tasks page when `AGENTS_DELIVERY` is on (preview, run, per-task status/logs, gate with PR links and Continue / Retry failed / Stop, reconnect); verify vitest with mocked fetch/SSE for preview, start, gate actions and toggle-off (panel absent)
- [x] 6.3 Run the full UI suite; verify all pass

## 7. End-to-end check

- [x] 7.1 Rebuild `haiven-local` with `AGENTS_DELIVERY=true`; verify preview and a run with a fake-free real path only after the user agrees to spend sandbox/GitHub resources (two small dependent tasks), otherwise verify preview + plan errors in the browser and report the run as not exercised for real

## 8. Docs

- [x] 8.1 Mark Level 3 in `docs/orchestrator/03_code_changes_per_level.md` as implemented with the decisions taken here; verify the doc points to this change

## 9. Agent time limit (after the first real run)

- [x] 9.1 Add `agent_timeout_seconds` to the run (state, start request with 400 outside 300–7200, `Send` payload, runner → `execute_task` with sandbox `timeout_seconds = max(3600, limit + 900)`, run view); verify graph, runner and API tests, including the default for a run without the field
- [x] 9.2 Add an "Agent minutes" input to the delivery panel sent as `agent_timeout_seconds`; verify the panel test's start body
- [ ] 9.3 Rebuild `haiven-local` and retry the paused Montage run; verify the retry uses the new limit (log or duration) and report each task's outcome
