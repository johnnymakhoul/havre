# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Tools that Haiven agents can be given, and the instructions that go with them.

Each tool records what it found (documents, web sources, token usage) in the
TurnContext of the turn it runs in, so the runner can report it afterwards.
"""
from typing import Callable, List

from langchain_core.tools import tool

from llms.tracing import observe

# --- Knowledge search ---------------------------------------------------------------

MAX_SEARCHES_PER_TURN = 3

KNOWLEDGE_INSTRUCTIONS = f"""
You can search the knowledge documents the user selected with the search_knowledge tool.
Search when the user's message needs information from those documents. Use at most
{MAX_SEARCHES_PER_TURN} searches per message, and usually 1 or 2 are enough: only search again
when the results so far do not cover part of the question.
Do not search for small talk or requests that do not need the documents.
Answer questions about the documents' subject only from what the searches return, and do
not give advice outside of it. If the searches return nothing relevant, say that the selected
documents do not cover the question instead of answering from general knowledge.
"""

# Relevance filter for search results. Scores are vector distances (lower is closer).
# Tuned for gemini-embedding-001 on the sample knowledge pack: unrelated queries land
# above ~0.9, and results much further away than the best hit are rarely useful.
MAX_SEARCH_DISTANCE = 0.85
MAX_DISTANCE_FROM_BEST = 0.10


def filter_relevant(results_with_scores):
    """Drop results that are far from the query or much worse than the best hit."""
    if not results_with_scores:
        return []
    best = min(score for _, score in results_with_scores)
    return [
        document
        for document, score in results_with_scores
        if score <= MAX_SEARCH_DISTANCE and score <= best + MAX_DISTANCE_FROM_BEST
    ]


def knowledge_search_tool(context, knowledge_base, document_keys: List[str]):
    searches_done = []

    @tool
    def search_knowledge(query: str) -> str:
        """Search the knowledge documents the user selected for this conversation.

        Args:
            query: A standalone search query with the important key words and phrases
        """
        if len(searches_done) >= MAX_SEARCHES_PER_TURN:
            print("Agent search limit reached, skipped:", query)
            return "Search limit reached. Answer with what you have already found."
        searches_done.append(query)

        with observe(
            "retrieve-documents",
            as_type="retriever",
            input={"query": query, "document_keys": document_keys},
        ) as retrieval:
            scored = knowledge_base.similarity_search_on_multiple_documents_with_scores(
                query=query, document_keys=document_keys
            )
            results = filter_relevant(scored)
            retrieval.update(
                output=[_described(document) for document in results],
                metadata={
                    "candidates": len(scored),
                    "kept": len(results),
                    "distances": [round(float(score), 3) for _, score in scored],
                },
            )
        print(f"Agent search query: {query} -> {len(results)} relevant results")
        context.documents.extend(results)
        if not results:
            return (
                "No relevant information found in the selected documents. "
                "Do not answer this from general knowledge."
            )
        return "\n---".join(document.page_content for document in results)

    return search_knowledge


def _described(document) -> dict:
    """What a reviewer needs to see of a retrieved chunk."""
    metadata = getattr(document, "metadata", {}) or {}
    return {
        "title": metadata.get("title") or metadata.get("source"),
        "content": document.page_content,
    }


# --- Web search --------------------------------------------------------------------

# Enough for a prompt that asks for one search per research area (market research
# has four), with one spare.
MAX_WEB_SEARCHES_PER_TURN = 5

WEB_SEARCH_INSTRUCTIONS = f"""
You can search the web with the web_search tool. Use it for facts that may have changed or
that you are not sure about: users and markets, existing products and solutions,
competitors, companies, pricing, market data and recent developments. When the user's
message lists areas to research, search each of them. Combine what the searches find
with the user's own description of their idea. Use at most {MAX_WEB_SEARCHES_PER_TURN}
searches per message.
Base facts about the market on the search results and do not invent companies, products
or numbers.
Follow the output format the user asks for exactly. When asked for JSON, respond with only
the JSON: no text before or after it and no citation markers inside it.
"""


def one_per_site(sources):
    """Keep the first source for each site. Google Search links are per-page
    redirects, while the title is the site (e.g. "app4sales.net")."""
    seen, unique = set(), []
    for source in sources:
        site = (source.get("title") or source["url"]).lower()
        if site not in seen:
            seen.add(site)
            unique.append(source)
    return unique


def web_search_tool(context, model_lite_id: str, search: Callable):
    """`search(model_lite_id, query)` returns a WebSearchResult (see llms.web_search)."""
    searches_done = []

    @tool
    def web_search(query: str) -> str:
        """Search the web for current information: companies, products, competitors,
        pricing, market data and recent news.

        Args:
            query: A focused search query, e.g. "field sales apps for food wholesale Europe"
        """
        if len(searches_done) >= MAX_WEB_SEARCHES_PER_TURN:
            print("Web search limit reached, skipped:", query)
            return "Search limit reached. Answer with what you have already found."
        searches_done.append(query)

        result = search(model_lite_id, query)
        context.web_sources.extend(result.sources)
        context.usage[f"web_search-{len(searches_done)}"] = result.usage
        print(f"Web search query: {query} -> {len(result.sources)} sources")
        return result.findings or "No results found."

    return web_search
