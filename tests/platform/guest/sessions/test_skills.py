"""U-GST-sessions: the organization's skills of a session (ADR-433 section 4, `agent_guest.skills`).

`harness.skills` is installed at `home/.claude/skills` of the session: directories 0755 and files 0444 of the control
process, never handed to the session user, the earlier set (and anything the session put there) replaced, nothing
followed through a link. A set outside the guest's own checks is refused with `request_invalid` before anything of the
session exists.
"""

from __future__ import annotations

import base64
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from agent_guest import sessions, skills
from agent_guest.schema import SchemaSet
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, FakeSystem, request

SKILL_MD = b"---\nname: review-rules\ndescription: How we review.\n---\n\nRead the diff.\n"


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def skill(name: str = "review-rules", files: dict[str, bytes] | None = None) -> dict[str, Any]:
    content = {"SKILL.md": SKILL_MD} if files is None else files
    return {"name": name, "files": [{"path": path, "content_b64u": b64u(data)} for path, data in content.items()]}


def home(tmp_path: Path) -> Path:
    """A session base with `home/.claude`, like `_create` makes it."""
    base = tmp_path / "base"
    (base / "home" / ".claude").mkdir(parents=True)
    return base


def mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def test_a_create_installs_the_skills_read_only(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    schemas: SchemaSet,
    tmp_path: Path,
    fake_system: FakeSystem,
) -> None:
    body = request()
    body["harness"] = {**body["harness"], "skills": [skill(files={"SKILL.md": SKILL_MD, "notes/a.md": b"- tests\n"})]}
    assert schemas.errors("guest/sessions-create.request.json", body) == []
    reply = control_client.request("POST", "/v1/sessions", body)
    assert (reply.status, reply.json()) == (200, {"state": "sandbox_ready"})
    root = tmp_path / "srv" / SESSION / "home" / ".claude" / "skills"
    assert (root / "review-rules" / "SKILL.md").read_bytes() == SKILL_MD
    assert (root / "review-rules" / "notes" / "a.md").read_bytes() == b"- tests\n"
    assert {mode(p) for p in (root, root / "review-rules", root / "review-rules" / "notes")} == {0o755}
    assert {mode(p) for p in root.rglob("*") if p.is_file()} == {0o444}
    assert not [path for path, _uid in fake_system.chowned if "/skills" in path]
    # the model reads the skills in its harness: the sandbox keeps the Skill tool and the home from it (ADR-008)
    text = (tmp_path / "run" / "harness" / f"{SESSION}.md").read_text(encoding="utf-8")
    block = text.split("\n# Organization skills\n", 1)[1]
    assert block == "\n## review-rules\n\n```\n" + SKILL_MD.decode("utf-8").strip("\n") + "\n```\n"


def test_without_skills_the_harness_has_no_skills_block(
    manager: sessions.SessionManager, control_client: ControlClient, tmp_path: Path
) -> None:
    reply = control_client.request("POST", "/v1/sessions", request())
    assert reply.status == 200
    text = (tmp_path / "run" / "harness" / f"{SESSION}.md").read_text(encoding="utf-8")
    assert "# Organization skills" not in text


def test_texts_are_the_skill_files_in_order() -> None:
    decoded = skills.check([skill("b", {"SKILL.md": "Bé".encode(), "x.md": b"\xff"}), skill("a", {"SKILL.md": b"A"})])
    assert skills.texts(decoded) == [("b", "Bé"), ("a", "A")]


@pytest.mark.parametrize(
    "value",
    [
        [skill(), skill()],
        [skill(files={"SKILL.md": SKILL_MD, "CLAUDE.md": b"x"})],
        [{"name": "a", "files": [{"path": "SKILL.md", "content_b64u": "_w=="}]}],
        [{"name": "a", "files": [{"path": "SKILL.md", "content_b64u": "_x"}]}],
        [{"name": "a", "files": [{"path": "x", "content_b64u": "AA"}, {"path": "x", "content_b64u": "AA"}]}],
        [skill(files={"SKILL.md": b"x" * (skills.MAX_FILE_BYTES + 1)})],
        [skill(f"s{i}", {"SKILL.md": b"x" * skills.MAX_FILE_BYTES}) for i in range(5)],
        [skill(f"t{i}", {"SKILL.md": b"x", "big.md": b"x" * skills.MAX_FILE_BYTES}) for i in range(5)],
        [skill(files={"notes.md": b"x"})],
        [skill(files={"SKILL.md": b"\xff"})],
        [skill(f"u{i}", {"SKILL.md": b"x" * (skills.MAX_TEXT_BYTES // 2 + 1)}) for i in range(2)],
    ],
)
def test_a_set_outside_the_checks_is_refused_before_the_session_exists(
    manager: sessions.SessionManager, control_client: ControlClient, tmp_path: Path, value: list[dict[str, Any]]
) -> None:
    body = request()
    body["harness"] = {**body["harness"], "skills": value}
    reply = control_client.request("POST", "/v1/sessions", body)
    assert reply.status == 400
    assert reply.json()["error"] == "request_invalid"
    assert not (tmp_path / "srv" / SESSION).exists()


def test_every_install_replaces_the_set_and_none_removes_it(tmp_path: Path) -> None:
    base = home(tmp_path)
    root = base / "home" / ".claude" / "skills"
    skills.install(str(base), [skill(), skill("other", {"SKILL.md": b"o", "a/b/c.md": b"c"})])
    assert sorted(p.name for p in root.iterdir()) == ["other", "review-rules"]
    assert (root / "other" / "a" / "b" / "c.md").read_bytes() == b"c"
    skills.install(str(base), [skill("other", {"SKILL.md": b"new"})])
    assert [p.name for p in root.iterdir()] == ["other"]
    assert (root / "other" / "SKILL.md").read_bytes() == b"new"
    skills.install(str(base), None)
    assert not root.exists()
    skills.install(str(base), [])
    assert not root.exists()


def test_what_the_session_left_at_skills_is_removed_and_never_followed(tmp_path: Path) -> None:
    base = home(tmp_path)
    claude = base / "home" / ".claude"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.md").write_text("keep", encoding="utf-8")
    (claude / "skills").symlink_to(outside)
    skills.install(str(base), [skill()])
    assert (outside / "keep.md").read_text(encoding="utf-8") == "keep"
    assert not (claude / "skills").is_symlink()
    assert (claude / "skills" / "review-rules" / "SKILL.md").is_file()
    os.chmod(claude / "skills" / "review-rules", 0o755)
    skills.install(str(base), None)
    (claude / "skills").write_text("a file", encoding="utf-8")
    skills.install(str(base), [skill()])
    assert (claude / "skills" / "review-rules" / "SKILL.md").is_file()


def test_a_linked_claude_directory_is_never_followed(tmp_path: Path) -> None:
    base = tmp_path / "base"
    (base / "home").mkdir(parents=True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (base / "home" / ".claude").symlink_to(elsewhere)
    with pytest.raises(OSError, match=r"symbolic links|Not a directory"):
        skills.install(str(base), [skill()])
    assert list(elsewhere.iterdir()) == []


def test_a_removed_claude_directory_fails_no_start(tmp_path: Path) -> None:
    """The session user owns `home` and may remove `.claude`: without skills nothing happens; with skills it is made
    again (0700) for the session user and holds the root-owned set."""
    base = tmp_path / "base"
    (base / "home").mkdir(parents=True)
    handed: list[str] = []
    skills.install(str(base), None, handed.append)
    skills.install(str(base), [], handed.append)
    assert not (base / "home" / ".claude").exists()
    assert handed == []
    skills.install(str(base), [skill()], handed.append)
    assert handed == [f"{base}/home/.claude"]
    assert mode(base / "home" / ".claude") == 0o700
    assert (base / "home" / ".claude" / "skills" / "review-rules" / "SKILL.md").read_bytes() == SKILL_MD
    (base / "home" / ".claude" / "skills" / "review-rules" / "SKILL.md").chmod(0o644)
    import shutil  # noqa: PLC0415

    shutil.rmtree(base / "home" / ".claude")
    skills.install(str(base), [skill()])  # without an owner the directory is still made
    assert (base / "home" / ".claude" / "skills" / "review-rules").is_dir()


@pytest.mark.parametrize(("text", "data"), [("", b""), ("AA", b"\x00"), ("_w", b"\xff"), ("aGk", b"hi")])
def test_canonical_content(text: str, data: bytes) -> None:
    assert skills.decode(text) == data


@pytest.mark.parametrize("text", ["_w==", "a", "aGl", "a b"])
def test_content_that_is_not_canonical(text: str) -> None:
    with pytest.raises(ValueError, match="content"):
        skills.decode(text)
