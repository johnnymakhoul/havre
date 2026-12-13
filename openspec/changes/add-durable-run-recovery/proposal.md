## Why

Definition and Delivery runs are checkpointed, but only runs paused at a review gate survive a server crash or redeploy. A run caught mid-step (a stage generating cards, a wave of sandboxed tasks) is stranded: its page shows it as neither running, paused nor done, the resume route answers 409, and A2A reports it as failed. Delivery steps cost up to an hour of sandbox time each and open GitHub issues, branches and pull requests, so the only workaround today — start a new run — wastes that time and duplicates those side effects.

## What Changes

- Every step of an orchestrated run is checkpointed **synchronously** before the run moves on, so a crash cannot lose a finished step.
- A run that stopped mid-step without an error is reported as **interrupted**; a run whose step raised is reported as **errored** with the error. Run views, the UI and A2A distinguish the two.
- New `POST /api/orchestrator/{definition|delivery}/runs/{run_id}/recover` continues an interrupted or errored run from its last checkpoint. Steps that had already finished (including sibling tasks of a wave) are not run again.
- On startup the server lists interrupted runs. With the new toggle `AGENTS_RECOVER_ON_START` (off by default) it recovers them itself; otherwise they wait for the user.
- A delivery task re-run by recovery is **idempotent**: if its earlier attempt already finished, opened a pull request or created an issue, that outcome / pull request / issue is reused instead of starting a new sandbox or creating duplicates. A user-chosen `retry` at the gate is still a fresh attempt.
- UI: an "Interrupted — Recover" state on the Workflow page and the Deliver-in-waves panel.

No breaking changes. Paused, running and finished runs behave as before.

## Capabilities

### New Capabilities
- `run-recovery`: synchronous checkpointing of orchestrated runs, interrupted vs errored states, the recover route, startup recovery and its toggle, idempotent re-execution of delivery tasks, and how A2A tasks report interrupted runs.

### Modified Capabilities
<!-- None in openspec/specs yet: definition-workflow, delivery-waves and internal-a2a-agents
     are still unarchived changes. Their "Durable, readable runs" requirements are extended,
     not altered, by run-recovery. -->

## Impact

- **Code**: `app/api/orchestrator_runs.py` (`GraphRuns`: durability, run status, recover, startup scan), `app/api/api_delivery.py` and `app/api/api_orchestrator.py` (recover route, view fields), `app/orchestration/checkpointer.py` (listing run ids), `app/orchestration/workflows/delivery/graph.py` and `task_runner.py` (attempt key), `app/llms/code_development_service.py` and `app/llms/github_service.py` (deterministic branch, reuse of issue / PR), `app/orchestration/a2a/runs.py` (interrupted state), `app/config_service.py`, `app/api/api_features.py`, `app/app.py`.
- **UI**: `ui/src/hooks/use_orchestrator_run.js`, `ui/src/hooks/use_definition_run.js`, `ui/src/app/_delivery_run_panel.js`, the Workflow page.
- **Storage**: no schema change; the existing `orchestrator_checkpoints.db` is read to find runs. Synchronous checkpointing adds one SQLite write per step.
- **External systems**: fewer duplicate GitHub issues, branches and PRs after a crash; one extra GitHub API read per recovered task.
- **Dependencies**: none new.
