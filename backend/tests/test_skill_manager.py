"""Skill installer: validation, zip safety, SSRF guard, lifecycle."""
from __future__ import annotations

import io
import zipfile

import pytest

from backend.services.skill_manager import (
    SkillError,
    disable_skill,
    enable_skill,
    github_zip_urls,
    install_from_folder,
    install_from_url,
    install_from_zip_bytes,
    list_skills,
    parse_skill_md,
    prompt_block,
    remove_skill,
    validate_public_https_url,
)

SKILL = """---
name: test-skill
description: A test skill for unit tests.
---
# Test Skill
Always answer with a test marker.
"""


def _zip(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_parse_skill_md_validation():
    meta = parse_skill_md(SKILL)
    assert meta["name"] == "test-skill"
    assert "test marker" in meta["body"]
    with pytest.raises(SkillError, match="frontmatter"):
        parse_skill_md("# no frontmatter")
    with pytest.raises(SkillError, match="invalid skill name"):
        parse_skill_md("---\nname: Bad Name!\ndescription: x\n---\nbody")
    with pytest.raises(SkillError, match="description"):
        parse_skill_md("---\nname: ok-name\n---\nbody")


def test_install_folder_lifecycle(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (src / "helper.py").write_text("print('never run on install')", encoding="utf-8")
    root = tmp_path / "skills"
    out = install_from_folder(src, root)
    assert out["name"] == "test-skill" and out["has_scripts"] is True
    with pytest.raises(SkillError, match="already installed"):
        install_from_folder(src, root)
    assert [s["name"] for s in list_skills(root)] == ["test-skill"]
    assert "test marker" in prompt_block(root)
    disable_skill("test-skill", root)
    assert prompt_block(root) == ""
    enable_skill("test-skill", root)
    assert "test marker" in prompt_block(root)
    removed = remove_skill("test-skill", root)
    assert removed["removed"] is True
    assert list_skills(root) == []


def test_install_zip_wrapped_folder(tmp_path):
    data = _zip({"repo-main/SKILL.md": SKILL, "repo-main/ref.md": "ref"})
    out = install_from_zip_bytes(data, "test", tmp_path / "skills")
    assert out["name"] == "test-skill" and out["files"] == 2


def test_zip_traversal_and_secrets_refused(tmp_path):
    with pytest.raises(SkillError, match="escapes"):
        install_from_zip_bytes(
            _zip({"../evil.txt": "x", "SKILL.md": SKILL}), "t", tmp_path / "s1"
        )
    with pytest.raises(SkillError, match="secret file"):
        install_from_zip_bytes(
            _zip({"SKILL.md": SKILL, ".env": "SECRET=1"}), "t", tmp_path / "s2"
        )
    with pytest.raises(SkillError, match="binary executable"):
        install_from_zip_bytes(
            _zip({"SKILL.md": SKILL, "run.exe": "MZ"}), "t", tmp_path / "s3"
        )


def test_github_urls_and_ssrf_guard():
    assert github_zip_urls("https://github.com/owner/repo") == [
        "https://codeload.github.com/owner/repo/zip/refs/heads/main",
        "https://codeload.github.com/owner/repo/zip/refs/heads/master",
    ]
    assert github_zip_urls("https://github.com/owner/repo/tree/dev") == [
        "https://codeload.github.com/owner/repo/zip/refs/heads/dev"
    ]
    assert github_zip_urls("https://example.com/x.zip") == []
    with pytest.raises(SkillError, match="https"):
        validate_public_https_url("http://example.com/skill.zip")
    with pytest.raises(SkillError, match="not allowed"):
        validate_public_https_url("https://localhost/skill.zip")
    private = lambda *a, **k: [(2, 1, 6, "", ("192.168.1.5", 443))]
    with pytest.raises(SkillError, match="non-public"):
        validate_public_https_url("https://evil.example/skill.zip", resolver=private)
    public = lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))]
    assert validate_public_https_url(
        "https://example.com/skill.zip", resolver=public
    ).startswith("https://")


@pytest.mark.asyncio
async def test_install_from_url_raw_skill_md(tmp_path):
    async def fake_fetch(url: str) -> bytes:
        assert url == "https://example.com/SKILL.md"
        return SKILL.encode()

    out = await install_from_url(
        "https://example.com/SKILL.md", tmp_path / "skills", fetcher=fake_fetch
    )
    assert out["name"] == "test-skill"
