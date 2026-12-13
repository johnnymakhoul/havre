## Purpose

Let orchestrated Definition and Delivery runs survive a server crash or redeploy in the middle of a step: no finished work is lost, a stopped run can be continued from where it stopped, and continuing it does not repeat its side effects.

## ADDED Requirements

### Requirement: Every finished step is persisted before the run continues
The system SHALL persist a Definition or Delivery run's state after each step before it starts the next one, so that a server crash at any moment loses at most the step that was in progress. For a Delivery wave, each task whose step has finished SHALL be persisted even while its sibling tasks are still running.

#### Scenario: Crash between steps
- **WHEN** a Definition run finishes a stage and the server is killed before the review starts
- **THEN** after a restart the run's stage results include that stage's cards

#### Scenario: Crash during a wave
- **WHEN** a Delivery wave runs tasks A and B, A finishes, and the server is killed while B is running
- **THEN** after a restart the run records A's outcome and B has no outcome

### Requirement: Interrupted and errored runs are reported distinctly
Reading a run SHALL report, besides whether it is running, paused or done, whether it is `interrupted` (it stopped in the middle of a step that raised no error, as after a crash) or `errored` (a step raised an error, reported as the run's `error` message). A run SHALL be in exactly one of the states running, paused, done, interrupted or errored. A run SHALL NOT be reported as interrupted while this server is advancing it.

#### Scenario: Interrupted after a restart
- **WHEN** the server restarts while a run is in the middle of a step, and a client reads the run
- **THEN** the read reports `interrupted: true`, `running: false`, `paused: false`, `done: false`

#### Scenario: Errored step
- **WHEN** a step of a run raises an error that the workflow does not handle itself, and a client reads the run
- **THEN** the read reports `errored: true` and `error` with the error's message, and `interrupted: false`

#### Scenario: Runs that are not stopped
- **WHEN** a client reads a run that is running, paused or done
- **THEN** the read reports `interrupted: false` and `errored: false`

### Requirement: Recover a stopped run
The system SHALL offer `POST /api/orchestrator/definition/runs/{run_id}/recover` and `POST /api/orchestrator/delivery/runs/{run_id}/recover`, each continuing an interrupted or errored run from its last persisted state and streaming its progress as the resume route does. Steps that had already finished SHALL NOT run again; the step that was in progress or raised SHALL run again. Recovery SHALL answer 404 for an unknown run and 409 for a run that is running, paused or done.

#### Scenario: Recover an interrupted Delivery run
- **WHEN** a wave's task A finished and task B was running when the server crashed, and the client recovers the run
- **THEN** only B runs again, and the run continues to the wave's review as if it had not stopped

#### Scenario: Recover an errored Definition run
- **WHEN** a Definition run errored in a stage, and the client recovers it
- **THEN** that stage runs again and the run continues to its review

#### Scenario: Recover a run that is not stopped
- **WHEN** the client recovers a run that is paused, running or done
- **THEN** the request is rejected with 409 and the run is unchanged

#### Scenario: Concurrent recovery
- **WHEN** two recover requests for the same run arrive together
- **THEN** one streams the run and the other is rejected with 409

### Requirement: Recovery on startup
On startup the system SHALL find every Definition and Delivery run that is interrupted. When the `AGENTS_RECOVER_ON_START` environment variable is `true`, it SHALL recover each of them in the background; otherwise it SHALL leave them interrupted for a user to recover. Errored runs SHALL NOT be recovered on startup. The feature flags response SHALL report whether the toggle is on. Startup SHALL NOT wait for recovered runs to make progress.

#### Scenario: Toggle off
- **WHEN** the server starts with an interrupted run and `AGENTS_RECOVER_ON_START` unset
- **THEN** the run stays interrupted until a client recovers it

#### Scenario: Toggle on
- **WHEN** the server starts with an interrupted run and `AGENTS_RECOVER_ON_START` is `true`
- **THEN** the run is reported as running shortly after startup, and continues as a recovered run

#### Scenario: Errored runs wait for the user
- **WHEN** the server starts with an errored run and `AGENTS_RECOVER_ON_START` is `true`
- **THEN** the run stays errored

### Requirement: Recovered delivery tasks do not repeat their side effects
When recovery runs a Delivery task again, the system SHALL treat it as the same attempt as the one that was cut off: if that attempt already recorded an outcome on the task, the outcome SHALL be reused without starting a sandbox; if it already opened a pull request, that pull request SHALL be reported as the task's pull request instead of a new branch and pull request being created; if it already created a GitHub issue, that issue SHALL be reused. A `retry` chosen at a wave's review SHALL remain a new attempt, with its own branch and pull request.

#### Scenario: Outcome recorded before the crash
- **WHEN** a task finished and its outcome was recorded on the task, the server crashed before the run persisted it, and the run is recovered
- **THEN** the task's outcome is reused and no sandbox is started for it

#### Scenario: Pull request opened before the crash
- **WHEN** a task's attempt opened a pull request, the server crashed before the outcome was recorded, and the run is recovered
- **THEN** the task finishes as succeeded with that pull request, and no second pull request is opened for that attempt

#### Scenario: Crash mid-sandbox
- **WHEN** a task's attempt created an issue but opened no pull request before the crash, and the run is recovered
- **THEN** the task runs again in a new sandbox on the same branch name, linked to the same issue

#### Scenario: Retry at the gate
- **WHEN** the user chooses `retry` for a failed task at a wave's review
- **THEN** the task runs as a new attempt with a new branch and pull request

### Requirement: A2A tasks follow recovery
An A2A task that follows a run SHALL be `input-required` while the run is interrupted, with a message that the run can be recovered on the run's page, and `failed` only while the run is errored, with the error in its message. Once the run is recovered the task SHALL follow it as before.

#### Scenario: Interrupted run seen through A2A
- **WHEN** a client reads an A2A task whose run is interrupted
- **THEN** the task's state is `input-required` and its message names the page where the run can be recovered

#### Scenario: Errored run seen through A2A
- **WHEN** a client reads an A2A task whose run is errored
- **THEN** the task's state is `failed` and its message includes the error

### Requirement: Recovery in the UI
The Workflow page and the Deliver-in-waves panel SHALL show an interrupted or errored run as such, with the error for an errored run, and offer a Recover action that calls the run's recover route and shows its progress as a resumed run does.

#### Scenario: Recover from the page
- **WHEN** the user opens the Deliver-in-waves panel for an interrupted run and chooses Recover
- **THEN** the panel shows the run running and then reaching its next review or finishing

### Requirement: Mock mode
With `MOCK_AI` set, runs SHALL be recoverable, on demand and on startup, without calling any external model or service.

#### Scenario: Mock recovery
- **WHEN** `MOCK_AI` is set and an interrupted Definition run is recovered
- **THEN** it continues to its next review without external calls
