## Purpose

Serve Haiven's Research, Project Definition and Delivery agents over the Agent2Agent (A2A) protocol, and let the Haiven coordinator reach them through it. Every agent then has the same contract (card, task, artifact) and can later be moved or replaced without changing the coordinator.

## ADDED Requirements

### Requirement: Feature toggle
The internal A2A agents SHALL be available only when `AGENTS_A2A_INTERNAL` is `true` and the Haiven coordinator is available (`AGENTS_ORCHESTRATOR` on, with `AGENTS_DEFINITION` or `AGENTS_DELIVERY` on). When they are not available:
- the `/a2a/*` routes SHALL NOT exist;
- the coordinator SHALL use its in-process tools exactly as without this change.

The feature flags response SHALL report `AGENTS_A2A_INTERNAL` as true only when the agents are available.

#### Scenario: Toggle off
- **WHEN** `AGENTS_A2A_INTERNAL` is unset or not `true`
- **THEN** requests to `/a2a/delivery/.well-known/agent-card.json` return 404
- **AND** the coordinator offers `start_definition` / `start_delivery` as before

#### Scenario: Toggle on without the coordinator
- **WHEN** `AGENTS_A2A_INTERNAL` is `true` and `AGENTS_ORCHESTRATOR` is off
- **THEN** the `/a2a/*` routes return 404, the feature flags report `AGENTS_A2A_INTERNAL` as false, and the server logs a warning at startup

#### Scenario: Toggle on
- **WHEN** `AGENTS_A2A_INTERNAL`, `AGENTS_ORCHESTRATOR` and `AGENTS_DELIVERY` are `true`
- **THEN** `/a2a/delivery/.well-known/agent-card.json` returns the Delivery agent card and the coordinator reaches Delivery through A2A

### Requirement: Agents and their cards
The system SHALL serve one A2A agent per specialist under `/a2a/<agent>/`, each with an agent card at `/a2a/<agent>/.well-known/agent-card.json` and a JSON-RPC endpoint at `/a2a/<agent>/`:
- `research` is always served when the toggle is on.
- `definition` is served only when `AGENTS_DEFINITION` is on.
- `delivery` is served only when `AGENTS_DELIVERY` is on.

Each card SHALL list the agent's skills, and SHALL tag every skill that starts a run with `starts-run`:

| Agent | Skills | Tagged `starts-run` |
|---|---|---|
| `research` | `research` | none |
| `definition` | `list-stages`, `start-definition` | `start-definition` |
| `delivery` | `preview-delivery`, `start-delivery` | `start-delivery` |

#### Scenario: Card lists skills
- **WHEN** a client fetches `/a2a/definition/.well-known/agent-card.json`
- **THEN** the card names the agent `definition`, gives its JSON-RPC URL, and lists `list-stages` and `start-definition`, with only `start-definition` tagged `starts-run`

#### Scenario: Workflow toggle off
- **WHEN** `AGENTS_DEFINITION` is off and the internal agents are on
- **THEN** `/a2a/definition/*` returns 404 and the coordinator does not offer the `definition` agent

### Requirement: Skill requests
A message to an agent SHALL name one of the agent's skills and carry its arguments as structured data. The arguments are:
- `start-definition`: brief, project, stages.
- `start-delivery`: project, tasks, maximum concurrency, agent time limit.
- `research`: the instruction text.

A missing project SHALL mean the active project.

A read-only skill (`research`, `list-stages`, `preview-delivery`) SHALL answer with a `completed` task whose artifact holds the result. A message that names an unknown skill, or that leaves out a required argument, SHALL get a `rejected` task that says why.

#### Scenario: Preview delivery
- **WHEN** the coordinator sends `preview-delivery` for a project to the `delivery` agent
- **THEN** the task completes with an artifact holding the planned waves, errors and warnings, and nothing starts

#### Scenario: Unknown skill
- **WHEN** a message to the `delivery` agent names the skill `deploy`
- **THEN** the task is `rejected` with a message that names the agent's skills

### Requirement: Start rules enforced by the agent
The `definition` and `delivery` agents SHALL apply the same start rules, with the same messages, as the workflow routes and the in-process coordinator tools. A refused start SHALL end as a `rejected` task whose status message is the rule's message, and no run SHALL start.

#### Scenario: Nothing to deliver
- **WHEN** `start-delivery` is sent for a project with no open tasks
- **THEN** the task is `rejected` with "There are no open tasks to deliver" and no run exists

#### Scenario: Empty brief
- **WHEN** `start-definition` is sent with an empty brief
- **THEN** the task is `rejected` with "A project brief is required"

### Requirement: A task is its run
A started Definition or Delivery run SHALL be represented by one A2A task whose id is the run id. The task's metadata SHALL carry the workflow, the run id and the project id. Reading the task at any time SHALL reflect the run's current state:
- `working` while the run advances;
- `input-required` while the run waits for review on its page, with a status message that names the page (Workflow page or Tasks page);
- `completed` when the run has finished;
- `failed` when the run has failed.

A `completed` or `input-required` task SHALL carry the run summary as an artifact: stage or wave, task outcomes and pull requests. The run SHALL stay an ordinary run of its workflow: it SHALL be visible and reviewable on its page exactly like a run started there. Its review gates SHALL be passed on that page, not over A2A.

#### Scenario: Delivery waits after a wave
- **WHEN** a Delivery run started over A2A finishes its first wave and pauses for review
- **THEN** reading its task returns `input-required`, a message that points to the Tasks page, and an artifact with the wave's task outcomes and pull requests

#### Scenario: Run page link
- **WHEN** a Definition task is started over A2A with task id `T`
- **THEN** `/workflow?definitionRun=T` shows that run

#### Scenario: Reply to a run waiting for review
- **WHEN** a client sends a message to a task that is `input-required` because its run waits for review
- **THEN** the run is not advanced and the task's status message again points to the review page

### Requirement: Unsupported operations
Cancelling a task SHALL be answered with the A2A unsupported-operation error, and the run SHALL keep going. Reading a task id that is not a run of that agent SHALL be answered with the A2A task-not-found error.

#### Scenario: Cancel
- **WHEN** a client cancels a running Delivery task
- **THEN** the response is the unsupported-operation error and the run keeps going

#### Scenario: Unknown task
- **WHEN** a client reads task `nope` from the `definition` agent
- **THEN** the response is the task-not-found error

### Requirement: Access control
The `/a2a/*` routes, the agent card routes included, SHALL require the same authentication as Haiven's other API routes (a signed-in session; requests without one are redirected to sign in). A call the coordinator makes to an agent in the same process SHALL NOT go over HTTP: it runs inside the coordinator's chat turn, which has already passed that authentication.

#### Scenario: Unauthenticated request
- **WHEN** a request without a session fetches `/a2a/delivery/.well-known/agent-card.json`
- **THEN** it is redirected to sign in, as other API routes are

### Requirement: Coordinator over A2A
When the internal A2A agents are available, the coordinator SHALL reach Research, Definition and Delivery only through A2A, using three tools, each taking an agent, a skill and the skill's arguments:
- `ask_agent`: for skills not tagged `starts-run`.
- `start_agent_task`: for skills tagged `starts-run`.
- `agent_task_status`: reads a task by agent and task id.

`ask_agent` SHALL refuse a skill tagged `starts-run` and say to use `start_agent_task`. `start_agent_task` SHALL refuse a skill that is not tagged `starts-run`. The coordinator SHALL offer only the agents that are served. The project-tasks tool SHALL stay as it is.

#### Scenario: Research
- **WHEN** the user asks the coordinator to compare two options
- **THEN** the coordinator calls `ask_agent` with the `research` agent and the turn shows that tool step and its report

#### Scenario: Wrong tool for a start
- **WHEN** the coordinator calls `ask_agent` with the skill `start-delivery`
- **THEN** no message is sent and the tool result says to use `start_agent_task`

### Requirement: Approval and run events unchanged over A2A
A call to `start_agent_task` SHALL always pause the turn for the user's approve / edit / reject, showing the agent, the skill and its arguments. Nothing SHALL be sent to the agent until the user approves. An edit SHALL send the edited arguments, and a rejection SHALL send nothing. When the task is started, the chat SHALL emit the same run event as for an in-process start (workflow, run id, project id), so the run card and its link appear. When the task is rejected, the tool result SHALL carry the rejection message and no run event SHALL be emitted.

#### Scenario: Approve a delivery start
- **WHEN** the coordinator calls `start_agent_task` for `delivery` / `start-delivery` and the user approves
- **THEN** a Delivery run starts, the chat emits a run event with its run id, and the run card links to `/tasks?deliveryRun=<run id>`

#### Scenario: Reject
- **WHEN** the user rejects a `start_agent_task` call
- **THEN** no message is sent to the agent and no run starts

#### Scenario: Start refused by the agent
- **WHEN** the user approves `start-delivery` for a project whose plan has a dependency cycle
- **THEN** the tool result carries the agent's rejection message, no run event is emitted, and the coordinator can explain the problem

### Requirement: Agent location
Each agent SHALL be reached in the same process by default, with no network hop. For each agent, a configured base URL SHALL make the coordinator fetch the agent's card from that URL and send its messages to that URL, whatever URL the card itself names. The coordinator's behavior SHALL NOT depend on where an agent runs.

#### Scenario: Default
- **WHEN** no agent URL is configured
- **THEN** the coordinator's calls to the agents open no network connection

#### Scenario: Configured URL
- **WHEN** the Delivery agent's URL is configured to another base URL
- **THEN** the coordinator fetches that agent's card from that URL and sends its messages there

### Requirement: Works with MOCK_AI
With `MOCK_AI` on, the internal A2A agents and the coordinator's A2A tools SHALL work with no real LLM calls. Research SHALL answer from the mock model.

#### Scenario: Mock research
- **WHEN** `MOCK_AI` is on and the coordinator asks the `research` agent a question
- **THEN** the task completes with a mock report and no LLM provider is called
