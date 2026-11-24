## Context

See proposal.md for why. Relevant current state:

- **Browser loop.** `ui/src/pages/workflow.js` runs stages via `/api/prompt` (`json: true`, `userContext` = `buildCumulativeContext(stages, idx)` from `ui/src/app/utils/_workflow_engine.js`), parses cards with `extractTopLevelJsonArray`, saves with `saveProjectCards` / `saveProjectWorkflow` (which sync to `/api/projects/{id}/cards` and `/workflow`). Auto-Pilot is a client timer. Follow-up specs are generated only on click, via `/api/prompt/follow-up`.
- **How a prompt runs.** `/api/prompt` → `build_prompt_request(...)` (`app/prompts/prompt_request.py`; rendering, JSON flag, grounding, prompt + project-pinned skills) → `chat_manager.json_chat(...)` → `AgentJSONChat` (agent loop in `app/llms/agent_runner.py`) or legacy `JSONChat` when `AGENT_CHAT_ENABLED` is off. `prompt_request.py` already anticipates "the workflow pipeline" as a second caller.
- **Persistence.** `DataRepository` (SQLite) has `save_cards(project_id, prompt_id, cards)` and `save_workflow(project_id, workflow)`.
- **Libraries.** `langgraph ^1.2` and `deepagents` are installed; `langgraph-checkpoint-sqlite` is not.
- **Conventions.** Constructor injection wired in `app/app.py`; toggles read by `ConfigService` (`is_agent_chat_enabled` pattern); `MOCK_AI` must keep working.

## Goals / Non-Goals

**Goals:**
- Stage output identical to today's for the same brief, context and prompt (parity first, improvements later).
- One small graph driven by the stage list, testable with a fake stage runner and no LLM.
- The existing Workflow page keeps working on server-written data even before its UI is switched over.

**Non-Goals:**
- Parallel stages (`depends_on` fan-out) — Level 3.
- The Haiven orchestrator / A2A exposure — Level 4.
- Moving `stages.yaml` into the knowledge pack.
- Background workers: a run advances only while a client request is streaming it (stages take seconds to a minute; delivery-length runs are Level 3's problem).
- Deleting the browser loop — clean-up after the toggle has been on for a release.

## Decisions

### D1. Package layout: `app/orchestration/`
```
app/orchestration/
  checkpointer.py                 SQLite saver factory
  workflows/definition/
    stages.yaml                   15 stages from _workflow_config.js
    stages.py                     load + validate stages
    context.py                    port of buildCumulativeContext
    cards.py                      port of extractTopLevelJsonArray + parse
    stage_runner.py               StageRunner: generate_cards / generate_spec
    state.py                      DefinitionState
    graph.py                      build_definition_graph(runner, stages, repo, checkpointer)
    workflow_record.py            state → project workflow record (UI shape)
app/api/api_orchestrator.py       routes
```
Matches the target layout in doc 03. *Alternative:* `app/llms/` next to the agent loop — rejected, that package is about chats, and Levels 3–4 add more workflows here.

### D2. A stage runs through the chat manager, not its own model call
`StageRunner.generate_cards` calls `build_prompt_request(prompts_chat, prompts_guided, stage.promptId, user_input, json=True, pinned_skills=pinned_skills(repo, project_id))`, opens a fresh session with `chat_manager.json_chat(model_config, options=ChatOptions(category="definition-workflow", prompt_id, web_search, skills), user_context=context)`, drains `session.run(prompt)` (watching for `[ERROR]` payloads → raise), then reads the answer from the session's last AI message and parses it with the port of `extractTopLevelJsonArray` + `json.loads`. `generate_spec` renders the follow-up exactly as `/api/prompt/follow-up` does (`output_framing` + "REVISED BY ME" cards) and uses `chat_manager.streaming_chat`.
- **Why:** parity for free — agent vs legacy switch, skills, web search, Langfuse traces, token usage logging, `MOCK_AI` — and sessions are persisted, so a stage's chat can later be opened for follow-ups.
- *Alternative:* call `new_chat_model` / `build_agent` directly (doc 03's sketch) — rejected; it duplicates `AgentTurns` and drops the legacy path.
- The runner takes `chat_manager`, `prompts_chat`, `prompts_guided`, `model_config`, `data_repository` in its constructor.
- Each stage's chat turn runs on a fresh thread (empty context variables). Inside a graph node, LangChain's context would make the stage's deep agent a nested subgraph, and the agent loop (`is_top_level`) would keep none of its answer — found in the browser check as "no cards" with a real model.
- The follow-up user input (output framing + "REVISED BY ME" items) moves from `ApiMultiStep` into `prompts/prompt_request.py` as `follow_up_user_input`, used by both the route and the runner, so the two cannot drift.

### D3. Graph: one data-driven loop with `interrupt()`
State: `project_id, brief, auto_pilot, with_specs, stage_keys, index, results (merge reducer: key → {cards, spec, status}), refine, pause_reason`.
Nodes: `run_stage → review → advance → (run_stage | END)`.
- `run_stage`: emits `stage_started`; builds context from `results` of earlier stages; generates cards (and spec if `with_specs`); saves cards; emits `stage_cards` / `stage_spec`. Retries up to 3 attempts inside the node (not LangGraph's `RetryPolicy`, which only retries a node that raises — and this node must not raise). On final failure it does not raise out of the graph: it records `pause_reason="error: …"` and emits `error`, so the user can refine or skip (spec: failure pauses the run).
- `review`: if `auto_pilot` and cards non-empty and no error → `Command(goto="advance")`. Otherwise `interrupt({"stage", "reason"})`; resume value → `approve` → advance; `refine` → `Command(goto="run_stage", update={"refine": instruction})`; `edit` → save cards, update results, advance; `skip` → mark skipped, advance.
- `advance`: marks the stage completed (unless skipped), `index += 1`, END when past the last stage.
- Every node ends by writing the project workflow record (D5).
- Stream with `stream_mode=["custom", "updates"]`; custom events come from `get_stream_writer()`; an `__interrupt__` update becomes the `interrupt` SSE event.
- *Alternative:* 15 hard-coded nodes — rejected, stage selection is per run.

### D4. Checkpointer: separate SQLite file
`SqliteSaver` on `<data dir>/orchestrator_checkpoints.db` (next to the `DataRepository` DB file), opened once at startup with `check_same_thread=False`. Run id = LangGraph `thread_id` (uuid4).
- *Why separate:* checkpoint tables churn and are owned by LangGraph's migrations; keeping them out of the app DB avoids lock contention with `DataRepository`'s connection-per-call and lets the file be deleted without data loss.
- *Alternative:* same DB file — rejected for the above; revisit if deployment needs a single file.
- Tests use `InMemorySaver`, plus one test on a temp SQLite file for the restart scenario.

### D5. Workflow record written by the server, in the UI's shape
`workflow_record.py` maps state → the object `initWorkflowState` creates (`projectId, projectName, initialInput, activeStepIndex, status, autoPilot, stages[{key, sectionKey, title, description, promptId, followUpId, promptType, status, cards, followUpContent, approvedAt, enabled}]`) and adds `runId`. Stages not in `stage_keys` are written with `enabled: false`. Written via `data_repository.save_workflow` after each node. The UI's hook reads the run id from it to reconnect.

### D6. API
`app/api/api_orchestrator.py`, class `ApiOrchestrator(app, graph, stages, data_repository)`:

| Route | Behaviour |
|---|---|
| `GET /api/orchestrator/definition/stages` | stage catalogue |
| `POST /api/orchestrator/definition/runs` | validate (400 on empty brief / unknown stage), new `thread_id`, stream `graph.stream(initial_state, config)`; run id returned in an `X-Run-Id` header, exposed via `Access-Control-Expose-Headers` like `X-Chat-ID` in `streaming_headers` |
| `POST …/runs/{id}/resume` | 404 if no checkpoint; 409 if not paused; 400 on unknown action; stream `graph.stream(Command(resume=decision), config)` |
| `GET …/runs/{id}` | 404 if none; else `{runId, workflow (workflow_record), paused, review (the pending interrupt: stage + reason), running, done}` from `graph.get_state(config)` |

SSE blocks use the existing `event: <type>\ndata: <json>\n\n` shape; `streaming_media_type()` and headers reuse `api_basics` helpers. New `EventType` values are not needed in `chat_events.py` — these events are emitted by the orchestrator API only.

### D7. Toggle
`ConfigService.is_agents_definition_enabled()` reads `AGENTS_DEFINITION`. `app.py` builds the checkpointer only when on and passes it to `BobaApi` as `definition_checkpointer` (else `None`). `BobaApi` owns the prompt lists and model config the runner needs, so when it gets a checkpointer it builds the `StageRunner` and graph and registers `ApiOrchestrator`; with `None` nothing is registered. `/api/features` adds `AGENTS_DEFINITION: bool` (same env-read style and key casing as the existing flags).

### D8. Defaults for the three open choices (recorded assumptions)
- Follow-up specs in the graph: **opt-in per run** (`with_specs`, default false) — matches today.
- Checkpoint storage: **separate file** (D4).
- Delivery order: **backend first, then UI**, in this change (tasks groups 1–6 then 7).

### D9. UI (after backend)
`ui/src/hooks/use_definition_run.js`: `start`, `resume(action, payload)`, `reload(runId)`; consumes SSE via `fetchSSE`; keeps stage state from events; on mount, if the saved workflow has a `runId`, calls `GET` and reconnects. `workflow.js` uses it when `features.AGENTS_DEFINITION` is true; the existing handlers stay for the off path. Review component's approve / refine / edit / skip call `resume`.

## Risks / Trade-offs

- [Card parsing diverges from the browser] → Port `extractTopLevelJsonArray` line for line and test it on fixtures covering prose around the array, fenced code, nested brackets inside strings, and truncated output.
- [Context string diverges] → Test `context.py` against expected strings generated from the JS function for a fixed stage list.
- [Client disconnects mid-stage (page reload)] → Found in the browser check: when the graph ran inside the response generator, a disconnect closed it and lost the stage, leaving the run neither running nor paused. The API now advances the run in a worker thread and the SSE response only relays its events, so the run always reaches its next review; the page reconnects with `GET` and polls while `running`.
- [Server restart mid-stage] → The in-flight stage is lost and the run is left not running and not paused (only a restart while paused resumes cleanly). Recovery (a `continue` action or resuming stalled runs on startup) is not in this change.
- [Two clients resume the same run] → Resume returns 409 unless the checkpoint is paused; a per-run in-process lock guards concurrent resumes.
- [Session memory grows: one chat session per stage run] → Sessions use category `definition-workflow`; same lifecycle as today's `/api/prompt` sessions.
- [Workflow record overwritten by an open legacy page] → When the toggle is on the page uses the hook and stops writing; documented in the UI task.
- [`RetryPolicy` re-runs a partially streamed stage] → Stage output is collected before saving, so retries never save partial cards.

## Migration Plan

1. Ship with `AGENTS_DEFINITION` off — no behaviour change.
2. Turn on locally / in a test environment; compare stage output with the legacy page for a fixed brief.
3. Turn on by default after a release; then remove the browser loop (separate change).
Rollback: unset `AGENTS_DEFINITION`. The checkpoint file can be deleted; project cards and workflow records stay valid for the legacy page.
