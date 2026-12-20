"""Robust file tools: safety, atomic writes, backups, diffs."""
from __future__ import annotations

import pytest

from backend.services.file_tools import (
    FileToolError,
    create_file,
    edit_file,
    list_files,
    read_file,
    write_file,
)


@pytest.fixture()
def root(tmp_path):
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "a.txt").write_text("hello\nworld\n", encoding="utf-8")
    return tmp_path


def test_read_and_list(root):
    out = read_file("notes/a.txt", root)
    assert out["content"] == "hello\nworld\n"
    assert out["total_lines"] == 2
    assert len(out["sha256"]) == 64
    listing = list_files(".", root)
    assert [e["name"] for e in listing["entries"]] == ["notes"]
    rec = list_files(".", root, recursive=True)
    assert any(e["path"] == "notes/a.txt" for e in rec["entries"])


def test_create_refuses_overwrite_then_overwrites_with_backup(root):
    made = create_file("new/deep.txt", "one\n", root)
    assert made["created"] is True
    with pytest.raises(FileToolError, match="already exists"):
        create_file("new/deep.txt", "two\n", root)
    over = create_file("new/deep.txt", "two\n", root, overwrite=True)
    assert over["overwritten"] is True
    assert over["backup"]
    assert (root / over["backup"]).read_text(encoding="utf-8") == "one\n"
    assert "-one" in over["diff"] and "+two" in over["diff"]
    assert read_file("new/deep.txt", root)["content"] == "two\n"


def test_write_dry_run_touches_nothing(root):
    preview = write_file("notes/a.txt", "changed\n", root, dry_run=True)
    assert preview["dry_run"] is True
    assert "+changed" in preview["diff"]
    assert read_file("notes/a.txt", root)["content"] == "hello\nworld\n"


def test_edit_unique_ambiguous_missing_and_sha_guard(root):
    sha = read_file("notes/a.txt", root)["sha256"]
    out = edit_file("notes/a.txt", "world", "jarvis", root, expected_sha256=sha)
    assert out["replaced"] == 1 and out["backup"]
    assert read_file("notes/a.txt", root)["content"] == "hello\njarvis\n"
    with pytest.raises(FileToolError, match="sha256 mismatch"):
        edit_file("notes/a.txt", "hello", "hi", root, expected_sha256=sha)
    with pytest.raises(FileToolError, match="not found"):
        edit_file("notes/a.txt", "nope", "x", root)
    write_file("dup.txt", "x x x", root)
    with pytest.raises(FileToolError, match="appears 3 times"):
        edit_file("dup.txt", "x", "y", root)
    assert edit_file("dup.txt", "x", "y", root, replace_all=True)["replaced"] == 3


def test_path_traversal_absolute_and_secrets_refused(root):
    with pytest.raises(FileToolError, match="escapes the workspace"):
        read_file("../outside.txt", root)
    with pytest.raises(FileToolError, match="escapes the workspace"):
        create_file("/tmp/evil.txt", "x", root)
    (root / ".env").write_text("SECRET=1", encoding="utf-8")
    with pytest.raises(FileToolError, match="secret file"):
        read_file(".env", root)
    with pytest.raises(FileToolError, match="secret file"):
        write_file("id_rsa", "x", root)
    # .env.example is fine
    create_file(".env.example", "KEY=\n", root)
    assert read_file(".env.example", root)["content"] == "KEY=\n"


def test_symlink_escape_refused(root, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    (outside / "secret.txt").write_text("nope", encoding="utf-8")
    (root / "link").symlink_to(outside, target_is_directory=True)
    with pytest.raises(FileToolError, match="escapes the workspace"):
        read_file("link/secret.txt", root)


def test_binary_and_missing_refused(root):
    (root / "bin.dat").write_bytes(b"\x00\x01\x02")
    with pytest.raises(FileToolError, match="binary"):
        read_file("bin.dat", root)
    with pytest.raises(FileToolError, match="does not exist"):
        read_file("missing.txt", root)
