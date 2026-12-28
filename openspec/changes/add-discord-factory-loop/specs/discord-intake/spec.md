## Purpose

Find bugs and feature requests in the normal conversation of one Discord channel and turn each into one well-described GitHub issue, without storing or acting on anything else that is said there.

## ADDED Requirements

### Requirement: The factory is off unless fully configured
The factory SHALL run only when `AGENTS_FACTORY` is `true` and the Discord bot, channel, approvers, GitHub App and repository are configured. If something is missing or rejected, the factory SHALL stay off, the rest of Havre SHALL start normally, and the reason SHALL be logged without secrets and shown on the Factory page.

#### Scenario: Toggle off
- **WHEN** `AGENTS_FACTORY` is not `true`
- **THEN** no connection to Discord is made, the factory API answers 404 and the Factory page is not in the navigation

#### Scenario: Bot may not read messages
- **WHEN** the bot's Message Content intent is not enabled
- **THEN** Havre starts, the factory is off, and the Factory page names the missing setting

### Requirement: Only the configured channel is read
The system SHALL process messages only from the configured channel and its public threads. It SHALL ignore direct messages, other channels, messages by bots, webhooks and Havre itself, and system messages. No mention of Havre SHALL be needed.

#### Scenario: Message in another channel
- **WHEN** a bug is described in a channel that is not configured, and the bot can see it
- **THEN** it is not processed

#### Scenario: Request without a mention
- **WHEN** members describe a bug in the configured channel without naming Havre
- **THEN** the conversation is evaluated

### Requirement: Conversations are evaluated when they go quiet
The system SHALL treat a thread as one conversation, and consecutive messages in the channel itself as one conversation until no message arrives for the quiet period (default 5 minutes). It SHALL evaluate a conversation once it is quiet, or after 30 minutes or 50 messages of continuous talk. Edited messages SHALL be evaluated in their latest form, and messages deleted before evaluation SHALL NOT be included. New messages in a thread that led to no request SHALL cause the thread to be evaluated again.

#### Scenario: Bug described over several messages
- **WHEN** three people discuss one bug in six messages and then stop
- **THEN** the six messages are evaluated together, once

#### Scenario: Deleted message
- **WHEN** a member deletes a message before the conversation goes quiet
- **THEN** its text is not sent to the model

### Requirement: Only requests for this product become work
The system SHALL classify each request found as a bug or a feature, and SHALL drop conversations with neither, such as questions, status updates, jokes and ideas that the participants themselves rejected. One conversation SHALL yield at most three requests. If the evaluation fails or returns an invalid result, it SHALL be retried once and then dropped, with the failure shown on the Factory page.

#### Scenario: Small talk
- **WHEN** a conversation contains no request
- **THEN** nothing is posted, created or stored apart from the fact that it was evaluated

#### Scenario: Rejected idea
- **WHEN** someone suggests a feature and the group agrees not to do it
- **THEN** no request is created

#### Scenario: Two requests
- **WHEN** a conversation describes two unrelated bugs
- **THEN** two requests are created

### Requirement: One question when something essential is missing
When a bug lacks what happens or where, or a feature lacks what is wanted, the system SHALL ask one question in the request's Discord thread. An answer there SHALL be added and the request continued. Without an answer after 24 hours the request SHALL be closed without an issue. The system SHALL NOT ask a second question; it SHALL state what is still unknown in the issue instead.

#### Scenario: Answered
- **WHEN** a member answers the question
- **THEN** an issue is created that includes the answer

#### Scenario: Not answered
- **WHEN** nobody answers for 24 hours
- **THEN** no issue is created and the request is shown as expired

### Requirement: Duplicates are linked, not created
Before creating an issue, the system SHALL compare the request with the repository's open issues and Havre's own unfinished requests. If one matches, it SHALL link the existing one in Discord and create no issue. A duplicate SHALL NOT be buildable from Discord.

#### Scenario: Known bug
- **WHEN** the described bug already has an open issue
- **THEN** Havre links that issue and creates none

### Requirement: One issue per request
The system SHALL create exactly one GitHub issue for each accepted request, also when the server stops during creation. The issue SHALL contain a title, the problem or need, expected behaviour, known steps, open points, and a link to the conversation. It SHALL be written as a summary, without member names or word-for-word quotes, and SHALL say that Havre created it from Discord. It SHALL NOT notify people through mentions. Havre SHALL then post the link and how to approve it in a thread on the conversation.

#### Scenario: Server stops after creation
- **WHEN** the server is killed after GitHub created the issue and before that was stored
- **THEN** after the restart the existing issue is used and the Discord message is posted

#### Scenario: Message contains a mass mention
- **WHEN** the request text contains `@everyone`
- **THEN** neither the issue nor Havre's Discord message notifies anyone

### Requirement: Public repositories need consent
The system SHALL refuse to create issues in a public repository unless `FACTORY_ALLOW_PUBLIC_REPO` is `true`, because this publishes the content of a private chat.

#### Scenario: Public repository
- **WHEN** the repository is public and the setting is not on
- **THEN** the factory stays in watch mode and the Factory page explains why

### Requirement: Watch mode
The mode SHALL be `watch` unless `FACTORY_MODE` is `live`. In watch mode the system SHALL evaluate conversations and list the requests it would have created, and SHALL write nothing to Discord or GitHub and build nothing.

#### Scenario: Watching
- **WHEN** a bug is described in watch mode
- **THEN** the Factory page lists it with the issue text it would have created, and nothing appears in Discord or GitHub

### Requirement: Private by default
The system SHALL store no message text of conversations that led to no request, and SHALL NOT write message text to logs. For a request it SHALL store its own summary and message links, not the messages.

#### Scenario: Dropped conversation
- **WHEN** a conversation is dropped
- **THEN** none of its text is in Havre's database, checkpoints or logs

### Requirement: Downtime
After a restart or lost connection the system SHALL evaluate messages missed in the last 24 hours, and SHALL NOT evaluate a conversation again that it had already handled. When first turned on it SHALL ignore earlier messages.

#### Scenario: Short outage
- **WHEN** a bug is described while Havre is down for an hour
- **THEN** one request is created after it returns

#### Scenario: First start
- **WHEN** the factory is turned on in a channel with a long history
- **THEN** none of the earlier messages is evaluated

### Requirement: Daily issue limit
The system SHALL create at most `FACTORY_MAX_ISSUES_PER_DAY` issues (default 10) in any 24 hours. Requests beyond it SHALL wait and be shown as waiting.

#### Scenario: Limit reached
- **WHEN** an eleventh request is accepted within 24 hours
- **THEN** no issue is created for it until the limit allows
