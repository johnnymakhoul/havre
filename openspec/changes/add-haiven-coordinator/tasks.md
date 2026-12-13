## 1. Toggle and run manager

- [x] 1.1 Add `ConfigService.is_agents_orchestrator_enabled()` (design D7: `AGENTS_ORCHESTRATOR` and at least one workflow toggle, startup warning otherwise) and report it in `/api/features`; verify unit tests for unset, on with no workflow (false), on with Definition, on with Delivery, and the features response
- [x] 1.2 Add `GraphRuns.start(run_id, graph_input, extra_config)` sharing the worker body with `stream` (design D2); verify a test with a fake graph that `start` returns at once, the run reaches its interrupt in the background, `is_running` is true while it runs, and a second claim gets 409
- [x] 1.3 Move Definition and Delivery start validation into shared functions used by the routes (design D2); verify `test_api_orchestrator.py` and `test_api_delivery.py` pass unchanged

## 2. Coordinator tools

- [x] 2.1 Implement `start_definition`, `preview_delivery`, `start_delivery`, `run_status`, `project_tasks` in `app/orchestration/agents/haiven/tools.py` over injected `GraphRuns`, data repository and validation (design D1); verify tests with fake graphs: start returns a run id readable through the existing run route, validation errors come back as text with no run started (plan cycle, no open tasks, bad concurrency, empty brief), `run_status` for a paused Delivery run lists wave tasks and PR links
- [x] 2.2 Build only the tools whose workflow toggle is on; verify a test that with only Delivery on there is no `start_definition` tool

## 3. Coordinator agent

- [x] 3.1 Implement the research subagent from `knowledge_search_tool` / `web_search_tool` with read-only skills (design D4); verify a test that its tools are only the search tools (web search only when configured) and it gets `skills`
- [x] 3.2 Implement `build_haiven_coordinator` and `prompt.md` (design D3) with `interrupt_on` for the two start tools; verify with a scripted fake chat model on a temp SQLite checkpointer: a `start_delivery` call interrupts before any run starts; `approve` starts it; `edit` starts it with the edited arguments; `reject` with a message starts nothing and the model sees the message; `preview_delivery` does not interrupt
- [x] 3.3 Verify `MOCK_AI`: a turn with `MockAgentModel` streams content, ends, and starts no run

## 4. Chat API

- [x] 4.1 Implement `ApiHaivenChat` (design D5): start turn, resume, read thread, event mapping (`todos`, `step`, `content`, `run`, `approval`, `end`, `error`); verify with `TestClient` + scripted fake model: new thread with `X-Thread-Id` and events, follow-up keeps history, approval → resume `approve` → `run` event with a run id also visible at `GET /api/orchestrator/delivery/runs/{id}`, read-back while waiting (messages, todos, runs, pending approval), 400 (empty message, unknown decision), 404 (unknown thread), 409 (message while waiting, resume while not waiting, concurrent resume)

## 5. Wiring

- [x] 5.1 Wire in `app.py` / `BobaApi`: checkpointer when any of the three toggles is on, the coordinator gets the same `GraphRuns` as `ApiOrchestrator` / `ApiDelivery` (expose them or build them once and pass them in), `ApiHaivenChat` registered only when the orchestrator is enabled; verify a test that `/api/orchestrator/chat` is 404 off, 404 on with no workflow, and available on, and that the Definition and Delivery toggle tests still pass
- [x] 5.2 Run the full backend suite; verify no new failures beyond the 9 known ones

## 6. UI

- [x] 6.1 Let the delivery panel open `?deliveryRun=<id>` and the Workflow page select the run's project from a link (design D6); verify vitest: with the param the panel reconnects to that run instead of the saved one; existing panel and workflow tests pass
- [x] 6.2 Add the Haiven chat page, `useHaivenChat` hook and navigation item behind `AGENTS_ORCHESTRATOR` (design D8); verify vitest with mocked fetch/SSE: streamed content and to-dos render, an approval card shows the arguments and Approve / Edit / Reject send the right resume bodies, a `run` event shows a card linking to the right page, reload reads the thread back, toggle off hides the navigation item
- [x] 6.3 Run the full UI suite; verify all pass

## 7. Evaluation and end-to-end

- [x] 7.1 Add a small routing eval (about 10 requests with the expected first tool or subagent: research / preview_delivery / start_definition / start_delivery / run_status) runnable against a real model behind an opt-in marker like `test_REAL_CALLS_*`; verify it runs and report the score, without adding it to the default suite
- [ ] 7.2 Rebuild `haiven-local` with all three toggles on; verify in the browser a research question, a Definition start approved and visible on the Workflow page, a delivery preview, and a Delivery start rejected; start a real Delivery run only after the user agrees to spend sandbox/GitHub resources, otherwise report it as not exercised for real

## 8. Docs

- [x] 8.1 Mark Level 4 in `docs/orchestrator/03_code_changes_per_level.md` as implemented with the decisions taken here (start-and-watch tools instead of `as_subagent`, research subagent, A2A deferred); verify the doc points to this change
