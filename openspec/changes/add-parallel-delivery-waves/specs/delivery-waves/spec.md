## Purpose

Deliver a project's WBS tasks on the server in waves computed from their dependencies: each wave's tasks run in parallel, their results are gathered, and the user reviews and merges a wave's work before the next wave starts.

## ADDED Requirements

### Requirement: Feature toggle
The delivery workflow SHALL be available only when the `AGENTS_DELIVERY` environment variable is `true`. When it is off, the `/api/orchestrator/delivery/*` routes SHALL NOT exist and existing task execution SHALL behave as before. The feature flags response SHALL report whether the toggle is on.

#### Scenario: Toggle off
- **WHEN** `AGENTS_DELIVERY` is unset or not `true`
- **THEN** requests to `/api/orchestrator/delivery/plan` return 404
- **AND** the feature flags report `AGENTS_DELIVERY` as false

#### Scenario: Toggle on
- **WHEN** `AGENTS_DELIVERY` is `true`
- **THEN** the delivery routes are available and the feature flags report `AGENTS_DELIVERY` as true

### Requirement: Wave planning
The system SHALL plan a project's open tasks (status other than `done` and `needs_review`) into ordered waves such that every task's dependencies are either satisfied before the run (a task with status `done` or `needs_review`) or in an earlier wave. A dependency SHALL match a task by its WBS code or its id, case-insensitively, where the WBS code is the task's `wbsCode` or, when absent, the code at the start of its title. A task SHALL be placed in the earliest wave its dependencies allow. A dependency on a task in `needs_review` SHALL be reported as a warning (its pull request may not be merged yet). Cycles and dependencies that match no task SHALL be reported as errors naming the tasks involved.

#### Scenario: Chain
- **WHEN** open tasks A, B (depends on A) and C (depends on B) are planned
- **THEN** the plan is three waves: [A], [B], [C]

#### Scenario: Diamond
- **WHEN** open tasks A, B (depends on A), C (depends on A) and D (depends on B and C) are planned
- **THEN** the plan is [A], [B, C], [D]

#### Scenario: Satisfied dependency
- **WHEN** open task B depends on task A whose status is `done`
- **THEN** B is in the first wave

#### Scenario: Run limited to some tasks
- **WHEN** a run is limited to task B, and B depends on open task A that is not in the run
- **THEN** the plan reports an error that A is not part of the run and contains no waves

#### Scenario: Cycle or unknown dependency
- **WHEN** open tasks depend on each other in a cycle, or a task depends on a code no task has
- **THEN** the plan reports an error naming those tasks and contains no waves

### Requirement: Plan preview
The system SHALL return the wave plan for a project, with each wave's tasks (id, WBS code, title, dependencies) and the plan's errors and warnings, without starting anything.

#### Scenario: Preview
- **WHEN** a client requests `GET /api/orchestrator/delivery/plan?project_id=P`
- **THEN** the response lists P's waves, errors and warnings, and no sandbox is started

### Requirement: Start a run
The system SHALL start a delivery run for a project (default: the active project), optionally limited to given task ids, with a maximum number of tasks running at once (default 3, between 1 and 10). It SHALL refuse to start when the plan has errors or no open tasks. The response SHALL carry the run id in a header and stream the run's progress as server-sent events.

#### Scenario: Valid start
- **WHEN** a client posts `{project_id}` to `/api/orchestrator/delivery/runs` and the plan has no errors
- **THEN** the response carries `X-Run-Id` and streams progress events

#### Scenario: Plan with errors
- **WHEN** the plan has a cycle or an unknown dependency
- **THEN** the request is rejected with 400 listing the errors and no run is created

#### Scenario: Nothing to run
- **WHEN** the project has no open tasks
- **THEN** the request is rejected with 400

### Requirement: Agent time limit per run
A delivery run SHALL take an agent time limit in seconds (default 2700, between 300 and 7200) that bounds each coding-agent pass of each task, and SHALL keep each task's sandbox alive at least that long plus 15 minutes, and never less than one hour. A run started before this option existed SHALL use the default when resumed.

#### Scenario: Default limit
- **WHEN** a run is started without an agent time limit
- **THEN** each task's coding agent may run for up to 45 minutes

#### Scenario: Out of range
- **WHEN** a run is started with an agent time limit below 300 or above 7200 seconds
- **THEN** the request is rejected with 400

### Requirement: Parallel fan-out within a wave
The system SHALL run all runnable tasks of the current wave concurrently, never more than the run's maximum at once, each with the existing task execution (sandbox, tests, branch and pull request). A task SHALL be marked `in_progress` when it starts. Each task in a delivery run SHALL branch off the project's default branch.

#### Scenario: Tasks overlap
- **WHEN** a wave has three tasks and the maximum is 3
- **THEN** the three tasks run at the same time

#### Scenario: Concurrency limit
- **WHEN** a wave has five tasks and the maximum is 2
- **THEN** no more than two tasks run at any moment and all five run

#### Scenario: Default branch
- **WHEN** a task in a delivery run has dependencies
- **THEN** its feature branch is created from the default branch, not from a predecessor's branch

### Requirement: Fan-in and failure isolation
The system SHALL wait for every task of a wave to finish before deciding what comes next, and SHALL record each task's outcome (success, status, pull request, error). A task that fails or raises SHALL NOT stop its siblings.

#### Scenario: One failure
- **WHEN** one task of a three-task wave fails
- **THEN** the other two tasks still finish and their results are recorded

### Requirement: Wave review gate
After a wave, the system SHALL pause the run for review when another wave follows or any task of the wave failed, reporting the wave's results and pull requests. A decision SHALL be one of: `continue` (go to the next wave, or finish after the last), `retry` (rerun only the wave's failed tasks, then review again), or `stop` (end the run). When the last wave finishes with no failures, the run SHALL end without pausing. Waiting runs SHALL use no sandbox time.

#### Scenario: Pause between waves
- **WHEN** wave 1 of a two-wave run finishes
- **THEN** the stream emits an `interrupt` event with wave 1's results and pull requests, and the run waits

#### Scenario: Retry failed tasks
- **WHEN** the client resumes with `retry` after a wave with one failed task
- **THEN** only that task runs again and the run pauses again after it

#### Scenario: Last wave succeeds
- **WHEN** the last wave finishes with no failures
- **THEN** the run ends with a `done` event and no `interrupt`

#### Scenario: Stop
- **WHEN** the client resumes with `stop`
- **THEN** the run ends and no further task runs

#### Scenario: Invalid decision
- **WHEN** a resume names an unknown action, or the run is not paused
- **THEN** the request is rejected with 400 or 409 respectively and the run is unchanged

### Requirement: Dependents of failed tasks are skipped
When the user continues past a wave with failed tasks, the system SHALL skip every later task that depends, directly or transitively, on a failed or skipped task, and report it as skipped.

#### Scenario: Skip dependents
- **WHEN** task A fails in wave 1, B (depends on A) and C (independent) are in wave 2, and the user continues
- **THEN** wave 2 runs C only and reports B as skipped

### Requirement: Durable, readable runs
The system SHALL persist each delivery run's state after every step so that it can be read back with `GET /api/orchestrator/delivery/runs/{run_id}` and resumed after a page reload or a server restart while paused. The read SHALL return the waves with each task's latest outcome, the current wave, whether the run is paused and why, whether it is running, and whether it is finished. A run SHALL keep going to its next pause when the client that started or resumed it disconnects.

#### Scenario: Read a paused run
- **WHEN** a client reads a run paused after wave 1
- **THEN** the response shows wave 1's task outcomes and the run as paused

#### Scenario: Unknown run
- **WHEN** a client reads or resumes an unknown run id
- **THEN** the response is 404

#### Scenario: Client disconnects
- **WHEN** the client that started a run disconnects while a wave is running
- **THEN** the wave finishes and the run pauses at its gate

### Requirement: Progress events
The run stream SHALL emit `event: <type>` / `data: <json>` blocks of the types `wave_started` (wave number, task ids), `task_started` (task id), `task_log` (task id, line), `task_finished` (task id, outcome), `task_skipped` (task id, reason), `interrupt` (wave number, results, pull requests, failed task ids), `done` and `error`.

#### Scenario: Event order for a one-task wave
- **WHEN** a one-wave run with one successful task is started
- **THEN** the stream emits `wave_started`, `task_started`, zero or more `task_log`, `task_finished`, then `done`
