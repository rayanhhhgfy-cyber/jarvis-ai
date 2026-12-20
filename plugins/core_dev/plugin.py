# ====================================================================
# JARVIS OMEGA — Core Dev Plugin
# ====================================================================
"""
Phase 8 seed plugin: filesystem, shell, and git tools.

These cover the daily-driver capabilities JARVIS needs to act as a software
engineer: reading/writing/editing files, running shell commands (with safety
gate), and basic git operations.

Browser tools live in a separate plugin (``plugins.browser``) because
Playwright is an optional dependency.
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from backend.tools import tool, RiskTier


# --------------------------------------------------------------------
# Filesystem tools (Tier 0 / 1)
# --------------------------------------------------------------------

@tool(
    name="files.read",
    description="Read a UTF-8 text file inside the workspace. Returns content plus sha256 (pass it back as expected_sha256 when editing). Secret files (.env, keys) are refused.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Workspace-relative path."},
            "start_line": {"type": "integer", "default": 1},
            "max_lines": {"type": "integer"},
        },
        "required": ["path"],
    },
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="filesystem",
)
async def files_read(path: str, start_line: int = 1, max_lines: int | None = None) -> Dict[str, Any]:
    from backend.services.file_tools import read_file

    return read_file(path, start_line=start_line, max_lines=max_lines)


@tool(
    name="files.list",
    description="List a workspace directory (bounded, sorted). Returns entries with name/path/type/size.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "default": "."},
            "recursive": {"type": "boolean", "default": False},
        },
    },
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="filesystem",
)
async def files_list(path: str = ".", recursive: bool = False) -> Dict[str, Any]:
    from backend.services.file_tools import list_files

    return list_files(path, recursive=recursive)


@tool(
    name="files.create",
    description="Create a NEW text file in the workspace (atomic write, parent dirs created). Fails if it already exists unless overwrite=true. dry_run=true returns a diff preview without writing.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "overwrite": {"type": "boolean", "default": False},
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["path", "content"],
    },
    risk_tier=RiskTier.TIER_1_REVERSIBLE,
    category="filesystem",
)
async def files_create(
    path: str, content: str, overwrite: bool = False, dry_run: bool = False
) -> Dict[str, Any]:
    from backend.services.file_tools import create_file

    return create_file(path, content, overwrite=overwrite, dry_run=dry_run)


@tool(
    name="files.write",
    description="Create or overwrite a text file in the workspace. Atomic write; previous content is backed up to .jarvis-backups/ and a diff preview is returned. dry_run=true previews only.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "dry_run": {"type": "boolean", "default": False},
        },
        "required": ["path", "content"],
    },
    risk_tier=RiskTier.TIER_1_REVERSIBLE,
    category="filesystem",
)
async def files_write(path: str, content: str, dry_run: bool = False) -> Dict[str, Any]:
    from backend.services.file_tools import write_file

    return write_file(path, content, dry_run=dry_run)


@tool(
    name="files.edit",
    description="Replace one exact substring inside a workspace file. Atomic write with backup + diff preview. Fails if old is missing/ambiguous, or if expected_sha256 no longer matches (file changed since read). dry_run=true previews the diff without writing.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old": {"type": "string"},
            "new": {"type": "string"},
            "replace_all": {"type": "boolean", "default": False},
            "dry_run": {"type": "boolean", "default": False},
            "expected_sha256": {"type": "string"},
        },
        "required": ["path", "old", "new"],
    },
    risk_tier=RiskTier.TIER_1_REVERSIBLE,
    category="filesystem",
)
async def files_edit(
    path: str,
    old: str,
    new: str,
    replace_all: bool = False,
    dry_run: bool = False,
    expected_sha256: str | None = None,
) -> Dict[str, Any]:
    from backend.services.file_tools import edit_file

    return edit_file(
        path,
        old,
        new,
        replace_all=replace_all,
        dry_run=dry_run,
        expected_sha256=expected_sha256,
    )


@tool(
    name="files.search",
    description="Recursive grep for a regex inside workspace files. Returns up to 50 matches with file, line number, and line content. Secret/binary files are skipped.",
    parameters={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Python regex pattern."},
            "path": {"type": "string", "default": "."},
            "include": {"type": "string", "description": "Filename glob filter (e.g. '*.py')."},
        },
        "required": ["pattern"],
    },
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="filesystem",
)
async def files_search(pattern: str, path: str = ".", include: str = "") -> List[Dict[str, Any]]:
    import fnmatch
    import re

    from backend.services.file_tools import list_files, read_file

    rx = re.compile(pattern)
    listing = list_files(path, recursive=True, max_entries=500)
    results: List[Dict[str, Any]] = []
    for entry in listing["entries"]:
        if entry["type"] != "file":
            continue
        if include and not fnmatch.fnmatch(entry["name"], include):
            continue
        if Path(entry["name"]).suffix.lower() in {
            ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp",
            ".mp3", ".mp4", ".wav", ".avi", ".zip", ".gz", ".tar",
            ".db", ".sqlite", ".pyc", ".so", ".dll", ".exe",
        }:
            continue
        try:
            content = read_file(entry["path"])["content"]
        except (OSError, ValueError):
            continue
        for i, line in enumerate(content.splitlines(), start=1):
            if rx.search(line):
                results.append(
                    {"file": entry["path"], "line": i, "content": line[:200]}
                )
                if len(results) >= 50:
                    return results
    return results


# --------------------------------------------------------------------
# Shell tool — reuses the chat-router safety validator
# --------------------------------------------------------------------

@tool(
    name="shell.run",
    description="Execute a shell command on the workstation. Returns exit_code, stdout, stderr. DANGEROUS commands are routed to the approval gateway before execution.",
    parameters={
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "The command string to execute."},
            "timeout": {"type": "number", "default": 30, "description": "Seconds before the command is killed."},
            "cwd": {"type": "string", "description": "Working directory."},
        },
        "required": ["command"],
    },
    risk_tier=RiskTier.TIER_2_SYSTEM,
    category="shell",
)
async def shell_run(command: str, timeout: float = 30.0, cwd: str = "") -> Dict[str, Any]:
    from backend.services.command_safety import command_safety, VerdictLevel
    verdict = command_safety.validate(command)
    if verdict.blocked:
        return {
            "exit_code": 126,
            "stdout": "",
            "stderr": f"Command blocked by safety validator: {verdict.reason}",
            "blocked": True,
        }

    is_windows = sys.platform.startswith("win")
    argv = ["cmd", "/c", command] if is_windows else ["/bin/sh", "-c", command]
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd or None,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        return {
            "exit_code": 124,
            "stdout": "",
            "stderr": f"Command exceeded timeout of {timeout}s and was killed.",
            "timed_out": True,
        }
    return {
        "exit_code": proc.returncode or 0,
        "stdout": stdout_b.decode("utf-8", errors="replace"),
        "stderr": stderr_b.decode("utf-8", errors="replace"),
    }


# --------------------------------------------------------------------
# Git tools (Tier 0/1)
# --------------------------------------------------------------------

async def _git(args: List[str], cwd: str = ".") -> Dict[str, Any]:
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )
    out, err = await proc.communicate()
    return {
        "exit_code": proc.returncode or 0,
        "stdout": out.decode("utf-8", errors="replace"),
        "stderr": err.decode("utf-8", errors="replace"),
    }


@tool(
    name="git.status",
    description="Run ``git status`` in a repository. Returns stdout.",
    parameters={
        "type": "object",
        "properties": {
            "cwd": {"type": "string", "default": "."},
        },
    },
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="git",
)
async def git_status(cwd: str = ".") -> Dict[str, Any]:
    return await _git(["status", "--porcelain"], cwd=cwd)


@tool(
    name="git.diff",
    description="Run ``git diff`` to see uncommitted changes.",
    parameters={
        "type": "object",
        "properties": {
            "cwd": {"type": "string", "default": "."},
            "staged": {"type": "boolean", "default": False},
        },
    },
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="git",
)
async def git_diff(cwd: str = ".", staged: bool = False) -> Dict[str, Any]:
    args = ["diff", "--cached"] if staged else ["diff"]
    return await _git(args, cwd=cwd)


@tool(
    name="git.commit",
    description="Stage all changes and create a git commit with the given message.",
    parameters={
        "type": "object",
        "properties": {
            "message": {"type": "string"},
            "cwd": {"type": "string", "default": "."},
            "add_all": {"type": "boolean", "default": True},
        },
        "required": ["message"],
    },
    risk_tier=RiskTier.TIER_1_REVERSIBLE,
    category="git",
)
async def git_commit(message: str, cwd: str = ".", add_all: bool = True) -> Dict[str, Any]:
    if add_all:
        await _git(["add", "-A"], cwd=cwd)
    return await _git(["commit", "-m", message], cwd=cwd)


@tool(
    name="git.log",
    description="Show the most recent commits.",
    parameters={
        "type": "object",
        "properties": {
            "cwd": {"type": "string", "default": "."},
            "limit": {"type": "integer", "default": 10},
        },
    },
    risk_tier=RiskTier.TIER_0_OBSERVE,
    category="git",
)
async def git_log(cwd: str = ".", limit: int = 10) -> Dict[str, Any]:
    return await _git(["log", f"-n{limit}", "--oneline"], cwd=cwd)


# --------------------------------------------------------------------
# Plugin metadata (used by the plugin loader)
# --------------------------------------------------------------------

PLUGIN_NAME = "core_dev"
PLUGIN_VERSION = "1.0.0"
PLUGIN_DESCRIPTION = "Filesystem + shell + git tools. The daily-driver capability set."
