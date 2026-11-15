# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Web search for agents, backed by Gemini's built-in Google Search.

This is the only Gemini-specific piece of the web search tool: to use another
provider (Tavily, SearXNG, ...), replace `search_web` and keep its return shape.
"""
from dataclasses import dataclass, field
from typing import Dict, List

from llms.litellm_wrapper import llmCompletion

SEARCH_PROMPT = (
    "Search the web and summarize the facts relevant to: {query}\n"
    "Be concise and factual. Include names of companies and products, dates and numbers."
)


@dataclass
class WebSearchResult:
    findings: str
    sources: List[Dict[str, str]] = field(default_factory=list)  # [{"url", "title"}]
    usage: Dict[str, int] = field(default_factory=dict)  # input/output/total tokens


def search_web(model_lite_id: str, query: str) -> WebSearchResult:
    """One model call with Google Search grounding turned on."""
    response = llmCompletion(
        model=model_lite_id,
        messages=[{"role": "user", "content": SEARCH_PROMPT.format(query=query)}],
        tools=[{"googleSearch": {}}],
    )
    return WebSearchResult(
        findings=response.choices[0].message.content or "",
        sources=_sources(response),
        usage=_usage(response),
    )


def _sources(response) -> List[Dict[str, str]]:
    sources = []
    for metadata in getattr(response, "vertex_ai_grounding_metadata", None) or []:
        for chunk in metadata.get("groundingChunks", []) or []:
            web = chunk.get("web") or {}
            if web.get("uri"):
                sources.append({"url": web["uri"], "title": web.get("title") or web["uri"]})
    return sources


def _usage(response) -> Dict[str, int]:
    usage = getattr(response, "usage", None)
    if not usage:
        return {}
    return {
        "input_tokens": getattr(usage, "prompt_tokens", 0) or 0,
        "output_tokens": getattr(usage, "completion_tokens", 0) or 0,
        "total_tokens": getattr(usage, "total_tokens", 0) or 0,
    }
