# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""The Project Definition stages (stages.yaml), in order."""
import os
from dataclasses import asdict, dataclass
from typing import Dict, List, Optional

import yaml

STAGES_FILE = os.path.join(os.path.dirname(__file__), "stages.yaml")
REQUIRED_FIELDS = ("key", "sectionKey", "title", "promptId")


@dataclass(frozen=True)
class Stage:
    key: str
    sectionKey: str
    title: str
    promptId: str
    description: str = ""
    followUpId: Optional[str] = None
    promptType: str = "cards"

    def to_dict(self) -> dict:
        return asdict(self)


class StageCatalogue:
    """The stages by key, in workflow order."""

    def __init__(self, stages: List[Stage]):
        self.stages = list(stages)
        self.by_key: Dict[str, Stage] = {stage.key: stage for stage in self.stages}

    def __getitem__(self, key: str) -> Stage:
        return self.by_key[key]

    def __contains__(self, key: str) -> bool:
        return key in self.by_key

    def keys(self) -> List[str]:
        return [stage.key for stage in self.stages]

    def unknown(self, keys: List[str]) -> List[str]:
        return [key for key in keys if key not in self.by_key]


def load_stages(path: str = STAGES_FILE) -> StageCatalogue:
    """Load and check the stages: every required field set, keys unique."""
    with open(path, encoding="utf-8") as file:
        entries = (yaml.safe_load(file) or {}).get("stages") or []
    stages, seen = [], set()
    for index, entry in enumerate(entries):
        missing = [field for field in REQUIRED_FIELDS if not entry.get(field)]
        if missing:
            raise ValueError(f"Stage {index} in {path} is missing {', '.join(missing)}")
        if entry["key"] in seen:
            raise ValueError(f"Duplicate stage key in {path}: {entry['key']}")
        seen.add(entry["key"])
        stages.append(Stage(**{k: v for k, v in entry.items() if k in Stage.__annotations__}))
    return StageCatalogue(stages)
