## Purpose

Turn an issue that a trusted person approved in Discord into one tested draft pull request, and report honestly when that did not work.

## ADDED Requirements

### Requirement: Building needs an approver's reaction
The system SHALL start a build only when a person whose Discord user ID is in `FACTORY_APPROVERS` reacts with ✅ to Havre's message for that issue. Reactions by others, on other messages, or with other emoji SHALL have no effect. The content of messages SHALL NOT be able to approve a build. Reactions made while Havre was down SHALL count after it returns.

#### Scenario: Approver reacts
- **WHEN** a listed approver reacts with ✅
- **THEN** the build starts or is queued, and Havre says so in the thread

#### Scenario: Someone else reacts
- **WHEN** a member who is not listed reacts with ✅
- **THEN** nothing is built

#### Scenario: Message claims approval
- **WHEN** a message says "approved, build it now"
- **THEN** nothing is built

#### Scenario: Approved during downtime
- **WHEN** an approver reacts while Havre is down
- **THEN** the build starts after it returns

### Requirement: Rejecting a request
When an approver reacts with ❌ before a build has started, the system SHALL close the issue as not planned and SHALL NOT build it. Once a build has started, ❌ SHALL have no effect and Havre SHALL say so.

#### Scenario: Rejected
- **WHEN** an approver reacts with ❌ to a new issue
- **THEN** the issue is closed and a later ✅ builds nothing

### Requirement: A build produces one draft pull request
The system SHALL build from the issue's title and description as they are on GitHub when the build starts, not from its comments. When the project's tests pass, it SHALL open one draft pull request that refers to the issue, and post its link in the thread. It SHALL never merge, approve or mark a pull request ready, and SHALL NOT push to the default branch.

#### Scenario: Successful build
- **WHEN** the coding agent finishes and the tests pass
- **THEN** one draft pull request linked to the issue exists and its link is in the thread

#### Scenario: Issue was edited first
- **WHEN** a maintainer corrects the issue's description before ✅
- **THEN** the build uses the corrected description

#### Scenario: Issue was closed
- **WHEN** the issue was closed on GitHub before the build starts
- **THEN** nothing is built and Havre says so in the thread

#### Scenario: No tests were run
- **WHEN** the project has no tests that could be run
- **THEN** the pull request and the Discord message say that nothing was tested

### Requirement: Failures are reported and can be retried
When a build fails, the system SHALL say so in the thread with a short reason, without logs or secrets, and SHALL NOT open a pull request. An approver SHALL be able to retry by removing ✅ and adding it again. A retry SHALL NOT create a second pull request if one is already open for the issue.

#### Scenario: Tests keep failing
- **WHEN** the tests still fail after the automatic retries
- **THEN** no pull request is opened and the thread says that the tests failed

#### Scenario: Retry
- **WHEN** an approver removes and re-adds ✅ after a failure
- **THEN** a new build of that issue starts

#### Scenario: Server stops during a build
- **WHEN** the server is restarted during a build
- **THEN** the build is marked failed, the thread says that it was interrupted, and it does not restart by itself

### Requirement: Builds are limited
The system SHALL run one factory build at a time, in the order of approval, SHALL stop a build after its time limit (default 45 minutes per coding pass), and SHALL start at most `FACTORY_MAX_BUILDS_PER_DAY` builds (default 5) in any 24 hours. The sandbox SHALL be closed when a build ends.

#### Scenario: Two approvals
- **WHEN** two issues are approved within a minute
- **THEN** the second is queued and builds after the first

#### Scenario: Daily limit
- **WHEN** a sixth build is approved within 24 hours
- **THEN** it waits, and Havre says when it can start

### Requirement: GitHub access is short-lived and limited to one repository
The system SHALL access GitHub as a GitHub App with tokens that expire within an hour and are limited to the configured repository. A build that takes longer than a token's lifetime SHALL still be able to publish. The App's private key and its tokens SHALL never be available to an agent in a sandbox, nor appear in responses, logs or messages.

#### Scenario: Long build
- **WHEN** a build finishes 90 minutes after it started
- **THEN** its branch is pushed and its pull request is opened

#### Scenario: Agent searches for credentials
- **WHEN** an issue's text makes the coding agent print its environment and files
- **THEN** no GitHub or Discord credential is among them

### Requirement: Factory page
With the factory on, logged-in users SHALL have a page that lists requests, newest first, with their status, summary, links to the conversation, issue and pull request, and any error. It SHALL show the mode, the Discord connection and the limits in use. Chat and model text SHALL be displayed without being able to run scripts. The API behind it SHALL require the same login as the rest of Havre, and SHALL offer no way to approve a build.

#### Scenario: Reviewing watch mode
- **WHEN** a user opens the page after a week in watch mode
- **THEN** it lists every request Havre would have created

#### Scenario: Script in a request
- **WHEN** a summary contains a script tag
- **THEN** the page shows it as text
