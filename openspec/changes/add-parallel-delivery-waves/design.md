## Context

See proposal.md for why. Current state that shapes the approach:

- `CodeDevelopmentService.execute_task(...)` (`app/llms/code_development_service.py`) runs one task in a sandbox: GitHub issue, feature branch, Pi coding agent, tests, PR. On finish it writes the task's `execution` record and status (`needs_review` on success, `in_progress` on failure) via `_update_task_in_repo`. With dependencies it branches off the **first** remote `haiven/*wbs-<dep>*` branch it finds, else the default branch.
- `execute_wave` picks tasks by `parallelGroup` and runs them in a `ThreadPoolExecutor(max_workers=3)`; `/api/development/execute-wave` is called once per wave from `ui/src/pages/tasks.js`.
- Tasks (`data_repository.get_tasks/save_tasks`): `id`, `wbsCode` (or a code in the title, see `extractWbsCode` in `_local_store.js`), `dependencies` (codes or ids), `status` (`backlog`, `in_progress`, `needs_review`, `done`), `parallelGroup`.
- The definition workflow (Level 2) already has: SQLite checkpointer, `ApiOrchestrator` with a worker-thread run streamer, SSE, run reads, and the UI `useDefinitionRun` hook with reconnect polling.

## Goals / Non-Goals

**Goals:**
- Waves from dependencies, parallel within a wave, human gate between waves.
- Reuse `execute_task` unchanged except for one opt-in flag; reuse the Level 2 run plumbing.
- Testable with a fake task executor and no sandbox.

**Non-Goals:**
- Automatic merging / integration branches (rejected option, see D4).
- Checking that a wave's PRs were actually merged before continuing (the user confirms by continuing).
- Recovering tasks in flight when the server restarts mid-wave (same gap as Level 2: the sandbox run is lost; the run is left stalled).
- Parallel definition stages (`depends_on` in `stages.yaml`) — later, reusing the planner.
- Retiring `execute_wave` / the per-wave button.

## Decisions

### D1. Layout
```
app/orchestration/workflows/delivery/
  planner.py       plan_waves(tasks) -> WavePlan(waves, errors, warnings); pure
  state.py         DeliveryState
  task_runner.py   DeliveryTaskRunner: marks a task started, calls execute_task
  graph.py         build_delivery_graph(runner, data_repository, checkpointer)
app/api/orchestrator_runs.py   GraphRuns: claim/release, snapshot, worker-thread SSE stream
app/api/api_delivery.py        /api/orchestrator/delivery/*
```
`ApiOrchestrator` (definition) is refactored onto `GraphRuns` with no behaviour change (its tests must pass unchanged).

### D2. Planner (Kahn layering)
- Open = status not in {`done`, `needs_review`}. Satisfied refs = refs of `done` and `needs_review` tasks (the latter also produce a warning).
- Refs of a task = lowercased `id` and WBS code (`wbsCode`, else `WBS 1.2` / leading `1.2.3` in the title — same regexes as `extractWbsCode`).
- Each open task's dependencies resolve to open task ids (edges) or satisfied refs; anything else is an "unknown dependency" error. A dependency on itself is ignored, as on the board.
- Layer by in-degree; tasks left over are a cycle error. Within a wave, order follows the task list order (stable, testable).
- Errors → no waves.

### D3. Graph: fan-out with `Send`, fan-in with a reducer, gate with `interrupt`
State: `project_id, max_concurrency, waves (list of lists of task ids), wave_index, results (Annotated[list, operator.add]; one entry per task attempt: {task_id, wave, success, status, pr_url, error}), skipped (list of ids), retry (ids to rerun or None)`.

```
START → plan ─fan_out→ run_task ×N → join ─┬→ gate ─continue→ next_wave ─fan_out→ …
                                            │       ├retry→ fan_out(failed only)
                                            │       └stop → END
                                            └→ END (last wave, no failures)
```
- `plan`: reads tasks, `plan_waves`, keeps only the run's task ids if given. (The API has already refused a plan with errors.)
- `fan_out` (conditional-edge function after `plan`, `next_wave` and `gate`-retry): the wave's task ids minus skipped ones and minus tasks depending on failed/skipped ids (newly skipped ones are recorded by `next_wave` before fanning out, and announced with `task_skipped`). Returns `[Send("run_task", {"project_id", "wave", "task"})…]`, or `"join"` when nothing is runnable.
- `run_task`: emits `task_started`, streams `task_log` via `on_log`, calls the runner; any exception becomes a failed result (never raises, so siblings and the join are unaffected); emits `task_finished`; returns `{"results": [result]}`.
- `join`: the wave's latest result per task. If no failures and no next wave → emit `done`, END. If no failures and nothing ran (all skipped) → `next_wave`. Else → `gate`.
- `gate`: `interrupt({wave, results, pull_requests, failed})`. `continue` → `next_wave` (or END after the last wave, emitting `done`), `retry` → `Command(goto=[Send(...) for failed tasks])`, `stop` → END.
- Concurrency: `config["max_concurrency"] = state.max_concurrency` on each stream call (LangGraph caps concurrent `Send` tasks per superstep).
- *Alternative:* a `ThreadPoolExecutor` inside one node — rejected: no per-task checkpointing, no native streaming per task, and it re-creates `execute_wave`.

### D4. Fan-in of code between waves: pause to merge PRs
The gate lists the wave's PRs; the user reviews and merges them, then continues. Every task in a delivery run branches off the default branch (`execute_task(..., base_on_predecessors=False)`), which then contains all merged earlier waves — this fixes the multi-dependency gap. `base_on_predecessors` defaults to `True`, so the existing endpoints are unchanged.
*Alternative:* auto integration branch per wave — rejected for now (merge conflicts inside the sandbox, PRs to main still pending).

### D5. Task runner
`DeliveryTaskRunner(dev_service, data_repository)`: `start(project_id, task)` sets the task's status to `in_progress` (so the board shows it), then calls `execute_task` with the same field mapping as `execute_wave` plus `base_on_predecessors=False`, and returns a compact result (`success`, `status`, `pr_url` from `pr_info`, `error`). `execute_task` itself records `execution` and the final status on the task.

### D5b. Agent time limit (added after the first real run)
The first real two-task run failed: both Pi agents were still working when `execute_task`'s default `agent_timeout_seconds=900` cut them off. Delivery runs now carry `agent_timeout_seconds` (default 2700, 300–7200) in their state; fan-out passes it in each `Send`, and the runner calls `execute_task(agent_timeout_seconds=…, timeout_seconds=max(3600, limit + 900))`. Runs started earlier fall back to the default on resume. The single-task and per-wave endpoints keep 900.

### D6. API and toggle
- `GraphRuns(graph)` (from `ApiOrchestrator`): `claim/release` (409 on a second concurrent stream), `snapshot` (404 when unknown), `stream(run_id, input, extra_config, to_events)` running the graph in a worker thread and relaying SSE; `to_events` maps custom chunks and interrupts to `(type, data)`.
- `ApiDelivery(app, graph, data_repository)`: `GET /plan`, `POST /runs` (400 on plan errors / no open tasks / bad max), `POST /runs/{id}/resume` (`continue|retry|stop`), `GET /runs/{id}`.
- `ConfigService.is_agents_delivery_enabled()` (`AGENTS_DELIVERY`), `/api/features` flag. `app.py` creates one SQLite checkpointer if either toggle is on and passes it as `definition_checkpointer` and/or `delivery_checkpointer`. `BobaApi` creates one `CodeDevelopmentService` shared by `ApiDevelopment` and the delivery runner.

### D7. UI
- `useOrchestratorRun(route, {onRun, onEvent})`: the generic part of `useDefinitionRun` (start/resume/reconnect/poll/SSE). `useDefinitionRun` becomes a thin wrapper with the same API (its tests must pass unchanged).
- `ui/src/app/_delivery_run_panel.js`: shown on the Tasks page when `featureToggleConfig.AGENTS_DELIVERY`: "Preview waves" (plan with errors/warnings), "Run all waves" (max concurrency), live per-task status and logs, and at a gate the wave's results and PR links with Continue / Retry failed / Stop. Reconnects to the last run id kept in `localStorage` per project. Tasks refresh from the server on each event.

## Risks / Trade-offs

- [Real runs cost sandbox time and create GitHub artefacts] → Preview before run; tests use a fake executor; the end-to-end check on the container uses two small tasks, only with the user's OK.
- [Server restart mid-wave] → In-flight sandbox runs are lost and the run is left stalled (not paused). Documented; recovery is a follow-up.
- [The user continues without merging] → Next-wave tasks branch off a default branch without the dependency code; their tests will likely fail and show at the next gate. The gate text says to merge first.
- [`execute_task` blocking for up to an hour per task in a graph worker thread] → Runs are already off the request thread (`GraphRuns`); the HTTP stream may drop, the page reconnects by polling.
- [Concurrent writes to the task list] → `_update_task_in_repo` reads all tasks and saves them back, so two tasks finishing together can lose one's update (this already affects `execute_wave`). Fix: a lock in `CodeDevelopmentService` around that read-modify-write, and a new `set_task_status(project_id, task_id, status)` under the same lock, which the runner uses to mark a task started.

## Migration Plan

Ship with `AGENTS_DELIVERY` off. Turn it on locally; compare a two-task run with the per-wave button. Rollback: unset the toggle.
