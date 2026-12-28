## Purpose

Make sure a login session can only be issued by this Havre installation, by signing session cookies with a secret that is not published anywhere.

## ADDED Requirements

### Requirement: Session cookies are signed with a private secret
The system SHALL sign session cookies with the value of `SESSION_SECRET` when it is set. When it is not set, the system SHALL generate a random secret on first start, store it with the app's data readable only by the server's user, and use it on every later start. The system SHALL NOT use a secret contained in the source code, and SHALL refuse to start when `SESSION_SECRET` is shorter than 32 characters.

#### Scenario: Secret is configured
- **WHEN** the server starts with a 32-character `SESSION_SECRET`
- **THEN** cookies are signed with it

#### Scenario: Secret is not configured
- **WHEN** the server starts without `SESSION_SECRET`, a user logs in, and the server restarts
- **THEN** the user is still logged in

#### Scenario: Forged cookie
- **WHEN** a request carries a cookie signed with the previously published secret
- **THEN** it is treated as not logged in

#### Scenario: Secret cannot be stored
- **WHEN** no secret is configured and the generated one cannot be saved
- **THEN** the server does not start and says to set `SESSION_SECRET`

#### Scenario: Weak secret
- **WHEN** `SESSION_SECRET` has fewer than 32 characters
- **THEN** the server does not start and names the setting without printing its value
