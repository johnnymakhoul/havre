# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""What the factory remembers: its requests, which conversations it has already
evaluated, and when it created issues and started builds. No chat text is kept,
only the factory's own summaries and links (design D2 and D4 of
openspec/changes/add-discord-factory-loop)."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Callable, Dict, Iterable, List, Optional

STORE_FILE = "agent_ops.db"
DAY_SECONDS = 24 * 60 * 60

WATCHED = "watched"
ASKING = "asking"
WAITING = "waiting"  # accepted; its issue is created as soon as the daily limit allows
CREATING = "creating"
OPEN = "open"
QUEUED = "queued"
BUILDING = "building"
DONE = "done"
FAILED = "failed"
DUPLICATE = "duplicate"
REJECTED = "rejected"
EXPIRED = "expired"

# An accepted request starts as waiting: entering creating is where the limit applies.
FIRST_STATES = {WATCHED, ASKING, WAITING, DUPLICATE}
NEXT_STATES = {
    ASKING: {WAITING, DUPLICATE, REJECTED, EXPIRED},
    WAITING: {CREATING},
    CREATING: {OPEN},
    OPEN: {QUEUED, REJECTED},
    QUEUED: {BUILDING, REJECTED, DONE},  # done: a pull request was already open
    BUILDING: {DONE, FAILED},
    FAILED: {QUEUED},
}

# What a daily limit counts, recorded as a request enters the state.
_COUNTED = {CREATING: "issue", BUILDING: "build"}

_FIELDS = (
    "kind", "title", "summary", "conversation_url", "message_urls", "question",
    "anchor_id", "thread_id", "message_id", "issue_number", "issue_url", "pr_url", "error", "notice",
)  # fmt: skip

_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    conversation_url TEXT,
    message_urls TEXT NOT NULL DEFAULT '[]',
    question TEXT,
    anchor_id TEXT,
    thread_id TEXT,
    message_id TEXT,
    issue_number INTEGER,
    issue_url TEXT,
    pr_url TEXT,
    error TEXT,
    notice TEXT,
    created_at REAL NOT NULL,
    state_changed_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS requests_by_state ON requests (state, state_changed_at);
CREATE INDEX IF NOT EXISTS requests_by_message ON requests (message_id);
CREATE INDEX IF NOT EXISTS requests_by_thread ON requests (thread_id);
CREATE TABLE IF NOT EXISTS evaluations (
    conversation_id TEXT NOT NULL,
    last_message_id INTEGER NOT NULL,
    error TEXT,
    evaluated_at REAL NOT NULL,
    PRIMARY KEY (conversation_id, last_message_id)
);
CREATE TABLE IF NOT EXISTS usage (
    kind TEXT NOT NULL,
    request_id TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_by_kind ON usage (kind, at);
"""


def store_path(data_persistence_path: str) -> str:
    """The factory's file in the folder of the app's data file."""
    return os.path.join(os.path.dirname(os.path.abspath(data_persistence_path)), STORE_FILE)


class FactoryStore:
    """Used from several threads: each operation is one transaction on its own
    connection, and writers take turns."""

    def __init__(self, path: str, clock: Callable[[], float] = time.time):
        self._path = path
        self._clock = clock
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with self._connection() as db:
            db.executescript(_SCHEMA)

    # --- conversations ---------------------------------------------------------

    def record_evaluation(
        self,
        conversation_id: str,
        last_message_id: int,
        requests: Iterable[Dict] = (),
        error: Optional[str] = None,
    ) -> Optional[List[str]]:
        """Mark a conversation as evaluated up to a message and add its requests,
        together. The new requests' ids, or None (adding nothing) when messages up
        to there were already evaluated."""
        now = self._clock()
        with self._transaction() as db:
            if self._covered(db, conversation_id) >= int(last_message_id):
                return None
            db.execute(
                "INSERT INTO evaluations VALUES (?, ?, ?, ?)",
                (str(conversation_id), int(last_message_id), error, now),
            )
            return [self._add(db, request, now) for request in requests]

    def covered_until(self, conversation_id: str) -> Optional[int]:
        """The last message evaluated in a channel or thread; None if there is none."""
        with self._connection() as db:
            return self._covered(db, conversation_id) or None

    def first_covered(self, conversation_id: str) -> Optional[int]:
        """Where evaluating a channel or thread began."""
        with self._connection() as db:
            return db.execute(
                "SELECT MIN(last_message_id) AS first FROM evaluations WHERE conversation_id = ?",
                (str(conversation_id),),
            ).fetchone()["first"]

    def failed_evaluations(self, limit: int = 20) -> List[Dict]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT * FROM evaluations WHERE error IS NOT NULL ORDER BY evaluated_at DESC LIMIT ?",
                (limit,),
            )
            return [dict(row) for row in rows]

    # --- requests --------------------------------------------------------------

    def get(self, request_id: str) -> Optional[Dict]:
        return self._one("SELECT * FROM requests WHERE id = ?", request_id)

    def by_message(self, message_id: str) -> Optional[Dict]:
        """The request a reaction belongs to: the one Havre's message is about."""
        return self._one("SELECT * FROM requests WHERE message_id = ?", str(message_id))

    def by_thread(self, thread_id: str) -> List[Dict]:
        """The requests discussed in a thread."""
        return self._many("SELECT * FROM requests WHERE thread_id = ? ORDER BY rowid", str(thread_id))

    def newest(self, limit: int = 200) -> List[Dict]:
        return self._many("SELECT * FROM requests ORDER BY created_at DESC, rowid DESC LIMIT ?", limit)

    def in_state(self, *states: str) -> List[Dict]:
        """Requests in these states, the one that has been there longest first."""
        marks = ", ".join("?" for _ in states)
        return self._many(
            f"SELECT * FROM requests WHERE state IN ({marks}) ORDER BY state_changed_at, rowid", *states
        )

    def with_notice(self) -> List[Dict]:
        """Requests with something Havre still has to say in their thread."""
        return self._many("SELECT * FROM requests WHERE notice IS NOT NULL ORDER BY state_changed_at, rowid")

    def clear_notice(self, request_id: str, notice: str) -> None:
        """Said; unless a newer notice has replaced it since."""
        with self._transaction() as db:
            db.execute("UPDATE requests SET notice = NULL WHERE id = ? AND notice = ?", (request_id, notice))

    def update(self, request_id: str, **fields) -> None:
        """Change details without changing the state."""
        _check_fields(fields)
        columns, values = _assignments(fields)
        with self._transaction() as db:
            db.execute(f"UPDATE requests SET {columns} WHERE id = ?", (*values, request_id))

    def change_state(
        self, request_id: str, current: str, new: str, daily_limit: Optional[int] = None, **fields
    ) -> bool:
        """Move a request from one state to another. False, changing nothing, when
        it is no longer in the current state (another event came first) or the
        daily limit for the new state is reached."""
        if new not in NEXT_STATES.get(current, ()):
            raise ValueError(f"A request cannot go from {current} to {new}")
        _check_fields(fields)
        columns, values = _assignments({**fields, "state": new, "state_changed_at": self._clock()})
        with self._transaction() as db:
            counted = _COUNTED.get(new)
            if counted and daily_limit is not None and len(self._recent(db, counted)) >= daily_limit:
                return False
            changed = db.execute(
                f"UPDATE requests SET {columns} WHERE id = ? AND state = ?", (*values, request_id, current)
            ).rowcount
            if changed and counted:
                self._count(db, counted, request_id)
            return bool(changed)

    # --- daily limits ----------------------------------------------------------

    def used_today(self, state: str) -> int:
        """How many requests entered creating or building in the last 24 hours."""
        with self._connection() as db:
            return len(self._recent(db, _COUNTED[state]))

    def available_at(self, state: str, daily_limit: int, ahead: int = 0) -> float:
        """When the limit next allows a request into the state; now if it does
        already. With others ahead of it, this is the earliest possible time."""
        with self._connection() as db:
            recent = self._recent(db, _COUNTED[state])
        over = len(recent) + ahead - daily_limit
        if over < 0:
            return self._clock()
        if not recent:
            return self._clock() + DAY_SECONDS
        return recent[min(over, len(recent) - 1)] + DAY_SECONDS

    # --- internals -------------------------------------------------------------

    def _add(self, db, request: Dict, now: float) -> str:
        state = request["state"]
        if state not in FIRST_STATES:
            raise ValueError(f"A request cannot start as {state}")
        request_id = uuid.uuid4().hex
        details = {name: value for name, value in request.items() if name != "state"}
        _check_fields(details)
        row = {**details, "id": request_id, "state": state, "created_at": now, "state_changed_at": now}
        row["message_urls"] = list(row.get("message_urls") or [])
        db.execute(
            f"INSERT INTO requests ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
            [_encoded(value) for value in row.values()],
        )
        return request_id

    def _count(self, db, kind: str, request_id: str) -> None:
        db.execute("INSERT INTO usage VALUES (?, ?, ?)", (kind, request_id, self._clock()))

    def _recent(self, db, kind: str) -> List[float]:
        since = self._clock() - DAY_SECONDS
        rows = db.execute("SELECT at FROM usage WHERE kind = ? AND at > ? ORDER BY at", (kind, since))
        return [row["at"] for row in rows]

    def _covered(self, db, conversation_id: str) -> int:
        row = db.execute(
            "SELECT MAX(last_message_id) AS last FROM evaluations WHERE conversation_id = ?",
            (str(conversation_id),),
        ).fetchone()
        return row["last"] or 0

    def _one(self, query: str, *values) -> Optional[Dict]:
        return next(iter(self._many(query, *values)), None)

    def _many(self, query: str, *values) -> List[Dict]:
        with self._connection() as db:
            return [_request(row) for row in db.execute(query, values)]

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(self._path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _transaction(self):
        with self._connection() as db:
            # Take the write lock before reading, so what was read still holds.
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")


def _check_fields(fields: Dict) -> None:
    unknown = set(fields) - set(_FIELDS)
    if unknown:
        raise ValueError(f"Unknown request fields: {', '.join(sorted(unknown))}")


def _assignments(fields: Dict):
    return ", ".join(f"{name} = ?" for name in fields), [_encoded(value) for value in fields.values()]


def _encoded(value):
    return json.dumps(value) if isinstance(value, list) else value


def _request(row) -> Dict:
    return {**dict(row), "message_urls": json.loads(row["message_urls"])}
