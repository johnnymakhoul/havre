# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Langfuse tracing for agent turns.

Off unless LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set (with
LANGFUSE_BASE_URL for the server, LANGFUSE_TRACING_ENVIRONMENT for the
environment). When off, every helper here is a no-op and Langfuse is never
imported.

Shape of a trace (one per chat turn, grouped by session = Haiven chat session):

  agent  <turn name>            input: the user's message, output: the answer
  ├─ generation  (each model call, from the LangChain callback handler)
  ├─ tool        search_knowledge
  │   └─ retriever  retrieve-documents
  ├─ tool        web_search
  │   └─ generation search-web  (the grounded Gemini call)
  └─ tool        read_file / write_todos / task ... (deep agent built-ins)
"""
import contextvars
import os
import re
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

_client = None
_public_key: Optional[str] = None  # identifies _client to the LangChain handler

# Secrets that must never leave the app, even if a user pastes one into a chat.
_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),  # Google API keys
    re.compile(r"\b(?:sk|pk)-lf-[0-9A-Za-z\-]{8,}"),  # Langfuse keys
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),  # OpenAI style keys
    re.compile(r"\be2b_[0-9a-f]{20,}"),  # E2B keys
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}"),
]


def mask_secrets(*, data: Any, **kwargs) -> Any:
    """Langfuse mask function: redact API keys and tokens anywhere in the data."""
    if isinstance(data, str):
        for pattern in _SECRET_PATTERNS:
            data = pattern.sub("[REDACTED]", data)
        return data
    if isinstance(data, dict):
        return {key: mask_secrets(data=value) for key, value in data.items()}
    if isinstance(data, (list, tuple)):
        return type(data)(mask_secrets(data=value) for value in data)
    return data


# Deep agent middleware hooks (e.g. PatchToolCallsMiddleware.before_agent) show up
# as empty agent nodes; they say nothing about what the agent did.
_MIDDLEWARE_HOOK = re.compile(r"Middleware\.(before|after|wrap)_")


def should_export_span(span) -> bool:
    """Langfuse's default export filter, minus deep agent middleware noise."""
    from langfuse.span_filter import is_default_export_span

    return is_default_export_span(span) and not _MIDDLEWARE_HOOK.search(span.name)


def model_for_pricing(lite_id: str) -> str:
    """The model name Langfuse prices: litellm ids carry a provider prefix
    (gemini/gemini-3.8-flash) that Langfuse's model table does not match."""
    return lite_id.split("/", 1)[-1] if lite_id else lite_id


def client_options() -> Dict[str, Any]:
    """Options every Haiven Langfuse client is created with."""
    return {"mask": mask_secrets, "should_export_span": should_export_span}


def tracing_enabled() -> bool:
    return _client is not None or bool(
        os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")
    )


def langfuse_client():
    """The one Langfuse client of the app, created on first use."""
    global _client, _public_key
    if _client is None:
        from langfuse import Langfuse

        _client = Langfuse(**client_options())
        _public_key = os.environ.get("LANGFUSE_PUBLIC_KEY")
    return _client


def use_client(client, public_key: Optional[str] = None) -> None:
    """Seam for tests: trace into this client (None turns tracing back to env)."""
    global _client, _public_key
    _client, _public_key = client, public_key


class _NoObservation:
    def update(self, **kwargs):
        pass


class TurnTrace:
    """What an agent turn needs from its trace: callbacks for the agent run and
    a way to record the turn's output."""

    def __init__(self, observation=None, callbacks: Optional[List] = None):
        self.observation = observation or _NoObservation()
        self.callbacks = callbacks or []

    def finish(self, output: str, metadata: Optional[Dict] = None):
        self.observation.update(output=output, metadata=metadata)


@contextmanager
def trace_turn(
    name: str,
    input: str,
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    tags: Optional[List[str]] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> Iterator[TurnTrace]:
    """One trace per agent turn. Everything the agent does inside nests under it."""
    if not tracing_enabled():
        yield TurnTrace()
        return

    from langfuse import propagate_attributes
    from langfuse.langchain import CallbackHandler

    client = langfuse_client()
    with client.start_as_current_observation(
        as_type="agent", name=name, input=input, metadata=metadata
    ) as root, propagate_attributes(
        trace_name=name,
        session_id=session_id,
        user_id=user_id,
        tags=tags,
    ):
        handler = CallbackHandler(public_key=_public_key)
        yield TurnTrace(root, [handler])


@contextmanager
def observe(name: str, as_type: str = "span", **attributes):
    """A step inside the current turn (retrieval, a model call outside LangChain)."""
    if not tracing_enabled():
        yield _NoObservation()
        return
    with langfuse_client().start_as_current_observation(
        name=name, as_type=as_type, **attributes
    ) as observation:
        yield observation


def in_own_context(steps: Iterator) -> Iterator:
    """Run a generator in one context of its own across all its resumes.

    FastAPI resumes a streaming generator on worker threads, each time in a fresh
    copy of the request context, so a trace opened inside the generator would be
    lost between chunks. Driving every resume through the same Context keeps the
    open trace (and the agent's nested steps) together.
    """
    context = contextvars.copy_context()
    while True:
        try:
            item = context.run(next, steps)
        except StopIteration:
            return
        yield item
