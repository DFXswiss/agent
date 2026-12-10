"""The organization's skill set of a session (ADR-433 section 4; `harness.skills` of `POST /v1/sessions`).

The runner sends the skills it pinned, read and checked (`agent_runner.skills`); the guest checks them once more
(`check`, before anything of the session is created) and installs them at every create and resume (`install`):

- `$CLAUDE_CONFIG_DIR/skills/<name>/<path>` of the session (`<base>/home/.claude/skills`), the user-level skills
  directory Claude Code reads at its start; directories 0755 and files 0444, created by the control process (root)
  and so owned by root, never handed to the session user (unlike `work` and `home`): the session user reads every
  file of a skill and changes none. `home/.claude` itself belongs to the session user, who could still move the
  `skills` directory aside as a whole and put another one there; the session's agent cannot (no execution, and the
  harness keeps `.claude` from its tools, ADR-045), and what the model reads is the harness block rendered from the
  request (`texts`), not this directory. A root-owned mount, for Claude Code's own skill loading, is part of ADR-433's
  follow-up 7;
- every step works on directory descriptors opened without following a link (`O_NOFOLLOW`): `home` and `home/.claude`
  belong to the session user, who could have put a link there;
- whatever is at `skills` (an earlier set, or anything the session left there) is removed first, so a session has
  exactly the set of this start - and none when the request has none;
- the session user owns `home` and may have removed `home/.claude`: without skills that is nothing to do (like
  `sessions.forget_logins`), with skills `.claude` is made again (0700) and handed to the session user (`owner`), so
  the session's own files stay its own and only `skills` below it is root's.

`check` refuses (`ValueError`) two skills of one name, a path twice in a skill, a path whose segment is a protected
name (`.claude`, `CLAUDE.md`, ...), content that is not canonical base64url, a file over `MAX_FILE_BYTES` and a set over
`MAX_SET_BYTES` decoded bytes, a skill without a UTF-8 `SKILL.md` or whose `SKILL.md` holds a backtick run longer
than `harness.MAX_BACKTICK_RUN` or a copy of a line only the platform writes (`imitates`, `PLATFORM_LINES`: the sender
line, a session notice, the ping notice), and a set whose harness block (`harness.skills_block`
of the `SKILL.md` texts) is over `MAX_BLOCK_CHARS`; the contract already bounds the counts and the path characters. The
runner runs this same check before it sends a set (`agent_runner.skills.manifest.fits_guest`), so a set the guest
would refuse fails the start `skills_unavailable` with the admins told, never `sandbox_failed`.

`texts` gives the `SKILL.md` of every skill for the harness (block "Organization skills" of `harness.py`): the
sandbox denies the `Skill` tool and every read below the session's home (ADR-008), so the installed files are for
Claude Code's own skill loading and the harness text is what the model reads. A resumed or restored conversation gets
the block of its start through session notices when it differs from the one it knows (`sessions.notice_keys`,
`take_notice`: announced, then handed over in pieces within Claude Code's limit of a hook's context).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import os
import re
import shutil
import stat
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from agent_guest import harness, policy

MAX_FILE_BYTES = 256 * 1024
MAX_SET_BYTES = 1024 * 1024
MAX_BLOCK_CHARS = 56 * 1024
"""The harness block of a set: it is in the system prompt of every conversation of the organization (about 14 000
tokens at most), and a resumed conversation gets it in at most 41 notice pieces (`harness.skills_parts`: two
neighbouring pieces hold more than `harness.SKILLS_PIECE_CHARS` together)."""
SKILL_FILE = "SKILL.md"
DIRECTORY = "skills"
DIR_MODE = 0o755
FILE_MODE = 0o444
_PROTECTED = policy.PROTECTED_DIRS | policy.PROTECTED_FILES
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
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
ping notice (`pings.NOTICE`), which share the hook answer of a resumed conversation with the skill pieces. A skill's
text reaches the harness and, on a resumed conversation, the hook context right after the real sender line, so a
`SKILL.md` holding one of them is refused (review 1 of #433)."""
_SEPARATORS_RE = re.compile(r"[\W_]+")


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
        if harness.longest_backtick_run(decoded) > harness.MAX_BACKTICK_RUN:
            raise ValueError("skill")  # its fence, and the fence of a notice piece, stay within known bounds
        if imitates(decoded):
            raise ValueError("skill")  # never a sender line or a notice of the platform in the hook context
        found.append((name, files))
    if len(block(found)) > MAX_BLOCK_CHARS:
        raise ValueError("size")
    return found


def block(decoded: Sequence[tuple[str, Sequence[tuple[str, bytes]]]]) -> str:
    """The harness block of a set `check` decoded (`""` for none)."""
    return "\n".join(harness.skills_block(texts(decoded)))


def texts(decoded: Sequence[tuple[str, Sequence[tuple[str, bytes]]]]) -> list[tuple[str, str]]:
    """`(name, SKILL.md text)` of every skill of a set `check` returned, in its order."""
    return [(name, dict(files)[SKILL_FILE].decode("utf-8")) for name, files in decoded]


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


def _directory(parent: int, name: str) -> int:
    """A new root-owned directory `name` below `parent` (`DIR_MODE`), opened."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(name, DIR_MODE, dir_fd=parent)
    found = os.open(name, _OPEN_DIR, dir_fd=parent)
    os.fchmod(found, DIR_MODE)
    return found


def _write(parent: int, name: str, data: bytes) -> None:
    handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, FILE_MODE, dir_fd=parent)
    with os.fdopen(handle, "wb") as out:
        out.write(data)
        os.fchmod(out.fileno(), FILE_MODE)


def _install_skill(skills_dir: int, name: str, files: Sequence[tuple[str, bytes]]) -> None:
    opened = [_directory(skills_dir, name)]
    try:
        for path, data in files:
            *parents, leaf = path.split("/")
            current = opened[0]
            for segment in parents:
                current = _directory(current, segment)
                opened.append(current)
            _write(current, leaf, data)
    finally:
        for descriptor in opened:
            os.close(descriptor)


def _claude(home: int, path: str, owner: Callable[[str], None] | None) -> int:
    """`home/.claude` opened; made again (0700, handed to `owner`) when the session user removed it."""
    try:
        return os.open(".claude", _OPEN_DIR, dir_fd=home)
    except FileNotFoundError:
        os.mkdir(".claude", 0o700, dir_fd=home)
        if owner is not None:
            owner(path)
        return os.open(".claude", _OPEN_DIR, dir_fd=home)


def install(base: str, skills: Sequence[Mapping[str, Any]] | None, owner: Callable[[str], None] | None = None) -> None:
    """Install the set of this start at `<base>/home/.claude/skills` (module docstring); `OSError` on failure."""
    decoded = check(skills)
    opened: list[int] = []
    try:
        opened.append(os.open(f"{base}/home", _OPEN_DIR))
        if not decoded and not os.path.lexists(f"{base}/home/.claude"):
            return
        opened.append(_claude(opened[0], f"{base}/home/.claude", owner))
        claude = opened[1]
        _remove(claude, DIRECTORY)
        if not decoded:
            return
        opened.append(_directory(claude, DIRECTORY))
        for name, files in decoded:
            _install_skill(opened[2], name, files)
    finally:
        for descriptor in opened:
            os.close(descriptor)
