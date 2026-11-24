# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Where agent skills come from: the knowledge pack's skills/ folder.

  skills/<category>/<name>/SKILL.md   e.g. method/adr-writing, stack/kafka
  skills/skills-lock.json             provenance of skills added with
                                      scripts/add-skill.mjs (npx skills)

A turn's skills are named by the prompt (frontmatter `skills:`) and pinned by
the active project (its `skills` list). Agents only ever get those; how they use
them is up to llms/agent_runner.py.
"""
import json
import os
from typing import Dict, List, Optional, Sequence

import frontmatter

LOCK_FILE = "skills-lock.json"


def skills_dir_of(knowledge_pack_path) -> Optional[str]:
    """The knowledge pack's skills folder, if it has one."""
    if not isinstance(knowledge_pack_path, str):
        return None
    path = os.path.join(knowledge_pack_path, "skills")
    return path if os.path.isdir(path) else None


def installed_skills(skills_dir: Optional[str]) -> List[Dict[str, str]]:
    """Every skill in the pack, by the name prompts and projects use for it."""
    if not skills_dir or not os.path.isdir(skills_dir):
        return []
    sources = _lock_entries(skills_dir)
    skills = []
    for folder, _, filenames in sorted(os.walk(skills_dir)):
        if "SKILL.md" not in filenames or os.path.samefile(folder, skills_dir):
            continue
        name = os.path.relpath(folder, skills_dir).replace(os.sep, "/")
        try:
            metadata = frontmatter.load(os.path.join(folder, "SKILL.md")).metadata
        except Exception as error:  # an unparsable skill is listed, not fatal
            metadata = {"description": f"Could not read SKILL.md: {error}"}
        skills.append(
            {
                "name": name,
                "description": str(metadata.get("description", "")),
                "source": sources.get(name, {}).get("source", "knowledge pack"),
            }
        )
    return skills


def pinned_skills(data_repository, project_id: Optional[str] = None) -> List[str]:
    """The skills a project has pinned (the active project when none is given)."""
    if data_repository is None:
        return []
    try:
        project_id = project_id or data_repository.get_active_project_id()
        projects = data_repository.get_projects()
    except Exception as error:
        print(f"Could not read pinned skills: {error}")
        return []
    project = next((p for p in projects if p.get("id") == project_id), None)
    return clean_skill_names((project or {}).get("skills"))


def clean_skill_names(names) -> List[str]:
    """A list of skill names from one name or a list, without blanks or repeats."""
    if isinstance(names, str):
        names = [names]
    cleaned = []
    for name in names or []:
        name = str(name).strip().strip("/")
        if name and name not in cleaned:
            cleaned.append(name)
    return cleaned


def merge_skills(*lists: Sequence[str]) -> List[str]:
    """Combine skill lists in order, keeping the first of any repeats."""
    return clean_skill_names([name for names in lists for name in names or []])


def _lock_entries(skills_dir: str) -> Dict[str, dict]:
    try:
        with open(os.path.join(skills_dir, LOCK_FILE), encoding="utf-8") as file:
            return json.load(file).get("skills", {})
    except (OSError, ValueError):
        return {}
