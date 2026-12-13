# © 2024 Thoughtworks, Inc. | Licensed under the Apache License, Version 2.0  | See LICENSE.md file for permissions.
"""Turn a prompt id + user input into what a chat needs to run it.

Shared by the /api/prompt route and (later) the workflow pipeline, so a prompt
runs the same way whoever starts it.
"""
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

from knowledge.skills import clean_skill_names, merge_skills


@dataclass
class PromptRequest:
    prompt: str  # the text sent to the model
    json_output: bool  # cards (JSON) or text
    web_search: bool  # the prompt is grounded
    prompt_id: Optional[str] = None
    # skills, relative to the knowledge pack's skills/ (e.g. method/adr-writing):
    # the prompt's own, then the ones the project pinned
    skills: List[str] = field(default_factory=list)


def build_prompt_request(
    prompts_chat,
    prompts_guided,
    prompt_id: Optional[str],
    user_input: str,
    json: bool = False,
    pinned_skills: Sequence[str] = (),
) -> PromptRequest:
    if not prompt_id:
        return PromptRequest(
            prompt=user_input,
            json_output=json,
            web_search=False,
            skills=merge_skills(pinned_skills),
        )

    prompts = prompts_guided if prompt_id.startswith("guided-") else prompts_chat
    rendered_prompt, _ = prompts.render_prompt(prompt_choice=prompt_id, user_input=user_input)
    prompt = prompts.get(prompt_id)
    return PromptRequest(
        prompt=rendered_prompt,
        json_output=json or prompts.produces_json_output(prompt_id),
        web_search=bool(prompt and prompt.metadata.get("grounded", True)),
        prompt_id=prompt_id,
        skills=merge_skills(_skills_of(prompt), pinned_skills),
    )


def _skills_of(prompt) -> List[str]:
    """The prompt's `skills:` frontmatter, as a list (one name or a list)."""
    return clean_skill_names(prompt.metadata.get("skills") if prompt else None)


def follow_up_user_input(
    prompts,
    previous_prompt_id: Optional[str],
    user_input: str,
    scenarios: Sequence[Tuple[Optional[str], Optional[str]]],
) -> str:
    """The user input of a follow-up prompt (/api/prompt/follow-up and the
    definition workflow): the first step's output framing and its (title,
    content) items, which the user may have revised."""
    if previous_prompt_id is None:
        return user_input
    output_framing = prompts.get(previous_prompt_id).metadata.get("output_framing", "")
    revised = [f"**{title}**\n**REVISED BY ME:** {content}" for title, content in scenarios]
    return f"""
                        {user_input}
                        
                        {output_framing}
                        {revised}
                    """
