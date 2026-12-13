## Context

See proposal.md for why. What exists today:

- **Definition** (Level 2) and **Delivery** (Level 3) are LangGraph graphs on one SQLite checkpointer. Each is driven by a `GraphRuns` (`app/api/orchestrator_runs.py`) that claims a run id, advances it in a worker thread and relays its events over SSE. `GraphRuns.stream` is tied to an HTTP response; there is no way to start a run without one.
- Both graphs pause with `interrupt()` for human review: Definition at stages (`definition/graph.py`, `review`), Delivery after each wave (`delivery/graph.py`, `gate`). The review UI is the Workflow page and the "Deliver in waves" panel on the Tasks page.
- **Reconnecting**: the Workflow page finds a project's Definition run through the `runId` in the saved workflow record. The delivery panel keeps its run id in `localStorage` per project, so it cannot yet open a run it did not start.
- **Validation lives in the route handlers**: Delivery's start checks (concurrency 1–10, agent time 300–7200 s, plan errors, no open tasks) and Definition's (brief, known stages) are inline in `api_delivery.py` / `api_orchestrator.py`.
- **Agents**: every Haiven chat is already a Deep Agent (`llms/agent_runner.py`: `build_agent`, `new_chat_model` via litellm, `MockAgentModel` for `MOCK_AI`, knowledge-pack skills mounted read-only at `/skills/`). `llms/agent_tools.py` has `knowledge_search_tool` and `web_search_tool`. Langfuse tracing wraps agent turns.
- `deepagents` is already a dependency.

## Goals / Non-Goals

**Goals:**
- One coordinator per chat thread that plans with `write_todos`, researches through a subagent, and starts and watches Definition and Delivery runs through tools.
- A run started from the chat is indistinguishable from one started on its page.
- Every start goes through a human approval; every review gate stays where it is.

**Non-Goals:**
- Running a workflow inside the coordinator's turn or answering its review gates from the chat.
- Waking the coordinator when a run changes state (no push from runs into the chat; the user asks, or the page shows live run cards).
- A2A, a router over legacy prompts, the standalone Explore agent (Level 1), creating projects from the chat (runs use the given or active project).

## Decisions

### D1. Workflows are start-and-watch tools, not compiled subagents
The roadmap sketch wrapped the Definition and Delivery graphs as subagents (`as_subagent`) behind the `task` tool. Deep Agents subagents are expected to run to completion and return one report. Our graphs run for minutes to hours and pause at their own `interrupt()`s; nested, those interrupts would surface in the coordinator's thread, block the chat turn for the whole run, and put the run in a second checkpoint thread the existing pages cannot see.

Instead the coordinator gets plain tools:

| Tool | Does | Pauses |
|---|---|---|
| `start_definition(brief, project_id?, stage_keys?)` | validates, starts a Definition run in the background, returns `{run_id}` | yes |
| `preview_delivery(project_id?, task_ids?)` | `plan_waves` → waves, errors, warnings | no |
| `start_delivery(project_id?, task_ids?, max_concurrency=3, agent_timeout_seconds?)` | validates (same rules as the route), starts a Delivery run, returns `{run_id}` | yes |
| `run_status(run_id)` | the same views as the `GET .../runs/{id}` routes, trimmed for the model | no |
| `project_tasks(project_id?)` | the project's tasks with status and PR link | no |

A tool is only registered when its workflow's toggle is on. Errors (plan errors, bad arguments) come back as the tool's result text, not exceptions, so the model can explain them.

*Alternative considered*: compiled subagents with the review gates proxied through the chat. Rejected: it duplicates the review UIs and keeps a chat turn open for hours.

### D2. Start a run without an HTTP stream
`GraphRuns` gains `start(run_id, graph_input, extra_config)`: claim, then advance in the same worker thread as `stream` but drain the events instead of relaying them. `stream` and `start` share the worker body. The route handlers and the tools call shared validation functions (`validate_delivery_start`, `validate_definition_start`, moved out of the handlers) so both entry points apply the same rules and messages. The coordinator holds the very `GraphRuns` instances the APIs use, so "already running" checks and `is_running` agree.

### D3. One coordinator, built per request from wired parts
`build_haiven_coordinator(model, tools, research_subagent, checkpointer)` in `app/orchestration/agents/haiven/coordinator.py` calls `create_deep_agent` with:
- the tools of D1, `interrupt_on={"start_definition": True, "start_delivery": True}` (approve / edit / reject);
- one custom subagent `research` (D4);
- the knowledge-pack skills mounted read-only as in `build_agent`;
- the shared SQLite checkpointer, thread id = chat thread id (a `chat-` prefix keeps it apart from run ids).

The model comes from `new_chat_model` with the configured default chat model; `MockAgentModel` under `MOCK_AI` (it never calls tools, so no run starts). The system prompt (`prompt.md` next to the code) says: plan with to-dos for multi-step goals; research before defining when the user asks to compare or explore; preview before starting delivery; never claim a run finished without `run_status`; send the user to the page for review gates.

### D4. Research subagent from existing tools
A dict subagent `{"name": "research", "description": ..., "system_prompt": ..., "tools": [knowledge_search, web_search?], "skills": ["/skills/"]}`. The tools are built with `knowledge_search_tool` / `web_search_tool` against the active knowledge context, exactly as chat turns build them; web search only when it is configured. Custom subagents do not inherit skills, hence the explicit `skills`. No write tools. This gives the coordinator its research specialist without waiting for Level 1; Level 1 can later replace it.

### D5. Chat API (`app/api/api_haiven_chat.py`)
- `POST /api/orchestrator/chat` `{message, thread_id?}` → SSE, header `X-Thread-Id`.
- `POST /api/orchestrator/chat/{thread_id}/resume` `{type: approve|edit|reject, args?, message?}` → SSE. Maps to `Command(resume={"decisions": [...]})`.
- `GET /api/orchestrator/chat/{thread_id}` → messages, todos, runs, pending approval.

The turn runs in a worker thread like `GraphRuns` (one stream per thread, 409 on a second), with `stream_mode=["updates", "messages"]` mapped to events: `todos` (on `write_todos` updates), `step` (tool call / result summaries, research-subagent steps tagged by namespace), `content` (top-level model tokens), `run` (`{workflow, runId, projectId}` after a start tool returns a run id), `approval` (the HITL interrupt's action requests), `end`, `error`. Runs started in a thread are found on read-back by scanning the thread's start-tool results, so no extra store is needed.

*Alternative considered*: reusing `GraphRuns` as is for the chat. Rejected: its event mapping is specific to the workflow graphs' `custom` events; a small sibling class keeps both simple. If they converge, merge later.

### D6. Opening a given run from a link
- Delivery panel: read `?deliveryRun=<id>` on the Tasks page; when present, reconnect to that run (and save it for the project) instead of the one in `localStorage`.
- Workflow page: already reconnects to the project's run from the workflow record; the link only needs to select the project (`?project=<id>`, existing behaviour if present, otherwise switch the active project before navigating).

### D7. Toggle
`ConfigService.is_agents_orchestrator_enabled()` returns true only when `AGENTS_ORCHESTRATOR=true` and at least one workflow toggle is on (startup warning otherwise). `/api/features` reports that value, not the raw variable. The checkpointer is created when any of the three toggles needs it.

### D8. UI
`ui/src/pages/haiven.js` (route `/boba/haiven`), navigation item behind the flag, a `useHaivenChat` hook (SSE parsing shared with `use_orchestrator_run.js` where it fits). Layout: message list with streamed content; side column with the to-do list and run cards (workflow, status from the run's `GET`, link); an approval card with the call's arguments as an editable form (Edit sends `edit` with the changed args).

## Risks / Trade-offs

- [The model starts the wrong workflow or invents arguments] → every start is approved with the arguments visible and editable; tool validation matches the routes; routing evals (task 7.1) catch regressions in the prompt.
- [The model claims progress it has not checked] → the prompt forbids it and `run_status` is cheap; run cards on the page show the real status regardless of the model.
- [Chat history grows with long tool results] → tools return trimmed views (summaries, no logs); Deep Agents' summarisation keeps long threads bounded.
- [Two writers to the same run] → the coordinator only starts runs and reads them; gates are answered on the pages, and `GraphRuns.claim` already serialises advancing a run.
- [Cost of the coordinator model on every message] → only when the toggle is on; traced in Langfuse with a `haiven-coordinator` tag so cost is visible.
- [Background runs started by the tool outlive the process on restart] → same as today's page-started runs: the checkpoint survives, the run is resumed from its page.

## Migration Plan

Additive behind `AGENTS_ORCHESTRATOR` (off). Roll out by turning it on in `haiven-local` with both workflow toggles on; roll back by turning it off. No data migration; chat threads live in the existing checkpoint store.

## Open Questions

- Model choice for the coordinator: the default chat model for now; a separate `ORCHESTRATOR_MODEL` setting can be added later without changing the specs.
