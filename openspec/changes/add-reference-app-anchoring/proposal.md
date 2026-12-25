## Why

The in-sandbox coding agent (Pi) has nothing real to copy. PoC spikes start from hardcoded Node and Python stubs in `PocSandboxService.generate_default_files_for_adr` (`AdrSpikeSolution`, a placeholder test, a README) that reflect no architecture or convention the team uses. WBS tasks in `CodeDevelopmentService` clone the target repo, but the prompt gives the agent no pattern to follow beyond the Definition of Done. Generated code therefore drifts from how the team builds software, and reviewers fix the same convention gaps (logging, error handling, layering, test style) over and over.

A **reference application** — a real repo the team keeps as the example of how things should be built — gives the agent that pattern. This change anchors sandbox runs to one (see https://martinfowler.com/articles/exploring-gen-ai.html, "reference application"). Drift detection against the reference is a follow-up change.

## What Changes

- A project can list **reference apps** (`referenceApps`: name, repo URL, ref, runtime, tags, optional conventions file). Havre can also ship **default reference apps** per runtime in the knowledge pack (`reference-apps/<name>/`).
- Sandbox runs use a reference in one of two modes:
  - **Seed** (greenfield PoC spikes): the reference app, at its pinned ref, becomes the starting code in `/home/user/app`, replacing the static templates.
  - **Anchor** (WBS tasks, and PoCs on an existing repo): the reference is placed read-only in `/home/user/reference`, next to the target repo, and the prompt tells Pi to follow its patterns.
- Reference resolution order: project reference app → Havre default reference for the runtime (seed only) → static templates (seed only). With no reference, anchor mode points the prompt at the target repo's own `AGENTS.md` / `CONVENTIONS.md` if present.
- Each PoC result and WBS execution record stores `templateSource` and `referenceSha` (and `referenceName`).
- Reference repos are cloned with the token passed through the environment, never in the command line or logs.
- New toggle `REFERENCE_APPS_ENABLED` (off by default), reported by `/api/features`. Off: behaviour is exactly as today.
- UI: a "Reference apps" section in the project settings, next to the GitHub section.

No breaking changes. The static templates remain as the last fallback.

## Capabilities

### New Capabilities
- `reference-app-anchoring`: project and default reference apps, reference resolution, seed and anchor modes in the sandbox, prompt anchoring, provenance on results, the toggle, and the project settings UI.

### Modified Capabilities
<!-- None: openspec/specs is empty; sandbox behaviour has no spec yet. -->

## Impact

- **Code**: new `app/llms/sandbox/reference_apps.py` (resolver, providers); `app/llms/poc_sandbox_service.py` (seed/anchor, prompt, result fields); `app/llms/code_development_service.py` (anchor, prompt, execution record); `app/api/api_poc.py`, `app/api/api_persistence.py` (request/project fields); `app/persistence/json_data_repository.py`, `app/persistence/sqlite_data_repository.py` (`referenceApps` on create/update); `app/config_service.py`, `app/api/api_features.py`; wiring in `app/api/boba_api.py`.
- **UI**: `ui/src/app/_project_selector.js` (reference apps section), `ui/src/app/_local_store.js` if projects are mirrored there.
- **Knowledge pack**: optional `reference-apps/` folder; none shipped is fine (falls back to static).
- **Storage**: `referenceApps` is a new key in the project JSON; no schema migration.
- **Sandbox cost**: one extra shallow clone per run that has a reference (seconds).
- **Dependencies**: none new.
- **Follow-ups (not in this change)**: drift detection and "close gaps" (`GitHubService.get_latest_commit` / `compare_commits`, `lastAnchoredSha`, orchestrator tool); a prebuilt E2B template with Node 22 and Pi installed.
