## Context

See proposal.md for the problem. Today:

- Definition and Delivery graphs, and the Haiven coordinator's chat threads, share one `SqliteSaver` (`orchestrator_checkpoints.db`, `app/orchestration/checkpointer.py`). A run's id is its `thread_id`.
- Every run is advanced by `GraphRuns` (`app/api/orchestrator_runs.py`), whether the HTTP routes, the coordinator's tools (`runs.start`) or the A2A agents start it. `GraphRuns` keeps "is this run being advanced" in an in-memory `_running` set, and `graph.stream` is called without a `durability` argument, so LangGraph 1.2 uses its `"async"` default.
- Run views (`ApiDelivery.run_view`, the Definition equivalent) derive `running` / `paused` / `done` from that set and the checkpoint; anything else falls through and A2A (`a2a/runs.py`) reports it as failed.
- A Delivery task runs `DeliveryTaskRunner.run` → `CodeDevelopmentService.execute_task`, which creates a GitHub issue, a branch named `haiven/issue-N-wbs-…-<timestamp>`, a sandbox, and on success a draft PR, then records the outcome on the task (`task.execution`).

## Goals / Non-Goals

**Goals:**
- One place (`GraphRuns`) owns durability, run status and recovery for both workflows, so the HTTP routes, coordinator and A2A all get it.
- Recovery reuses LangGraph's own resume-from-checkpoint (`graph.stream(None, config)`), which already keeps the pending writes of finished parallel `run_task`s.
- Delivery side effects are safe to repeat within one attempt.

**Non-Goals:**
- Multi-process or multi-host deployments: liveness stays in-process; leases across workers come with a move to Postgres.
- Recovering the coordinator's chat turns (a lost turn is re-asked by the user) or giving the coordinator a recover tool; recovery happens on the run's page or route.
- Re-attaching to a sandbox that outlived the server: its work is abandoned and the attempt reruns (the sandbox times out on its own).
- Making Definition stages cheaper to rerun: a rerun stage repeats its LLM calls; `save_cards` and the workflow record already overwrite.

## Decisions

### D1. `durability="sync"` at the single `graph.stream` call in `GraphRuns._advance`
Every step is checkpointed before the next starts. Steps here take seconds (LLM) to an hour (sandbox), so one synchronous SQLite write per step is negligible. *Alternative:* keep `"async"` — rejected, it can drop exactly the finished step the user paid for. `"exit"` — rejected, loses everything on crash.

### D2. Run status derived from the checkpoint, not stored
`GraphRuns.status(run_id, snapshot)` returns one of `running | paused | done | interrupted | errored`:
- `running`: in `_running`.
- `paused`: `snapshot.interrupts` non-empty.
- `errored`: some `snapshot.tasks[i].error` is set (LangGraph records a raising node's error as a pending write); its message is the run's `error`.
- `interrupted`: `snapshot.next` non-empty, no interrupt, no error.
- `done`: otherwise.

Run views gain `interrupted`, `errored`, `error`, built from this, and keep their existing fields. *Alternative:* write a status field into graph state (via `update_state`) at crash/startup — rejected: a crash can't write it, and a stored flag can go stale where a derived one can't.

### D3. `GraphRuns.recover(run_id)` and a `/recover` route per workflow
Checks status is `interrupted` or `errored` (else 409), `claim`s the run (so concurrent recovers get 409 as today), and advances it with `graph.stream(None, config)` through the existing `_advance`, so SSE events, disconnect behaviour and release are unchanged. The Delivery route passes the run's stored `max_concurrency` as `resume_run` does. *Alternative:* overload the resume route with a `recover` action — rejected: resume validates review actions against a paused interrupt, and its 409 for non-paused runs is specified behaviour.

### D4. Startup scan in `BobaApi.add_endpoints`, after the APIs are built
`checkpointer.run_ids()` reads `SELECT DISTINCT thread_id FROM checkpoints WHERE checkpoint_ns = ''`. The checkpointer is shared, so each `GraphRuns` gets an `owns(values)` predicate (Delivery: has `waves`; Definition: has `stage_keys`) to pick its runs and ignore coordinator threads. For each owned `interrupted` run: log it; if `AGENTS_RECOVER_ON_START` is on (`ConfigService.is_recover_on_start_enabled()`, reported by `/api/features`), `claim` + `start(None)` in the background as the coordinator does. Errored runs are never auto-recovered: an error is likely to repeat. *Alternative:* a separate runs-index table — rejected, the checkpoint table already is the index.

### D5. Delivery attempt key
`sends()` puts `attempt` in each `TaskInput`: 1 + the number of results already recorded for that task in the run's state. Because state is restored from the checkpoint, a recovered `run_task` gets the same attempt number as the one cut off, while a gate `retry` (after the failed result is recorded) gets the next one. The key is `{run_id}:{task_id}:{attempt}`; `run_task` reads `run_id` from its config.

### D6. Idempotent `DeliveryTaskRunner.run(…, attempt_key)`
Before any side effect:
1. If `task.execution.attempt_key == attempt_key` → return the recorded outcome (no sandbox).
2. Branch name is deterministic for delivery runs: `haiven/wbs-<code>-<slug>-<short hash of attempt_key>` (replaces the timestamp, opt-in parameter on `execute_task`; other callers unchanged). Ask GitHub for an open PR with that head (`GitHubService.find_pull_request(head)`); if one exists → record and return success with it.
3. Otherwise record `task.deliveryAttempt = {key, issue}` (issue kept only when the key matches) and run `execute_task` with `attempt_key`, `branch_name`, `existing_issue` and an `on_issue` callback, through which the runner stores a newly created issue (`{number, html_url}`) into `deliveryAttempt` right away; `execute_task` writes `attempt_key` into the execution record with the outcome.

A remote branch left from a cut-off attempt is overwritten by force-pushing the new attempt's commit to it (same attempt, nothing else should be on it). *Alternative:* look up PRs by issue link — rejected, needs search API and is fuzzier than an exact head match.

### D7. A2A mapping
`run_state` checks `interrupted` before the failed fallthrough → `input-required`, message pointing at the run's page ("…was interrupted by a server restart; recover it on the …"). `errored` → `failed` with the error.

## Risks / Trade-offs

- [In-process liveness: a second worker process would see another worker's running run as interrupted] → Single-worker is the current deployment; documented as a non-goal; recover is guarded by `claim` within a process only.
- [Auto-recovery on start relaunches expensive sandbox work after a deploy] → Off by default; only interrupted (not errored) runs; logged per run.
- [Errored-run detection depends on LangGraph recording node errors in pending writes] → Covered by a test that raises in a node and asserts `errored`; pinned langgraph version.
- [Force-push to a half-pushed branch] → Branch is unique to the attempt key, so only that attempt's own work is replaced.
- [Recovered Definition stage repeats LLM calls] → Accepted (seconds, cheap relative to Delivery).
- [Synchronous checkpoint writes on the shared SQLite connection] → One write per step; `SqliteSaver` already serialises access.

## Migration Plan

No data migration. Existing checkpoints are read as-is; runs started before this change get attempt numbers derived from their recorded results, and tasks without `execution.attempt_key` simply never match step 1 of D6. Rollback: revert; interrupted runs go back to being stranded, nothing is corrupted.
