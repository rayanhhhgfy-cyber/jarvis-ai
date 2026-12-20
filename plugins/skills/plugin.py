# ====================================================================
# JARVIS OMEGA — Skills plugin (install / manage SKILL.md skills)
# ====================================================================
"""
Tools for installing and managing skills. Installing never executes
skill code; enabled skills are loaded into the chat prompt by
``backend.services.skill_manager.prompt_block``.
"""

from __future__ import annotations

from typing import Any, Dict, List

from backend.tools import RiskTier, tool


@tool(
    name="skills.list",
    description="List installed skills with enabled state, description and source.",
    parameters={"type": "object", "properties": {}},
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="skills",
)
async def skills_list() -> List[Dict[str, Any]]:
    from backend.services.skill_manager import list_skills

    return list_skills()


@tool(
    name="skills.install_url",
    description="Install a skill from a GitHub repo URL, a zip URL, or a raw SKILL.md URL (https only). Validates SKILL.md and archive safety; never executes skill code.",
    parameters={
        "type": "object",
        "properties": {
            "url": {"type": "string"},
            "overwrite": {"type": "boolean", "default": False},
        },
        "required": ["url"],
    },
    risk_tier=RiskTier.TIER_2_SYSTEM,
    category="skills",
)
async def skills_install_url(url: str, overwrite: bool = False) -> Dict[str, Any]:
    from backend.services.skill_manager import install_from_url

    return await install_from_url(url, overwrite=overwrite)


@tool(
    name="skills.install_local",
    description="Install a skill from a workspace folder or .zip file containing SKILL.md. Never executes skill code.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Workspace-relative folder or .zip path."},
            "overwrite": {"type": "boolean", "default": False},
        },
        "required": ["path"],
    },
    risk_tier=RiskTier.TIER_2_SYSTEM,
    category="skills",
)
async def skills_install_local(path: str, overwrite: bool = False) -> Dict[str, Any]:
    from backend.services.file_tools import resolve_path
    from backend.services.skill_manager import install_from_folder, install_from_zip_file

    # Local installs are confined to the workspace like the file tools.
    resolved = resolve_path(path, must_exist=True)
    if resolved.is_dir():
        return install_from_folder(resolved, overwrite=overwrite)
    if resolved.suffix.lower() == ".zip":
        return install_from_zip_file(resolved, overwrite=overwrite)
    raise ValueError("path must be a skill folder or a .zip file")


@tool(
    name="skills.enable",
    description="Enable an installed skill so it loads into the prompt.",
    parameters={
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
    risk_tier=RiskTier.TIER_1_REVERSIBLE,
    category="skills",
)
async def skills_enable(name: str) -> Dict[str, Any]:
    from backend.services.skill_manager import enable_skill

    return enable_skill(name)


@tool(
    name="skills.disable",
    description="Disable an installed skill (kept on disk, not loaded).",
    parameters={
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
    risk_tier=RiskTier.TIER_1_REVERSIBLE,
    category="skills",
)
async def skills_disable(name: str) -> Dict[str, Any]:
    from backend.services.skill_manager import disable_skill

    return disable_skill(name)


@tool(
    name="skills.remove",
    description="Remove an installed skill (moved to a recoverable trash folder).",
    parameters={
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
    risk_tier=RiskTier.TIER_2_SYSTEM,
    category="skills",
)
async def skills_remove(name: str) -> Dict[str, Any]:
    from backend.services.skill_manager import remove_skill

    return remove_skill(name)
