# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Runs of an orchestrated workflow graph, shared by the orchestrator APIs:
one stream per run at a time, reading a run back, and advancing it in a worker
thread while the HTTP response relays its events as server-sent events
(`event: <type>` + `data: <json>`)."""
import json
import queue
import threading
from typing import Optional

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from api.api_basics import streaming_media_type


def sse(event_type: str, data: dict) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


class GraphRuns:
    def __init__(self, graph, name: str = "run"):
        self.graph = graph
        self.name = name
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
