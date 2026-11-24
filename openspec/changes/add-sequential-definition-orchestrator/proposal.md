## Why

The Project Automation Workflow (15 definition stages, from Project Objectives to WBS) is driven entirely by the browser: `ui/src/pages/workflow.js` calls `/api/prompt` stage by stage, builds the cumulative context, parses cards, and runs the Auto-Pilot countdown on a timer. A run dies with the tab, cannot be resumed after a reload or restart, cannot be started by anything other than that page, and is invisible to the coming Haiven orchestrator (Level 4). This change is Level 2 of the orchestrator roadmap (`docs/orchestrator/03_code_changes_per_level.md`): move the sequential loop to the server as a resumable workflow with human review gates.

## What Changes

- New server-side **definition workflow** that runs the enabled stages in order for a project brief, feeding each stage the cumulative context of earlier stages, exactly as the browser does today.
- Each stage produces cards by running the stage's prompt the same way `/api/prompt` does (same prompt rendering, agent loop, skills, web search, tracing), and saves them to the project like the UI does.
- **Review gates**: after each stage the run pauses for the user to approve, refine (rerun with an instruction), edit the cards, or skip. Auto-Pilot runs through without pausing, except when a stage returns no cards.
- Runs are **durable**: their state is checkpointed, so a run can be read back and resumed after a page reload or a server restart.
- The project's workflow record is updated as the run progresses, so the existing Workflow page and the board see the same data.
- Optional follow-up specification per stage (off by default, matching today's on-demand behaviour).
- New HTTP API under `/api/orchestrator/definition/*` streaming progress as SSE events.
- New toggle `AGENTS_DEFINITION` (off by default). When off, nothing is registered and today's browser-driven workflow is unchanged. The flag is exposed via `/api/features` so the UI can choose.
- UI: the Workflow page uses the server run when the toggle is on; otherwise the current code runs. (Delivered after the backend, in the same change.)
- New dependency: `langgraph-checkpoint-sqlite`.

No breaking changes.

## Capabilities

### New Capabilities
- `definition-workflow`: server-run, resumable sequential Project Definition workflow — stage execution with cumulative context, review gates, Auto-Pilot, persistence, its HTTP/SSE API and toggle.

### Modified Capabilities
<!-- None: no specs exist yet under openspec/specs/. -->

## Impact

- **New code**: `app/orchestration/` (stages, stage runner, context builder, graph, checkpointer), `app/api/api_orchestrator.py`.
- **Touched at enabling points only**: `app/app.py` (wiring), `app/api/boba_api.py` (register API when on), `app/config_service.py` (toggle), `app/api/api_features.py` (flag).
- **UI**: `ui/src/pages/workflow.js`, new `ui/src/hooks/use_definition_run.js`, stage review component.
- **Data**: new SQLite checkpoint file next to the app database; existing `prompt_cards` and `project_workflows` written in their current shapes.
- **Dependencies**: `langgraph-checkpoint-sqlite` in `app/pyproject.toml` (`langgraph` already present).
