## Context

See proposal.md for the motivation and specs/ for the behaviour. What shapes the approach:

- Havre is one server process, often without a public address. Discord delivers events over a WebSocket that the bot opens, so this works from a laptop.
- Reading message text needs Discord's privileged Message Content intent, switched on in the developer portal. Bots in 100 or more servers also need Discord's approval; a private bot does not.
- `CodeDevelopmentService.execute_task` already clones, runs the coding agent, retries on failing tests and opens a draft pull request. It accepts an existing issue and a fixed branch name. It takes a token as a value at the start, and writes task-specific titles.
- Task and PoC runs clone with the token in the URL, which git keeps in `.git/config`, and push from the sandbox after the agent ran. `reference_apps.py` already fetches safely, with a credential helper that reads the token from one command's environment.
- `E2BSandboxInstance.run_command` returns an exit code, but the SDK raises `CommandExitException` for a non-zero one. Unit test fakes return the code, which hides this.
- `server.py` signs cookies with `"!secret"`. The runtime image has no `git`.

## Goals / Non-Goals

**Goals:**
- The smallest loop that ends in a pull request, with a person deciding before code is written.
- A chat connector that Slack can implement later without touching the rest.

**Non-Goals:**
- Several channels, servers or repositories; one of each is configured.
- Reading images or attachments; the issue says when some were present.
- Reviewing pull requests, reproducing bugs before the build, or following up on review comments.
- Resuming an interrupted build. It fails visibly, and re-adding ✅ retries it.
- Stopping sandbox code from using the internet, or hiding the coding agent's model key from it.

## Decisions

### D1. One small package with a chat interface

```
app/factory/
├── chat.py            ChatSource and its listener: history, reactions, threads, post
├── discord_source.py  the discord.py implementation
├── conversations.py   grouping by time
├── reader.py          the worker that reads, evaluates in order and catches up
├── intake.py          evaluate, ask, find duplicates, create the issue
├── builds.py          queue and build
├── store.py           tables in agent_ops.db
└── github_app.py      App sign-in and tokens
```
Only `discord_source.py` imports `discord.py`. Its event loop runs in its own thread; intake and builds run in worker threads, so a slow model call cannot make the bot miss Discord's heartbeat.
*Alternative:* a hand-written gateway client. Rejected: reconnecting and resuming are the hard part, and the library handles them.

### D2. Text is read when it is needed
Memory holds only message IDs and times, enough to tell when a conversation is over. Its text is then read from Discord, so edits and deletions are right without tracking them, and the library's own message cache is off. The database holds, per evaluated conversation, its ID and the last message ID covered. After a restart or a new connection, everything since the last covered message (at most 24 hours) is read again. LangGraph checkpoints and Langfuse tracing are not used for the evaluation call, since both would keep the text.

One worker evaluates conversations in order: "covered up to a message" is only true if nothing before it is still waiting. If Discord cannot be read, it waits and tries the same conversation again.

A thread is evaluated as a whole, its latest 50 messages, because a reply makes little sense without what it answers. The first start is recorded as a point in time, and nothing older is read, in the channel or in threads.

During an outage, new messages are found in the channel and in all threads that are still active. A thread that was archived meanwhile is missed until someone writes in it again. Accepted limitation.

### D3. One structured model call without tools
The evaluation returns validated JSON: up to three requests with kind, title, problem, expected behaviour, steps, missing essentials, the message IDs that support it, and the number of a matching open issue. Message IDs and issue numbers that were not in the input are rejected. The model has no tools, so the worst an injected message can do is propose a misleading issue, which a person sees before anything is built.

Up to 100 recently updated open issues (number and title) are part of the input for the duplicate check. Havre's own unfinished requests are part of it too. The model sees short numbers and "Person 1" instead of Discord IDs and names. The call is not traced and its content is not logged. It uses the configured chat model; `FACTORY_INTAKE_MODEL` can name a cheaper one from the same configuration.
*Alternative:* embeddings for duplicates. Rejected as more machinery than a small tracker needs.

### D4. Request states
`watched` | `asking` → `creating` → `open` → `queued` → `building` → `done` or `failed`; also `duplicate`, `rejected`, `expired`, `waiting`. Changes are conditional updates in SQLite, so two events cannot both act. `failed` can return to `queued`.

An accepted request starts as `waiting` and moves to `creating` as soon as the daily limit allows, so the limit is checked in one place. Issues created and builds started are counted in a log of their own, in the same transaction as the state change, because a retried build is a second start of the same request. A conversation's evaluation and its requests are saved together.

Evaluating only records what was found. A separate step then takes every unfinished request further from its state in the store, so it can stop anywhere and continue later. An answer to a question leads to one more evaluation; if that is unusable, the issue is created with the question as unanswered. An answer that withdraws the request leads to `rejected`.

The issue carries a hidden marker with the request's ID. On restart, a request in `creating` first looks for the marker among recent issues created by the App; it creates one only after a complete read finds none. The Discord post is checked the same way, by looking for Havre's own message with the issue link in the thread.

### D5. Approval is a reaction, checked by user ID
Havre posts in a thread started from the last message of the conversation, or in the existing thread. It stores the ID of its message; a reaction counts only on that message and from an ID in `FACTORY_APPROVERS`. User IDs do not change, unlike names. On connecting, Havre reads the reactions of all `open` and `queued` requests, which covers downtime; if there is both a ✅ and a ❌, the rejection wins. A retry (removing and re-adding ✅ after a failure) is only noticed while Havre is connected, because an old ✅ looks the same as a new one.

Approving builds the issue as it is on GitHub at that moment. The App created the issue, so only people with write or triage access can edit it. Comments are excluded because on a public repository anyone can add them.

### D6. Reuse `execute_task` with small optional parameters
Added: a function that returns a token, used once for the clone and again for the push and pull request, plus overrides for the pull request title, commit message and prompt heading. The issue is passed as `existing_issue`, and the branch is `haiven/factory-issue-<number>`, so a retry replaces its own branch. Before building, `find_pull_request` checks for one already open. Existing callers pass none of these and are unaffected.

It must also report whether tests actually ran. Today a project without tests counts as passed. The factory passes its own test command: the default one runs `pytest || python3 -m unittest`, which can turn failing pytest tests into a success. Tests get 15 minutes instead of two.

Builds run in a thread of their own, one at a time, and share only the store with the thread that handles Discord. What a build has to say is saved together with its new state and posted when Discord is connected. Failures are reported in fixed words, because the errors can contain output of the project or the agent. The factory uses its own `CodeDevelopmentService`, without the projects' task lists, and closes its sandboxes after every build.

A sandbox is requested for 3¼ hours, enough for three coding passes with their tests. E2B's basic plan allows one hour; there the sandbox gets that hour and a longer build fails.

The server-side push enforces the `haiven/` prefix and refuses the default branch.

### D7. GitHub App
Havre signs a short-lived JWT with the App's private key, looks up the installation of `FACTORY_REPO`, and requests a token limited to that repository, renewed when less than ten minutes remain. Permissions: contents, issues and pull requests (read and write). The workflows permission is not requested, so a change to `.github/workflows` is rejected by GitHub and the build reports it.
*Alternative:* a bot account with a fine-grained token. GitHub does not support those for repositories where the account is only a collaborator.

### D8. Settings

| Variable | Default |
|---|---|
| `AGENTS_FACTORY` | `false` |
| `FACTORY_MODE` | `watch` |
| `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID` | required |
| `FACTORY_APPROVERS` | required (comma-separated Discord user IDs) |
| `FACTORY_REPO` | required (`owner/repo`) |
| `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH` | required |
| `FACTORY_ALLOW_PUBLIC_REPO` | `false` |
| `FACTORY_QUIET_MINUTES` | `5` |
| `FACTORY_MAX_ISSUES_PER_DAY`, `FACTORY_MAX_BUILDS_PER_DAY` | `10`, `5` |
| `FACTORY_INTAKE_MODEL` | the chat model |

Environment variables, so nothing an agent or the web page can reach changes who may approve. Bot permissions: view channel, read message history, send messages in the channel and in threads, create public threads.

With `MOCK_AI` the mode is always `watch`, and evaluation uses a fixed rule instead of a model.

### D9. Fetch with a one-command credential, shared by all callers
Move the credential helper from `reference_apps.py` to `app/llms/sandbox/git_access.py` as `clone(sandbox, repo, token, ref, depth)`. The token is passed only as that command's environment and the remote is the plain HTTPS URL. A failed clone raises, so no agent starts; today WBS runs log the error and continue in an empty folder.
*Alternative:* clone with the token in the URL, then rewrite the remote. Rejected: it can remain in git's logs, and an interruption leaves it in place.

### D10. Export a git bundle, push from the server
After the commit, the sandbox runs `git bundle create` for `<base sha>..<branch>` and prints it as base64. The server decodes it (limit 50 MB) and, in a new temporary bare repository, fetches the base commit from GitHub, checks and fetches the bundle, confirms the branch descends from the base, and pushes exactly one refspec. Server-side git runs with system and global configuration off, hooks disabled, object checks on, and the token supplied through the one-command helper. Nothing is ever checked out, so no filter, hook or submodule runs.

The base SHA is recorded by the server right after the clone, not read back after the agent ran.
*Alternatives:* push from the sandbox with a token injected at that moment: rejected, a process the agent left running could capture it. A patch file: loses binary files and commit metadata. GitHub's Git Data API: avoids installing git, but needs one call per file and reimplements trees.

### D11. Convert only `CommandExitException` into a result
`E2BSandboxInstance.run_command` catches that one exception and returns its code, stdout and stderr. Timeouts and transport errors still raise. Callers that relied on the exception must be checked: each `run_command` call whose failure should stop the run needs an explicit check.
*Alternative:* leave it and handle it in each caller. Rejected: the interface already promises a result.

### D12. Session secret file
`load_session_secret(data_dir)` returns `SESSION_SECRET`, or reads `session_secret`, or creates it with exclusive create and mode 0600. If saving fails the server stops, because a secret that changes on every restart would log everyone out unpredictably.

## Risks / Trade-offs

- [Wrong or missed requests] → Watch mode first; an evaluation set of example conversations; issues are cheap to reject.
- [Text from chat misleads the coding agent] → An approver sees the issue first; no GitHub or Discord credential is in the sandbox; the result is a draft.
- [The coding agent's Gemini key is in its sandbox and could leak] → Use a separate key with a spending limit; stated in the setup guide.
- [Members do not know that their messages go to a model provider] → The setup guide asks the operator to announce it in the channel topic.
- [Every quiet conversation costs a model call] → One call each, on a cheaper model if configured. There is no daily cap on evaluations.
- [Two unrelated topics interleaved in the channel] → Up to three requests per conversation; threads separate them better.
- [An interrupted build loses up to an hour of work] → Accepted for the lean version.
- [Commands that used to raise now return, so a missed check would continue after a failure] → A task checks every `run_command` call; tests use a fake with E2B's real behaviour.
- [Pushing moves work to the server] → Size limit, and the temporary folder is always removed.

## Migration Plan

1. Rebuild the image, which now includes `git`. Everyone logs in again once. Setting `SESSION_SECRET` is optional.
2. Create the Discord bot and the GitHub App, and install the App on a test repository.
3. Run in watch mode for about a week and review the Factory page.
4. Set `FACTORY_MODE=live` on the test repository, then change `FACTORY_REPO`.

Rollback: set `AGENTS_FACTORY=false` and restart. Issues and pull requests remain on GitHub. Uninstalling the App or resetting the bot token cuts access at once.
