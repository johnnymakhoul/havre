## 0. Environment

- [x] 0.1 Repair `app/.venv` (its base interpreter `/usr/local/bin/python3.12` no longer exists) or use `uv` with the project lock; verify `python -c "import langgraph, deepagents"` and `pytest app/tests/test_prompts.py` pass before any change

## 1. Setup and toggle

- [x] 1.1 Add `langgraph-checkpoint-sqlite` to `app/pyproject.toml` and lock; verify `from langgraph.checkpoint.sqlite import SqliteSaver` imports
- [x] 1.2 Add `ConfigService.is_agents_definition_enabled()` (env `AGENTS_DEFINITION`, default false); verify with a unit test for unset / `true` / `false`
- [x] 1.3 Add `AGENTS_DEFINITION` to `/api/features`; verify `test_feature_toggle.py` (or a new test) sees it false by default and true when set
- [x] 1.4 Create the `app/orchestration/` and `app/orchestration/workflows/definition/` packages; verify they import

## 2. Stage catalogue and pure helpers

- [x] 2.1 Write `stages.yaml` with the 15 stages copied from `ui/src/app/_workflow_config.js` and `stages.py` to load and validate it (unique keys, required fields); verify a test asserts 15 stages in UI order with matching prompt ids
- [x] 2.2 Verify every `promptId` / `followUpId` in `stages.yaml` exists in the chat prompt list (test against the test knowledge pack or the real pack if available; skip with a reason otherwise)
- [x] 2.3 Port `extractTopLevelJsonArray` and card parsing to `cards.py`; verify tests for prose around the array, fenced code, brackets inside strings, escaped quotes, truncated output (no array → empty list)
- [x] 2.4 Port `buildCumulativeContext` to `context.py`; verify the output string for a fixed 3-stage input (cards with summary, cards with content only, a spec, a disabled stage) matches the JS function's output exactly

## 3. Stage runner

- [x] 3.1 Implement `StageRunner.generate_cards(stage, brief, context, refine, project_id)` via `build_prompt_request` + `chat_manager.json_chat` (design D2); verify with a fake chat manager that the rendered prompt, `user_context`, `web_search`, skills (prompt + pinned) and `json` match what `/api/prompt` passes for the same input
- [x] 3.2 Make `generate_cards` raise on `[ERROR]` payloads and return `[]` on unparsable output; verify both with the fake chat manager
- [x] 3.3 Implement `StageRunner.generate_spec(...)` rendering the follow-up like `/api/prompt/follow-up`; verify the rendered prompt matches for the same cards
- [x] 3.4 Save cards through `data_repository.save_cards(project_id, promptId, cards)`; verify with a temp-file `DataRepository` that `get_cards` returns them

## 4. Graph and persistence

- [x] 4.1 Define `DefinitionState` with a merge reducer for `results`; verify a reducer unit test
- [x] 4.2 Implement `build_definition_graph` (`run_stage → review → advance`, design D3) with `RetryPolicy(max_attempts=3)` and stream-writer events; verify with a fake runner + `InMemorySaver`: stages run in order, context of stage 2 contains stage 1's cards, run pauses at `review` with an `interrupt`
- [x] 4.3 Implement review decisions `approve` / `refine` / `edit` / `skip`; verify one test per decision (refine reruns the same stage with `Refinement Request: …` input; edit saves the given cards; skip marks the stage skipped)
- [x] 4.4 Implement Auto-Pilot, including the pause on empty cards and on failure after retries; verify: all-stages run ends without interrupt, empty-card stage pauses, failing stage emits `error` and pauses
- [x] 4.5 Implement `with_specs`; verify specs are generated only when on and appear in the next stage's context
- [x] 4.6 Implement `workflow_record.py` and write it after every node; verify the saved workflow matches the `initWorkflowState` shape (statuses, `activeStepIndex`, `enabled: false` for unselected stages, `runId`)
- [x] 4.7 Implement `checkpointer.py` (separate SQLite file next to the data DB); verify the restart test: run to a pause on a temp file, build a new graph on the same file, resume with `approve`, next stage runs with earlier results intact

## 5. API

- [x] 5.1 Implement `ApiOrchestrator` routes (design D6) with SSE `event:`/`data:` blocks and the `X-Run-Id` header; verify with `TestClient` + fake runner: start → `stage_started`, `stage_cards`, `interrupt` in order; resume `approve` continues; `GET` shows paused state
- [x] 5.2 Validation and errors: 400 empty brief / unknown stage / unknown action, 404 unknown run, 409 resume when not paused; verify one test each
- [x] 5.3 Guard concurrent resumes of the same run with a per-run lock; verify a second concurrent resume gets 409

## 6. Wiring

- [x] 6.1 Wire checkpointer, `StageRunner` and graph in `app/app.py` only when the toggle is on; pass `None` otherwise; register `ApiOrchestrator` in `BobaApi` only when not `None`; verify `test_api.py` / `test_server.py` pass unchanged and a test asserts `/api/orchestrator/definition/stages` is 404 with the toggle off and 200 with it on
- [x] 6.2 Smoke test with `MOCK_AI=true AGENTS_DEFINITION=true`: start the server, start a 2-stage run with curl, approve, read the run; verify no external calls and the project's workflow record updates
- [x] 6.3 Run the full backend suite (`pytest app/tests`) and verify no regressions

## 7. UI (after backend is merged-ready)

- [x] 7.1 Add `ui/src/hooks/use_definition_run.js` (start, resume, reload, SSE → stage state); verify with a vitest using a mocked SSE stream
- [x] 7.2 In `ui/src/pages/workflow.js`, use the hook when `features.AGENTS_DEFINITION` is true (no client Auto-Pilot timer, no client card writes); keep the current handlers otherwise; verify `workflow.test.js` still passes and a new test covers the toggle-on path
- [x] 7.3 Wire approve / refine / edit / skip in the stage review component to `resume`; reconnect on page load from the saved `runId`; verify manually in the browser with `MOCK_AI` and the toggle on (start, reload mid-run, approve, finish)

## 8. Docs

- [x] 8.1 Update `docs/orchestrator/03_code_changes_per_level.md` Level 2 to reflect the decisions taken here (chat-manager stage runner, separate checkpoint file, opt-in specs); verify the doc no longer describes the superseded `chat_model_for` path for Level 2
