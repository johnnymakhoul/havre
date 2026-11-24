## Purpose

Run a project's sequential Project Definition workflow on the server: stage by stage from a brief, with human review gates, Auto-Pilot, and runs that survive reloads and restarts.

## ADDED Requirements

### Requirement: Feature toggle
The definition workflow SHALL be available only when the `AGENTS_DEFINITION` environment variable is `true`. When it is off, the `/api/orchestrator/definition/*` routes SHALL NOT exist and the existing browser-driven workflow SHALL behave as before. The feature flags response SHALL report whether the toggle is on.

#### Scenario: Toggle off
- **WHEN** `AGENTS_DEFINITION` is unset or not `true`
- **THEN** requests to `/api/orchestrator/definition/stages` return 404
- **AND** the feature flags report the definition workflow as disabled

#### Scenario: Toggle on
- **WHEN** `AGENTS_DEFINITION` is `true`
- **THEN** the definition workflow routes are available
- **AND** the feature flags report the definition workflow as enabled

### Requirement: Stage catalogue
The system SHALL expose the ordered list of definition stages, each with its key, section key, title, description, cards prompt id and follow-up prompt id, matching the 15 stages the Workflow page uses today and in the same order.

#### Scenario: List stages
- **WHEN** a client requests `GET /api/orchestrator/definition/stages`
- **THEN** the response lists the 15 stages in order from `project-objectives` to `wbs`, each with its prompt ids

### Requirement: Start a run
The system SHALL start a run from a project id, a non-empty brief, an ordered subset of stage keys, and an Auto-Pilot flag, and SHALL return a run id that identifies the run for later reads and resumes. The response SHALL stream the run's progress as server-sent events.

#### Scenario: Valid start
- **WHEN** a client posts `{project_id, brief, stage_keys, auto_pilot}` to `/api/orchestrator/definition/runs`
- **THEN** the response carries the run id in a header and streams progress events

#### Scenario: Empty brief
- **WHEN** the brief is empty or only whitespace
- **THEN** the request is rejected with a 400 error and no run is created

#### Scenario: Unknown stage
- **WHEN** `stage_keys` contains a key that is not in the stage catalogue
- **THEN** the request is rejected with a 400 error naming the unknown key

### Requirement: Sequential stage execution
The system SHALL run the selected stages one at a time, in the workflow's stage order (the catalogue order), whatever order the keys were given in. Each stage SHALL run its cards prompt with the brief as user input (plus the refinement instruction, when one was given) and SHALL receive as context the cards and specifications of the earlier stages of the run, formatted as the Workflow page formats its cumulative context today. The stage SHALL run with the same prompt rendering, skills (prompt and project-pinned), web grounding and agent settings as the same prompt sent to `/api/prompt` with JSON output.

#### Scenario: Order and context
- **WHEN** a run with stages A then B is approved through stage A
- **THEN** stage B runs after A and its context contains A's cards

#### Scenario: Refinement input
- **WHEN** a stage is rerun with the instruction "focus on mobile"
- **THEN** the stage's user input is the brief followed by `Refinement Request: focus on mobile`

### Requirement: Cards are saved to the project
When a stage produces cards, the system SHALL save them as the project's cards for that stage's prompt, and SHALL update the project's workflow record (stage statuses, cards, active stage, overall status, brief, Auto-Pilot flag) in the shape the Workflow page reads.

#### Scenario: Cards visible to existing screens
- **WHEN** a stage finishes with cards
- **THEN** reading the project's cards for that stage's prompt id returns them
- **AND** reading the project's workflow shows that stage with its cards and `in-review` (or `completed` on Auto-Pilot) status

### Requirement: Review gate
Unless Auto-Pilot is on, the system SHALL pause the run after each stage and wait for a review decision. A decision SHALL be one of: `approve` (mark the stage completed and continue), `refine` with an instruction (rerun the same stage), `edit` with cards (replace the stage's cards, save them, then continue), or `skip` (mark the stage skipped and continue). Paused runs SHALL consume no model calls while waiting.

#### Scenario: Pause after a stage
- **WHEN** a stage finishes and Auto-Pilot is off
- **THEN** the stream emits an `interrupt` event naming the stage and ends, and the run waits

#### Scenario: Approve
- **WHEN** the client resumes a paused run with `approve`
- **THEN** the stage is marked completed and the next stage starts

#### Scenario: Refine
- **WHEN** the client resumes with `refine` and an instruction
- **THEN** the same stage runs again with that instruction and the run pauses again after it

#### Scenario: Edit
- **WHEN** the client resumes with `edit` and a list of cards
- **THEN** those cards replace the stage's cards in the run and the project, and the next stage starts

#### Scenario: Invalid decision
- **WHEN** the client resumes a run that is not paused, or with an unknown action
- **THEN** the request is rejected with a 4xx error and the run is unchanged

### Requirement: Auto-Pilot
When Auto-Pilot is on, the system SHALL continue to the next stage without pausing, as long as each stage produces at least one card. If a stage produces no cards or fails after retries, the system SHALL pause the run for review regardless of Auto-Pilot.

#### Scenario: Run straight through
- **WHEN** a run is started with Auto-Pilot and every stage returns cards
- **THEN** all stages run without an `interrupt` event and the run ends with a `done` event

#### Scenario: Empty stage pauses Auto-Pilot
- **WHEN** a stage on Auto-Pilot returns no cards
- **THEN** the run pauses with an `interrupt` event that says the stage produced no cards

### Requirement: Optional follow-up specification
When a run is started with follow-up specifications enabled, the system SHALL, after a stage's cards, generate the stage's follow-up specification from its follow-up prompt, the brief, the cards and the cumulative context, and include it in that stage's result and in later stages' context. It SHALL be disabled by default.

#### Scenario: Default run
- **WHEN** a run is started without enabling follow-up specifications
- **THEN** no follow-up prompt is run

#### Scenario: Specs enabled
- **WHEN** a run is started with follow-up specifications enabled
- **THEN** each stage's result includes its specification text

### Requirement: Durable, readable runs
The system SHALL persist each run's state after every step so that the run can be read back with `GET /api/orchestrator/definition/runs/{run_id}` and resumed after a page reload or a server restart. The read SHALL return the run's stages with their status and cards, the current stage, whether it is paused and why, and whether it is finished.

#### Scenario: Read a paused run
- **WHEN** a client reads a run that is paused at stage B
- **THEN** the response shows stages before B as completed, B with its cards, and the run as paused at B

#### Scenario: Resume after restart
- **WHEN** the server restarts while a run is paused and the client then resumes it with `approve`
- **THEN** the run continues from the next stage with the earlier stages' results intact

#### Scenario: Unknown run
- **WHEN** a client reads or resumes a run id that does not exist
- **THEN** the response is 404

### Requirement: Progress events
The run stream SHALL emit events, in the existing `event: <type>` / `data: <json>` SSE block format, of the types `stage_started` (stage key), `stage_cards` (stage key and cards), `stage_spec` (stage key and text, when specs are on), `interrupt` (stage key and reason), `done` (run finished) and `error` (message). A stage that fails SHALL be retried before an `error` is reported.

#### Scenario: Event sequence for one stage
- **WHEN** a single-stage run without Auto-Pilot is started and the stage succeeds
- **THEN** the stream emits `stage_started`, then `stage_cards`, then `interrupt`, in that order

#### Scenario: Failure after retries
- **WHEN** a stage's model call fails on every retry
- **THEN** the stream emits an `error` event and the run is paused at that stage so it can be retried with `refine` or skipped

### Requirement: Works without a real model
With `MOCK_AI` set, runs SHALL start, run their stages, pause and resume without calling any external model.

#### Scenario: Mock mode
- **WHEN** `MOCK_AI` is set and a run is started
- **THEN** stages run against the mock model and no external call is made
