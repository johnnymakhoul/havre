# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Runs of an orchestrated workflow graph, shared by the orchestrator APIs:
one stream per run at a time, reading a run back, and advancing it in a worker
thread while the HTTP response relays its events as server-sent events
(`event: <type>` + `data: <json>`).

Every step is checkpointed before the next starts (durability "sync"), so a
crash loses at most the step in progress. A run is then in one of five
states (status): running (advanced by this server now), paused (waiting at a
review gate), done, errored (a step raised) or interrupted (stopped mid-step
with no error: the server went away). Errored and interrupted runs can be
recovered: continued from their last checkpoint, re-running only the steps
that had not finished."""
import json
import logging
import queue
import re
import threading
from typing import Callable, Optional, Tuple

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from api.api_basics import streaming_media_type
from orchestration.checkpointer import thread_ids


RUNNING, PAUSED, DONE, INTERRUPTED, ERRORED = "running", "paused", "done", "interrupted", "errored"
RECOVERABLE = (INTERRUPTED, ERRORED)

logger = logging.getLogger(__name__)


def error_message(error) -> str:
    """A step's error as a message. Read back from a checkpoint it is the
    exception's repr, e.g. "RuntimeError('boom')"."""
    if isinstance(error, BaseException):
        return str(error) or type(error).__name__
    text = str(error)
    match = re.fullmatch(r"""(\w+)\((['"])(.*)\2\)""", text, re.DOTALL)
    if match:
        return match.group(3) or match.group(1)
    match = re.fullmatch(r"(\w+)\(\)", text)
    return match.group(1) if match else text


def checkpoint_status(snapshot) -> Tuple[str, Optional[str]]:
    """The state a run's checkpoint shows when nobody is advancing it."""
    if snapshot.interrupts:
        return PAUSED, None
    if not snapshot.next:
        return DONE, None
    for task in snapshot.tasks:
        if task.error:
            return ERRORED, error_message(task.error)
    return INTERRUPTED, None


def sse(event_type: str, data: dict) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


class GraphRuns:
    def __init__(self, graph, name: str = "run", owns: Optional[Callable[[dict], bool]] = None):
        self.graph = graph
        self.name = name
        # Whether a checkpointed thread's values are a run of this graph: the
        # checkpoint store is shared with other graphs and the coordinator's chats.
        self.owns = owns or (lambda values: True)
        self._running = set()  # run ids being advanced right now
        self._running_lock = threading.Lock()

    def config(self, run_id: str, extra: Optional[dict] = None) -> dict:
        return {"configurable": {"thread_id": run_id}, **(extra or {})}

    def is_running(self, run_id: str) -> bool:
        return run_id in self._running

    def snapshot(self, run_id: str):
        """The run's latest checkpoint; 404 when there is no such run."""
        snapshot = self.graph.get_state(self.config(run_id))
        if not snapshot.values:
            raise HTTPException(status_code=404, detail=f"No run {run_id}")
        return snapshot

    def status(self, run_id: str, snapshot) -> Tuple[str, Optional[str]]:
        """The run's state (RUNNING, PAUSED, DONE, ERRORED, INTERRUPTED) and, when
        it errored, the error's message."""
        if self.is_running(run_id):
            return RUNNING, None
        return checkpoint_status(snapshot)

    def paused_snapshot(self, run_id: str):
        """The run's checkpoint, which must be waiting for a decision (else 409)."""
        snapshot = self.snapshot(run_id)
        if not snapshot.interrupts:
            raise HTTPException(status_code=409, detail="The run is not waiting for a review")
        return snapshot

    def claim(self, run_id: str):
        """One stream per run at a time: a second resume while one runs is a conflict."""
        with self._running_lock:
            if run_id in self._running:
                raise HTTPException(status_code=409, detail="The run is already running")
            self._running.add(run_id)

    def release(self, run_id: str):
        with self._running_lock:
            self._running.discard(run_id)

    def _advance(self, run_id: str, graph_input, extra_config: Optional[dict], emit) -> None:
        """Advance a claimed run to its next pause in a worker thread, passing each
        event (an SSE string, then None at the end) to emit."""

        def work():
            try:
                for mode, chunk in self.graph.stream(
                    graph_input,
                    self.config(run_id, extra_config),
                    stream_mode=["custom", "updates"],
                    durability="sync",
                ):
                    if mode == "custom":
                        emit(sse(chunk["type"], {**chunk, "runId": run_id}))
                    elif "__interrupt__" in chunk:
                        review = chunk["__interrupt__"][0].value
                        emit(sse("interrupt", {**review, "runId": run_id}))
            except Exception as error:
                emit(sse("error", {"message": str(error) or type(error).__name__, "runId": run_id}))
            finally:
                self.release(run_id)
                emit(None)

        threading.Thread(target=work, name=f"{self.name}-{run_id}", daemon=True).start()

    def claim_recoverable(self, run_id: str):
        """Claim a run that is interrupted or errored (404 unknown, 409 otherwise)."""
        snapshot = self.snapshot(run_id)
        self.claim(run_id)
        state, _ = checkpoint_status(snapshot)
        if state not in RECOVERABLE:
            self.release(run_id)
            raise HTTPException(status_code=409, detail=f"The run is {state}, not interrupted or errored")
        return snapshot

    def recover(self, run_id: str, extra_config: Optional[dict] = None) -> StreamingResponse:
        """Continue an interrupted or errored run from its last checkpoint and
        relay its events; finished steps are not run again."""
        self.claim_recoverable(run_id)
        return self.stream(run_id, None, extra_config)

    def run_ids(self, checkpointer) -> list:
        """Ids of this graph's runs in the checkpoint store."""
        ids = []
        for thread_id in thread_ids(checkpointer):
            try:
                values = self.graph.get_state(self.config(thread_id)).values
            except Exception:  # a thread of another graph whose state does not load here
                continue
            if values and self.owns(values):
                ids.append(thread_id)
        return ids

    def recover_on_start(self, checkpointer, auto: bool, extra_config: Callable[[dict], Optional[dict]] = None) -> list:
        """At startup: find this graph's interrupted runs and, when auto, continue
        each in the background. Errored runs wait for a user. The ids found."""
        found = []
        for run_id in self.run_ids(checkpointer):
            snapshot = self.graph.get_state(self.config(run_id))
            state, _ = self.status(run_id, snapshot)
            if state != INTERRUPTED:
                continue
            found.append(run_id)
            if not auto:
                logger.warning("%s %s was interrupted; recover it from its page", self.name, run_id)
                continue
            try:
                self.claim(run_id)
            except HTTPException:
                continue
            logger.warning("%s %s was interrupted; recovering it", self.name, run_id)
            self.start(run_id, None, extra_config(snapshot.values) if extra_config else None)
        return found

    def start(self, run_id: str, graph_input, extra_config: Optional[dict] = None) -> None:
        """Advance a claimed run in the background with no one listening (the
        coordinator starts runs this way); the run's page reads it back."""
        self._advance(run_id, graph_input, extra_config, lambda event: None)

    def stream(self, run_id: str, graph_input, extra_config: Optional[dict] = None) -> StreamingResponse:
        """Advance a claimed run in a worker thread and relay its events. The run
        goes on to its next pause even if the client disconnects (a page
        reload): the page reads it back and sees it running, then paused."""
        events = queue.Queue()
        self._advance(run_id, graph_input, extra_config, events.put)

        def relay():
            while True:
                event = events.get()
                if event is None:
                    return
                yield event

        return StreamingResponse(
            relay(),
            media_type=streaming_media_type(),
            headers={
                "Connection": "keep-alive",
                "Content-Encoding": "none",
                "Access-Control-Expose-Headers": "X-Run-Id",
                "X-Run-Id": run_id,
            },
        )
