## 1. Setup

- [x] 1.1 Check the current `a2a-sdk` release for the names listed in design decision 7. Record the version and any renamed APIs in design.md. Verify: a short note added under Decisions §7.
- [x] 1.2 Add `a2a-sdk` (pinned minor) to `app/pyproject.toml` and lock it. Verify: `poetry install` succeeds, and `python -c "import a2a"` works in `app/.venv`.
- [x] 1.3 Add `ConfigService.a2a_internal_enabled()` (`AGENTS_A2A_INTERNAL` plus the coordinator check), the `AGENTS_A2A_INTERNAL` feature flag, and the startup warning in `app.py`. Verify: unit tests for the three toggle scenarios pass.

## 2. Shared pieces

- [x] 2.1 Move `definition_summary` / `delivery_summary` to `orchestration/a2a/summaries.py`, with `tools.py` importing them from there. Verify: the existing `test_haiven_tools.py` passes unchanged.
- [x] 2.2 Add `task_state(view)` per workflow (run view → A2A task state, status message and `DataPart` artifact). Verify: unit tests cover working, input-required (with the page named), completed and failed for both workflows.
- [x] 2.3 Implement `RunTaskStore`: the SDK record in memory, and the state and artifact rebuilt from `read_run`. Verify: tests show a restart (empty memory) still returns the right state, and that an unknown id returns none (task not found).

## 3. Agents

- [x] 3.1 Implement `DeliveryExecutor` (`preview-delivery`, `start-delivery`, start rules → `reject`, run id = task id, a reply to `input-required` points to the Tasks page, cancel unsupported). Verify: executor tests for the scenarios "Preview delivery", "Nothing to deliver", "Delivery waits after a wave", "Cancel" and "Unknown skill".
- [x] 3.2 Implement `DefinitionExecutor` (`list-stages`, `start-definition`). Verify: executor tests for "Empty brief", a started run whose task id equals its run id, and `input-required` at a stage gate.
- [x] 3.3 Move the research subagent behind a builder used by both the coordinator and `ResearchExecutor`, and implement the executor (user, project and documents taken from message metadata, one report artifact). Verify: an executor test with `MOCK_AI` passes and makes no provider call.
- [x] 3.4 Write the agent cards (skills, the `starts-run` tags, URLs under `/a2a/<agent>/`). Verify: a test for the "Card lists skills" scenario.

## 4. Serving

- [x] 4.1 Add `api/api_a2a.py`, which mounts one A2A app per served agent at `/a2a/<agent>`, and register it from `BobaApi` when the toggle is on. Verify: API tests show the card returns 200 with the toggle on, 404 with it off, and 404 for `definition` when `AGENTS_DEFINITION` is off.
- [x] 4.2 Confirm that `/a2a/*` is covered by `check_authentication`. Verify: a test for "Unauthenticated request" against the full app.
- [x] 4.3 Test the JSON-RPC round trip over HTTP (send message, then `tasks/get`) for `delivery` with a fake `GraphRuns`. Verify: the test shows task id == run id, and metadata that carries workflow, runId and projectId.

## 5. Coordinator

- [x] 5.1 Implement the registry (in-process ASGI transport by default, `A2A_AGENT_URL_<AGENT>` plus `A2A_AGENT_API_KEY` for remote agents, cards cached). Verify: a test shows the default opens no socket, and a test with a configured URL fetches the card from it (mocked with httpx).
- [x] 5.2 Implement `ask_agent`, `start_agent_task` and `agent_task_status`: sync tools on their own event loop, `starts-run` checks, the same JSON shape as the current start tools. Verify: tool tests for "Wrong tool for a start", "Start refused by the agent", and a call made from a worker thread while an event loop is running.
- [x] 5.3 Add `start_agent_task` to `START_TOOLS`. Make `CoordinatorFactory` / `build_haiven_coordinator` take the A2A mode (no research subagent, client tools plus `project_tasks`, an agent list from the cards added to the prompt). Wire it in `BobaApi._add_coordinator`. Verify: `test_haiven_coordinator.py` cases pass in both toggle states.
- [x] 5.4 Chat-level tests through `/api/orchestrator/chat` with the toggle on: an approved start emits a run event and a run card link, a rejection sends nothing, and the "Research" tool step appears. Verify: the new tests in `test_api_haiven_chat.py` pass.

## 6. Verification and docs

- [ ] 6.1 Run the full backend suite with `AGENTS_A2A_INTERNAL` on and off, and the UI coordinator tests. Verify: `pytest app/tests` and `yarn vitest run src/__tests__/haiven_coordinator.test.js` pass.
- [ ] 6.2 Run the opt-in routing eval with the A2A tools (`HAIVEN_COORDINATOR_EVAL=true`). Verify: routing results are recorded in the change notes, with no regressions compared with the in-process tools.
- [ ] 6.3 Manual check in `/haiven` with `MOCK_AI` and the toggle on: start a delivery, approve it, and follow the run card link to the Tasks page. Verify: the run appears and pauses at its first wave.
- [x] 6.4 Update `docs/orchestrator/03_code_changes_per_level.md` (internal A2A behind `AGENTS_A2A_INTERNAL`; a separate Delivery service is the next step). Verify: the doc links to this change.
