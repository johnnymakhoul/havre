## Purpose

Give the user one free-text entry point where a coordinator agent plans the work, researches what it needs, and starts and watches the Project Definition and Delivery workflows, while the user approves every run before it starts and keeps every review gate.

## ADDED Requirements

### Requirement: Feature toggle
The coordinator SHALL be available only when the `AGENTS_ORCHESTRATOR` environment variable is `true` and at least one of `AGENTS_DEFINITION` or `AGENTS_DELIVERY` is `true`. When it is not available, the `/api/orchestrator/chat*` routes SHALL NOT exist and nothing else SHALL change. The feature flags response SHALL report `AGENTS_ORCHESTRATOR` as true only when the coordinator is available.

#### Scenario: Toggle off
- **WHEN** `AGENTS_ORCHESTRATOR` is unset or not `true`
- **THEN** requests to `/api/orchestrator/chat` return 404
- **AND** the feature flags report `AGENTS_ORCHESTRATOR` as false

#### Scenario: Toggle on without any workflow
- **WHEN** `AGENTS_ORCHESTRATOR` is `true` and both `AGENTS_DEFINITION` and `AGENTS_DELIVERY` are off
- **THEN** requests to `/api/orchestrator/chat` return 404, the feature flags report `AGENTS_ORCHESTRATOR` as false, and the server logs a warning at startup

#### Scenario: Toggle on
- **WHEN** `AGENTS_ORCHESTRATOR` is `true` and `AGENTS_DEFINITION` or `AGENTS_DELIVERY` is `true`
- **THEN** the chat routes are available and the feature flags report `AGENTS_ORCHESTRATOR` as true

### Requirement: Workflows offered by their toggles
The coordinator SHALL only be able to start and read runs of the workflows whose toggles are on: Project Definition with `AGENTS_DEFINITION`, Delivery with `AGENTS_DELIVERY`. When asked for a workflow that is off, it SHALL tell the user that the workflow is not enabled.

#### Scenario: Only Delivery on
- **WHEN** only `AGENTS_DELIVERY` is on and the user asks the coordinator to define a new project
- **THEN** no Definition run is started and the reply says that project definition is not enabled

### Requirement: Chat turns
The system SHALL accept a user message for a chat thread (a new thread when none is given) and stream the coordinator's turn as server-sent events: plan updates (the to-do list with each item's status), tool steps (name and short summary of the arguments and result, including research-subagent steps), content, a run event whenever the coordinator starts a run, an approval request when the turn pauses, and an end event. The response SHALL carry the thread id in a header. A thread SHALL keep its history so later messages build on earlier ones. An empty message SHALL be rejected with 400. A message on a thread that is waiting for an approval SHALL be rejected with 409.

#### Scenario: New thread
- **WHEN** a client posts `{message}` to `/api/orchestrator/chat`
- **THEN** the response carries `X-Thread-Id` and streams the turn's events ending with an end event

#### Scenario: Follow-up on a thread
- **WHEN** a client posts a second message with the same thread id
- **THEN** the coordinator answers with the earlier messages and tool results in its context

#### Scenario: Empty message
- **WHEN** the message is empty or whitespace
- **THEN** the request is rejected with 400

#### Scenario: Thread waiting for approval
- **WHEN** a client posts a message to a thread whose last turn is waiting for an approval
- **THEN** the request is rejected with 409

### Requirement: Approval before starting a run
Starting a Project Definition run or a Delivery run SHALL always pause the turn and ask the user to approve, edit or reject the call, showing the workflow and its arguments (brief, project, stages; or project, tasks, maximum concurrency, agent time limit). Nothing SHALL start until the user approves. An edit SHALL start the run with the edited arguments. A rejection, with an optional message, SHALL be returned to the coordinator as the call's result, and no run SHALL start. Reading status, previewing a delivery plan and research SHALL NOT pause.

#### Scenario: Approve
- **WHEN** the coordinator calls the start-delivery tool and the user approves
- **THEN** a Delivery run starts and the turn continues with its run id

#### Scenario: Reject with a message
- **WHEN** the user rejects a start-definition call with "use only the first five stages"
- **THEN** no run starts and the coordinator receives the rejection and its message

#### Scenario: Edit
- **WHEN** the user edits a start-delivery call's maximum concurrency from 3 to 1 and approves
- **THEN** the Delivery run starts with a maximum concurrency of 1

#### Scenario: Preview does not pause
- **WHEN** the coordinator previews a project's delivery plan
- **THEN** the turn continues without an approval request

### Requirement: Resume after an approval
The system SHALL resume a thread waiting for an approval with the user's decision (`approve`, `edit` with the edited arguments, or `reject` with an optional message) and stream the rest of the turn. It SHALL reject an unknown decision with 400, a thread that does not exist with 404, a thread that is not waiting with 409, and a second resume while one is streaming with 409.

#### Scenario: Resume
- **WHEN** a client posts `{type: "approve"}` to `/api/orchestrator/chat/{thread_id}/resume` on a waiting thread
- **THEN** the turn continues and streams its remaining events

#### Scenario: Not waiting
- **WHEN** a client resumes a thread that is not waiting for an approval
- **THEN** the request is rejected with 409

### Requirement: Runs started by the coordinator are ordinary runs
A run started from the chat SHALL be the same kind of run as one started from its own page: it SHALL advance on the server without the chat being open, pause at the same review gates, be readable and resumable through the existing Definition and Delivery run routes, and be validated with the same rules (for Delivery, a plan with errors or no open tasks SHALL NOT start, and the coordinator SHALL receive the errors). The chat SHALL NOT answer a run's review gate; the coordinator SHALL point the user to the page that holds it.

#### Scenario: Run visible on its page
- **WHEN** the coordinator starts a Delivery run with id R
- **THEN** `GET /api/orchestrator/delivery/runs/R` returns the run, and the Tasks page opens it from the chat's link

#### Scenario: Run keeps going without the chat
- **WHEN** the user closes the chat page after a Definition run starts
- **THEN** the run reaches its next review gate as it would from the Workflow page

#### Scenario: Delivery plan with errors
- **WHEN** the coordinator tries to start a Delivery run for a project whose plan has a cycle
- **THEN** no run starts and the coordinator receives the plan's errors

### Requirement: Watching runs
The coordinator SHALL be able to read the status of any run it started in the thread: for Definition, the current stage and whether it is paused for review or finished; for Delivery, the current wave, each task's status and pull request link, and whether it is paused at a gate or finished. It SHALL be able to preview a project's delivery plan (waves, errors, warnings) and to read the project's tasks and their statuses.

#### Scenario: Paused delivery run
- **WHEN** the user asks "how is the build going?" while a Delivery run started in the thread is paused after wave 1
- **THEN** the coordinator reports wave 1's task outcomes and pull requests and that the run waits for review on the Tasks page

### Requirement: Research
The coordinator SHALL be able to delegate research to a read-only research subagent that can search the knowledge pack and, when web search is configured, the web, and read the knowledge pack's skills. The research subagent SHALL NOT start or change runs, projects or tasks.

#### Scenario: Research before defining
- **WHEN** the user asks to compare two options before defining a project
- **THEN** the coordinator delegates to the research subagent and answers with its findings before proposing a Definition run

### Requirement: Read a thread back
The system SHALL return a thread's messages, its current to-do list, the runs started in it (workflow, run id, project) and the pending approval if it is waiting, so the chat page can be reloaded. An unknown thread SHALL return 404.

#### Scenario: Reload while waiting
- **WHEN** a client reads a thread that is waiting for an approval
- **THEN** the response includes the messages, the to-do list, the runs and the pending approval

### Requirement: Works without a real model
With `MOCK_AI` on, the chat SHALL complete a turn without calling a real model and without starting any run.

#### Scenario: Mock turn
- **WHEN** `MOCK_AI` is on and a client posts a message
- **THEN** the turn streams content and ends, and no run is started

### Requirement: Chat page
When `AGENTS_ORCHESTRATOR` is reported true, the UI SHALL show a Haiven chat page in the navigation that sends messages, shows the to-do list, tool steps and content as they stream, shows approval requests with Approve, Edit and Reject, shows a card for each run started with a link to the Workflow page or the Tasks page that opens that run, and reloads a thread from the server. When the toggle is off, the page and its navigation item SHALL NOT be shown.

#### Scenario: Approval in the page
- **WHEN** a turn pauses for approval to start a Delivery run
- **THEN** the page shows the run's arguments with Approve, Edit and Reject, and Approve resumes the turn

#### Scenario: Toggle off
- **WHEN** the feature flags report `AGENTS_ORCHESTRATOR` as false
- **THEN** there is no Haiven chat item in the navigation
