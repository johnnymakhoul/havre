# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The context a stage gets from the stages before it
(port of buildCumulativeContext in ui/src/app/utils/_workflow_engine.js)."""
from typing import List, Optional


def build_cumulative_context(stages: List[dict], up_to_index: Optional[int] = None) -> str:
    """stages are workflow-record stages (title, description, status, enabled,
    cards, followUpContent); only those before up_to_index are included."""
    if not isinstance(stages, list) or not stages:
        return ""

    limit = up_to_index if isinstance(up_to_index, int) else len(stages)
    included = [
        stage
        for stage in stages[:limit]
        if stage.get("enabled") is not False
        and (stage.get("status") == "completed" or _cards(stage))
    ]
    if not included:
        return ""

    sections = []
    for number, stage in enumerate(included, start=1):
        text = f"### Stage {number}: {stage.get('title')}\n"
        if stage.get("description"):
            text += f"*Scope: {stage['description']}*\n\n"

        cards = _cards(stage)
        if cards:
            text += f"**Approved Deliverables & Cards ({len(cards)}):**\n\n"
            for card_number, card in enumerate(cards, start=1):
                title = card.get("title") or f"Item {card_number}"
                text += f"#### {card_number}. {title}\n"
                if card.get("summary"):
                    text += f"{card['summary']}\n\n"
                elif card.get("content"):
                    text += f"{card['content']}\n\n"

        follow_up = stage.get("followUpContent")
        if follow_up and isinstance(follow_up, str):
            text += f"**Synthesized Specification & Detail:**\n\n{follow_up}\n\n"
        sections.append(text)

    return (
        "## Cumulative Project Context from Prior Approved Stages:\n\n"
        + "\n---\n\n".join(sections)
    )


def _cards(stage: dict) -> list:
    cards = stage.get("cards")
    return cards if isinstance(cards, list) else []
