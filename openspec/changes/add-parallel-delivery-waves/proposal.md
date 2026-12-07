## Why

Delivery (building the WBS tasks in sandboxes) is where a project's time goes: each task is a sandboxed coding run of minutes to an hour. Today the user runs one "wave" at a time from the Tasks page; a wave is whatever tasks share a free-text `parallelGroup` label, not what their `dependencies` allow, and a task with several dependencies branches off only one predecessor's branch, so it never sees the others' code. This is Level 3 of the orchestrator roadmap (`docs/orchestrator/03_code_changes_per_level.md`): fan the tasks out in waves computed from their dependencies, fan the results back in, and gate each wave on human review.

## What Changes

- New server-side **delivery workflow**: plans the project's open tasks into waves from their dependencies, runs each wave's tasks in parallel (fan-out, at most N at once, default 3), collects the results (fan-in), and pauses after each wave so the user can review and merge its pull requests before the next wave starts.
- **Wave plan preview** before any sandbox time is spent, reporting cycles and unknown dependencies as errors.
- **Failure handling**: a failed task does not cancel its siblings; at the gate the user can retry the failed tasks, continue (tasks that depend on a failed task are skipped), or stop.
- Tasks in a delivery run build on the project's default branch (which holds the merged earlier waves), instead of on a single predecessor branch.
- Durable, resumable runs (same checkpointing as the definition workflow) and SSE progress with per-task logs.
- New toggle `AGENTS_DELIVERY` (off by default), exposed via `/api/features`. When off, nothing changes; the existing per-wave button stays as the legacy path either way.
- UI: a "Run all waves" panel on the Tasks page when the toggle is on.

No breaking changes.

## Capabilities

### New Capabilities
- `delivery-waves`: server-run, resumable delivery of a project's WBS tasks in dependency waves, with parallel fan-out, fan-in, a review gate per wave, failure handling, plan preview, HTTP/SSE API and toggle.

### Modified Capabilities
<!-- None: definition-workflow is unchanged. -->

## Impact

- **New code**: `app/orchestration/workflows/delivery/` (planner, state, task runner, graph), `app/api/api_delivery.py`, a shared run-streaming helper used by both orchestrator APIs.
- **Enabling points**: `app/config_service.py` (toggle), `app/api/api_features.py`, `app/app.py` and `app/api/boba_api.py` (wiring), `app/llms/code_development_service.py` (`execute_task` gains an opt-in to branch off the default branch; default behaviour unchanged).
- **UI**: `ui/src/pages/tasks.js`, new delivery panel component and hook; the definition hook is generalised without changing its behaviour.
- **External systems**: real runs create sandboxes, GitHub issues, branches and PRs, as the existing wave button does.
- **Dependencies**: none new.
