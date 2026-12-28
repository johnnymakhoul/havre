## Purpose

Keep GitHub credentials out of the places where model-written commands run and out of logs, while agents can still deliver their work as pull requests.

## ADDED Requirements

### Requirement: No GitHub token is available to an agent in a sandbox
The system SHALL ensure that, from the moment a coding agent or project code starts running in a sandbox, no GitHub token is present in that sandbox's files, git configuration, remotes, environment or running processes. A token MAY be used in the sandbox only by the commands that fetch a repository, before that moment. This SHALL hold for WBS tasks, delivery waves and PoC spikes.

#### Scenario: Private repository is cloned
- **WHEN** a WBS task runs against a linked private repository
- **THEN** the repository is available to the agent, and searching the sandbox's files, git configuration and environment for the token finds nothing

#### Scenario: Agent tries to push
- **WHEN** the agent runs `git push` in the sandbox
- **THEN** GitHub rejects it for lack of credentials

#### Scenario: Clone fails
- **WHEN** the repository cannot be cloned
- **THEN** the run fails with a message that names the repository and does not contain the token, and no agent is started

### Requirement: The server pushes finished work
The system SHALL transfer an agent's commits out of the sandbox and push them from the server. Only the commits on the run's own branch SHALL be pushed. Code from the sandbox SHALL NOT be executed on the server, including git hooks and git configuration. Work larger than the configured limit SHALL be refused with an error instead of being pushed in part.

#### Scenario: Successful task
- **WHEN** a WBS task finishes with passing tests
- **THEN** its branch appears on GitHub with the agent's commit and a draft pull request is opened, as before this change

#### Scenario: Repository contains hooks
- **WHEN** the agent adds git hooks or git configuration to its working copy
- **THEN** none of them runs on or affects the server

#### Scenario: Work is too large
- **WHEN** the commits exceed the size limit
- **THEN** nothing is pushed and the run reports that the work exceeded the limit

#### Scenario: Agent rewrote the base
- **WHEN** the run's branch no longer descends from the commit the run started from
- **THEN** nothing is pushed and the run reports the reason

### Requirement: Tokens do not appear in logs
The system SHALL replace GitHub tokens with a placeholder in run logs, server logs, stored records and error messages, including in failures raised by git or the sandbox provider.

#### Scenario: Git error contains the token
- **WHEN** a git command fails with output containing the token
- **THEN** the run log and server log show the placeholder instead

### Requirement: Failed sandbox commands are reported as results
A sandbox command that exits with a non-zero code SHALL be reported to its caller with that exit code and its output. Failures of the sandbox itself, such as a timeout or a lost connection, SHALL remain errors distinct from a failing command.

#### Scenario: Tests fail
- **WHEN** a task's tests exit with a non-zero code
- **THEN** the task starts its automatic retry with the test output, up to its retry limit

#### Scenario: Sandbox times out
- **WHEN** a command exceeds its time limit
- **THEN** the caller receives an error and does not treat it as a failed test

### Requirement: Only Havre's own branches are pushed
The system SHALL push only to branches whose name starts with `haiven/`. It SHALL never push to a repository's default branch, delete a branch or push a tag.

#### Scenario: Default branch
- **WHEN** a push to the default branch is attempted
- **THEN** it is refused and nothing is sent to GitHub
