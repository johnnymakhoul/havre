## ADDED Requirements

### Requirement: Projects can list reference apps
A project SHALL accept a `referenceApps` list whose entries have a `name`, `repoUrl` and `runtime`, and optionally a `ref`, `tags`, `conventionsPath` and `token`. Creating or updating a project SHALL store the list as given, and an update without `referenceApps` SHALL leave it unchanged. Saving SHALL be rejected with 400 when an entry lacks `name`, `repoUrl` or `runtime`, or when two entries share a `name`.

#### Scenario: Save reference apps
- **WHEN** a client updates a project with `referenceApps: [{name: "api-ref", repoUrl: "https://github.com/acme/api-ref", runtime: "node"}]`
- **THEN** reading the project returns that list

#### Scenario: Update without the field
- **WHEN** a project has reference apps and a client updates only its name
- **THEN** the reference apps are unchanged

#### Scenario: Invalid entry
- **WHEN** a client saves two entries named `api-ref`
- **THEN** the request is rejected with 400 and the project is unchanged

### Requirement: Havre default reference apps
The system SHALL treat each folder under `<knowledge pack>/reference-apps/` that contains a valid `reference.yaml` (with at least `runtime`) as a default reference app named after the folder. Folders without a valid `reference.yaml` SHALL be ignored. A missing `reference-apps` folder SHALL mean there are no default references.

#### Scenario: Default reference discovered
- **WHEN** the knowledge pack has `reference-apps/node-api/reference.yaml` with `runtime: node`
- **THEN** a seed run for runtime `node` in a project without reference apps uses `node-api`

#### Scenario: Folder without manifest
- **WHEN** a folder under `reference-apps/` has no `reference.yaml`
- **THEN** it is never used as a reference

### Requirement: Reference resolution order
For each sandbox run the system SHALL pick at most one reference app, in this order: (1) the project reference app named in the request, if any; (2) the first project reference app whose `runtime` matches the run's runtime, or else whose `tags` include it; (3) for seed runs only, a default reference app matched the same way. Runtimes `node`, `javascript`, `typescript` and `react` SHALL match each other. A requested name that matches no entry SHALL be ignored with a notice in the run log.

#### Scenario: Project reference wins
- **WHEN** a project has a `node` reference app and the knowledge pack has a `node` default, and a node PoC spike runs with no repo
- **THEN** the project reference app is used

#### Scenario: Named reference
- **WHEN** a project has two `node` reference apps and a PoC request names the second
- **THEN** the second is used

#### Scenario: Unknown name
- **WHEN** a PoC request names a reference app the project does not have
- **THEN** the run logs a notice and resolves as if no name was given

### Requirement: The reference and the run share one language
A run SHALL never be given a reference app of another runtime. In seed mode, a named reference app SHALL set the run's runtime to its own, and the run log SHALL say so. In anchor mode, a named reference app whose runtime differs from the run's SHALL be rejected with a notice in the run log, and resolution SHALL continue by runtime match. For a WBS task, when reference apps are enabled, the run's runtime SHALL be the one detected from the cloned target repo (`package.json` → node; `pyproject.toml`, `requirements.txt` or `setup.py` → python) whenever one is detected, and the run log SHALL say so.

#### Scenario: Named reference sets the spike's language
- **WHEN** a node PoC spike with no repo names a python reference app
- **THEN** the spike is seeded from that reference and runs as a python spike

#### Scenario: Mismatched named reference in anchor mode
- **WHEN** a PoC spike on a node repo names a python reference app and the project also has a node reference app
- **THEN** the run logs a notice and is anchored to the node reference app

#### Scenario: Python target detected
- **WHEN** a WBS task with the default runtime runs on a target repo that has `pyproject.toml`, and the project has a node and a python reference app
- **THEN** the task is anchored to the python reference app

### Requirement: Seed mode for greenfield PoC spikes
When a PoC spike runs with no caller files and no GitHub repo, and a reference app resolves, the system SHALL place that reference at its `ref` in `/home/user/app` as the starting code, without its git history, instead of writing the static templates. When none resolves, the system SHALL write the static templates as today.

#### Scenario: Seed from a project reference
- **WHEN** a node PoC spike runs with no repo and the project has a node reference app pinned to SHA `abc1234`
- **THEN** `/home/user/app` holds that reference's files at `abc1234`, it has a fresh git history, and no static template file is written

#### Scenario: Seed from a default reference
- **WHEN** a python PoC spike runs with no repo, the project has no reference apps, and the knowledge pack has a python default
- **THEN** `/home/user/app` holds the default reference's text files

#### Scenario: No reference available
- **WHEN** a PoC spike runs with no repo and no reference resolves
- **THEN** the static templates are written exactly as before this change

### Requirement: Anchor mode for runs on an existing codebase
When a WBS task runs, or a PoC spike runs on a GitHub repo or on caller files, and a project reference app resolves, the system SHALL place that reference read-only in `/home/user/reference` next to the target in `/home/user/app`. Default reference apps SHALL NOT be used in anchor mode. The target repo's handling (clone, branch, tests, PR) SHALL be unchanged.

#### Scenario: WBS task anchored
- **WHEN** a WBS task runs for a project with a node reference app
- **THEN** the reference is at `/home/user/reference`, files under it are not writable, and the task's branch and PR contain no file from it

#### Scenario: Defaults are not anchors
- **WHEN** a WBS task runs for a project with no reference apps and the knowledge pack has defaults
- **THEN** nothing is placed at `/home/user/reference`

### Requirement: Prompts point the agent at the reference
In anchor mode with a reference, the agent's prompt SHALL include a reference section that gives `/home/user/reference`, the reference's name and SHA, its conventions file when one is found (the configured `conventionsPath`, else `AGENTS.md`, `CONVENTIONS.md` or `CONTRIBUTING.md`), and instructions to follow its patterns, not copy its business logic and not modify it. In seed mode with a reference, the prompt SHALL say the project was started from that reference and to keep its structure and conventions. In anchor mode with no reference, if the target has `AGENTS.md` or `CONVENTIONS.md`, the prompt SHALL tell the agent to follow it. In every other case the prompt SHALL be unchanged from before this change.

#### Scenario: Anchored prompt
- **WHEN** a WBS task is anchored to `api-ref` whose repo has a `CONVENTIONS.md`
- **THEN** the prompt names `/home/user/reference`, `api-ref`, its SHA and `/home/user/reference/CONVENTIONS.md`

#### Scenario: Target conventions without a reference
- **WHEN** a WBS task runs with no reference and the target repo has `AGENTS.md`
- **THEN** the prompt tells the agent to follow `/home/user/app/AGENTS.md`

#### Scenario: Nothing to anchor to
- **WHEN** a WBS task runs with no reference and the target has no conventions file
- **THEN** the prompt equals the prompt produced before this change

### Requirement: A reference that cannot be placed does not fail the run
If placing a reference fails (clone error, missing ref, missing local folder), the system SHALL log a notice and continue as if no reference had resolved: seed runs fall back to the next source in the resolution order, anchor runs continue without a reference.

#### Scenario: Clone fails in seed mode
- **WHEN** a seed run's project reference cannot be cloned and a default reference exists
- **THEN** the run logs a notice and seeds from the default reference

#### Scenario: Clone fails in anchor mode
- **WHEN** a WBS task's reference cannot be cloned
- **THEN** the task runs as it would with no reference and records `templateSource: "none"`

### Requirement: Reference credentials stay out of commands and logs
The system SHALL clone a reference app with its token (the entry's `token`, else the project's GitHub token) supplied through the sandbox command's environment, not in the command text, and SHALL redact that token from run logs.

#### Scenario: Private reference
- **WHEN** a private reference app is cloned with a token
- **THEN** no executed command string and no log line contains the token

### Requirement: Runs record what they were anchored to
Every PoC result and WBS execution record SHALL include `templateSource` (`project-reference`, `default-reference`, `static` or `none`), `referenceName` (or null) and `referenceSha` (the git SHA used, or null for default references, static templates and none).

#### Scenario: Anchored task record
- **WHEN** a WBS task anchored to `api-ref` at SHA `abc1234…` finishes
- **THEN** its execution record has `templateSource: "project-reference"`, `referenceName: "api-ref"`, `referenceSha: "abc1234…"`

#### Scenario: Static PoC
- **WHEN** a PoC spike seeds from the static templates
- **THEN** its result has `templateSource: "static"`, `referenceName: null`, `referenceSha: null`

### Requirement: Feature toggle
Reference apps SHALL be used only when `REFERENCE_APPS_ENABLED` is true; it SHALL default to false and be reported by `/api/features`. When false, every run SHALL behave as before this change apart from recording `templateSource` (`static` for static seeds, `none` otherwise) with null reference fields.

#### Scenario: Toggle off
- **WHEN** `REFERENCE_APPS_ENABLED` is unset and a project has reference apps
- **THEN** PoC spikes use the static templates, nothing is placed at `/home/user/reference`, and prompts are unchanged

#### Scenario: Features endpoint
- **WHEN** a client reads `/api/features` with `REFERENCE_APPS_ENABLED=true`
- **THEN** the response has `REFERENCE_APPS_ENABLED: true`

### Requirement: Manage reference apps in project settings
When the toggle is on, the project settings SHALL show a "Reference apps" section where the user can add, edit and remove reference apps (name, repo URL, ref, runtime, tags, conventions path, optional token) and save them with the project. When the toggle is off the section SHALL be hidden.

#### Scenario: Add a reference app
- **WHEN** the user adds a reference app in the project settings and saves
- **THEN** the project is saved with the new `referenceApps` entry and it is shown on reopening the settings

#### Scenario: Toggle off hides the section
- **WHEN** `/api/features` reports `REFERENCE_APPS_ENABLED: false`
- **THEN** the project settings show no Reference apps section
