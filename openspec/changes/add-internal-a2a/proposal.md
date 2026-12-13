## Why

The Haiven coordinator (`add-haiven-coordinator`) reaches its specialists through in-process tools that are bound to Haiven's own objects: the research subagent, the `GraphRuns` of the Definition and Delivery workflows, and their run views. That works while everything is one process. It also means no specialist can move out of that process, be replaced, or be reached by anything other than this coordinator. Putting the Agent2Agent (A2A) protocol between the coordinator and its specialists gives every agent the same contract: an agent card, tasks with a lifecycle, and artifacts. Behavior inside Haiven stays the same, and Delivery, which uses the most sandbox time, can later run on its own by changing a URL.

## What Changes

- Research, Project Definition and Delivery each become an A2A agent: an agent card that lists its skills, plus a request handler that wraps what exists today (the research subagent, the definition workflow, the delivery runs). Each agent is served under `/a2a/<agent>/` in the existing FastAPI app.
- The start rules (`start_rules.py`) are enforced by the Definition and Delivery agents themselves. A refused start becomes a `rejected` A2A task with the same message.
- An A2A task is the run it started. The task id is the run id, so the run pages (`/workflow?definitionRun=`, `/tasks?deliveryRun=`) and the coordinator's run cards keep working. The task's state is read from the run: `working`, then `input-required` while the run waits for review on its page, then `completed` or `failed`, with the run summary as an artifact.
- When `AGENTS_A2A_INTERNAL` is on, the coordinator replaces its research subagent and its workflow tools with generic A2A client tools:
  - `ask_agent`: read-only skills, with no approval.
  - `start_agent_task`: skills that start a run, always paused for the user's approve / edit / reject, as `start_definition` / `start_delivery` are today.
  - `agent_task_status`: reads a task.
- An agent registry resolves agent names to agent cards. By default it calls the agents in the same process, with no network hop. A configured URL can point an agent at another service.
- New toggle `AGENTS_A2A_INTERNAL`, off by default, effective only when the coordinator is available. With it off, nothing changes.
- New dependency: `a2a-sdk`.

Out of scope: exposing the coordinator itself to external agents, actually moving Delivery into its own service, the coordinator calling agents outside Haiven, and cancelling tasks. The runs have no cancel today, so a cancel request is answered as unsupported.

## Capabilities

### New Capabilities
- `internal-a2a-agents`: Haiven's Research, Project Definition and Delivery agents served over A2A. This covers their cards and skills, how a task maps to a run, start refusals, access control on the endpoints, and how the coordinator uses these agents when the toggle is on.

### Modified Capabilities
None. `haiven-coordinator` is still an open change (`add-haiven-coordinator`) and is not yet a main spec. Its user-visible behavior is unchanged: approvals, run events, run cards and review gates. The requirements here restate that behavior for the A2A path.

## Impact

- **New code:** `app/orchestration/a2a/` (registry, client tools, one executor per agent, a run-backed task store) and `app/api/api_a2a.py` (mounts the agents and is registered in `BobaApi`).
- **Changed code:**
  - `app/api/boba_api.py`: `_add_coordinator` chooses the A2A tools or the in-process tools.
  - `app/orchestration/agents/haiven/coordinator.py`: the coordinator can run without the research subagent.
  - `app/orchestration/agents/haiven/tools.py`: the start-tool names, so run events also fire for `start_agent_task`.
  - `app/config_service.py`: the new toggle and the feature flag.
  - `app/api/api_haiven_chat.py`: run-event detection.
  - `app/orchestration/agents/haiven/prompt.md`: the agent list.
- **API:** new routes under `/a2a/research/`, `/a2a/definition/` and `/a2a/delivery/`, each with `/.well-known/agent-card.json` and a JSON-RPC endpoint. These are behind the existing session / API-key authentication.
- **Dependencies:** `a2a-sdk` in `app/pyproject.toml`. Check the current API before building; it changed between 0.2 and 0.3. `httpx` is already installed (as a transitive dependency), and the SDK uses it.
- **Docs:** `docs/orchestrator/03_code_changes_per_level.md`, which notes that internal A2A is behind a toggle.
