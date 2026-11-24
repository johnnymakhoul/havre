# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Cards from a model answer: the JSON array in it, as the Workflow page reads it
(port of extractTopLevelJsonArray in ui/src/app/utils/jsonArrayStream.js)."""
import json
from typing import List


def extract_top_level_json_array(text) -> str:
    """The first top-level [...] in text (to the end if it is not closed);
    the stripped text itself when there is no '['."""
    value = text.strip() if isinstance(text, str) else ""
    start = value.find("[")
    if start == -1:
        return value

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(value)):
        char = value[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return value[start : index + 1]
    return value[start:]


def parse_cards(answer: str) -> List[dict]:
    """The cards in a model answer; [] when there is no complete array of objects."""
    candidate = extract_top_level_json_array(answer)
    if not candidate.startswith("["):
        return []
    try:
        cards = json.loads(candidate)
    except ValueError:
        return []
    if not isinstance(cards, list):
        return []
    return [card for card in cards if isinstance(card, dict)]
