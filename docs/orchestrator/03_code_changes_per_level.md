# Code changes per level

Status: plan. Builds on [01](01_seams_value_streams_product_lines.md) (seams, roadmap)
and [02](02_skills_for_explore_and_ideate.md) (skills).

Rules for every level:

- **Additive.** New code goes in a new `app/orchestration/` package. Legacy
  files only change at their enabling points (a constructor argument, one
  routing call), and the legacy behaviour stays the default.
- **One switch per level**, off by default: `AGENTS_EXPLORE`,
  `AGENTS_DEFINITION`, `AGENTS_DELIVERY`, `AGENTS_ORCHESTRATOR` (env vars read in
  `app/app.py`). The enabling point is **whether the agent dependency is
  injected**: when a switch is off, `app.py` passes `None` and the legacy code
  runs. The flags reach the UI (`/api/features`) only from level 2, when the UI
  has to choose.
- **Constructor injection**, per `AGENT.md`. Everything is wired in `app/app.py`.
- **Same wire format.** Agents stream the same `ChatEvent`s. New event kinds
  (from level 2) are sent as `event: <type>\ndata: <json>\n\n` blocks. The UI's
  `filterSSEEvents` (`ui/src/app/utils/_sse_event_filter.js`) already removes
  that shape from the visible text, so old screens ignore them safely.
- **`MOCK_AI` keeps working.** The model provider returns a fake chat model, so
  local dev and tests never call a real LLM.

Target layout after level 4 (each file is tagged with the level that adds it):

```
app/orchestration/
├── __init__.py
├── model.py                   L0  chat_model_for(ModelConfig) → LangChain chat model
├── agent_session.py           L0  AgentChatSession: streams an agent as ChatEvents
├── toggles.py                 L2  AgentToggles, exposed by /api/features
├── skills.py                  L1  SkillCatalog (reads SKILL.md front matter)
├── tools/
│   ├── knowledge.py           L1  retrieve_knowledge
│   ├── project.py             L1  read_project_cards
│   ├── skills.py              L1  load_skill, load_skill_reference
│   └── delivery.py            L4  start_delivery / project status, for the orchestrator
├── agents/
│   ├── explore.py             L1  create_agent(...)
│   └── haiven.py              L4  create_deep_agent(...)
├── workflows/
│   ├── definition/            L2  stages.yaml, state.py, stage_runner.py, graph.py
│   └── delivery/              L3  planner.py, state.py, graph.py
└── checkpointer.py            L2  SQLite checkpointer next to the data repository
app/api/api_orchestrator.py    L2+ /api/orchestrator/* routes
```

---

## Level 0 — Two building blocks, nothing wired

Level 0 only adds what level 1 can't run without: a LangChain chat model, and a
session object that streams an agent's output the way the UI already expects.
Nothing calls either of them yet, so behaviour can't change.

Left out on purpose, and added only when a later level needs it:

| Not in level 0 | Why it can wait | Added at |
|---|---|---|
| `ChatSession` protocol | `ServerChatSessionMemory` stores any object with `run`, `memory`, `log_run` and `memory_as_text`. Duck typing is enough. | never, unless types are wanted |
| `ExecutionRouter` | Level 1 switches one endpoint. One `if` is simpler than a router. | when three or more entry points branch the same way |
| Toggles module + `/api/features` flags | Level 1 is server-only; the UI doesn't need to know. The enabling point is **whether a dependency is injected** (see level 1). | level 2 (the UI must choose the workflow) |
| New event types (`tool_call`, `step`, `interrupt`) | Level 1 only needs content, usage and errors, which already exist. | level 2 (`interrupt`) |
| `ChatManager` changes | `chat_session_memory.get_or_create_chat(factory, ...)` already takes any factory. | never |
| `prompts_guided` injection in `BobaApi` | Unrelated clean-up. | separate PR, any time |
| New dependencies | `langgraph` and `langchain_community.chat_models.ChatLiteLLM` are already installed. | level 2 (`langgraph-checkpoint-sqlite`) |

### New (two files)

**`app/orchestration/model.py`** — one function, the S2 seam:

```python
def chat_model_for(model_config: ModelConfig) -> BaseChatModel:
    if os.environ.get("MOCK_AI"):
        return FakeToolCallingModel(...)                 # tests + local dev
    kwargs = {"api_base": os.environ.get("OLLAMA_HOST", "")} if model_config.provider == "ollama" else {}
    return ChatLiteLLM(model=model_config.lite_id, streaming=True, **kwargs)
```

It mirrors `ChatClient._get_kwargs`, so every provider in `config.yaml` is
reached the same way as today.

**`app/orchestration/agent_session.py`** — streams an agent through the
**existing** event classes and formatter:

```python
class AgentChatSession:
    def __init__(self, agent, system_message: str, recursion_limit: int = 12):
        self.agent = agent
        self.recursion_limit = recursion_limit
        self.memory = [HaivenSystemMessage(content=system_message)]

    def run(self, message: str, user_query: str | None = None):
        self.memory.append(HaivenHumanMessage(content=message))
        answer = ""
        try:
            for chunk, _meta in self.agent.stream(
                {"messages": [m.to_langchain() for m in self.memory]},
                config={"recursion_limit": self.recursion_limit},
                stream_mode="messages",
            ):
                if isinstance(chunk, AIMessageChunk) and chunk.content:
                    answer += chunk.content
                    yield ChatEventFormatter.format_for_streaming(create_content_event(chunk.content))
                if getattr(chunk, "usage_metadata", None):
                    u = chunk.usage_metadata
                    yield ChatEventFormatter.format_for_streaming(create_token_usage_event(
                        u["input_tokens"], u["output_tokens"], u["total_tokens"], "agent"))
        except Exception as error:
            yield ChatEventFormatter.format_for_streaming(create_error_event(str(error)))
        if user_query:
            self.memory[-1].content = user_query
        self.memory.append(HaivenAIMessage(content=answer))

    def log_run(self, extra={}):
        HaivenLogger.get().analytics("Sending message", {"chat_type": "AgentChatSession", **extra})

    def memory_as_text(self):
        return "\n".join(str(m) for m in self.memory)
```

`memory` holds `HaivenMessage`s, so `ServerChatSessionMemory` saves and
restores agent conversations with no changes. Tool messages stay inside the
agent; only the final answer goes into `memory`.

### Modified

**None.** No existing file changes at level 0.

### Tests

- `tests/test_agent_session.py` — with a stub agent whose `stream` yields known
  chunks: `run()` yields the same strings `StreamingChat` would, `memory` ends
  with the human and AI messages, and an exception becomes an error event.
- `tests/test_orchestration_model.py` — `MOCK_AI` returns the fake, Ollama gets
  `api_base`, and everything else gets `lite_id`.
- Check that `ChatLiteLLM` tool calling works for the providers in
  `config.yaml` (a manual smoke test, one call per provider). If it doesn't,
  switch to the `langchain-litellm` package; that change stays inside
  `model.py`.

---

## Level 1 — Agent with tools (Explore, then knowledge chat)

### New

**`app/orchestration/skills.py`** — reads `<knowledge_pack>/skills/*/SKILL.md`
with `python-frontmatter` (already a dependency):

```python
class SkillCatalog:
    def __init__(self, root: str): ...
    def summary(self) -> str            # "- name: description" lines for the system prompt
    def load(self, name: str) -> str     # SKILL.md body
    def load_reference(self, name: str, file: str) -> str   # rejects ".." and absolute paths
```

**`app/orchestration/tools/*.py`** — tool factories close over the injected
services, so the tools stay small and testable:

```python
def make_knowledge_tools(knowledge_manager, document_keys: list[str]):
    @tool
    def retrieve_knowledge(query: str) -> str:
        """Search the team's knowledge documents. Use it when the question needs facts
        from the project's documents rather than general know-how.

        Args:
            query: a standalone search query
        """
        docs = knowledge_manager.knowledge_base_documents.similarity_search_on_multiple_documents(
            query=query, document_keys=document_keys)
        return format_with_sources(docs)          # reuses DocumentsUtils
    return [retrieve_knowledge]

def make_project_tools(data_repository, project_id):
    @tool
    def read_project_cards(section_prompt_id: str | None = None) -> str:
        """Read the cards already produced for this project, optionally for one section."""
        return render_cards(data_repository.get_cards(project_id, section_prompt_id))
    return [read_project_cards]

def make_skill_tools(catalog: SkillCatalog):   # load_skill, load_skill_reference
    ...
```

**`app/orchestration/agents/explore.py`**

```python
def build_explore_agent(model, *, tools, catalog: SkillCatalog, system_message: str):
    return create_agent(
        model=model,
        tools=tools,
        system_prompt=f"{system_message}\n\n## Skills you can load\n{catalog.summary()}\n"
                      "Load a skill only when the question needs that method.",
    )
```

No checkpointer at this level. The conversation lives in `AgentChatSession.memory`
(level 0), which is already persisted per `chatSessionId`. The tools are built
per request because they depend on the project and the selected documents.

### Modified

| File | Change |
|---|---|
| `app/api/api_multi_step.py` | Constructor takes `explore_agent_factory=None`. `/api/prompt/explore` builds the same `user_input` as today, then: `if self.explore_agent_factory:` → `self.stream_agent_chat(...)`, else `stream_text_chat` as today. That one `if` is the whole switch. |
| `app/api/api_basics.py` | Add `stream_agent_chat(...)` to `HaivenBaseApi`: a copy of `stream_text_chat` that gets its session from `chat_manager.chat_session_memory.get_or_create_chat(lambda: factory.new_session(...), ...)`. Later, `/api/prompt` with `document` keys gets the same `if` for knowledge chat. |
| `app/api/boba_api.py` | Pass `explore_agent_factory` through to `ApiMultiStep` (and later `ApiBasics`). |
| `app/app.py` | If `AGENTS_EXPLORE=true`: build `SkillCatalog(knowledge_pack_path + "/skills")` and `ExploreAgentFactory(knowledge_manager, data_repository, catalog)`, which uses `chat_model_for`. Otherwise pass `None`. |
| `app/config.yaml` | Optional `skills_path` (defaults to `<knowledge_pack>/skills`). |
| Knowledge pack | Add `skills/<section>/SKILL.md`. Start with one section (ADR) and grow from there. |
| UI | **None needed.** (A "Looking up: …" hint from tool calls can come with the level 2 event types.) |

### Tests

- Tool unit tests with fake `KnowledgeManager` / `DataRepository`.
- `SkillCatalog` tests, including path-traversal rejection.
- An agent test with a fake chat model that scripts one `load_skill` tool call,
  then an answer. It checks that the tool ran and the answer streamed.
- `test_api.py`: `/api/prompt/explore` with no factory injected is unchanged;
  with a fake factory it streams from the agent.

**Done when:** the same 10–20 explore questions give answers that are at least
as good as legacy, with one or two tool calls each (checked in the traces).

---

## Level 2 — Sequential (Project Definition)

> **Status: implemented** — OpenSpec change
> `openspec/changes/add-sequential-definition-orchestrator/` (spec, design, tasks).
> Where the code differs from the sketch below:
>
> - **Stage runner goes through the chat manager**, not `chat_model_for`: a stage
>   calls `build_prompt_request` + `chat_manager.json_chat` (specs:
>   `streaming_chat` with the `/api/prompt/follow-up` rendering, now shared as
>   `follow_up_user_input`). That keeps the agent / legacy switch, skills,
>   web search, tracing and `MOCK_AI` identical to `/api/prompt`.
> - **Specs are opt-in per run** (`with_specs`, off by default), matching the
>   page, where the spec is generated on click.
> - **Retries happen inside `run_stage`** (3 attempts); a stage that still fails,
>   or returns no cards, pauses the run for review even on Auto-Pilot.
> - **Review decisions:** `approve`, `refine`, `edit`, `skip`.
> - **Checkpoints live in their own SQLite file**, `orchestrator_checkpoints.db`
>   next to the app data, so they never contend with `DataRepository`.
> - **Toggle:** `AGENTS_DEFINITION` via `ConfigService.is_agents_definition_enabled()`;
>   `app.py` injects the checkpointer, `BobaApi` builds runner + graph and
>   registers `ApiOrchestrator` only when it gets one. No `toggles.py` module and
>   no new `EventType`s: the orchestrator API writes its own SSE blocks.
> - **The server writes the project's workflow record** (the page's shape, plus
>   `runId`), so the page, the board and a reload all see the run.

### New

**`workflows/definition/stages.yaml`** — the 15 entries from
`ui/src/app/_workflow_config.js`, moved to the server unchanged (`key`,
`sectionKey`, `title`, `promptId`, `followUpId`). Later it can move into the
knowledge pack.

**`workflows/definition/state.py`**

```python
def merge(a: dict, b: dict) -> dict: return {**a, **b}

class DefinitionState(TypedDict):
    project_id: str
    brief: str
    auto_pilot: bool
    stage_keys: list[str]                       # enabled stages, in order
    index: int
    results: Annotated[dict, merge]             # stage_key -> {"cards": [...], "spec": str}
    refine: str | None
```

**`workflows/definition/stage_runner.py`** — one stage = today's two calls,
done on the server. It reuses `PromptList.render_prompt` and the existing JSON
prompt, so the output matches today. The cumulative context is built from
`results`, the way `buildCumulativeContext` does it in the browser:

```python
class StageRunner:
    def __init__(self, chat_manager, prompts_chat, prompts_guided, model_config, data_repository): ...   # runs prompts like /api/prompt
    def generate_cards(self, stage, brief, context, refine) -> list[dict]
    def generate_spec(self, stage, brief, context, cards) -> str
```

Card JSON is parsed with a Python port of `extractTopLevelJsonArray`, which
keeps ADR 004's "no structured output framework" decision. Cards are saved with
`data_repository.save_cards(...)`, as the UI does today, so the board and the
pinboard still see them.

**`workflows/definition/graph.py`** — one data-driven loop, not 15 hard-coded nodes:

```python
def build_definition_graph(runner: StageRunner, stages: dict, checkpointer):
    def run_stage(state):
        stage = stages[state["stage_keys"][state["index"]]]
        writer = get_stream_writer()
        writer({"type": "stage_started", "stage": stage["key"]})
        ctx = cumulative_context(state["results"], stages)
        cards = runner.generate_cards(stage, state["brief"], ctx, state.get("refine"))
        spec = runner.generate_spec(stage, state["brief"], ctx, cards)
        return {"results": {stage["key"]: {"cards": cards, "spec": spec}}, "refine": None}

    def review(state) -> Command[Literal["run_stage", "advance"]]:
        if state["auto_pilot"]:
            return Command(goto="advance")
        decision = interrupt({"stage": state["stage_keys"][state["index"]]})
        if decision["action"] == "refine":
            return Command(goto="run_stage", update={"refine": decision["instruction"]})
        if decision["action"] == "edit":
            key = state["stage_keys"][state["index"]]
            return Command(goto="advance", update={"results": {key: {**state["results"][key], "cards": decision["cards"]}}})
        return Command(goto="advance")

    def advance(state):
        return {"index": state["index"] + 1}

    g = StateGraph(DefinitionState)
    g.add_node("run_stage", run_stage, retry_policy=RetryPolicy(max_attempts=3))
    g.add_node("review", review)
    g.add_node("advance", advance)
    g.add_edge(START, "run_stage")
    g.add_edge("run_stage", "review")
    g.add_conditional_edges("advance", lambda s: "run_stage" if s["index"] < len(s["stage_keys"]) else END)
    return g.compile(checkpointer=checkpointer)
```

`review` has no static outgoing edge, because `Command` decides where it goes.

**`app/orchestration/checkpointer.py`** — a `SqliteSaver` in a file next to
`data_repository.db_path`. Needs `langgraph-checkpoint-sqlite`. Open question
1 in doc 01 decides whether it shares the same database file.

**`app/api/api_orchestrator.py`**

| Route | Purpose |
|---|---|
| `GET  /api/orchestrator/definition/stages` | Stage list (replaces the hard-coded UI config when the toggle is on) |
| `POST /api/orchestrator/definition/runs` | `{project_id, brief, stage_keys, auto_pilot}` → SSE. `thread_id` is returned in a header, like `chatSessionId` today |
| `POST /api/orchestrator/definition/runs/{thread_id}/resume` | `{action: approve \| refine \| edit, instruction?, cards?}` → SSE, continues with `Command(resume=...)` |
| `GET  /api/orchestrator/definition/runs/{thread_id}` | Current state from the checkpointer (reload, recover after a restart) |

The SSE stream uses `stream_mode=["custom", "updates"]` and maps them to `step`,
`content` and `interrupt` events.

### Modified

| File | Change |
|---|---|
| `app/orchestration/toggles.py` (new) | `AgentToggles.from_env()` for the four `AGENTS_*` switches. `app.py` uses it instead of reading env vars one by one. |
| `app/api/api_features.py` | Take `AgentToggles` and add the four flags to the response, so `workflow.js` can choose. |
| `app/llms/chat_events.py` | Add `EventType.STEP` and `INTERRUPT` (and `TOOL_CALL` if the UI wants it), sent as `event: <type>` blocks. |
| `app/api/boba_api.py` | Register `ApiOrchestrator` when `AGENTS_DEFINITION` is on. |
| `app/app.py` | Build the checkpointer, `StageRunner` and the definition graph. |
| `ui/src/pages/workflow.js` | With `AGENTS_DEFINITION` on, a new `useDefinitionRun` hook replaces `handleGenerateDeliverables`, `handleGenerateFollowUp` and the auto-pilot countdown. Otherwise, the current code runs as it does today. |
| `ui/src/hooks/use_definition_run.js` (new) | Start, resume and reload a run, and keep stage state from SSE events. |
| `ui/src/app/_workflow_stage_review.js` | Approve, refine and edit call `/resume` when the toggle is on. |
| `app/pyproject.toml` | `langgraph-checkpoint-sqlite` |

### Tests

- Graph tests with a fake `StageRunner`: stages run in order; it stops at
  `review`; `refine` reruns the same stage with the instruction; auto-pilot
  runs straight through; a new graph on the same SQLite file resumes the
  interrupted run (the restart test).
- `StageRunner` parity: for a fixed brief, the rendered prompts match what the
  browser sends today.
- UI: vitest for `useDefinitionRun` with a mocked SSE stream.

---

## Level 3 — Parallel (Delivery waves)

> **Status: implemented** — OpenSpec change
> `openspec/changes/add-parallel-delivery-waves/` (spec, design, tasks).
> Where the code differs from the sketch below:
>
> - **Graph:** `plan → start_wave =Send=> run_task ×N → join → gate`. `start_wave`
>   decides which of the wave's tasks run (dependents of failed tasks are
>   skipped); `join` is the fan-in (results through an `operator.add` reducer);
>   `gate` is the review `interrupt` with `continue | retry | stop`. A clean last
>   wave ends without a gate.
> - **Code between waves:** the gate lists the wave's PRs to review and merge;
>   delivery tasks branch off the default branch (`execute_task(...,
>   base_on_predecessors=False)`), so a task with several dependencies sees all
>   of them once merged.
> - **Planner** also reports a dependency on an open task outside a limited run,
>   and warns about dependencies whose PR is still in review.
> - **Runs** advance in a worker thread (`api/orchestrator_runs.py`, shared with
>   Level 2), so a run keeps going without the page; `max_concurrency` (1–10,
>   default 3) caps parallel tasks.
> - `CodeDevelopmentService` gained a lock around task-list writes (parallel
>   tasks could lose each other's status updates) and `set_task_status`.
> - **Toggle:** `AGENTS_DELIVERY`; one checkpoint store shared with Level 2. UI:
>   the "Deliver in waves" panel on the Tasks page.

### New

**`workflows/delivery/planner.py`** — waves come from task dependencies
(Kahn layering) instead of the UI's `parallelGroup` labels. A pure function,
easy to test:

```python
def plan_waves(tasks: list[dict]) -> list[list[dict]]:
    """Layer tasks so each wave only depends on earlier waves. Raises on cycles or unknown deps."""
```

**`workflows/delivery/state.py` + `graph.py`**

```python
class DeliveryState(TypedDict):
    project_id: str
    waves: list[list[dict]]
    wave_index: int
    results: Annotated[list, operator.add]      # one entry per finished task, all waves

class TaskInput(TypedDict):
    project_id: str
    task: dict

def build_delivery_graph(dev_service: CodeDevelopmentService, data_repository, checkpointer):
    def plan(state):
        tasks = data_repository.get_tasks(project_id=state["project_id"])
        return {"waves": plan_waves(open_tasks(tasks)), "wave_index": 0}

    def fan_out(state):
        if state["wave_index"] >= len(state["waves"]):
            return END
        return [Send("run_task", {"project_id": state["project_id"], "task": t})
                for t in state["waves"][state["wave_index"]]]

    def run_task(inp: TaskInput):
        writer = get_stream_writer()
        t = inp["task"]
        res = dev_service.execute_task(            # unchanged, still runs Pi in E2B
            wbs_code=t.get("wbsCode", ""), title=t["title"], task_id=t["id"],
            summary=t.get("summary", ""), dependencies=t.get("dependencies", []),
            project_id=inp["project_id"],
            on_log=lambda line: writer({"type": "task_log", "task": t["id"], "line": line}),
        )
        return {"results": [{"task_id": t["id"], **res}]}

    def join(state) -> Command[Literal["fan_out_node", "__end__"]]:
        wave_ids = {t["id"] for t in state["waves"][state["wave_index"]]}
        failed = [r for r in state["results"] if r["task_id"] in wave_ids and not r.get("success")]
        if failed:
            decision = interrupt({"wave": state["wave_index"], "failed": [r["task_id"] for r in failed]})
            if decision["action"] == "stop":
                return Command(goto=END)
            # "continue": move on; "retry": replan from the remaining open tasks
        return Command(goto="fan_out_node", update={"wave_index": state["wave_index"] + 1})

    g = StateGraph(DeliveryState)
    g.add_node("plan", plan)
    g.add_node("fan_out_node", lambda s: {})        # routing anchor
    g.add_node("run_task", run_task, retry_policy=RetryPolicy(max_attempts=2))
    g.add_node("join", join)
    g.add_edge(START, "plan")
    g.add_edge("plan", "fan_out_node")
    g.add_conditional_edges("fan_out_node", fan_out, ["run_task", END])
    g.add_edge("run_task", "join")
    return g.compile(checkpointer=checkpointer)
```

Run it with `config={"max_concurrency": 3, ...}`, which matches today's
`ThreadPoolExecutor(max_workers=3)`. Task status updates (`execute_task`
already calls `_update_task_in_repo`) keep the Kanban board live.

**Routes** in `api_orchestrator.py`:

| Route | Purpose |
|---|---|
| `POST /api/orchestrator/delivery/runs` | `{project_id, task_ids?}` → SSE of `step` / `task_log` / `interrupt` |
| `POST /api/orchestrator/delivery/runs/{thread_id}/resume` | `{action: continue \| retry \| stop}` |
| `GET  /api/orchestrator/delivery/runs/{thread_id}` | State, for reload |

Delivery runs can take an hour. Run the graph in a background worker that writes
to the checkpointer. The SSE route streams from it and can reconnect with the
`GET`. Don't tie a run's life to one HTTP request.

### Modified

| File | Change |
|---|---|
| `ui/src/pages/tasks.js` | With `AGENTS_DELIVERY` on, a "Run all waves" action starts a delivery run and shows per-task logs. The existing per-wave button stays as the legacy path. |
| `app/llms/code_development_service.py` | **None.** `execute_wave` stays for the legacy path until it's retired. |

**Optional — parallel definition stages.** Add `depends_on` to `stages.yaml`
(for example, cost, legal and NFRs depend only on requirements). Then reuse
`plan_waves` to fan stages out with `Send` in the level 2 graph.

### Tests

- `plan_waves`: a linear chain, a diamond, independent tasks, a cycle (raises),
  an unknown dependency (raises).
- Graph with a fake `dev_service`: tasks within a wave overlap (barrier-based
  fake), one failure doesn't cancel its siblings, `interrupt` on failure,
  `continue` and `stop` both work, and no more than 3 run at once.

---

## Level 4 — Multi-agent coordination (Haiven orchestrator)

> **Status: implemented** — OpenSpec change
> `openspec/changes/add-haiven-coordinator/` (spec, design, tasks).
> Where the code differs from the sketch below:
>
> - **Workflows are start-and-watch tools, not subagents.** `as_subagent` was
>   dropped: the Definition and Delivery graphs run for hours and pause at their
>   own `interrupt()`s, so nested they would block the chat turn and pull their
>   review gates into the chat. The coordinator gets `start_definition`,
>   `preview_delivery`, `start_delivery`, `run_status`, `project_tasks` and
>   `definition_stages` (`orchestration/agents/haiven/tools.py`). A start returns
>   a run id at once (`GraphRuns.start`, a run with no HTTP stream); the run is
>   an ordinary run of its workflow, reviewed on its own page.
> - **Approval before spend:** `interrupt_on` for the two start tools
>   (approve / edit / reject in the chat).
> - **Research subagent** instead of the Level 1 explore agent: built from the
>   existing `knowledge_search_tool` / `web_search_tool`, with the active
>   project's pinned skills, read-only. Level 1 is not a prerequisite.
> - **Shared start rules:** `orchestration/workflows/start_rules.py`, used by the
>   workflow routes and the tools.
> - `write_todos` is not a `create_deep_agent` default in deepagents 0.7.38; the
>   coordinator adds `TodoListMiddleware` itself.
> - **API:** `POST /api/orchestrator/chat`, `.../chat/{thread_id}/resume`,
>   `GET .../chat/{thread_id}` (`api/api_haiven_chat.py`). **UI:** `/haiven`
>   (Haiven Coordinator); run cards link to `/tasks?deliveryRun=` and
>   `/workflow?definitionRun=`. The page is also in `server.py`'s allowed paths.
> - **Toggle:** `AGENTS_ORCHESTRATOR`, effective only with `AGENTS_DEFINITION`
>   or `AGENTS_DELIVERY` on. Exposing the coordinator over A2A is deferred.
> - **Internal A2A** (`AGENTS_A2A_INTERNAL`, OpenSpec change `add-internal-a2a`):
>   Research, Definition and Delivery are A2A agents under `/a2a/<agent>/`
>   (`api/api_a2a.py`, `orchestration/a2a/`), and the coordinator reaches them
>   with `ask_agent` / `start_agent_task` / `agent_task_status`. An A2A task is
>   the run it started (task id = run id). Calls go to an in-process sub-app by
>   default. The next step is running Delivery as its own service and setting
>   `A2A_AGENT_URL_DELIVERY`.
> - **Routing eval:** `tests/test_REAL_CALLS_coordinator_routing.py`
>   (opt-in, `HAIVEN_COORDINATOR_EVAL=true`).

### New

**`app/orchestration/agents/haiven.py`**

```python
def build_haiven_orchestrator(model, *, explore_spec, definition_graph, delivery_graph,
                              skills_backend, checkpointer):
    return create_deep_agent(
        name="haiven",
        model=model,
        system_prompt=HAIVEN_ORCHESTRATOR_PROMPT,     # which line does what; ask before Delivery
        tools=[read_project_status],
        subagents=[
            explore_spec,                              # level 1 agent: prompt + tools + skills
            as_subagent("definition", definition_graph, "Run the project-definition stages for a brief"),
            as_subagent("delivery", delivery_graph, "Build the open WBS tasks wave by wave"),
        ],
        skills=["/skills/"],                           # native skills replace load_skill here
        backend=skills_backend,                        # read-only view of the knowledge pack
        interrupt_on={"task": True},                   # confirm before spending sandbox time
        checkpointer=checkpointer,
    )
```

- **`as_subagent`** is a thin wrapper graph. The `task` tool hands a subagent a
  message, but the definition and delivery graphs expect a `brief` and a
  `project_id`. The wrapper turns the message into that input, and the result
  back into a message. Check the exact compiled-subagent API in the
  `deep-agents-orchestration` skill before building.
- Subagents don't inherit skills, so `explore_spec` gets `skills=["/skills/"]`
  explicitly. `load_skill` (level 1) is no longer needed here, but stays for
  the standalone explore agent until it moves under the orchestrator.
- **Backend:** a read-only `FilesystemBackend(root_dir=<knowledge_pack>, virtual_mode=True)`,
  or a `StoreBackend` loaded at startup in containers. Reject writes.

**Routes**

| Route | Purpose |
|---|---|
| `POST /api/orchestrator/chat` | Free-form request → SSE (todos, subagent steps, content, interrupts) |
| `POST /api/orchestrator/chat/{thread_id}/resume` | Approve or reject an interrupted `task` |
| `/.well-known/agent-card.json` + A2A endpoint | Expose the orchestrator over A2A (check the current `a2a-sdk` before building) |

### Modified

| File | Change |
|---|---|
| `app/pyproject.toml` | `deepagents` (plus the A2A SDK) |
| `app/app.py` | Build the orchestrator from the level 1–3 parts it already has |
| `ui/src/pages/orchestrator.js` (new) + `_navigation_items.js` | A chat page that shows the plan (todos) and subagent progress. Hidden unless `AGENTS_ORCHESTRATOR` is on |

### Tests

- Routing evals: a small dataset of requests with the expected subagent
  ("compare these two options" → explore; "define a project for X" → definition).
- Interrupt before delivery is always raised.

---

## Clean-up (after all four toggles have been on for a release)

Delete the legacy explore and knowledge chat, `StreamingChat.run_with_document`,
the browser workflow loop, `execute_wave`, the toggles and the `if` branches at
each enabling point. Delete `ChatClient` and its LiteLLM stream only if Studio card
generation has moved to `chat_model_for` too.

## Dependency summary

| Level | Add to `app/pyproject.toml` |
|---|---|
| 0 | none (`langgraph` and `ChatLiteLLM` are already installed; pin `langgraph` explicitly when level 2 starts using it directly) |
| 2 | `langgraph-checkpoint-sqlite` |
| 4 | `deepagents`, A2A SDK |
