## Context

See proposal.md for the problem. Today:

- `PocSandboxService.execute_poc` uses `generate_default_files_for_adr(title, content, runtime)` when the caller gives no `files` and no GitHub repo. With a repo, `_execute_with_sandbox` clones it into `/home/user/app` and writes no template. The prompt comes from `generate_spike_prompt`.
- `CodeDevelopmentService.execute_task` always clones the project's target repo into `/home/user/app`, builds the prompt with `generate_wbs_prompt`, runs Pi, runs tests, and records an execution record on the task (`record_execution`).
- Both services take a `SandboxStrategy` by constructor; `SandboxInstance` offers `write_file`, `run_command(envs=…)` and nothing more. Both are built in `api/boba_api.py` (`CodeDevelopmentService`) and `api/api_poc.py` (`PocSandboxService`, defaulted inside `ApiPoc`).
- Projects are JSON documents in the data repository; `github` (`repoUrl`, `defaultBranch`, `token`, `draftPr`) is copied on create and replaced on update. The UI edits it in `_project_selector.js`.
- The knowledge pack path comes from `ConfigService.load_knowledge_pack_path()`; the pack is its own repo, mounted at `/knowledge-pack` in the container.
- Feature toggles are env flags read through helpers in `config_service.py` (`_env_flag`) and reported by `/api/features`.

## Goals / Non-Goals

**Goals:**
- One resolver decides which reference (if any) a run uses, shared by both services.
- Pi reads the reference itself; the prompt carries only a path and a conventions-file pointer, so prompt size does not grow with the reference.
- With the toggle off, or with nothing configured, behaviour and outputs are as today.
- Every run records what it was anchored to.

**Non-Goals:**
- Drift detection, `lastAnchoredSha`, "close gaps" tasks and an orchestrator drift tool (follow-up change).
- A prebuilt E2B template (follow-up).
- Moving the *target* repo clone off a token-in-URL (existing behaviour, unchanged here; only the new reference clone avoids it).
- Anchoring existing repos to Havre's default references (see D3).
- Binary files in default references (see D5).

## Decisions

### D1. `ReferenceAppResolver` + `ReferenceApp` value, in `app/llms/sandbox/reference_apps.py`
```
@dataclass
class ReferenceApp:
    name: str
    source: Literal["project-reference", "default-reference"]
    runtime: str                 # normalised: "node" | "python" | other as given
    tags: list[str]
    conventions_path: str | None # relative to the reference root
    repo_url: str | None         # project references
    ref: str | None              # branch, tag or SHA; None = repo default
    token: str | None            # project references
    local_path: str | None       # default references

class ReferenceAppResolver:
    def __init__(self, enabled: Callable[[], bool], defaults_dir: str | None, data_repository): ...
    def resolve(self, project_id, runtime, mode: Literal["seed","anchor"], name: str | None = None) -> ReferenceApp | None
```
Runtime is normalised the way the services already branch: `node|javascript|typescript|react → node`, `python → python`, anything else lower-cased as is.

Order:
1. Disabled → `None`.
2. The project's `referenceApps`: the entry whose `name` equals `name` if one was asked for; else the first entry whose `runtime` matches; else the first entry whose `tags` contain the runtime.
3. `mode == "seed"` only: the default reference in `defaults_dir` with the same rules.
4. `None` (callers fall back to static templates / no anchor).

A requested `name` that matches nothing resolves as if no name was given, and the run log says so. *Alternative:* fail the run — rejected; a stale name should not block a spike.

**Runtime of a named reference.** In seed mode a named reference sets the run's language: the spike's `runtime` becomes the reference's runtime (logged), since "start from this app" means its language. In anchor mode the target already has a language, so a named reference whose runtime does not match is rejected with a notice and resolution continues by runtime match. `resolve` therefore returns the effective runtime with the reference.

**Runtime of a WBS task.** `execute_task` defaults `runtime="node"`, which is wrong for a Python target. After the target clone the runtime is detected from the target (`package.json` → `node`; `pyproject.toml`, `requirements.txt`, `setup.py` → `python`; one `ls` command) and, when detected, used for resolution and the prompt instead of the default. An explicit non-default runtime from the caller is kept.

Both services receive the resolver by constructor (`reference_resolver=`). When not given they build one with the toggle off, so tests and other callers are unchanged. `boba_api.py` builds one resolver and passes it to `ApiPoc` and `CodeDevelopmentService`.

### D2. Placing a reference: `ReferenceInstaller.install(sandbox, ref_app, target_dir, *, keep_git) -> InstalledReference(sha, conventions_path)`
- **Project reference (git)**: `git clone --depth 1 [--branch <ref>] <url> <dir>`; if `ref` looks like a SHA (7–40 hex), clone without `--branch`, then `git fetch --depth 1 origin <sha> && git checkout <sha>`. The token goes in `envs={"HAVRE_REF_TOKEN": token}` and git reads it through
  `-c credential.helper='!f() { echo username=x-access-token; echo password=$HAVRE_REF_TOKEN; }; f'`,
  so it never appears in the command string or the logs. `sha = git rev-parse HEAD`.
  Token: the entry's own `token`, else the project's `github.token`, else none (public repo).
- **Default reference (local)**: walk `local_path`, `write_file` each text file under `target_dir` (skip `.git/`, `node_modules/`, files over 256 KB, and files that are not UTF-8). `sha = None`.
- `keep_git=False` (seed): `rm -rf <dir>/.git && git init -q` so the PoC starts as a fresh repo with no reference history.
- Anchor: `chmod -R a-w <dir>` after install.
- Conventions file: `conventions_path` if it exists in the installed tree, else the first of `AGENTS.md`, `CONVENTIONS.md`, `CONTRIBUTING.md` that exists (checked with one `ls` command), else `None`.

A failed install (clone error, missing path) logs a notice and the run continues as if no reference resolved (static seed / no anchor), with `templateSource` reflecting what was actually used. *Alternative:* fail the run — rejected; the reference is guidance, not an input the task needs.

### D3. Mode per run
| Run | `/home/user/app` holds | Mode | Fallbacks |
|---|---|---|---|
| PoC, no `files`, no GitHub repo | nothing yet | **seed** into `/home/user/app` | project ref → default ref → static templates |
| PoC with GitHub repo | target repo | **anchor** into `/home/user/reference` | project ref → none |
| PoC with explicit `files` | caller's files | **anchor** | project ref → none |
| WBS task | target repo | **anchor** | project ref → none |

Default references are seed-only: they are generic starters, and anchoring a real codebase to them would push foreign conventions onto it. *Alternative:* anchor to defaults too — rejected for that reason; a team that wants it adds the starter as a project reference.

### D4. Prompt changes
`generate_spike_prompt` and `generate_wbs_prompt` take an optional `reference: InstalledReference | None` and `target_conventions: str | None`.

- Anchor with a reference — appended section:
  ```
  ### REFERENCE APPLICATION
  A reference application is checked out read-only at /home/user/reference (<name>, <sha or "local">).
  It is the example of how this team builds software. Before writing code, read it
  [and its conventions file /home/user/reference/<conventions>]. Follow its structure,
  naming, logging, error handling, configuration and test style. Do not copy its
  business logic and do not modify files under /home/user/reference.
  ```
- Seed with a reference — the spike prompt's "Create all required source files" line becomes: *The project in /home/user/app was started from the reference application <name>; extend it, keep its structure and conventions [see <conventions>], and remove example code the spike does not need.*
- Anchor without a reference, target has a conventions file — one line: *Follow the conventions in /home/user/app/<file>.* Detected with the same `ls` check against the target.
- Otherwise prompts are byte-identical to today (asserted by test).

### D5. Default references in the knowledge pack
`<knowledge_pack>/reference-apps/<name>/` holds the starter's files plus `reference.yaml`:
```yaml
runtime: node            # required
tags: [node-api]
conventions: CONVENTIONS.md   # optional
```
Folders without a valid `reference.yaml` are ignored with a warning. The directory is read when resolving (no cache: it is small and the pack can change without restart). Missing directory → no defaults. Text files only (D2); a starter that needs binaries should be a project reference repo instead.

### D6. Provenance fields
PoC result dict and WBS execution record gain:
- `templateSource`: `project-reference | default-reference | static | none` (`static` only in seed mode; `none` = anchor mode with no reference)
- `referenceName`: string or null
- `referenceSha`: git SHA or null (default references and static)

The `referenceSha` recorded here is what the drift follow-up will compare against.

### D7. Project field `referenceApps`
List of `{name, repoUrl, ref?, runtime, tags?, conventionsPath?, token?}`. JSON and SQLite repositories copy it on create and replace it on update exactly like `github`. The API (`api_persistence.py` models) accepts it. Validation on save: `name` and `repoUrl` required, `name` unique within the project, `runtime` required. Tokens are returned to the UI as today's `github.token` is (no change to that behaviour), and redacted in logs.

### D8. Toggle
`REFERENCE_APPS_ENABLED` via `reference_apps_enabled()` / `ConfigService.is_reference_apps_enabled()`, reported in `/api/features`. The UI hides the Reference apps section when it is off. The resolver reads it per call, so the server need not restart.

### D9. PoC request field
`PocExecutionRequest.reference_app: Optional[str]` (name) is passed to the resolver. WBS tasks have no per-task choice in this change; they use the runtime match.

## Risks / Trade-offs

- [Pi ignores or half-follows the reference] → The prompt names concrete aspects to copy and the conventions file; effectiveness is checked manually in verification. Drift detection (follow-up) is the systematic check.
- [Pi copies reference business logic] → Prompt says not to; read-only mount stops edits but not copying. Reviewed in PRs as today.
- [Large reference repos slow sandbox start] → Shallow clone; defaults capped per file. Documented that references should be small exemplars.
- [Private reference repo with a different owner than the target] → Per-entry `token`; falls back to the project token.
- [Seed reference has its own tests that fail in the sandbox] → The spike's normal build/test step reports it; that is the reference's problem to fix, made visible.
- [Default reference text-only] → Acceptable for starters; noted in D5.

## Implementation notes (deviations found while building)

- **Spike prompt**: the reference section is appended to the spike prompt inside `_execute_with_sandbox`, after the reference is installed, instead of `generate_spike_prompt` taking a `reference` argument. The prompt can be caller-supplied (`PocExecutionRequest.prompt`), and the section can only be written once the install has succeeded. `generate_wbs_prompt` does take `reference` / `target_conventions` as designed.
- **WBS runtime detection**: `execute_task` cannot tell an explicit `runtime="node"` from the default (`api_development.py` passes `body.runtime or "node"`). So with the toggle on, a runtime detected from the cloned target always wins and is logged; the target's language is the truth in anchor mode. With the toggle off nothing is detected, so prompts are unchanged.
- **Target conventions line**: only added with the toggle on, so the toggle-off prompt stays byte-identical.
- **Error results**: PoC results returned before a sandbox exists (not configured) carry `templateSource` `static` (seed) or `none` (anchor) with null reference fields; WBS early failures carry `none`.
- **UI**: the editor lives in `ui/src/app/_reference_apps_editor.js` and is shown only in the project *settings* modal (not the Add Project modal); projects are mirrored in `_local_store.js` through the generic `updateProject`, which needed no change.

## Migration Plan

Nothing to migrate: `referenceApps` absent means none. Ship with the toggle off; turn on per environment. Rollback = toggle off.

## Open Questions

- Should WBS tasks get a per-task reference choice (e.g. from the task's tags)? Deferred until a project has more than one reference per runtime.
- Should the static templates be removed once default references ship? Kept for MOCK/offline and as the final fallback for now.
