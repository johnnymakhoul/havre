## Why

Bugs and feature ideas come up in team chat and are lost, or someone has to copy them into a tracker by hand. Havre can already turn a described task into a tested draft pull request; what is missing is noticing the request and carrying it there. This change adds the smallest complete loop: from a Discord conversation, to a GitHub issue, to a draft pull request.

## What Changes

- With `AGENTS_FACTORY` on, Havre reads **one Discord channel** and its threads. Nobody has to mention it.
- When a conversation goes quiet, a model decides whether it contains a bug or feature request. Everything else is dropped and not stored.
- For a request, Havre asks at most one question if something essential is missing, looks for a duplicate, and otherwise creates **one GitHub issue** and links it in a Discord thread.
- When a listed approver reacts with ✅, Havre builds the issue with the existing coding agent and posts the **draft pull request**. ❌ closes the issue. Nothing is built without that ✅.
- It starts in **watch mode**: it only lists what it would have done, on a new Factory page.
- GitHub access uses a **GitHub App** installed on one repository, with one-hour tokens.
- Three fixes the loop depends on, which also apply to today's task, delivery and PoC runs:
  - The GitHub token no longer stays in a sandbox; the Havre server pushes the finished work.
  - A failing sandbox command is reported as a result. Today the E2B SDK raises instead, so the "tests failed, retry" step is never reached.
  - Login cookies are signed with a private secret instead of one published in the source. Everyone is **logged out once**.

The factory is off by default. The three fixes are always on.

## Capabilities

### New Capabilities
- `discord-intake`: what is read, how a conversation becomes a request, clarification, duplicates, issue creation, watch mode, privacy and limits.
- `factory-build`: approval, building an issue into a draft pull request, reporting, restart, GitHub App access and the Factory page.

- `agent-credential-boundaries`: where GitHub tokens may exist, how work leaves a sandbox, which branches may be pushed, and how failed commands are reported.
- `session-signing`: how login cookies are signed.

### Modified Capabilities
<!-- None: openspec/specs has no archived capabilities. -->

## Impact

- **Backend**: new `app/factory/` package and `app/api/api_factory.py`; optional parameters on `CodeDevelopmentService.execute_task`; `poc_sandbox_service.py`, `app/llms/sandbox/`, `github_service.py`, `config_service.py`, `api_features.py`, `boba_api.py`, `app.py`, `server.py`.
- **Docker image**: needs `git`, for the server-side push.
- **Behaviour change**: existing runs whose tests fail now retry as designed, which can lengthen them.
- **UI**: a basic Factory page and its navigation item.
- **Dependencies**: `discord.py`; `cryptography` declared directly (already installed) for GitHub App sign-in.
- **Storage**: `agent_ops.db` and a generated `session_secret` file next to the app's data.
- **External systems**: messages of the watched channel are sent to the configured model provider.
- **Setup by the operator**: a Discord bot with the Message Content intent, and a GitHub App.
- **Later**: Slack, several channels or repositories, reviewing pull requests, reproducing bugs before building, starting the Project Definition workflow for larger ideas, schedules.
