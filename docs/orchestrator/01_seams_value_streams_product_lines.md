# Orchestrator refactor — Seams, value streams and product lines

Status: analysis (no code changed yet). Branch: `71-orchestrator-agent-and-a2a`.

Goal: move Haiven from "one prompt → one LLM call, chained by the browser" to an
orchestrator pattern, where agents (an LLM with tools, or a graph of them) do the
work. We do this as a **transitional architecture**: the new agentic path and the
legacy path live side by side, behind enabling points, until legacy is removed.

This document does three things:

1. Lists the **seams** in today's code and the **enabling point** for each.
2. Extracts the **value streams** (end-to-end flows that deliver value).
3. Extracts the **product lines**, and says where an agent belongs in each.

It finishes with the transitional architecture and the order to do it in.

---

## 1. How Haiven works today (what the seams sit in)

Every LLM-backed request goes down the same narrow pipe:

```mermaid
flowchart TD
    UI[React UI pages] -->|SSE fetch| EP["FastAPI endpoint<br/>(ApiBasics, ApiMultiStep, ApiScenarios,<br/>ApiCreativeMatrix, ApiCompanyResearch)"]
    EP -->|render prompt| PL[PromptList<br/>knowledge-pack prompts + metadata]
    EP --> BASE["HaivenBaseApi<br/>stream_text_chat / stream_json_chat"]
    BASE --> CM["ChatManager<br/>streaming_chat / json_chat"]
    CM --> MEM[ServerChatSessionMemory<br/>+ DataRepository]
    CM -->|create_chat| CHAT["StreamingChat / JSONChat<br/>(HaivenBaseChat)"]
    CHAT -->|RAG| KM[KnowledgeManager<br/>FAISS similarity search]
    CHAT --> CC[ChatClient.stream]
    CC --> LL[llmCompletion → LiteLLM]
    CHAT -->|ChatEvent| FMT[ChatEventFormatter] --> UI

    UI2[tasks.js / PoC UI] --> DEV["ApiDevelopment / ApiPoc"]
    DEV --> SVC[CodeDevelopmentService<br/>PocSandboxService]
    SVC --> SB["SandboxStrategy (E2B)<br/>Pi coding agent + Gemini"]
    SVC --> GH[GitHubService]
```

Two facts shape the whole refactor:

- **Orchestration lives in the browser today.** The 15-stage project workflow
  (`ui/src/pages/workflow.js:286`, `handleGenerateDeliverables`) loops over stages
  defined as data in `ui/src/app/_workflow_config.js`. It builds a cumulative
  context, calls `/api/prompt`, parses the cards, then calls
  `/api/prompt/follow-up`. "Auto-pilot" is a timer in React. The backend only
  ever sees one stateless prompt at a time.
- **There is already one agent, but it is a black box.** Code development and
  PoC run the Pi coding agent inside an E2B sandbox
  (`app/llms/code_development_service.py:172`, `app/llms/poc_sandbox_service.py:158`).
  Haiven drives it with shell commands. It has no tools from Haiven, and Haiven
  has no visibility into its steps.

---

## 2. Seams and enabling points

A seam is a place where behaviour can change without editing that place. The
enabling point is where we decide which behaviour to use. Ranked from lowest
(model call) to highest (whole workflow).

| # | Seam | Kind | Where | Enabling point | What it lets us insert |
|---|------|------|-------|----------------|------------------------|
| S1 | `llmCompletion` | Link seam | `app/llms/litellm_wrapper.py:12` | Module import (tests already patch it) | Swap the raw model call. Too low for agents — no tools, no messages beyond text. Keep for legacy only. |
| S2 | `ChatClient.stream` / `ChatClientFactory.new_chat_client` | Object seam | `app/llms/clients.py:112`, `:212` | `ChatClientFactory`, built in `App.__init__` (`app/app.py`) | A tool-calling chat model (LangChain `BaseChatModel` built from the same `ModelConfig`). This is where "call an LLM" gets a LangChain-native implementation. |
| S3 | `ChatManager.create_chat` closures | Object seam (factory) | `app/llms/chats.py:557`, `:581` | `ChatManager`, injected into every API class | Return an **agent session** instead of `StreamingChat`/`JSONChat`. It must honour the same session contract: `run(message)` yielding formatted events, `memory`, `log_run`, `memory_as_text`. |
| S4 | `HaivenBaseApi.stream_text_chat` / `stream_json_chat` | Object seam (template method) | `app/api/api_basics.py:82`, `:171` | The `HaivenBaseApi` subclass, or a router injected into it | **Main choke point.** Five API classes and nine endpoints go through these two methods. A router here can send one `chat_category` or `prompt_id` to an agent and leave the rest on legacy. |
| S5 | Prompt metadata routing | Configuration seam | `app/api/api_basics.py:404–415` (`produces_json_output`, `grounded`) | Front matter of the knowledge-pack prompt (`.md`) | Add `executor: agent:<name>` to a prompt and the router picks it up. **The knowledge pack decides per prompt, with no code change.** |
| S6 | `BobaApi.add_endpoints` | Registration seam | `app/api/boba_api.py:62` | `BobaApi` + config toggle | Register new routers (`ApiOrchestrator`, `/api/agents/...`, A2A endpoints) next to the legacy ones. |
| S7 | Wire events `ChatEvent` / `ChatEventFormatter` | Contract seam | `app/llms/chat_events.py:17`, `:87` | `EventType` enum | Agents emit the same `content`, `metadata`, `token_usage` and `error` events, so the UI keeps working. Add new events (`step`, `tool_call`, `interrupt`) that old UIs ignore. |
| S8 | Session state | Object seam | `ServerChatSessionMemory` (`app/llms/chats.py:341`), `DataRepository` | Injected into `ChatManager` | Map an agent's `thread_id` to `chatSessionId`. A LangGraph checkpointer can sit beside the existing repository (SQLite already exists). |
| S9 | Sandbox strategy | Object seam (strategy) | `SandboxStrategyFactory.get_strategy` (`app/llms/sandbox/factory.py:13`) | `sandbox_provider` in config | Already a clean seam. Keep it. The coding agent stays a sandboxed sub-worker. |
| S10 | Dev/PoC services | Object seam (constructor DI) | `ApiDevelopment(dev_service=…)`, `ApiPoc(poc_service=…)` | `BobaApi` wiring | Wrap `execute_task` / `execute_wave` / `execute_poc` as **tools** for an orchestrator without changing them. |
| S11 | Retrieval | Object seam | `KnowledgeBaseDocuments.similarity_search_on_multiple_documents` (`app/knowledge/documents.py:154`) | `KnowledgeManager` | Expose it as a retriever **tool**. Today RAG is hard-wired inside `StreamingChat.run_with_document`. |
| S12 | Client-side workflow | Data + feature-toggle seam | `_workflow_config.js` (stage data), `workflow.js:286` (loop), `feature_toggle.js` + `/api/features` | A feature toggle (server or localStorage) | Switch the workflow page from "browser loops over `/api/prompt`" to "one server-side orchestrator run, streamed". Stage definitions are already data, so they move to the server unchanged. |

### Seams that are missing or weak (fix when a level needs them, not up front)

- **No session interface.** `HaivenBaseChat` is a concrete base class, and the
  "chat session protocol" in S3 is implicit. That's fine for now:
  `ServerChatSessionMemory` accepts any object with the same methods, so
  `AgentChatSession` can duck-type it without inheriting RAG logic.
- **The routing logic is inlined in the endpoint.** In `/api/prompt` the choice
  between JSON and text, and the Perplexity routing, are `if` statements in the
  handler. Pull them into an `ExecutionRouter` only once three or more entry
  points branch the same way; until then, one `if` per endpoint is simpler.
- **`prompts_guided` is built inside `BobaApi`** with a hard-coded path
  (`PromptsFactory("./resources/prompts_guided")`). It should be injected like
  everything else, per `AGENT.md`.
- **The Pi coding agent's prompt is an f-string inside the service**
  (`generate_wbs_prompt`). It is a prompt seam only by editing. Move it to the
  knowledge pack like other prompts.
- **Grounded routing is split across two places.** `metadata.get("grounded", True)`
  at `app/api/api_basics.py:415` looks as if it defaults to Perplexity, but
  `PromptList.__init__` (`app/prompts/prompts.py`) already sets `grounded: False`
  when a prompt leaves it out. So the behaviour is right, but the default lives
  in the loader while the decision lives in the endpoint. The router should own
  both.

---

## 3. Value streams

A value stream is an end-to-end flow, from a user's trigger to the value they
get. Each stream lists its steps and which code serves it.

```mermaid
flowchart LR
    subgraph VS1[VS1 Ask & learn]
      a1[Question] --> a2[Retrieve knowledge] --> a3[Grounded answer]
    end
    subgraph VS2[VS2 Explore & ideate]
      b1[Prompt + context] --> b2[Cards] --> b3[Edit / iterate] --> b4[Follow-up / explore]
    end
    subgraph VS3[VS3 Research]
      c1[Company / tool name] --> c2[Web-grounded research] --> c3[Canvas]
    end
    subgraph VS4[VS4 Define the project]
      d1[Initial brief] --> d2[15 stages: objectives → … → WBS] --> d3[Reviewed dossier] --> d4[Kanban tasks]
    end
    subgraph VS5[VS5 Build & deliver]
      e1[Task / ADR] --> e2[Coding agent in sandbox] --> e3[Tests pass] --> e4[Draft PR / preview]
    end
    VS4 -->|WBS → tasks| VS5
    VS2 -.->|pinned cards as context| VS4
```

| Value stream | Trigger → outcome | Endpoints | UI | LLM shape today |
|---|---|---|---|---|
| **VS1 Ask & learn** | Question → answer grounded in the knowledge pack | `/api/prompt` with `document`, `/api/knowledge/*` | `chat.js`, `knowledge-chat.js` | Chat with RAG fixed inline (query rewrite + FAISS + answer) |
| **VS2 Explore & ideate** | A prompt → editable cards → deeper threads | `/api/prompt` (json), `/api/prompt/iterate`, `/api/prompt/follow-up`, `/api/prompt/explore`, `/api/make-scenario`, `/api/creative-matrix` | `cards.js`, `scenarios.js`, `creative-matrix.js`, `_chat_exploration.js` | One structured-output call per step. The user is the orchestrator. |
| **VS3 Research** | Company or AI tool → research canvas | `/api/research` (+ prompts with `grounded`) | `company-research.js` | One Perplexity call |
| **VS4 Define the project** | Brief → 15-stage dossier → WBS | `/api/prompt` (json) + `/api/prompt/follow-up` per stage | `workflow.js`, `_workflow_stage_review.js`, `_workflow_dossier_handoff.js` | **Multi-step chain run by the browser**, with cumulative context, human review per stage and auto-pilot |
| **VS5 Build & deliver** | WBS task or ADR → code, tests, PR or preview | `/api/development/*`, `/api/poc/*`, `/api/projects/{id}/github/*` | `tasks.js` (kanban), PoC panel | Opaque coding agent (Pi + Gemini) in E2B, with waves in a thread pool |

Supporting (not value streams on their own, but every stream uses them): the
knowledge pack (prompts, contexts, documents), projects and persistence, models
and config, auth and API keys, and distribution (MCP server, prompt and rule
downloads).

**What this tells us:** VS4 and VS5 are where the value is **multi-step**, and
where orchestration already exists, in the wrong place (browser) or in a black
box (sandbox). VS1 gains from an agent (retrieval becomes a tool the model calls
when needed). VS2 and VS3 are mostly single calls. An agent adds little there,
except as a capability the orchestrator can call.

---

## 4. Product lines — and where agents go

A product line is a group of value streams that share users, data and a reason
to change. Each line can evolve on its own, and each is a natural home for one
agent (or none).

```mermaid
flowchart TB
    subgraph PL0["PL0 Platform (shared capabilities → tools)"]
      K[Knowledge pack: prompts, contexts, documents]
      P[Projects & persistence]
      M[Model config]
      S[Sandbox + GitHub]
    end
    subgraph PL1["PL1 Assist + PL2 explore  (VS1, VS2)"]
      A1[[L1 Explore & Assist agent<br/>LangChain create_agent<br/>tools: retrieve, cards, load_skill]]
    end
    subgraph PL2["PL2 Studio generation  (VS2, VS3)"]
      A2[(Card generators<br/>plain model calls +<br/>preloaded skill)]
    end
    subgraph PL3["PL3 Project Definition  (VS4)"]
      A3[[L2 Definition workflow — sequential<br/>LangGraph StateGraph<br/>stage nodes + review interrupts]]
    end
    subgraph PL4["PL4 Delivery  (VS5)"]
      A4[[L3 Delivery workflow — parallel<br/>LangGraph Send per wave<br/>execute_task, open_pr]]
      PI[Pi coding agent in sandbox]
      A4 --> PI
    end
    TOP{{"L4 Haiven orchestrator — multi-agent<br/>Deep Agents supervisor<br/>subagents = L1, L2, L3"}}
    TOP --> A1 & A2 & A3 & A4
    A1 & A3 & A4 --> PL0
    A3 -->|calls generators as tools| A2
```

| Product line | Value streams | Agent? | Pattern level (§6) | Layer (per LangChain's decision table) | Why |
|---|---|---|---|---|---|
| **PL0 Platform** | supports all | No — becomes **tools** | used from level 1 | — | Retrieval, prompt rendering, project read/write, skills, sandbox and GitHub are capabilities an agent calls. They are not agents. |
| **PL2 Studio** — explore / iterate / enrich | VS2 | **Yes**, single agent | **1 — agent with tools** | LangChain `create_agent` | Exploring a card is open-ended and often needs another section's method. A small fixed tool set covers it: retrieve knowledge, read project cards, load a section skill. Card *generation* stays a plain model call with the section skill preloaded (see [02](02_skills_for_explore_and_ideate.md)). Generators are later exposed as tools. |
| **PL1 Assist** | VS1 | **Yes**, same agent | **1 — agent with tools** (second entry point) | LangChain `create_agent` | Knowledge chat is the explore agent without a card in focus. The model decides when to retrieve, which replaces the forced query-rewrite call. |
| **PL3 Project Definition** | VS4 | **Yes** | **2 — sequential** | LangGraph `StateGraph` | Stages in a fixed order, with cumulative state and a human review between stages. These map directly to nodes, state and `interrupt()`. Auto-pilot means "no interrupt". This moves the loop from `workflow.js` to the server. |
| **PL4 Delivery** | VS5 | **Yes** | **3 — parallel** | LangGraph fan-out (`Send`) per WBS wave, with the sandbox coding agent as a worker | Waves in dependency order, tasks within a wave in parallel, then join, verify and open a PR. Today this is a thread pool. The Pi agent stays as is, behind S9 and S10. |
| **Haiven orchestrator** | across lines | **Yes, last** | **4 — multi-agent coordination** | Deep Agents supervisor, with the level 1–3 agents and graphs as subagents | Only worth it once levels 1–3 exist. It routes a free-form request ("define and start building X") to Definition, then Delivery, and uses explore along the way. It also suits A2A exposure (the branch name). |

Placement rule: **agents live at product-line boundaries, tools live in the
platform.** No agent reaches into another line's internals. Lines talk through
tools or as subagents of the top orchestrator.

---

## 5. Transitional architecture

Legacy and agentic paths coexist. Each request is routed at the enabling points
above. Defaults stay legacy until a line is proven.

```mermaid
flowchart TD
    REQ[Request] --> EP[Endpoint]
    EP --> R{"agent dependency injected?<br/>(one if per endpoint, S4)"}
    R -->|"no (switch off)"| LEG[Legacy ChatManager → StreamingChat / JSONChat]
    R -->|"yes (switch on)"| AG[AgentChatSession]
    AG --> G[LangChain agent / LangGraph graph]
    G --> T[Tools wrapping PL0 services]
    G --> LLM["Chat model built from ModelConfig (S2)"]
    LEG --> EV[ChatEvent stream — same wire format S7]
    AG --> EV
    EV --> UI
    AG -.thread_id = chatSessionId.-> MEM[(Session memory / checkpointer S8)]
    LEG -.-> MEM
```

Building blocks (new code only, legacy untouched):

1. **`chat_model_for(model_config)`** (at S2, level 0) — `ModelConfig` → LangChain
   chat model with tool calling, reading the same `config.yaml`. The legacy
   `ChatClient` is kept.
2. **`AgentChatSession`** (at S3 and S7, level 0) — streams an agent through the
   existing `ChatEvent` classes and keeps `memory` as `HaivenMessage`s, so session
   persistence works unchanged.
3. **Tool layer** (from level 1) — thin wrappers over `KnowledgeManager`,
   `PromptList`, `DataRepository`, `CodeDevelopmentService` and `GitHubService`.
   They have no new behaviour.
4. **Switches** — one env var per level (`AGENTS_EXPLORE`, `AGENTS_DEFINITION`,
   `AGENTS_DELIVERY`, `AGENTS_ORCHESTRATOR`). `app.py` injects the agent
   dependency only when its switch is on; the endpoint's single `if` checks for
   it. From level 2 the flags are also exposed through `/api/features`, so the
   UI (S12) can pick the server-side workflow or the browser loop.
5. **Parity checks** — run both paths on the same inputs (offline, through
   LangSmith datasets) before flipping a default. Characterization tests
   already exist (`test_chats.py`, `test_api.py`) and guard the legacy path.

---

## 6. Roadmap: four levels, simplest first

Each level adds **one** new pattern on top of the previous one, and is shipped
behind its own toggle before the next one starts. Every level reuses what the
one before built: the level 1 tools become the level 2 nodes, the level 2 graph
gains fan-out at level 3, and levels 1–3 become subagents at level 4.

```mermaid
flowchart LR
    L0["Level 0<br/>Model + agent session<br/>(nothing wired)"] --> L1
    L1["Level 1<br/>Agent with tools<br/>Explore & Assist"] --> L2
    L2["Level 2<br/>Sequential<br/>Project Definition"] --> L3
    L3["Level 3<br/>Parallel<br/>Delivery waves"] --> L4
    L4["Level 4<br/>Multi-agent coordination<br/>Haiven orchestrator"]
```

### Level 0 — Two building blocks (prerequisite)

- `chat_model_for(model_config)` (S2) and `AgentChatSession` (S3, S7). Two new
  files, no existing file changed, no new dependency. They are built and
  tested, but nothing calls them yet.
- Everything else (router, toggles module, new event types, session protocol)
  waits until a level needs it. See doc 03 for the list.
- **Switch:** none. **Done when:** the new unit tests pass and the existing ones
  are untouched.

### Level 1 — Agent with tools

One agent, one loop: the model calls tools until it can answer.

```mermaid
flowchart LR
    U[User question on a card] --> A((Explore agent<br/>create_agent))
    A -->|tool call| T1[retrieve_knowledge]
    A -->|tool call| T2[read_project_cards]
    A -->|tool call| T3[load_skill]
    T1 & T2 & T3 --> A
    A --> R[Streamed answer]
```

- **Where:** VS2 explore (`/api/prompt/explore`), then knowledge chat (VS1) as a
  second entry point to the same agent.
- **Build:** LangChain `create_agent` with three read-only tools over PL0:
  `retrieve_knowledge` (S11), `read_project_cards` (`DataRepository`), and
  `load_skill(name)`, which returns a section's `SKILL.md`. The skill catalogue
  (names and descriptions) goes in the system prompt. This gives progressive
  disclosure with no extra framework.
- **Toggle:** `AGENTS_EXPLORE`. Session `thread_id` = `chatSessionId`.
- **Legacy retired when:** the explore chat and `StreamingChat.run_with_document`
  are no longer routed to.
- **Exit criteria for level 2:** traces show sensible tool use (one or two calls,
  not loops), answers are at least as good as legacy on a fixed question set,
  and latency is acceptable.

### Level 2 — Sequential (prompt chaining / pipeline)

Fixed steps in a fixed order. Each step's output is the next step's input.

```mermaid
flowchart LR
    S([brief]) --> N1[Stage 1<br/>cards → spec] --> H1{review?} --> N2[Stage 2] --> H2{review?} --> N3[…] --> W[WBS stage] --> E([dossier + tasks])
```

- **Where:** VS4 Project Definition. The 15 stages from `_workflow_config.js`
  move to the server as data (YAML in the knowledge pack).
- **Build:** LangGraph `StateGraph`. State = brief, plus cards and spec per stage
  (today's "cumulative context"). Each stage node is a deterministic call:
  model + preloaded section skill + structured output. Between stages,
  `interrupt()` for review, skipped when auto-pilot is on. Needs a checkpointer
  (see open question 1).
- **Endpoint:** `/api/orchestrator/definition` (SSE, resume after interrupt).
  `workflow.js` switches by toggle (S12).
- **Toggle:** `AGENTS_DEFINITION`.
- **Legacy retired when:** the browser loop in `workflow.js` is unused.
- **Exit criteria for level 3:** a full run survives a server restart mid-flow,
  and review/resume works from the UI.

### Level 3 — Parallel (fan-out / fan-in)

Independent units of work run at the same time, then are joined.

```mermaid
flowchart LR
    P[Plan waves from WBS dependencies] --> W1{{Wave 1}}
    W1 -->|Send| T1[task A] & T2[task B] & T3[task C]
    T1 & T2 & T3 --> J1[join + verify] --> W2{{Wave 2}} --> D[Draft PRs]
```

- **Where:** VS5 Delivery. Today `execute_wave` uses a `ThreadPoolExecutor(max_workers=3)`.
- **Build:** LangGraph `Send` fan-out per wave, with a concurrency limit that
  matches today's three workers. Each worker node calls the existing
  `CodeDevelopmentService.execute_task` unchanged (S10); the Pi agent stays in its
  sandbox (S9). Waves are planned deterministically from the task dependencies.
  The join node collects results and updates the task board.
- **Optional second use:** Definition stages that don't depend on each other
  (for example cost, legal and NFRs once requirements exist) can run in parallel
  inside the level 2 graph. This needs a stage dependency map first.
- **Toggle:** `AGENTS_DELIVERY`.
- **Legacy retired when:** the `execute_wave` thread pool is unused.
- **Exit criteria for level 4:** one failed task doesn't sink its wave, and a
  partial wave can be retried.

### Level 4 — Multi-agent coordination

A coordinator decides **which** agent or workflow to run, and passes results
between them.

```mermaid
flowchart TB
    U[Free-form request] --> O{{Haiven orchestrator<br/>Deep Agents}}
    O -->|task| E[Explore agent — level 1]
    O -->|task| D[Definition graph — level 2]
    O -->|task| V[Delivery graph — level 3]
    D -->|WBS| V
```

- **Where:** across product lines, for requests like "define this project and
  start building the first wave".
- **Build:** a Deep Agents supervisor. The level 1 agent and the compiled level 2
  and 3 graphs are registered as subagents. Deep Agents' native skills support
  replaces the `load_skill` tool here. Skills are not inherited by subagents, so
  pass them explicitly. Expose the orchestrator over A2A.
- **Toggle:** `AGENTS_ORCHESTRATOR` (new route only, nothing legacy to replace).

### Clean-up

Once all toggles have defaulted to on for a release, delete the legacy paths,
the toggles, and the `ChatClient`/LiteLLM stream if nothing else uses it.

---

## Open questions for you

1. Should LangGraph checkpoints (needed from level 2) live in the existing
   SQLite repository, or a separate store?
2. Is LangSmith available (tracing and parity datasets), or should parity
   checks be local only?
3. Should A2A exposure wait for level 4, or should the level 1 agent be exposed
   over A2A early as a test?
