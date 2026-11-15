# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Turn a prompt id + user input into what a chat needs to run it.

Shared by the /api/prompt route and (later) the workflow pipeline, so a prompt
runs the same way whoever starts it.
"""
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class PromptRequest:
    prompt: str  # the text sent to the model
    json_output: bool  # cards (JSON) or text
    web_search: bool  # the prompt is grounded
    prompt_id: Optional[str] = None
    # skill folders, relative to the knowledge pack's skills/ (e.g. method/adr-writing)
    skills: List[str] = field(default_factory=list)


def build_prompt_request(
    prompts_chat, prompts_guided, prompt_id: Optional[str], user_input: str, json: bool = False
) -> PromptRequest:
    if not prompt_id:
        return PromptRequest(prompt=user_input, json_output=json, web_search=False)

    prompts = prompts_guided if prompt_id.startswith("guided-") else prompts_chat
    rendered_prompt, _ = prompts.render_prompt(prompt_choice=prompt_id, user_input=user_input)
    prompt = prompts.get(prompt_id)
    return PromptRequest(
        prompt=rendered_prompt,
        json_output=json or prompts.produces_json_output(prompt_id),
        web_search=bool(prompt and prompt.metadata.get("grounded", True)),
        prompt_id=prompt_id,
        skills=_skills_of(prompt),
    )


def _skills_of(prompt) -> List[str]:
    """The prompt's `skills:` frontmatter, as a list (one name or a list)."""
    skills = prompt.metadata.get("skills") if prompt else None
    if isinstance(skills, str):
        skills = [skills]
    return [str(skill).strip() for skill in skills or [] if str(skill).strip()]
