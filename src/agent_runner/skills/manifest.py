"""The rules of an organization skill set (ADR-433 section 3; `contracts/skills/manifest.json`).

A source is a GitHub repository, a ref (a branch or a full commit SHA) and the repository-relative path of its manifest
(`Source`, from the body of a `settings.skills` event: `source_of`). The manifest is JSON `{"version": 1, "skills":
[<dir>, ...]}`; each listed directory is relative to the manifest's directory and holds one skill. Only the listed
directories are read - never hooks, settings, commands, agents, MCP servers or anything else of the repository.

`plan(tree, manifest_path, dirs)` checks the commit's tree before a single file is read:

- every path segment is a plain name: no empty, `.` or `..` segment, no leading dot, no control character or backslash,
  no protected name of the session (`.claude`, `CLAUDE.md`, `AGENTS.md`, ... - `github.tarsafe.protected`), at most
  `MAX_PATH` characters (`path_invalid`);
- a link anywhere in or above a skill directory is `symlink`; a submodule is `path_invalid`;
- a skill's name is its directory's last segment (`skill_name` of the contract: lower-case letters, digits and
  hyphens); a missing directory, a directory without `SKILL.md` or two skills of one name are `skill_invalid`;
- at most `MAX_SKILLS` skills, `MAX_FILES_PER_SKILL` files per skill, `MAX_FILE_BYTES` per file and `MAX_SET_BYTES` for
  the whole set (`size_exceeded`).

`check_skill(planned, contents)` then checks the read files: `SKILL.md` is UTF-8 and starts with a frontmatter of
exactly `name` (the skill's name) and `description` (one line of 1 to `MAX_DESCRIPTION` characters; the guest's own
parser, `agent_guest.skills.description`) - any other key (such as `allowed-tools`, which would widen what the session
may do) is `skill_invalid`, and so is a `SKILL.md` that copies a line only the platform writes
(`agent_guest.skills.imitates`: the sender line, a session or ping notice), since its description reaches the hook
context next to the real sender line.

`fits_guest(skill_set)` finally runs the guest's own check (`agent_guest.skills.check`, also the size of the harness
block the guest renders from the names and descriptions, `MAX_BLOCK_CHARS`): a set the guest would refuse fails here as
`size_exceeded` (or `skill_invalid`), so the start fails `skills_unavailable` with the admins told, never as a refused
`POST /v1/sessions` (`sandbox_failed`). `fits_pasting_guest(skill_set)` is the same for a guest from before the skills
load on demand, which pastes every `SKILL.md` into the harness and refuses a set over its own bounds
(`PASTED_BLOCK_CHARS`, `PASTED_BACKTICKS`).

`SkillSet` is the result: the source, the commit SHA and the skills with their files; `body()` is `harness.skills` of
`POST /v1/sessions`, `to_json`/`from_json` the form kept per commit (`skills.fetch`).
"""

from __future__ import annotations

import base64
import binascii
import json
import posixpath
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_guest import skills as guest_skills
from agent_runner.github.tarsafe import protected

MAX_MANIFEST_BYTES = 64 * 1024
MAX_SKILLS = 64
MAX_FILES_PER_SKILL = 64
MAX_FILE_BYTES = 256 * 1024
MAX_SET_BYTES = 1024 * 1024
MAX_PATH = 255
MAX_DESCRIPTION = guest_skills.MAX_DESCRIPTION
PASTED_BLOCK_CHARS = 56 * 1024
PASTED_BACKTICKS = 64
"""The bounds of an older guest's harness block, which holds the text of every `SKILL.md` (`fits_pasting_guest`)."""
SKILL_FILE = "SKILL.md"
LINK_MODE = "120000"
_NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")
_REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
_REF_RE = re.compile(r"^(?!/)(?!.*//)(?!.*\.\.)(?!.*@\{)[A-Za-z0-9._/-]{1,255}(?<![./])$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_BAD_CHARS = re.compile(r"[\x00-\x1f\x7f\\]")
_PRINTABLE_RE = re.compile(r"[\x20-\x7e]+")


class SkillError(Exception):
    """A skill set that cannot be used, with its `skill_error` code (`contracts/common.json`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Source:
    repo: str
    ref: str
    manifest: str

    def body(self) -> dict[str, str]:
        return {"repo": self.repo, "ref": self.ref, "manifest": self.manifest}


@dataclass(frozen=True)
class SkillFile:
    path: str
    content: bytes


@dataclass(frozen=True)
class Skill:
    name: str
    files: tuple[SkillFile, ...]


@dataclass(frozen=True)
class Planned:
    """A listed skill before its files are read: its name, its directory and `(path in the skill, blob SHA, size)`."""

    name: str
    directory: str
    files: tuple[tuple[str, str, int], ...]


@dataclass(frozen=True)
class SkillSet:
    source: Source
    sha: str
    skills: tuple[Skill, ...]

    @property
    def names(self) -> list[str]:
        return [skill.name for skill in self.skills]

    def body(self) -> list[dict[str, Any]]:
        """`harness.skills` of `POST /v1/sessions` (canonical base64url without padding)."""
        return [
            {
                "name": skill.name,
                "files": [{"path": file.path, "content_b64u": _b64u(file.content)} for file in skill.files],
            }
            for skill in self.skills
        ]

    def to_json(self) -> str:
        return json.dumps({"source": self.source.body(), "sha": self.sha, "skills": self.body()}, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> SkillSet | None:
        """A kept set again; None for anything that is not one (a damaged file is read from GitHub anew)."""
        try:
            data = json.loads(text)
            source = Source(**data["source"])
            skills = tuple(
                Skill(
                    str(skill["name"]),
                    tuple(SkillFile(str(f["path"]), _unb64u(str(f["content_b64u"]))) for f in skill["files"]),
                )
                for skill in data["skills"]
            )
            found = cls(source, str(data["sha"]), skills)
        except (KeyError, TypeError, ValueError, binascii.Error):
            return None
        return found if _SHA_RE.fullmatch(found.sha) else None


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64u(text: str) -> bytes:
    """Canonical base64url without padding; `ValueError` (or `binascii.Error`) for anything else."""
    data = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    if _b64u(data) != text:
        raise ValueError("content")
    return data


def path_ok(path: str) -> bool:
    """A relative path of plain segments (module docstring); never a protected name."""
    if not path or len(path) > MAX_PATH or _BAD_CHARS.search(path):
        return False
    if any(not segment or segment.startswith(".") for segment in path.split("/")):
        return False
    return not protected(path)


def manifest_path_ok(path: str) -> bool:
    """The manifest's path (`contracts/events/objects.json` `skill_manifest_path`): printable ASCII, plain segments,
    none hiding in a dot directory; the manifest is only read here, never installed, so a protected name of a session
    is no concern for it."""
    if _PRINTABLE_RE.fullmatch(path) is None or len(path) > MAX_PATH or _BAD_CHARS.search(path):
        return False
    return all(segment and not segment.startswith(".") for segment in path.split("/"))


def source_of(body: object) -> Source | None:
    """The source of a `settings.skills` body; None for `source: null`; `SkillError("settings_unreadable")` for a body
    outside the contract (it may have named a source, so it never counts as none)."""
    if not isinstance(body, Mapping) or set(body) != {"source"}:
        raise SkillError("settings_unreadable")
    source = body["source"]
    if source is None:
        return None
    if not isinstance(source, Mapping) or set(source) != {"repo", "ref", "manifest"}:
        raise SkillError("settings_unreadable")
    repo, ref, path = source["repo"], source["ref"], source["manifest"]
    if not (isinstance(repo, str) and _REPO_RE.fullmatch(repo)):
        raise SkillError("settings_unreadable")
    if not (isinstance(ref, str) and _REF_RE.fullmatch(ref)):
        raise SkillError("settings_unreadable")
    if not (isinstance(path, str) and manifest_path_ok(path)):
        raise SkillError("settings_unreadable")
    return Source(repo, ref, path)


def listed(raw: bytes) -> list[str]:
    """The skill directories of a manifest file (`manifest_invalid`, `size_exceeded`)."""
    if len(raw) > MAX_MANIFEST_BYTES:
        raise SkillError("size_exceeded")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise SkillError("manifest_invalid") from None
    if not isinstance(data, dict) or set(data) != {"version", "skills"} or data["version"] != 1:
        raise SkillError("manifest_invalid")
    dirs = data["skills"]
    if not isinstance(dirs, list) or not dirs or not all(isinstance(d, str) for d in dirs):
        raise SkillError("manifest_invalid")
    if len(dirs) > MAX_SKILLS:
        raise SkillError("size_exceeded")
    if len(set(dirs)) != len(dirs):
        raise SkillError("manifest_invalid")
    if not all(path_ok(d) for d in dirs):
        raise SkillError("path_invalid")
    return list(dirs)


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def plan(tree: Sequence[Mapping[str, Any]], manifest_path: str, dirs: Sequence[str]) -> list[Planned]:
    """The listed skills with their files, every limit checked (module docstring)."""
    entries = {str(entry.get("path")): entry for entry in tree}
    base = posixpath.dirname(manifest_path)
    found: list[Planned] = []
    names: set[str] = set()
    total = 0
    for listed_dir in dirs:
        directory = posixpath.join(base, listed_dir) if base else listed_dir
        if not path_ok(directory):
            raise SkillError("path_invalid")
        for above in _ancestors(directory):
            if str(entries.get(above, {}).get("mode")) == LINK_MODE:
                raise SkillError("symlink")
        if entries.get(directory, {}).get("type") != "tree":
            raise SkillError("skill_invalid")
        name = posixpath.basename(directory)
        if not _NAME_RE.fullmatch(name) or name in names:
            raise SkillError("skill_invalid")
        names.add(name)
        files = _files(entries, directory)
        total += sum(size for _, _, size in files)
        if len(files) > MAX_FILES_PER_SKILL or total > MAX_SET_BYTES:
            raise SkillError("size_exceeded")
        if SKILL_FILE not in {path for path, _, _ in files}:
            raise SkillError("skill_invalid")
        found.append(Planned(name, directory, tuple(sorted(files))))
    return found


def _files(entries: Mapping[str, Mapping[str, Any]], directory: str) -> list[tuple[str, str, int]]:
    """`(path in the skill, blob SHA, size)` of every file below a skill directory."""
    files: list[tuple[str, str, int]] = []
    prefix = directory + "/"
    for path, entry in entries.items():
        if not path.startswith(prefix):
            continue
        inner = path[len(prefix) :]
        if str(entry.get("mode")) == LINK_MODE:
            raise SkillError("symlink")
        if entry.get("type") not in ("blob", "tree") or not path_ok(inner):
            raise SkillError("path_invalid")
        if entry["type"] == "tree":
            continue
        size, sha = entry.get("size"), entry.get("sha")
        if type(size) is not int or size < 0 or not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
            raise SkillError("path_invalid")
        if size > MAX_FILE_BYTES:
            raise SkillError("size_exceeded")
        files.append((inner, sha, size))
    return files


def check_skill(planned: Planned, contents: Mapping[str, bytes]) -> Skill:
    """The skill of the read files (module docstring)."""
    try:
        text = contents[SKILL_FILE].decode("utf-8")
        guest_skills.description(planned.name, text)
    except ValueError:  # also a text that is no UTF-8
        raise SkillError("skill_invalid") from None
    if guest_skills.imitates(text):
        raise SkillError("skill_invalid")  # a sender line or notice of the platform, the guest's own rule
    return Skill(planned.name, tuple(SkillFile(path, contents[path]) for path, _, _ in planned.files))


def fits_guest(skill_set: SkillSet) -> SkillSet:
    """`skill_set` itself when the guest takes it (module docstring); else `size_exceeded` or `skill_invalid`."""
    try:
        guest_skills.check(skill_set.body())
    except ValueError as error:
        raise SkillError("size_exceeded" if str(error) == "size" else "skill_invalid") from None
    return skill_set


def fits_pasting_guest(skill_set: SkillSet) -> bool:
    """Whether a guest that pastes every `SKILL.md` into the harness takes this set too (module docstring)."""
    lines: list[str] = ["# Organization skills"]
    for skill in skill_set.skills:
        text = next(file.content for file in skill.files if file.path == SKILL_FILE).decode("utf-8")
        run = max((len(found) for found in re.findall(r"`+", text)), default=0)
        if run > PASTED_BACKTICKS:
            return False
        fence = "`" * max(3, run + 1)
        lines += ["", f"## {skill.name}", "", fence, text.strip("\n"), fence]
    return len("\n".join(lines)) <= PASTED_BLOCK_CHARS
