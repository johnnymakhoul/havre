# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""/api/orchestrator/chat: free-form chat with the Haiven coordinator, which
plans, researches, and starts and watches the Definition and Delivery
workflows. Registered only when AGENTS_ORCHESTRATOR is on (with at least one
workflow toggle).

A turn streams server-sent events, `event: <type>` + `data: <json>`:
todos, step (a tool call or result; `subagent` for research steps), content,
run (a workflow run started), approval (the turn waits for approve / edit /
reject; the stream ends), end and error."""
import json
import queue
import threading
import uuid
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command
from pydantic import BaseModel

from api.api_basics import streaming_media_type
from api.orchestrator_runs import sse
from llms.agent_runner import TurnContext
from llms.tracing import in_own_context, trace_turn
from orchestration.agents.haiven.tools import START_TOOLS, started_run

ROUTE = "/api/orchestrator/chat"
DECISIONS = ("approve", "edit", "reject")
RECURSION_LIMIT = 80
SUMMARY_CHARS = 300


class ChatRequest(BaseModel):
    message: str
    thread_id: Optional[str] = None


class ResumeRequest(BaseModel):
    type: str
    args: Optional[dict] = None  # edit: the call's new arguments
    message: Optional[str] = None  # reject: why


def short(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= SUMMARY_CHARS else text[: SUMMARY_CHARS - 1] + "…"


def message_list(update) -> list:
    """The messages of a node's update (a list, or an Overwrite-like wrapper)."""
    messages = (update or {}).get("messages") if isinstance(update, dict) else None
    messages = getattr(messages, "value", messages)
    return list(messages) if isinstance(messages, (list, tuple)) else []


class ApiHaivenChat:
    def __init__(self, app: FastAPI, coordinator_factory):
        self.factory = coordinator_factory
        self._streaming = set()
        self._lock = threading.Lock()

        @app.post(ROUTE)
        def chat(request: ChatRequest):
            if not request.message.strip():
                raise HTTPException(status_code=400, detail="A message is required")
            thread_id = request.thread_id or f"chat-{uuid.uuid4()}"
            if request.thread_id and self.pending(thread_id):
                raise HTTPException(status_code=409, detail="The chat is waiting for an approval")
            self.claim(thread_id)
            graph_input = {"messages": [HumanMessage(content=request.message)]}
            return self.stream(thread_id, graph_input, request.message, with_files=True)

        @app.post(f"{ROUTE}/{{thread_id}}/resume")
        def resume(thread_id: str, request: ResumeRequest):
            if request.type not in DECISIONS:
                raise HTTPException(status_code=400, detail=f"Unknown decision: {request.type}")
            self.thread_state(thread_id)  # 404
            approval = self.pending(thread_id)
            if not approval:
                raise HTTPException(status_code=409, detail="The chat is not waiting for an approval")
            requests = approval.get("action_requests") or []
            if request.type == "edit" and (request.args is None or len(requests) != 1):
                raise HTTPException(status_code=400, detail="edit needs args for a single call")
            decisions = [self.decision(request, action) for action in requests]
            self.claim(thread_id)
            return self.stream(
                thread_id, Command(resume={"decisions": decisions}), f"[{request.type}]"
            )

        @app.get(f"{ROUTE}/{{thread_id}}")
        def get_thread(thread_id: str):
            return JSONResponse(self.read_thread(thread_id))

    # -- threads ------------------------------------------------------------

    def config(self, thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}

    def state_agent(self):
        agent, _ = self.factory.build(TurnContext())
        return agent

    def thread_state(self, thread_id: str):
        snapshot = self.state_agent().get_state(self.config(thread_id))
        if not snapshot.values:
            raise HTTPException(status_code=404, detail=f"No chat {thread_id}")
        return snapshot

    def pending(self, thread_id: str) -> Optional[dict]:
        snapshot = self.state_agent().get_state(self.config(thread_id))
        return snapshot.interrupts[0].value if snapshot.interrupts else None

    def claim(self, thread_id: str):
        with self._lock:
            if thread_id in self._streaming:
                raise HTTPException(status_code=409, detail="The chat is already answering")
            self._streaming.add(thread_id)

    def release(self, thread_id: str):
        with self._lock:
            self._streaming.discard(thread_id)

    @staticmethod
    def decision(request: ResumeRequest, action: dict) -> dict:
        if request.type == "edit":
            return {"type": "edit", "edited_action": {"name": action["name"], "args": request.args}}
        if request.type == "reject":
            return {"type": "reject", **({"message": request.message} if request.message else {})}
        return {"type": "approve"}

    def read_thread(self, thread_id: str) -> dict:
        snapshot = self.thread_state(thread_id)
        messages, runs = [], []
        for message in snapshot.values.get("messages") or []:
            if isinstance(message, HumanMessage):
                messages.append({"role": "user", "content": message.text})
            elif isinstance(message, AIMessage) and message.text:
                messages.append({"role": "assistant", "content": message.text})
            elif isinstance(message, ToolMessage) and message.name in START_TOOLS:
                run = started_run(message.content)
                if run:
                    runs.append(run)
        return {
            "threadId": thread_id,
            "messages": messages,
            "todos": snapshot.values.get("todos") or [],
            "runs": runs,
            "approval": snapshot.interrupts[0].value if snapshot.interrupts else None,
            "answering": thread_id in self._streaming,
        }

    # -- streaming a turn ---------------------------------------------------

    def events(self, agent, graph_input, config, callbacks):
        """Map the agent's stream to (event type, data) pairs."""
        for namespace, mode, chunk in agent.stream(
            graph_input,
            {**config, "callbacks": callbacks},
            stream_mode=["updates", "messages"],
            subgraphs=True,
        ):
            subagent = bool(namespace)
            if mode == "messages":
                token, metadata = chunk
                if not subagent and metadata.get("langgraph_node") == "model" and token.text:
                    yield "content", {"text": token.text}
                continue
            for node, update in (chunk or {}).items():
                if node == "__interrupt__":
                    if not subagent:
                        yield "approval", update[0].value
                    continue
                todos = update.get("todos") if isinstance(update, dict) else None
                if todos is not None and not subagent:
                    yield "todos", {"todos": getattr(todos, "value", todos)}
                for message in message_list(update):
                    if isinstance(message, AIMessage):
                        for call in message.tool_calls or []:
                            yield "step", {
                                "kind": "call",
                                "tool": call["name"],
                                "args": short(call.get("args") or {}),
                                "subagent": subagent,
                            }
                    elif isinstance(message, ToolMessage):
                        yield "step", {
                            "kind": "result",
                            "tool": message.name,
                            "result": short(message.content),
                            "subagent": subagent,
                        }
                        run = started_run(message.content) if message.name in START_TOOLS else None
                        if run and not subagent:
                            yield "run", run

    def stream(self, thread_id: str, graph_input, trace_input: str, with_files=False) -> StreamingResponse:
        out = queue.Queue()

        def turn():
            context = TurnContext()
            agent, files = self.factory.build(context)
            if with_files and files and isinstance(graph_input, dict):
                graph_input["files"] = files
            with trace_turn(
                "haiven-coordinator",
                input=trace_input,
                session_id=thread_id,
                tags=["agent", "haiven-coordinator"],
            ) as trace:
                answer = []
                for event_type, data in self.events(
                    agent, graph_input, self.config(thread_id), trace.callbacks
                ):
                    if event_type == "content":
                        answer.append(data["text"])
                    yield event_type, data
                trace.finish("".join(answer))

        def work():
            try:
                for event_type, data in in_own_context(turn()):
                    out.put(sse(event_type, {**data, "threadId": thread_id}))
                out.put(sse("end", {"threadId": thread_id}))
            except Exception as error:
                out.put(sse("error", {"message": str(error) or type(error).__name__, "threadId": thread_id}))
            finally:
                self.release(thread_id)
                out.put(None)

        threading.Thread(target=work, name=f"haiven-chat-{thread_id}", daemon=True).start()

        def relay():
            while True:
                event = out.get()
                if event is None:
                    return
                yield event

        return StreamingResponse(
            relay(),
            media_type=streaming_media_type(),
            headers={
                "Connection": "keep-alive",
                "Content-Encoding": "none",
                "Access-Control-Expose-Headers": "X-Thread-Id",
                "X-Thread-Id": thread_id,
            },
        )
