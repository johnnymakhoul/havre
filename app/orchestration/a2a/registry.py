# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Where the coordinator finds each A2A agent, and a blocking way to call it.

By default an agent is its in-process sub-app (api/api_a2a.py), reached
through httpx's ASGI transport: no socket, and no trip through the server's
authentication middleware (the coordinator runs inside an authenticated chat
turn). A2A_AGENT_URL_<AGENT> (e.g. A2A_AGENT_URL_DELIVERY) points an agent at
another service instead; A2A_AGENT_API_KEY is then sent as X-API-Key.

The coordinator's tools are synchronous and run in its worker thread. Every
call runs on the registry's own event loop (one background thread), because
the SDK's request handler keeps asyncio tasks alive between calls."""
import asyncio
import os
import threading
from typing import Awaitable, Callable, Dict, List, Optional, TypeVar

import httpx
from a2a.client import A2ACardResolver, Client, ClientConfig, ClientFactory
from a2a.types import AgentCard

from orchestration.a2a.agents import STARTS_RUN

LOCAL_BASE_URL = "http://a2a.local"
CALL_TIMEOUT_SECONDS = 600  # research can take a while
T = TypeVar("T")


def configured_urls(names) -> Dict[str, str]:
    urls = {}
    for name in names:
        url = os.environ.get(f"A2A_AGENT_URL_{name.upper()}", "").strip()
        if url:
            urls[name] = url.rstrip("/")
    return urls


class AgentRegistry:
    def __init__(self, local_apps: Dict[str, object], urls: Optional[Dict[str, str]] = None):
        self.local_apps = dict(local_apps)
        self.urls = configured_urls(self.local_apps) if urls is None else dict(urls)
        self.api_key = os.environ.get("A2A_AGENT_API_KEY", "")
        self._cards: Dict[str, AgentCard] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_lock = threading.Lock()

    @property
    def names(self) -> List[str]:
        return list(self.local_apps)

    def is_remote(self, name: str) -> bool:
        return name in self.urls

    # --- the registry's event loop

    def loop(self) -> asyncio.AbstractEventLoop:
        with self._loop_lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="a2a-registry", daemon=True).start()
                self._loop = loop
            return self._loop

    def close(self) -> None:
        """Cancel what still runs on the registry's loop and stop it."""
        with self._loop_lock:
            loop, self._loop = self._loop, None
        if loop is None:
            return

        async def cancel_all():
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        try:
            asyncio.run_coroutine_threadsafe(cancel_all(), loop).result(timeout=10)
        finally:
            loop.call_soon_threadsafe(loop.stop)

    def call(self, work: Callable[[], Awaitable[T]]) -> T:
        """Run a coroutine on the registry's loop and wait for its result."""
        future = asyncio.run_coroutine_threadsafe(work(), self.loop())
        return future.result(timeout=CALL_TIMEOUT_SECONDS)

    # --- clients

    def http_client(self, name: str) -> httpx.AsyncClient:
        if self.is_remote(name):
            headers = {"X-API-Key": self.api_key} if self.api_key else {}
            return httpx.AsyncClient(base_url=self.urls[name], headers=headers, timeout=CALL_TIMEOUT_SECONDS)
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.local_apps[name]),
            base_url=LOCAL_BASE_URL,
            timeout=CALL_TIMEOUT_SECONDS,
        )

    def base_url(self, name: str) -> str:
        return self.urls.get(name, LOCAL_BASE_URL)

    async def card(self, name: str, http: httpx.AsyncClient) -> AgentCard:
        if name not in self._cards:
            fetched = await A2ACardResolver(http, self.base_url(name)).get_agent_card()
            # The agent's JSON-RPC endpoint is its base URL: its sub-app in
            # process, or the configured URL (whatever public URL its card names).
            for interface in fetched.supported_interfaces:
                interface.url = self.base_url(name) + "/"
            self._cards[name] = fetched
        return self._cards[name]

    async def client(self, name: str, http: httpx.AsyncClient) -> Client:
        card = await self.card(name, http)
        return ClientFactory(ClientConfig(streaming=False, httpx_client=http)).create(card)

    def with_client(self, name: str, use: Callable[[Client], Awaitable[T]]) -> T:
        """Blocking: open a client for the agent, run use(client), close it."""

        async def work():
            async with self.http_client(name) as http:
                return await use(await self.client(name, http))

        return self.call(work)

    def cards(self) -> Dict[str, AgentCard]:
        """Every agent's card (fetched once)."""

        async def fetch():
            cards = {}
            for name in self.names:
                async with self.http_client(name) as http:
                    cards[name] = await self.card(name, http)
            return cards

        return self.call(fetch)

    def skill_starts_run(self, name: str, skill: str) -> Optional[bool]:
        """True or False for a skill of the agent; None when it has no such skill."""
        for card_skill in self.cards()[name].skills:
            if card_skill.id == skill:
                return STARTS_RUN in card_skill.tags
        return None
