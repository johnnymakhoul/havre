## 1. Safety fixes

- [x] 1.1 Return a `CommandResult` for `CommandExitException` in `E2BSandboxInstance.run_command`, still raising on timeout and transport errors (design D11); verify unit tests with a fake SDK that raises like the real one, for a failing command, a timeout and a success
- [x] 1.2 Check every `run_command` call in `code_development_service.py`, `poc_sandbox_service.py` and `reference_apps.py`, and add explicit handling where a failure must stop the run; verify tests that failing tests trigger the retry with their output, and that a failed setup still fails the run
- [x] 1.3 Move the credential helper to `llms/sandbox/git_access.py` and use it from `reference_apps.py`; verify `test_reference_apps.py` passes unchanged
- [x] 1.4 Clone through it in WBS tasks and PoC spikes, record the base SHA, and stop the run when the clone fails; verify tests that no command text or remote contains the token, that only fetch commands receive it, and that no agent starts after a failed clone
- [x] 1.5 Implement bundle export and server-side push (design D10); verify tests against local bare repositories for a normal push, a binary file, hooks and git config in the working copy, an oversized bundle, a rewritten base, a refused push to the default branch, and removal of the temporary folder after success and failure
- [x] 1.6 Replace the in-sandbox pushes with it, keeping delivery's forced push to its own branch; verify `test_delivery_attempts.py` and `test_code_development_service.py`, updated to assert the server-side push
- [x] 1.7 Apply token redaction to raised errors and server logs as well as run logs; verify a test where git fails with the token in its output
- [x] 1.8 Install `git` in the runtime image; verify `git --version` in the built image
- [x] 1.9 Implement `load_session_secret` and use it in `server.py` (design D12); verify tests for each scenario in the session-signing spec, including file mode 0600

## 2. Foundations

- [x] 2.1 Add `discord.py` and `cryptography` to `app/pyproject.toml`; verify the lock file updates and the existing backend suite passes
- [x] 2.2 Add the settings with one check that lists what is missing, and the flag in `/api/features` (design D8); verify unit tests for off, complete, each missing value, and `MOCK_AI` forcing watch mode
- [x] 2.3 Add the request and evaluated-conversation tables with conditional state changes (design D4); verify tests for reopening the file, competing changes, and the daily counts

## 3. GitHub App

- [x] 3.1 Implement sign-in, installation lookup and repository-limited tokens with renewal (design D7); verify tests with a generated key for a valid request, renewal near expiry, a missing installation, and no key or token in errors
- [x] 3.2 Add reading an issue, listing open issues, creating and closing an issue, and the repository's visibility to `GitHubService`; verify tests for paging and errors

## 4. Reading Discord

- [x] 4.1 Define `ChatSource` and a fake implementation for tests; verify the later intake and build tests need no Discord import
- [x] 4.2 Implement conversation grouping with a controllable clock; verify tests for the quiet period, threads, the 30-minute and 50-message limits, edits and deletions
- [x] 4.3 Implement the Discord source: channel and thread filter, bots and webhooks ignored, reactions, history, posting without notifications within the 2,000-character limit, and a clean stop; verify tests with stubbed library objects, including a missing Message Content intent
- [x] 4.4 Implement catching up after downtime and the first start (design D2); verify tests for a one-hour outage, a two-day outage, an already evaluated conversation, and a first start

## 5. Intake

- [x] 5.1 Implement the evaluation call with validation and one retry (design D3); verify tests with a scripted model for no request, two requests, an unknown message ID, an unknown issue number and invalid output
- [x] 5.2 Implement the question, its answer and its expiry; verify a test per scenario of that requirement, and that a second question is never asked
- [x] 5.3 Implement issue creation: duplicates, text rules, mentions, limit, public repository check, marker, and the Discord thread; verify a test per scenario, including a simulated stop after each external call
- [x] 5.4 Implement watch mode; verify a test that a complete evaluation makes no Discord or GitHub write
- [x] 5.5 Verify privacy with a test that sends a unique phrase through a dropped conversation and finds it in no database, checkpoint or log

## 6. Building

- [x] 6.1 Add the optional token function, text overrides and "tests ran" result to `execute_task` (design D6); verify new tests and that existing development and delivery tests pass unchanged
- [x] 6.2 Implement approval and rejection by reaction, including on reconnect (design D5); verify a test per scenario of both requirements
- [x] 6.3 Implement the build queue with its limits, the closed-issue and open-pull-request checks, reporting, retry, and failing interrupted builds at startup; verify a test per scenario, including a build longer than a token's lifetime

## 7. Wiring and page

- [x] 7.1 Start and stop the factory from `app.py` / `BobaApi`; verify tests that nothing connects when it is off and that rejected credentials do not stop Havre
- [x] 7.2 Add `/api/factory` (status and requests, read-only) and the page route in `server.py`; verify tests for 404 when off and for login being required
- [x] 7.3 Add the Factory page and navigation item; verify vitest for the list, links, watch-mode label, connection error, a script in a summary, and the item being hidden when off

## 8. Verification and docs

- [ ] 8.1 Add an end-to-end test with the fake chat, a fake GitHub and a scripted model: conversation, issue, ✅, draft pull request, with one restart in between; verify it passes repeatedly
- [ ] 8.2 Add an opt-in evaluation with a real model on about 20 invented conversations (bugs, features, small talk, rejected ideas, injected instructions); verify it runs and record the missed and wrong requests in this change
- [ ] 8.3 Write the setup guide: Discord bot, GitHub App, separate Gemini key, telling the channel, watch mode first, how to shut it off; verify the steps by using them for 8.5
- [ ] 8.4 Run the full backend and UI suites; verify no failures beyond the known baseline
- [ ] 8.5 With the user's Discord channel, GitHub App and test repository, and their agreement to post and spend sandbox time, run the loop for real in watch mode and then live; otherwise report it as not exercised for real
