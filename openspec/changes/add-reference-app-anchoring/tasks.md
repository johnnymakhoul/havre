## 1. Toggle and project field

- [x] 1.1 Add `reference_apps_enabled()` (`REFERENCE_APPS_ENABLED`, default false), `ConfigService.is_reference_apps_enabled()`, and the flag in `/api/features` (design D8); verify unit tests for unset / true and the features response
- [x] 1.2 Store `referenceApps` on project create and update in the JSON and SQLite repositories, like `github`; accept it in the `api_persistence.py` models with validation (name, repoUrl, runtime required; unique names → 400) (design D7); verify repository and API tests for save, update-without-field, and invalid entries

## 2. Resolver and installer

- [x] 2.1 Add `ReferenceApp`, runtime normalisation and `ReferenceAppResolver.resolve(project_id, runtime, mode, name)` in `app/llms/sandbox/reference_apps.py` (design D1); verify unit tests: disabled → None, project name match, runtime match, tag match, unknown name, node/react/typescript equivalence, defaults used for seed only
- [x] 2.1b Return the effective runtime from `resolve`: a named reference sets it in seed mode, a mismatched named reference is rejected in anchor mode (design D1); verify unit tests for both
- [x] 2.2 Load default references from `<knowledge pack>/reference-apps/*/reference.yaml` (design D5); verify tests on a temp folder: valid manifest found, missing manifest ignored, missing folder → no defaults
- [x] 2.3 Add `ReferenceInstaller.install(sandbox, ref_app, target_dir, keep_git)` for git and local references: shallow clone by branch or SHA with the token in `envs` and the credential helper, local text-file upload with skips, seed re-init, anchor `chmod`, conventions detection, SHA read (design D2); verify with a recording fake sandbox: commands per case, token absent from every command string, skipped files, returned SHA and conventions path, failure returns None

## 3. PoC spikes

- [x] 3.1 Inject the resolver and installer into `PocSandboxService` (defaulting to a disabled resolver) and wire one resolver in `boba_api.py` / `ApiPoc` (design D1); verify existing PoC tests pass unchanged
- [x] 3.2 Apply seed / anchor per design D3 in `execute_poc` / `_execute_with_sandbox`, falling back through the order on install failure; add `reference_app` to `PocExecutionRequest` (design D9); verify tests: seed from project ref (no static files written), seed from default, static fallback, clone failure → next source, PoC on repo → anchor, explicit files → anchor
- [x] 3.3 Extend `generate_spike_prompt` for seed / anchor (design D4); verify the prompt is byte-identical with no reference and contains the reference section otherwise
- [x] 3.4 Add `templateSource`, `referenceName`, `referenceSha` to every PoC result, including error results (design D6); verify in the tests above

## 4. WBS tasks

- [x] 4.1 Inject the resolver and installer into `CodeDevelopmentService` and wire in `boba_api.py`; after the target clone, anchor to the resolved project reference (design D3); verify with the fake sandbox that `/home/user/reference` is installed read-only and default references are never used
- [x] 4.1b Detect the target repo's runtime after the clone (with the toggle on; a detected runtime wins, see design Implementation notes) (design D1); verify tests for package.json, pyproject.toml and no marker
- [x] 4.2 Extend `generate_wbs_prompt` with the reference section and the target-conventions line (design D4); verify the three prompt scenarios of the spec, including byte-identical output when there is nothing to anchor to
- [x] 4.3 Record `templateSource`, `referenceName`, `referenceSha` on the execution record and the returned result; redact the reference token in task logs; verify tests for anchored, unanchored and clone-failure tasks

## 5. UI

- [x] 5.1 Add a "Reference apps" section to `_project_selector.js` (list, add, edit, remove; name, repo URL, ref, runtime, tags, conventions path, token), saved with the project and hidden when `REFERENCE_APPS_ENABLED` is off; mirror the field in `_local_store.js` if projects are stored there; verify vitest component tests for add/save, reopen shows entries, toggle off hides the section

## 6. Default reference (knowledge pack)

- [ ] 6.1 Document the `reference-apps/<name>/reference.yaml` format in the knowledge pack README and add one small `node-api` starter with a `CONVENTIONS.md` (in the knowledge-pack repo, committed separately); verify a seed run picks it up locally

## 7. Verification

- [x] 7.1 Run the full backend suite and the UI suite; verify no new failures beyond the known ones
- [ ] 7.2 With E2B and Gemini configured and the toggle on, run a node PoC spike with a project reference, one with only the default, and a WBS task anchored to a reference; check the logs show no token, the PR has no reference files, the records carry the provenance fields, and the generated code follows the reference's conventions
- [ ] 7.3 With the toggle off, run a PoC spike and confirm the static templates and prompt are as before
