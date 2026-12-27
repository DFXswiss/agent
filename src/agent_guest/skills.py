"""The organization's skill set of a session (ADR-433 section 4; `harness.skills` of `POST /v1/sessions`).

The runner sends the skills it pinned, read and checked (`agent_runner.skills`); the guest checks them once more
(`check`, before anything of the session is created), installs them at every create, resume and restore (`install`) and
answers the session's reads of them (`listing`, `page`, `paths`):

- `<base>/skills` of the session (`Paths.session_dir`), for every agent program: `index.json` with the name, the
  description and the file paths of every skill, and `<name>/<path>` for every file. Directories are 0700 and files
  0400, created by the control process (root) in the base folder that is root's as well, so the session user neither
  reads nor changes nor replaces anything of it. The folder is no part of a context (`contexts.py` exports `work` and
  the conversation's own files below `home` only) and goes with the base folder of the session;
- a set installed by an earlier guest at `home/.claude/skills` is removed (`_forget_earlier`);
- every step works on directory descriptors opened without following a link (`O_NOFOLLOW`): `home` and `home/.claude`
  belong to the session user, who could have put a link there;
- whatever is at `skills` is removed first, so a session has exactly the set of this start - and none when the request
  has none.

`check` refuses (`ValueError`) two skills of one name, a path twice in a skill, a path whose segment is a protected
name (`.claude`, `CLAUDE.md`, ...), content that is not canonical base64url, a file over `MAX_FILE_BYTES` and a set
over `MAX_SET_BYTES` decoded bytes; a skill without a UTF-8 `SKILL.md`, whose frontmatter is not exactly its name and a
description of one line of at most `MAX_DESCRIPTION` characters (`description`), or whose `SKILL.md` holds a copy of a
line only the platform writes (`imitates`, `PLATFORM_LINES`: the sender line, a session notice, the ping notice); and a
set whose harness block (`block`: names and descriptions) is over `MAX_BLOCK_CHARS` or reads like such a line. The
contract already bounds the counts and the path characters. The runner runs this same check before it sends a set
(`agent_runner.skills.manifest.fits_guest`), so a set the guest would refuse fails the start `skills_unavailable` with
the admins told, never `sandbox_failed`.

`listed` gives the name and the description of every skill for the harness (block "Organization skills" of
`harness.py`); the session reads the rest on demand with the platform tool `read_skill` (`mcp_tools/read_skill.py`,
answered by the control process, `control_routes/skills.py`). `digests` is what a conversation is recorded to know: one
digest per skill, so the notice of a resumed one names what changed (`sessions.notice_keys`).

An answer holds at most `PAGE_CHARS` characters of a file and `PAGE_BYTES` bytes as the program may see it; the rest
follows from its `next_offset`, and the rest of a skill's file paths from its `next_files_offset`. A file that is not
UTF-8 comes as base64 (`encoding`), its offsets counting bytes. A read looks a skill and a path up in the index and
never opens a name the session sent, so nothing outside the set is reachable (`Unknown`).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from agent_guest import harness, policy

MAX_FILE_BYTES = 256 * 1024
MAX_SET_BYTES = 1024 * 1024
MAX_BLOCK_CHARS = 16 * 1024
"""The harness block of a set, names and descriptions: it is in the system prompt of every conversation of the
organization (about 4 000 tokens at most), room for 64 skills with descriptions of about 180 characters."""
MAX_DESCRIPTION = 1024
PAGE_CHARS = 20_000
PAGE_BYTES = 36_000
"""One answer as the program may see it (`encoded`): the second program cuts a tool's output at 10 000 tokens, which it
counts as four bytes each, and a text cut there would be lost without a word."""
FIRST_PATHS_BYTES = 17_000
"""The part of the first page of a `SKILL.md` its file paths may take (`encoded`), so text always stands next to them:
64 ASCII paths of the longest length fit, the rest of longer ones follows (`paths`)."""
RAW_BYTES = PAGE_CHARS // 4 * 3
"""The bytes of a file one page holds as base64: `PAGE_CHARS` characters without padding, so the pages of a file joined
are its base64."""
SKILL_FILE = "SKILL.md"
INDEX_FILE = "index.json"
"""The index next to the skills' folders; no skill has this name (`skill_name` of the contract holds no dot)."""
DIRECTORY = "skills"
DIR_MODE = 0o700
FILE_MODE = 0o400
_PROTECTED = policy.PROTECTED_DIRS | policy.PROTECTED_FILES
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_KEY_RE = re.compile(r"^([A-Za-z0-9_-]+):(.*)$")
PLATFORM_LINES = (
    "agent dfx swiss instruction from",
    "agent dfx swiss session notice",
    "agent dfx swiss notice",
    "an instruction waits for this session",
    "hook additional context",
    "system reminder",
)
"""Lines only the platform writes, in the form of `fold`: the sender line and the look-alikes the runner marks in a
prompt (`agent_runner.prompts.speaker.IMITATIONS`), the session notices (`harness.NOTICE_PREFIX`, `waiting`) and the
ping notice (`pings.NOTICE`), which share the hook answer of a resumed conversation with the skills' descriptions. So
a `SKILL.md` holding one of them is refused (review 1 of #433)."""
_SEPARATORS_RE = re.compile(r"[\W_]+")

Decoded = Sequence[tuple[str, Sequence[tuple[str, bytes]]]]


class Unknown(LookupError):
    """The set has no such skill, or the skill no such file."""


def fold(text: str) -> str:
    """NFKC, case-folded, format characters removed, every run of white space and punctuation one space (the form of
    `agent_runner.prompts.speaker.fold`)."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    folded = "".join(char for char in folded if unicodedata.category(char) != "Cf")
    return _SEPARATORS_RE.sub(" ", folded)


def imitates(text: str) -> bool:
    """`text` holds a copy of a platform line (`PLATFORM_LINES`), also with other case, spacing or punctuation."""
    folded = fold(text)
    return any(line in folded for line in PLATFORM_LINES)


def decode(text: str) -> bytes:
    """Canonical base64url without padding; `ValueError` for anything else."""
    try:
        data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise ValueError("content") from None
    if base64.urlsafe_b64encode(data).decode("ascii").rstrip("=") != text:
        raise ValueError("content")
    return data


def frontmatter(text: str) -> dict[str, str]:
    """The keys of a `SKILL.md` frontmatter (`---` lines around `key: value` lines; quotes around a value are
    removed); `ValueError` for anything else."""
    lines = text.split("\n")
    if lines[0].rstrip("\r") != "---":
        raise ValueError("skill")
    found: dict[str, str] = {}
    for raw in lines[1:]:
        line = raw.rstrip("\r")
        if line == "---":
            return found
        match = _KEY_RE.match(line)
        if match is None or match.group(1) in found:
            raise ValueError("skill")
        value = match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        found[match.group(1)] = value
    raise ValueError("skill")


def description(name: str, text: str) -> str:
    """The description of the skill `name` from its `SKILL.md`, on one line (`harness.inline`); `ValueError` when the
    frontmatter is not exactly this name and a description of 1 to `MAX_DESCRIPTION` characters without a control
    character."""
    keys = frontmatter(text)
    if set(keys) != {"name", "description"} or keys["name"] != name or len(keys["description"]) > MAX_DESCRIPTION:
        raise ValueError("skill")
    found = harness.inline(keys["description"])
    if not found or any(unicodedata.category(char) == "Cc" for char in found):
        raise ValueError("skill")
    return found


def encoded(value: object) -> int:
    """The bytes of `value` in an answer as a program may see it: JSON text inside a JSON text."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8"))


def check(skills: Sequence[Mapping[str, Any]] | None) -> list[tuple[str, list[tuple[str, bytes]]]]:
    """The decoded set (module docstring); empty without skills."""
    found: list[tuple[str, list[tuple[str, bytes]]]] = []
    names: set[str] = set()
    total = 0
    for skill in skills or ():
        name = skill["name"]
        if name in names:
            raise ValueError("name")
        names.add(name)
        files: list[tuple[str, bytes]] = []
        paths: set[str] = set()
        for entry in skill["files"]:
            path = entry["path"]
            if path in paths or any(segment.casefold() in _PROTECTED for segment in path.split("/")):
                raise ValueError("path")
            paths.add(path)
            data = decode(entry["content_b64u"])
            total += len(data)
            if len(data) > MAX_FILE_BYTES or total > MAX_SET_BYTES:
                raise ValueError("size")
            files.append((path, data))
        text = dict(files).get(SKILL_FILE)
        if text is None:
            raise ValueError("skill")
        try:
            decoded = text.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("skill") from None
        description(name, decoded)
        if imitates(decoded):
            raise ValueError("skill")  # never a sender line or a notice of the platform in the hook context
        found.append((name, files))
    rendered = block(found)
    if len(rendered) > MAX_BLOCK_CHARS:
        raise ValueError("size")
    if imitates(rendered):
        raise ValueError("skill")  # a name and its description may only together read like a platform line
    return found


def listed(decoded: Decoded) -> list[tuple[str, str]]:
    """`(name, description)` of every skill of a set `check` returned, in its order."""
    return [(name, description(name, dict(files)[SKILL_FILE].decode("utf-8"))) for name, files in decoded]


def block(decoded: Decoded) -> str:
    """The harness block of a set `check` decoded (`""` for none)."""
    return "\n".join(harness.skills_block(listed(decoded)))


def digests(decoded: Decoded) -> dict[str, str]:
    """One SHA-256 per skill over its name and every path and content (its description is part of `SKILL.md`), each with
    its length, whatever the order of the files."""
    found: dict[str, str] = {}
    for name, files in decoded:
        digest = hashlib.sha256()
        for part in (name.encode("utf-8"), *(p for f in sorted(files) for p in (f[0].encode("utf-8"), f[1]))):
            digest.update(len(part).to_bytes(8, "big") + part)
        found[name] = digest.hexdigest()
    return found


# -- the installed set ------------------------------------------------------------------------------------------------


def _remove(parent: int, name: str) -> None:
    """Remove `name` below the descriptor `parent`, whatever it is, never following a link."""
    try:
        mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if stat.S_ISDIR(mode):
        shutil.rmtree(name, dir_fd=parent)
    else:
        os.unlink(name, dir_fd=parent)


@contextlib.contextmanager
def _opened(name: str, parent: int | None = None) -> Iterator[int]:
    """The directory `name` (below `parent`) opened, never following a link."""
    found = os.open(name, _OPEN_DIR, dir_fd=parent)
    try:
        yield found
    finally:
        os.close(found)


@contextlib.contextmanager
def _directory(parent: int, name: str) -> Iterator[int]:
    """The root-only directory `name` below `parent` (`DIR_MODE`), made when it is missing, and opened."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, DIR_MODE, dir_fd=parent)
    with _opened(name, parent) as found:
        os.fchmod(found, DIR_MODE)
        yield found


def _write(parent: int, path: str, data: bytes) -> None:
    """The file `path` below `parent` with its folders (`FILE_MODE`)."""
    name, _, rest = path.partition("/")
    if rest:
        with _directory(parent, name) as folder:
            _write(folder, rest, data)
        return
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE, dir_fd=parent)
    with os.fdopen(handle, "wb") as out:
        out.write(data)
        os.fchmod(out.fileno(), FILE_MODE)


def _read(parent: int, path: str) -> bytes:
    """The content of the file `path` below `parent`."""
    name, _, rest = path.partition("/")
    if rest:
        with _opened(name, parent) as folder:
            return _read(folder, rest)
    with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent), "rb") as found:
        return found.read()


def _forget_earlier(base: str) -> None:
    """Remove the set an earlier guest installed at `home/.claude/skills`. The session user owns the folders above it:
    where they are missing or no folders any more there is no such set."""
    with (
        contextlib.suppress(FileNotFoundError, NotADirectoryError),
        _opened(f"{base}/home") as home,
        _opened(".claude", home) as claude,
    ):
        _remove(claude, DIRECTORY)


def install(base: str, skills: Sequence[Mapping[str, Any]] | None) -> None:
    """Install the set of this start at `<base>/skills` (module docstring); `OSError` on failure."""
    decoded = check(skills)
    _forget_earlier(base)
    with _opened(base) as folder:
        _remove(folder, DIRECTORY)
        if not decoded:
            return
        index = [
            {"name": name, "description": found, "files": sorted(path for path, _ in files)}
            for (name, files), (_, found) in zip(decoded, listed(decoded), strict=True)
        ]
        with _directory(folder, DIRECTORY) as root:
            for name, files in decoded:
                for path, data in files:
                    _write(root, f"{name}/{path}", data)
            _write(root, INDEX_FILE, json.dumps(index).encode("utf-8"))


# -- the reads of the session -----------------------------------------------------------------------------------------


def _index(base: str) -> list[dict[str, Any]]:
    """The index of the installed set; empty when the session has none."""
    try:
        with _opened(f"{base}/{DIRECTORY}") as root:
            found: list[dict[str, Any]] = json.loads(_read(root, INDEX_FILE))
    except FileNotFoundError:
        return []
    return found


def listing(base: str, offset: int = 0) -> dict[str, Any]:
    """`{skills: [{name, description}], next_offset}`: the installed set without its first `offset` skills, as many as
    one answer holds (`PAGE_BYTES`); `next_offset` is null with the last one."""
    entries = [{"name": entry["name"], "description": entry["description"]} for entry in _index(base)]
    room = PAGE_BYTES - encoded({"skills": [], "next_offset": len(entries)})
    shown, after = _entries(entries, offset, room)
    return {"skills": shown, "next_offset": after}


def _entries(entries: list[Any], offset: int, room: int) -> tuple[list[Any], int | None]:
    """The entries from `offset` on that fit `room` bytes (`encoded`), and the offset of the next one, None after the
    last. At least one fits every caller's room: a description (`MAX_DESCRIPTION`) and a path are bounded."""
    shown: list[Any] = []
    for entry in entries[offset:]:
        room -= encoded(entry)
        if room < 0:
            break
        shown.append(entry)
    after = offset + len(shown)
    return shown, after if after < len(entries) else None


def _installed(base: str, skill: str) -> list[str]:
    """The file paths of the installed `skill`, sorted; `Unknown` for one the set does not have."""
    for entry in _index(base):
        if entry["name"] == skill:
            found: list[str] = entry["files"]
            return found
    raise Unknown


def paths(base: str, skill: str, offset: int) -> dict[str, Any]:
    """`{skill, files, next_files_offset}`: the file paths of the installed skill without its first `offset` ones, as
    many as one answer holds (`PAGE_BYTES`); `next_files_offset` is null with the last one. `Unknown` as for `page`."""
    files = _installed(base, skill)
    room = PAGE_BYTES - encoded({"skill": skill, "files": [], "next_files_offset": len(files)})
    shown, after = _entries(files, offset, room)
    return {"skill": skill, "files": shown, "next_files_offset": after}


def page(base: str, skill: str, path: str = SKILL_FILE, offset: int = 0) -> dict[str, Any]:
    """`{skill, path, text, next_offset, files?, next_files_offset?, encoding?}`: the text of the file `path` of the
    installed skill from the character `offset` on, at most `PAGE_CHARS` characters and `PAGE_BYTES` bytes (`encoded`),
    at least one character; `next_offset` is null with the end of the file. The first page of `SKILL.md` names the
    files of the skill (`files`, at most `FIRST_PATHS_BYTES`; `next_files_offset` leads to the rest, `paths`). A file
    that is not UTF-8 has `encoding` `base64`: `text` is the base64 of at most `RAW_BYTES` bytes from the byte `offset`
    on. `Unknown` for a skill or path the set does not have."""
    files = _installed(base, skill)
    if path not in files:
        raise Unknown
    with _opened(f"{base}/{DIRECTORY}") as root:
        data = _read(root, f"{skill}/{path}")
    answer: dict[str, Any] = {"skill": skill, "path": path, "text": "", "next_offset": MAX_FILE_BYTES}
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        after = offset + RAW_BYTES
        answer["encoding"] = "base64"
        answer["text"] = base64.b64encode(data[offset:after]).decode("ascii")
        answer["next_offset"] = after if after < len(data) else None
        return answer
    if path == SKILL_FILE and offset == 0:
        answer["files"], answer["next_files_offset"] = _entries(files, 0, FIRST_PATHS_BYTES)
    answer["text"] = _fitting(text[offset : offset + PAGE_CHARS], PAGE_BYTES - encoded(answer))
    after = offset + len(answer["text"])
    answer["next_offset"] = after if after < len(text) else None
    return answer


def _fitting(text: str, room: int) -> str:
    """The longest start of `text` within `room` bytes (`encoded`), at least one character of it."""
    if encoded(text) <= room:
        return text
    fits, over = 1, len(text)
    while over - fits > 1:
        middle = (fits + over) // 2
        if encoded(text[:middle]) <= room:
            fits = middle
        else:
            over = middle
    return text[:fits]
