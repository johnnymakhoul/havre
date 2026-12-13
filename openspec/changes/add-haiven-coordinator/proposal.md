## Why

Defining a project (Level 2) and delivering it in waves (Level 3) now run on the server, but the user still drives each one from its own page and has to know which to start, in what order, and when. This is Level 4 of the orchestrator roadmap (`docs/orchestrator/03_code_changes_per_level.md`): one place where the user states a goal in free text ("look into X, define a project for it and start building") and a coordinator agent plans the work, researches what it needs, starts the right workflows and reports back, while the user keeps every review and every spend decision.

## What Changes

- New **Haiven coordinator**: a Deep Agents agent with a to-do plan (`write_todos`), one research subagent and tools that start and watch the existing workflows. It runs per chat thread and keeps its history in the shared checkpoint store.
- **Workflows as start-and-watch tools, not nested subagents**: the coordinator starts a Definition or Delivery run and gets a run id back at once; the run advances in its own worker thread exactly as when started from its page, and its review gates stay on the Workflow page and the Tasks panel. The coordinator reads a run's progress with a status tool and links the user to the page that holds the gate.
- **Approval before spend**: starting a Definition run or a Delivery run always pauses the chat for the user to approve, edit or reject the call. Previewing a delivery plan and reading status never pause.
- **Research subagent**: built from Haiven's existing knowledge-search and web-search tools and the knowledge pack's skills; read-only.
- **Chat API with SSE**: start a turn, resume after an approval, read a thread back.
- New toggle `AGENTS_ORCHESTRATOR` (off by default), exposed via `/api/features`. It needs at least one of `AGENTS_DEFINITION` / `AGENTS_DELIVERY` on; the coordinator only gets the tools of the workflows that are on.
- **UI**: a Haiven chat page (navigation item hidden unless the toggle is on) that shows the plan, tool steps, approval prompts and run cards linking to the existing pages.
- **Out of scope**: A2A exposure (agent card and endpoint), a free-form router over legacy prompts, and the standalone Explore agent (Level 1). They can follow on top of this change.

No breaking changes.

## Capabilities

### New Capabilities
- `haiven-coordinator`: free-form chat with a coordinator agent that plans, researches, and starts and watches the Definition and Delivery workflows, with approval before any run starts, a resumable chat API and toggle.

### Modified Capabilities
<!-- None: definition-workflow and delivery-waves keep their requirements; their run manager only gains a way to start a run without an HTTP stream. -->

## Impact

- **New code**: `app/orchestration/agents/haiven/` (coordinator, tools, research subagent, prompt), `app/api/api_haiven_chat.py`.
- **Enabling points**: `app/config_service.py` (toggle), `app/api/api_features.py`, `app/app.py` and `app/api/boba_api.py` (wiring: the coordinator gets the same `GraphRuns` the Definition and Delivery APIs use), `app/api/orchestrator_runs.py` (start a run in the background without an HTTP response).
- **UI**: new chat page and hook, a navigation item; the Workflow page and the delivery panel open a given run id from a link.
- **External systems**: approved Delivery runs create sandboxes, GitHub issues, branches and PRs, as from the Tasks page; LLM calls for the coordinator and the research subagent (traced in Langfuse like other agents).
- **Dependencies**: none new (`deepagents` is already a dependency).
