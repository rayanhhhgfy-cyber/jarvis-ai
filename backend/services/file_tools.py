# ====================================================================
# JARVIS OMEGA — Robust file tools (create / edit / read / list)
# ====================================================================
"""
Safe, reliable filesystem operations for Jarvis.

Design rules:
* Every path is confined to the workspace root
  (``JARVIS_WORKSPACE_ROOT`` env, else ``settings.workspace_dir``,
  else ``./workspace``). Absolute paths outside the root, ``..``
  traversal and symlinks escaping the root are rejected.
* Secret files (``.env``, private keys, credential stores) can never
  be read or written through these tools. ``.env.example`` is allowed.
* Writes are atomic: content goes to a temp file in the same
  directory, is flushed + fsynced, then ``os.replace`` swaps it in.
  A crash mid-write never leaves a half-written file.
* Overwriting or editing an existing file first saves a timestamped
  backup under ``<root>/.jarvis-backups/`` and returns a unified-diff
  preview of exactly what changed.
* ``dry_run=True`` returns the diff preview without touching disk.
* ``expected_sha256`` gives optimistic concurrency: if the file
  changed since it was read, the edit is refused instead of silently
  clobbering the newer version.
* Binary files, oversized files and non-UTF-8 content fail with a
  clear error instead of corrupting data.

This module depends only on the standard library so it can be unit
tested in isolation.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_READ_BYTES = 1 * 1024 * 1024          # 1 MiB
MAX_WRITE_BYTES = 2 * 1024 * 1024         # 2 MiB
MAX_LIST_ENTRIES = 500
MAX_DIFF_CHARS = 8000
BACKUP_DIR_NAME = ".jarvis-backups"

_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", BACKUP_DIR_NAME}
_SECRET_NAME_RE = re.compile(
    r"(^\.env($|\.(?!example$|sample$|template$)))"
    r"|(\.(pem|key|p12|pfx|keystore)$)"
    r"|(^id_(rsa|ed25519|ecdsa|dsa)$)"
    r"|(credentials.*\.json$)"
    r"|(^\.netrc$)",
    re.IGNORECASE,
)


class FileToolError(ValueError):
    """A file operation was refused or failed safely."""


# --------------------------------------------------------------------
# Path safety
# --------------------------------------------------------------------

def workspace_root(root: str | Path | None = None) -> Path:
    """Resolve the workspace root every operation is confined to."""
    if root is not None:
        return Path(root).expanduser().resolve()
    env_root = os.environ.get("JARVIS_WORKSPACE_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    try:
        from backend.config import settings

        configured = (getattr(settings, "workspace_dir", "") or "").strip()
        if configured:
            return Path(configured).expanduser().resolve()
    except Exception:  # config unavailable (isolated tests) — fall through
        pass
    return Path("./workspace").resolve()


def _is_secret(path: Path) -> bool:
    return bool(_SECRET_NAME_RE.search(path.name))


def resolve_path(
    path: str,
    root: str | Path | None = None,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve ``path`` inside the workspace root or raise FileToolError.

    Rejects empty/NUL paths, ``~`` expansion tricks, traversal outside
    the root, symlinks escaping the root, ``.git`` internals and secret
    files.
    """
    if not path or not str(path).strip():
        raise FileToolError("path is empty")
    raw = str(path).strip()
    if "\x00" in raw:
        raise FileToolError("path contains a NUL byte")
    if raw.startswith("~"):
        raise FileToolError("home-relative (~) paths are not allowed; use a workspace-relative path")

    base = workspace_root(root)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = base / candidate
    # resolve() follows symlinks for the existing part, so a symlink
    # inside the workspace pointing outside is caught by the check below.
    resolved = candidate.resolve(strict=False)

    if resolved != base and base not in resolved.parents:
        raise FileToolError(
            f"path escapes the workspace root ({base}): {path!r}. "
            "Use a path inside the workspace."
        )
    rel_parts = resolved.relative_to(base).parts if resolved != base else ()
    if ".git" in rel_parts:
        raise FileToolError("refusing to touch .git internals")
    if _is_secret(resolved):
        raise FileToolError(
            f"refusing to access secret file {resolved.name!r} through file tools"
        )
    if must_exist and not resolved.exists():
        raise FileToolError(f"path does not exist: {path!r}")
    return resolved


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _read_text_checked(path: Path) -> tuple[str, bytes]:
    if not path.is_file():
        raise FileToolError(f"not a file: {path}")
    size = path.stat().st_size
    if size > MAX_READ_BYTES:
        raise FileToolError(
            f"file too large to read safely ({size} bytes > {MAX_READ_BYTES}): {path.name}"
        )
    data = path.read_bytes()
    if _looks_binary(data):
        raise FileToolError(f"refusing to treat binary file as text: {path.name}")
    try:
        return data.decode("utf-8"), data
    except UnicodeDecodeError as e:
        raise FileToolError(f"file is not valid UTF-8: {path.name} ({e})") from e


def _diff_preview(old: str, new: str, rel: str) -> str:
    diff = "\n".join(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
            lineterm="",
        )
    )
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n…[diff truncated]"
    return diff


def _backup(path: Path, root: Path) -> str | None:
    """Copy current content into <root>/.jarvis-backups/... ; return rel path."""
    if not path.is_file():
        return None
    data = path.read_bytes()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    rel = Path(_rel(path, root))
    backup_path = (
        root / BACKUP_DIR_NAME / rel.parent
        / f"{rel.name}.{stamp}.{_sha256(data)[:8]}.bak"
    )
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_bytes(data)
    return _rel(backup_path, root)


def _atomic_write(path: Path, data: bytes) -> None:
    """Write via temp file in the same directory + os.replace (atomic)."""
    if len(data) > MAX_WRITE_BYTES:
        raise FileToolError(
            f"content too large to write safely ({len(data)} bytes > {MAX_WRITE_BYTES})"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode if path.exists() else 0o644
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    # Best-effort directory fsync so the rename itself is durable.
    try:
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


# --------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------

def read_file(
    path: str,
    root: str | Path | None = None,
    *,
    start_line: int = 1,
    max_lines: int | None = None,
) -> dict[str, Any]:
    """Read a UTF-8 text file (optionally a 1-based line range)."""
    base = workspace_root(root)
    p = resolve_path(path, base, must_exist=True)
    text, data = _read_text_checked(p)
    lines = text.splitlines()
    total = len(lines)
    start = max(1, int(start_line or 1))
    if max_lines is not None:
        sliced = lines[start - 1 : start - 1 + max(0, int(max_lines))]
        content = "\n".join(sliced)
        if sliced and text.endswith("\n"):
            content += "\n"
    elif start > 1:
        content = "\n".join(lines[start - 1 :])
    else:
        content = text
    return {
        "path": _rel(p, base),
        "content": content,
        "bytes": len(data),
        "sha256": _sha256(data),
        "total_lines": total,
        "start_line": start,
    }


def list_files(
    path: str = ".",
    root: str | Path | None = None,
    *,
    recursive: bool = False,
    max_entries: int = MAX_LIST_ENTRIES,
) -> dict[str, Any]:
    """List a directory inside the workspace (bounded, sorted, no .git)."""
    base = workspace_root(root)
    p = resolve_path(path or ".", base, must_exist=True)
    if not p.is_dir():
        raise FileToolError(f"not a directory: {path!r}")
    cap = max(1, min(int(max_entries or MAX_LIST_ENTRIES), MAX_LIST_ENTRIES))
    entries: list[dict[str, Any]] = []
    truncated = False

    def _add(child: Path) -> bool:
        nonlocal truncated
        if len(entries) >= cap:
            truncated = True
            return False
        try:
            is_dir = child.is_dir() and not child.is_symlink()
            entries.append(
                {
                    "name": child.name,
                    "path": _rel(child, base),
                    "type": "dir" if is_dir else "file",
                    "size": None if is_dir else child.stat().st_size,
                }
            )
        except OSError:
            entries.append(
                {"name": child.name, "path": _rel(child, base), "type": "other", "size": None}
            )
        return True

    if recursive:
        for dirpath, dirnames, filenames in os.walk(p, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            for name in sorted(dirnames):
                if not _add(Path(dirpath) / name):
                    break
            for name in sorted(filenames):
                if not _add(Path(dirpath) / name):
                    break
            if truncated:
                break
    else:
        for child in sorted(p.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower())):
            if child.name in _SKIP_DIRS:
                continue
            if not _add(child):
                break

    return {"path": _rel(p, base), "entries": entries, "truncated": truncated}


def create_file(
    path: str,
    content: str,
    root: str | Path | None = None,
    *,
    overwrite: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create a new text file. Refuses to overwrite unless asked.

    With ``overwrite=True`` the previous content is backed up first.
    ``dry_run=True`` only returns the diff preview.
    """
    if not isinstance(content, str):
        raise FileToolError("content must be a string")
    base = workspace_root(root)
    p = resolve_path(path, base)
    if p.is_dir():
        raise FileToolError(f"path is a directory: {path!r}")
    exists = p.exists()
    if exists and not overwrite:
        raise FileToolError(
            f"file already exists: {_rel(p, base)} — pass overwrite=true to replace it, "
            "or use files.edit for a targeted change"
        )
    old_text = ""
    if exists:
        old_text, _ = _read_text_checked(p)
    data = content.encode("utf-8")
    result: dict[str, Any] = {
        "path": _rel(p, base),
        "created": not exists,
        "overwritten": exists,
        "bytes": len(data),
        "sha256": _sha256(data),
        "diff": _diff_preview(old_text, content, _rel(p, base)),
        "dry_run": dry_run,
        "backup": None,
    }
    if dry_run:
        return result
    if exists:
        result["backup"] = _backup(p, base)
    _atomic_write(p, data)
    return result


def write_file(
    path: str,
    content: str,
    root: str | Path | None = None,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Create or overwrite a file (with backup + diff when it existed)."""
    return create_file(path, content, root, overwrite=True, dry_run=dry_run)


def edit_file(
    path: str,
    old: str,
    new: str,
    root: str | Path | None = None,
    *,
    replace_all: bool = False,
    dry_run: bool = False,
    expected_sha256: str | None = None,
) -> dict[str, Any]:
    """Replace an exact substring, with backup, diff and atomic write.

    Fails when ``old`` is empty, missing, or ambiguous (appears more
    than once without ``replace_all``), and when the file changed
    since ``expected_sha256`` was read.
    """
    if not old:
        raise FileToolError("old string is empty — nothing to replace")
    if not isinstance(new, str):
        raise FileToolError("new must be a string")
    base = workspace_root(root)
    p = resolve_path(path, base, must_exist=True)
    text, data = _read_text_checked(p)
    if expected_sha256 and _sha256(data) != expected_sha256.strip().lower():
        raise FileToolError(
            "file changed since it was read (sha256 mismatch) — re-read it and retry the edit"
        )
    count = text.count(old)
    if count == 0:
        raise FileToolError(
            "old string not found in file — read the file first and copy the exact text"
        )
    if count > 1 and not replace_all:
        raise FileToolError(
            f"old string appears {count} times; include more context to make it unique "
            "or pass replace_all=true"
        )
    updated = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    new_data = updated.encode("utf-8")
    result: dict[str, Any] = {
        "path": _rel(p, base),
        "replaced": count if replace_all else 1,
        "bytes": len(new_data),
        "sha256": _sha256(new_data),
        "diff": _diff_preview(text, updated, _rel(p, base)),
        "dry_run": dry_run,
        "backup": None,
    }
    if dry_run:
        return result
    result["backup"] = _backup(p, base)
    _atomic_write(p, new_data)
    return result
