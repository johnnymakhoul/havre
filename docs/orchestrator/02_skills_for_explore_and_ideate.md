# Agent skills for VS2 Explore & ideate

Status: proposal. Builds on [01_seams_value_streams_product_lines.md](01_seams_value_streams_product_lines.md).

Idea: give each section of Explore & ideate (ADR, Volere constraints, TOGAF
baseline, PBS, WBS, TCO, and so on) an **agent skill**. A skill is a `SKILL.md`
with front matter (`name`, `description`) plus optional `references/` and
`templates/`. An agent loads it on demand (progressive disclosure).

## 1. What a "section" is today

`app/resources/prompts_chat/` holds 40 prompts. Most come in pairs: a **cards**
prompt (first step) and a **spec/report** prompt (follow-up). For example,
`adr_cards.md` + `adr_madr_spec.md`, and `cost_analysis_cards.md` +
`cost_analysis_tco_report.md`. `prompt_flows.yaml` then links each first step
to follow-ups **across sections**. For example, market research cards can be
followed by the Volere, NFR, TCO, legal, SDLC and spec prompts.

Each prompt mixes three different things in one always-loaded block:

| Part | Example (ADR) | Changes when… |
|---|---|---|
| **Task** | "identify the critical ADRs…" | the product flow changes |
| **Method know-how** | MADR / Nygard format, the six decision domains, how to weigh options | the practice evolves |
| **Output contract** | card JSON fields, `output_framing` | the UI changes |

The method know-how is repeated between the cards prompt and its spec prompt.
`adr_cards.md` is about 700 words and `adr_madr_spec.md` about 375. Neither can
draw on another section's method unless that method is copied in.

## 2. Verdict: yes — but load skills differently per step

Skills fit the **method know-how** part. Whether the agent should *discover*
them depends on the step:

| VS2 step | Who picks the section? | How to use the skill | Agent loop? |
|---|---|---|---|
| **Generate cards** (`/api/prompt`, json) | The user, explicitly | **Preload**: the section's `SKILL.md` is put into the system prompt deterministically | **No.** It stays one streamed, structured call. Discovery would add a round trip and no value. |
| **Spec / report follow-up** (`/api/prompt/follow-up`) | The user picks the follow-up, which is often in **another** section | Preload the follow-up's skill. Let the model **pull** the original section's skill if it needs to. | Optional, light |
| **Explore a card / iterate / enrich** (`/api/prompt/explore`, `/iterate`, `_enrich_card.js`) | Nobody — it's an open question | **On demand**: all section skills are available, and the agent loads what the question needs | **Yes** — this is where skills pay off |

Example: a user exploring an ADR card asks *"what does this do to our latency
budget and cloud cost?"* The explore agent loads `nfr-architecture-characteristics`
and `cost-analysis-tco`, reads the project's NFR and cost cards through a
tool, and answers. Today that thread only has the ADR prompt's text.

## 3. Shape of a section skill

The skills live in the **knowledge pack**, next to the prompts, so the
knowledge pack stays the single place where content is maintained:

```
<knowledge-pack>/skills/
└── architecture-decision-records/
    ├── SKILL.md                 # when to use, MADR/Nygard method, decision domains, quality bar
    ├── references/
    │   ├── madr-template.md
    │   ├── option-evaluation.md # how to weigh options against Volere / TOGAF / cost inputs
    │   └── worked-example.md
    └── templates/
        └── card.schema.json     # output contract for the cards step
```

```markdown
---
name: architecture-decision-records
description: Identify, evaluate and write Architecture Decision Records in MADR/Nygard format. Use when generating ADR cards, writing an ADR spec, or when a question needs a decision weighed against constraints, NFRs or cost.
---
```

The prompts get thinner and point to their skill through front matter. This is
seam **S5** (prompt metadata) from doc 01:

```yaml
identifier: adr-cards-4f8a1c6e
type: "cards"
skill: architecture-decision-records   # new
```

`adr_cards.md` keeps only the task and the output contract. `adr_madr_spec.md`
keeps only the spec task. Both share one method.

Keep skills **content only** (no `scripts/`) while they are served from the API
process. If card-JSON validation is wanted (the ADR 004 reliability problem), do
it in Python with the schema file, not by letting the model run code.

## 4. Where it plugs in (transitional)

```mermaid
flowchart TD
    REQ[VS2 request] --> R{endpoint switch}
    R -->|cards / follow-up| LEG["Legacy JSONChat / StreamingChat<br/>prompt = task + preloaded SKILL.md"]
    R -->|"explore / iterate / enrich<br/>AGENTS_EXPLORE on"| AG["Explore agent<br/>skills = knowledge-pack/skills (read-only)<br/>tools = retrieve_knowledge, read_project_cards, update_card"]
    R -->|"AGENTS_EXPLORE off"| LEG2[Legacy explore chat]
    SK[(knowledge-pack/skills)] --> LEG
    SK --> AG
    SK --> P3[PL3 Definition stages]
    SK --> P4[PL4 Pi coding agent]
    SK --> EXT[MCP / download for Claude Code, Cursor]
```

Steps, each shippable on its own:

1. **Skills as content, legacy path.** `PromptList.render_prompt` adds the
   `SKILL.md` body when a prompt has `skill:`. There is no agent and no toggle;
   the output should match today's. This proves the content split. The test is
   a parity run of each cards prompt before and after.
2. **Explore agent behind `AGENTS_EXPLORE` (roadmap level 1).** `explore`
   (then knowledge chat) is routed to an agent session that loads skills on
   demand. Same SSE events, so the UI is unchanged. `thread_id` = `chatSessionId`.
   `iterate` and `enrich` follow once explore is proven.
3. **Reuse across product lines.** Level 2 Definition stages preload the same
   skills. At level 3 the Pi coding agent gets the relevant skill copied into
   its sandbox (for example the ADR skill for a PoC spike). The MCP server and
   the download page offer the skills as an installable pack.
4. **Remove** method text from the prompts and drop the legacy explore chat.

### How skills are loaded, per roadmap level

Start simple: no Deep Agents until level 4.

| Level | Skill loading |
|---|---|
| **1 — Agent with tools** | Plain LangChain `create_agent`. The system prompt lists the skill catalogue (`name` + `description` from each `SKILL.md`). A read-only `load_skill(name)` tool returns the body, and `load_skill_reference(name, file)` returns a file under `references/`. This is progressive disclosure built from two tools, with no write access to the pack. |
| **2 — Sequential** | Each stage node preloads its section's skill. No discovery is needed. |
| **3 — Parallel** | Workers get the skill for their task (copied into the sandbox for the Pi agent). |
| **4 — Multi-agent** | Deep Agents' native skills (`create_deep_agent(skills=[...], backend=...)`) replace the `load_skill` tool. Use a read-only `FilesystemBackend(root_dir=<pack>, virtual_mode=True)`, or a `StoreBackend` loaded at startup in a container. Subagents don't inherit skills, so pass them explicitly. |

The `SKILL.md` format is the same at every level, so content written for level 1
works unchanged at level 4.

## 5. Risks

- **Skill quality is the product.** Splitting prompts into task and method can
  silently change outputs. Step 1 exists to catch that with a parity check
  before any agent is involved.
- **Latency on explore.** Every skill load is a tool call. Keep `description`s
  sharp so the agent loads one or two skills, not all of them.
- **Discovery quality.** About 20 skills is a manageable catalogue, but their
  descriptions must be distinct (for example "TOGAF baseline" and "TOGAF gap
  analysis").
- **Two copies of content during the transition.** Until step 4, method text
  exists in both the prompt and the skill. Do step 1 one section at a time, and
  delete the prompt text as each one moves.

## Open questions

1. Is a "section" for you the cards+spec pair (about 20 skills), or the
   workflow `sectionKey` groups (analysis, architecture, specification,
   project management — 4 skills with many references each)? This proposal
   uses the pair: finer skills give sharper on-demand loading.
2. Do the skills belong in the sample knowledge pack
   (`haiven-sample-knowledge-pack`) or in `app/resources` with the current
   prompts?
3. Should iterate (bulk JSON rewrite of all cards) stay a plain call? It
   needs a strict output contract more than know-how.
