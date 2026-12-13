## Context

See proposal.md for the motivation, and specs/internal-a2a-agents/spec.md for the requirements. Today:

- **The coordinator** (`orchestration/agents/haiven/coordinator.py`) is a deep agent. It has a `research` subagent built per turn from `TurnContext`, the knowledge base, web search and pinned skills. Its tools come from `coordinator_tools()`: `start_definition`, `definition_stages`, `preview_delivery`, `start_delivery`, `run_status` and `project_tasks`. `interrupt_on` covers `START_TOOLS`.
- **Starting a run** means a call to `GraphRuns.claim(run_id)` and then `GraphRuns.start(run_id, state, config)`. The run advances in its own worker thread and pauses at its review gates. `read_run(run_id)` returns the run's view, which `definition_summary` / `delivery_summary` condense. There is no cancel.
- **Start rules** live in `orchestration/workflows/start_rules.py` and raise `StartError`.
- **The chat API** (`api/api_haiven_chat.py`) emits a run event when a tool named in `START_TOOLS` returns JSON with `runId` (`started_run`).
- **Authentication** is the `check_authentication` middleware in `server.py`: a session, or an API key when that is enabled.

## Goals / Non-Goals

**Goals:**
- Every specialist is called through A2A. The coordinator no longer holds references to `GraphRuns`.
- What the user sees in `/haiven` stays the same: approvals, run cards, links and review gates.
- The default deployment has no extra network hop. Moving an agent elsewhere is configuration only.

**Non-Goals:**
- Streaming subagent steps live into the chat over A2A. Research arrives as one report.
- Push notifications, and A2A `message/stream` from the coordinator. It reads tasks with `tasks/get`.
- A persistent A2A task store. Run state already persists in the checkpointer.
- Passing review gates over A2A.

## Decisions

### 1. One A2A app per agent, mounted in the existing FastAPI app
`api/api_a2a.py` builds each agent's A2A application:
- an `AgentCard`;
- a `DefaultRequestHandler` with the agent's `AgentExecutor` and task store.

It mounts each one at `/a2a/<agent>` and is registered from `BobaApi.add_endpoints` next to `ApiHaivenChat`. Because the apps are mounted under the main app, `check_authentication` already covers them.

*Alternatives:*
- One A2A app with a skill router. Rejected, because it would blur the per-agent cards that make moving one agent possible.
- Separate processes now. Rejected as out of scope; the registry makes that a later step.

### 2. Task id = run id, with a run-backed task store
`definition` and `delivery` use `RunTaskStore`, an implementation of the SDK's `TaskStore`:
- `save` keeps the SDK's own task record, which holds history and the initial status, in memory.
- `get` rebuilds the status and artifact from `read_run(task_id)` whenever the run exists.

The executor starts the run with `run_id = context.task_id`. It publishes `working` with metadata `{workflow, runId, projectId}`, then returns. The run keeps advancing in its `GraphRuns` thread, and every later `tasks/get` reads its live state.

The mapping from run view to task is one function per workflow, `task_state(view)`:

| Run view | Task state |
|---|---|
| paused / waiting for review | `input-required` |
| done | `completed` |
| failed | `failed` |
| otherwise | `working` |

The artifact is a `DataPart` with `definition_summary` / `delivery_summary`. These move from `tools.py` to a shared module (`orchestration/a2a/summaries.py`), and `tools.py` re-imports them.

*Alternatives:*
- Keep `execute` open and stream updates until the run ends. Rejected: Delivery can run for hours, and the SDK's event queue would hold a worker for that long.
- Mirror run state into an `InMemoryTaskStore` from a watcher thread. Rejected: two copies of state, and lost after a restart.

### 3. Executors wrap what exists, and the start rules stay the single source
- **`DefinitionExecutor` and `DeliveryExecutor`.** Each reads the skill and its arguments from the message's `DataPart` (`{"skill": ..., "args": {...}}`). A `TextPart` alone is accepted for `research`. Each calls `definition_start` / `delivery_start`, turns a `StartError` into `TaskUpdater.reject(message)`, and calls `GraphRuns.claim` / `start`. They take the same `DefinitionAccess` / `DeliveryAccess` objects as today, so `BobaApi` wiring stays in one place.
- **`ResearchExecutor`.** It builds the research subagent's deep agent for one request, by moving `research_subagent()` behind a small builder. It runs that agent to completion and completes with a `TextPart` artifact. The turn context it needs (user, project, document keys) comes from the A2A message metadata. The coordinator fills it in from its `TurnContext`.
- **A reply to an `input-required` task** gets a status message that points to the review page again. The executor never resumes a graph.
- **`cancel`** raises the SDK's `UnsupportedOperationError`.

### 4. Coordinator tools: three generic tools, approval tied to `starts-run`
`orchestration/a2a/client_tools.py` builds `ask_agent(agent, skill, args?, message?)`, `start_agent_task(agent, skill, args)` and `agent_task_status(agent, task_id)` over the registry.

Deep Agents' `interrupt_on` is set per tool name and cannot look at arguments. So the tool name itself carries the "needs approval" meaning: `start_agent_task` goes into `interrupt_on`, and each tool checks the skill's `starts-run` tag on the card.

`START_TOOLS` gains `start_agent_task`. The result of `start_agent_task` is the same JSON shape as today's start tools: `{"workflow", "runId", "projectId"}`, or `{"error"}` when the agent rejects the start. That way `started_run` and the UI run cards work unchanged.

`agent_task_status` returns the same summaries as `run_status`, plus the task state.

`CoordinatorFactory` gets an `a2a` flag:
- When on, `subagents=[]` and the tools are the client tools plus `project_tasks`.
- The prompt gets an agent list built from the cards: names, skill ids, descriptions and the `starts-run` tags.

*Alternatives:*
- One `delegate` tool, with approval decided inside the tool by raising `interrupt()`. Rejected because it would bypass the existing approve / edit / reject plumbing in `api_haiven_chat.py`.
- One tool per agent skill, generated from the cards. A reasonable option, but it multiplies tool names and moves away from the "add an agent, change only the registry" goal.

### 5. Registry and transport
`orchestration/a2a/registry.py` maps each agent name to either:
- its in-process sub-app: `httpx.AsyncClient(transport=ASGITransport(app=<agent app>), base_url="http://a2a.local")`;
- or, when `A2A_AGENT_URL_<AGENT>` is set, a plain `httpx.AsyncClient` to that URL, sending `X-API-Key` from `A2A_AGENT_API_KEY`.

It resolves each card once with `A2ACardResolver`. It then points the card's interface URL at that base URL, because the served card names the public URL (`A2A_PUBLIC_BASE_URL`, default `http://localhost:8080`).

The in-process transport targets the agent's own sub-app, not the outer app, so the call does not go through `check_authentication`. The coordinator is already inside an authenticated chat turn. Nothing in the agents depends on the user, so no user is passed along.

**One event loop for in-process calls.** The SDK's request handler keeps asyncio tasks between calls (an active task per task id), so it cannot be shared across event loops:
- The registry runs every call on its own long-lived loop, in one daemon thread. The sync tools submit coroutines to it with `run_coroutine_threadsafe`.
- `ApiA2A` builds two sets of agent apps. One set is mounted and served on the server's loop. The other set is called only on the registry's loop.
- The task stores are not shared between the two sets. Run tasks still agree, because both stores read the run.
- `interrupted_task_timeout=120` releases the SDK's active task of a task waiting for input, so it does not stay alive until garbage collection. Its pending coroutines being finalised on another thread deadlocked a queue lock in tests.
- `AgentRegistry.close()` cancels the loop's tasks and stops it. Tests call it; in the app the registry lives as long as the process.

The tool argument holding the skill's arguments is called `arguments`. LangChain's tool schemas reject a parameter named `args`.

### 6. Toggle and wiring
- `ConfigService.a2a_internal_enabled()` checks `AGENTS_A2A_INTERNAL` together with the existing coordinator check. `app.py` logs a warning when `AGENTS_A2A_INTERNAL` is on and the coordinator is off.
- `BobaApi._add_coordinator`:
  - toggle on: builds the A2A apps, mounts them, and builds the client tools;
  - toggle off: the current code path, unchanged.
- Feature flags gain `AGENTS_A2A_INTERNAL`. The UI does not need it, but it helps debugging.

### 7. SDK version
Pin `a2a-sdk` to the current minor version and check these names against it before writing code:
- `A2AFastAPIApplication` / `A2AStarletteApplication`, `DefaultRequestHandler`;
- `AgentExecutor`, `RequestContext`, `EventQueue`, `TaskUpdater`, `TaskStore`;
- `A2ACardResolver`, `ClientFactory`;
- `AgentCard`, `AgentSkill`, `DataPart`.

**Checked against `a2a-sdk` 1.4.1 (A2A protocol 1.0), pinned `~1.4.1` with the `fastapi` extra.** Differences from 0.3:
- Types are protobuf messages (`a2a.types`). `Part` has `text` / `data` fields instead of `TextPart` / `DataPart`. Use the helpers in `a2a.helpers.proto_helpers` (`new_data_part`, `get_data_parts`, `new_text_message`, `new_task`). Numbers in data parts come back as floats, so integer arguments have to be narrowed.
- There is no `A2AFastAPIApplication`. Routes come from `create_agent_card_routes(card)` and `create_jsonrpc_routes(handler, rpc_url="/")`, mounted on a sub-app per agent.
- `DefaultRequestHandler` (V2) takes `agent_executor`, `task_store` and `agent_card`. A plain `TaskStore` is wrapped by `LegacyTaskStoreAdapter`, so `RunTaskStore.get` (a subclass of `InMemoryTaskStore`) is what `tasks/get` reads. Its cancel would record CANCELED for a task that has no active executor, so the handler subclass overrides `on_cancel_task` to raise `UnsupportedOperationError`.
- The executor must enqueue a `Task` (`new_task(...)`) before any `TaskUpdater` status event. It may return while the task is `working`; `message/send` then returns that task.
- `AgentInterface` needs `protocol_binding="JSONRPC"`, `url` and `protocol_version="1.0"`. Message metadata is read from `context.message.metadata`, not `context.metadata`.
- Client: `A2ACardResolver(http, base_url).get_agent_card()`, then `ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(card)`. `send_message` is an async iterator of `StreamResponse`, and `get_task` / `cancel_task` take `GetTaskRequest` / `CancelTaskRequest`. Errors are raised as `a2a.utils.errors.*`.

If `TaskStore.get` cannot be overridden as described in decision 2, fall back to a custom request-handler `on_get_task` that reads the run. That changes nothing in the spec.

## Risks / Trade-offs

- [Research steps no longer stream into the chat] → The tool step shows the request and the final report. This is accepted and recorded as a non-goal. The in-process path keeps streaming while the toggle is off.
- [Sync tools that wrap async clients can deadlock if they run on the server's event loop] → The tools always run their own loop in the coordinator's worker thread. A test calls a tool from a thread while the app loop is running.
- [The SDK's task record and the run can disagree after a restart, because the in-memory `save` is lost] → `get` falls back to the run view alone, so the state is still right. Only the message history is lost.
- [Passing the user as message metadata, in process, trusts the caller] → Only the in-process transport skips the middleware. External requests to `/a2a/*` are still authenticated.
- [A new dependency whose API is still changing] → Pin it, keep every SDK call inside `orchestration/a2a/`, and verify the names before building (decision 7).
- [Two code paths while the toggle exists] → Both are covered by the same chat-level tests, run in both toggle states.

## Migration Plan

1. Ship with `AGENTS_A2A_INTERNAL` off. Nothing changes.
2. Turn it on in a dev environment, then run the coordinator tests and the opt-in routing eval (`HAIVEN_COORDINATOR_EVAL=true`) with the A2A tools.
3. Rollback: unset the toggle. Runs started over A2A are ordinary runs and stay reviewable on their pages.
4. Later, as a separate change: run Delivery as its own service and set `A2A_AGENT_URL_DELIVERY`.
