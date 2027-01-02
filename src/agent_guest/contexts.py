"""Context archives of a session: export, staging and restore (ADR-072 sections 2 and 7; 03-api.md section 7.1
``context/export`` and ``contexts/{id}/stage``; 05-runner.md sections 4.3 and 6.3; review KOR-33 nos. 5, 9, 13, 14 and
19).

A context archive (v1) is a tar stream with the members, in this order - and never a member of the workspace: the hub
stores no copies of code, git holds it (rule E-67, ADR-072 addendum 2026-12-12):

1. ``context.json`` - canonical JSON ``{v: 1, agent_kind, agent_version, claude_session_id, session_id, task_id, cwd,
   created_at, transcript_files, workspace: "none", workspace_files, workspace_bytes, unsaved?}``; ``cwd`` is the
   session's work directory as its program names it (``shown.work``: for a restored session the one its conversation
   was written with, which is another session's text), ``transcript_files`` the exported transcript paths relative
   to the session's Claude
   directory ``home/.claude`` (sorted), ``workspace_files`` and ``workspace_bytes`` what the workspace holds (counts
   only), ``unsaved`` what of it git does not hold: ``{changed, deleted, outside, unread, paths}`` against the
   ``trees`` the runner sends (``Unsaved``; paths and counts, at most ``UNSAVED_PATHS`` paths, never content; absent
   when the walk exceeded ``files.MAX_ENTRIES``). Every regular file of the session user is read once to hash it as a
   git blob and nothing of it is kept; where a tree names its ``executable`` files (``CONTEXT-TREE-MODES``, ADR-4681
   section 8; as ``executable_bits`` with ``CONTEXT-MODE-BITS``), a tracked file with another execute bit, or a link
   in its place, is ``changed`` although its blob is the same; a link counts like a file whose content is its target,
   an entry the walk cannot read (a special file, a file of another owner, an unreadable file or directory) is
   ``unread``, only protected names (``files.path_ok``) are not counted. A runner that sends no ``trees`` (one before
   ``CONTEXT-NO-WORKSPACE``; above ``TREE_DIRS_MAX`` directories, ``TREE_FILES_MAX`` paths or ``TREE_REQUEST_BYTES``;
   a commit's tree it does not know; asked again without them after a ``413 size_exceeded`` of the request with them
   - 05-runner.md section 3.6) gets ``workspace: "omitted_too_large"`` with
   zero counts and no ``unsaved``: nothing was counted, so an older runner names the workspace as not restored and
   holds a golden switch, and this release records it as not counted - never ``empty``, which an older runner would
   take for a complete workspace
2. ``transcript/<path>`` - only the conversation's own files below ``home/.claude``: ``projects/<cwd key>/<id>.jsonl``,
   the companion directory ``projects/<cwd key>/<id>/**`` (tool results, subagents) and ``todos/<id>*``. Every
   ``.jsonl`` among them is cut after its last line feed (an incomplete last line - the agent was writing - is left
   out) and holds no picture: the hub stores no pictures (owner decision of 2026-12-12, ADR-072 addendum 2026-12-12),
   so every line with a picture (a ``Read`` of an image, a screenshot of a tool, a pasted image) is written again
   without it (``transcript.without_pictures``: a content block becomes a text block with the hub's
   ``image_placeholder``, another picture object keeps its shape without its bytes, a line that names a picture but is
   no JSON is left out). The conversation's other files (a tool result Claude Code saved in the companion directory
   because it was too large for its line, a todo list) hold no picture either: a file with a picture suffix of the
   rule is left out, a file that is one JSON value has its picture objects replaced the same way, and every picture
   data URL in a file becomes the placeholder (``transcript.companion_without_pictures``; a file above
   ``transcript.COMPANION_CLEAN_MAX`` that names a picture is left out). Nothing else of a transcript is ever
   changed. The rule comes with the export order
   (``Exclude``, the hub's ``contexts.exclude`` of the desired state, which the runner passes on; an order without it
   is refused, ``control_routes.context``); the guest only applies it, since the sealed archive leaves the hub no way
   to check it. Settings, ``.claude.json``, commands, agents, skills, hooks and credentials are never exported, so a
   session cannot plant configuration into its successor. Claude Code's ``file-history/<id>/`` is not exported either
   (ADR-072 addendum 2026-12-08): it holds a copy of every file the agent edited, before each edit, for Claude Code's
   own rewind - not the conversation, and not needed to resume it; on 2026-12-08 it made up 95 % of the largest
   checkpoint (1.5 GB against a conversation of 21 MB). An archive of an older guest that still carries it is staged
   and restored as before

The rule's workspace parts - the screenshot directories, the picture downloads and the files the screenshot tools
wrote (``Exclude.picture_path``) - have nothing to leave out of a checkpoint, which holds no workspace; they apply to
an export of workspace files into the hub's storage (``files.py``), which no runner orders since the ADR-631 addendum
of 2026-12-12 (no run is handed over). Such pictures in the workspace are counted in ``unsaved`` like every
other file git does not hold: the restore names them as lost, never silently.

A checkpoint sealed before 2026-12-12 also held ``work/<path>``, the workspace (directories, regular files with their
execute bit, links inside it); ``stage`` and ``restore`` still take it from such a checkpoint, so nothing stored is
lost (rule E-66). Every file is read with ``O_NOFOLLOW`` from root-owned parents through the walk of ``files.py``;
members are owned by 0 with time 0.

Before anything is read the conversation file must be quiet (``settle``, KOR-33 E2E: the runner asks for a
checkpoint when the session becomes ``idle``, which the ``Stop`` hook reports before Claude Code has written the
turn to its transcript - such checkpoints held 545-623 bytes and failed the restored start). The export waits,
polling every ``SETTLE_POLL_SECONDS`` and at most ``SETTLE_MAX_SECONDS``, until the file was not written for
``SETTLE_SECONDS`` and - while the session is ``idle`` - its last conversation record (``user`` or ``assistant``,
side chains left out, within the last ``TAIL_BYTES``) is a final assistant answer (no ``tool_use`` block). A
``working`` session (the periodic checkpoint) or one that is still starting is exported at once. When the wait runs
out, what is there is exported. A conversation file that then holds no complete turn - no ``user`` and no
``assistant`` record - is ``state_conflict``: there is nothing to save yet (``has_turn``; the runner refuses such
an archive as well).

``export_context(session, ...)`` builds the archive in a staging directory of the session (``files.make_stage``):
the transcript is written to a part file, and the answer stream (``files.Stream``) sends the ``context.json`` member,
the part without its end-of-archive blocks and one end. The transcript is limited by the caller's ``transcript_max``
(``size_exceeded``); the request's ``workspace_max`` is no longer used. A session that never had a
conversation (no Claude session ID, no transcript file) or whose sandbox was never created is ``state_conflict``;
directories removed by the retention are ``not_found``.

``stage(sessions_root, session_id, stream, now=...)`` takes such an archive for a session that is about to be created
(or restored under its own ID) into ``<sessions_root>/.contexts/<session_id>`` - root 0700, invisible to sessions
(their units mount an empty ``/srv/sessions``) and on the file system of the session directories, so the restore
moves instead of copying. The archive is extracted with the import rules of ``files.py`` (regular files and
directories, path rules, entry and header limits, at most ``MAX_STAGE_BYTES``; execute bits kept; symbolic links only
below ``work/`` with a relative target inside it) into a fresh directory first and then checked: top level only
``context.json`` (regular, at most ``MAX_CONTEXT_JSON`` bytes, a valid v1 object), ``transcript/`` and ``work/``;
``transcript/`` holds only the files of the conversation ``claude_session_id`` (``projects/<key of cwd>/<id>.jsonl``,
``projects/<key of cwd>/<id>/``, ``todos/<id>*`` and, in an archive of an older guest, ``file-history/<id>/``; review
no. 19). Transcript lines are not parsed one by one (review no. 13): the runner verified the archive (AEAD, digest,
signed manifest) and Claude Code tolerates damaged lines of its own transcripts. Then the heavy part of the restore is
done here, not in the ``POST /v1/sessions`` that follows (review no. 9). The conversation keeps its paths (ADR-072
amendment of 2027-01-02, ``agent_guest.shown``): a new sandbox is shown to its program under the session directory the
archive's ``cwd`` names, so the paths of an archive whose ``cwd`` is ``<sessions root>/<uuid>/work`` stay as they are,
and that session ID is recorded in the staging (``shown.ROOT_FILE``) for the restore to move in. One text is replaced
there: the directory of the archived session itself, where a session that was restored has it in its conversation beside
the shown one (a file the runner placed for the window); the next unit binds only its own and the shown directory.
Only where that cannot be - a sandbox that already exists keeps the directory it is shown under, and a ``cwd`` of
another form names no session directory of this guest - the paths are rewritten once, as every archive was before:
in the contents of every transcript file the old session directory ``/srv/sessions/<old id>/`` and the old cwd key
are replaced byte for byte by those of the directory the program will name (``_target_base``), and so is the key in
every file name (``projects/<cwd key>/`` itself included) - nothing else of the
transcript changes, entries are never filtered or reordered (spike KOR-33: filtering broke compacted transcripts). The
record keys of the conversation files are written to ``transcript-baseline.json`` of the staging. A refused archive
leaves an earlier staging of the session as it was; an accepted one replaces it. Stagings older than
``STAGE_TTL_SECONDS`` are removed at every stage and by the session cleanup (``prune``).

``restore(staged, base, chown)`` (``sessions.SessionManager`` while it creates or resumes the sandbox, before
``sandbox_ready``, so the workspace scanner takes the restored tree as its baseline) only renames: the transcript
files into ``home/.claude`` (an existing file or directory of the same name - a suspended session restored under its
own ID, A->B->A, review no. 14 - is replaced), the staged workspace replaces ``work``, the baseline file and the
record of the shown session directory go to the session directory (root's, never handed over); then everything
below ``home/.claude`` and ``work`` is handed to the session user (``chown``
without following links). The session user owns ``home`` and everything below it, so every directory there is opened
relative to its parent without following a link (``files.walk``) and every create, rename and ``chown`` names an
entry of such an open directory; a link where the restore needs a directory fails it before anything is created or
moved (the caller fails the sandbox), and the hand-over hands a link over itself and never enters it (at most
``files.MAX_DEPTH`` levels deep). ``discard(staged)`` removes the staging afterwards.
Claude Code resumes the conversation under the same ID and appends to the same file (``--resume``, never
``--fork-session``).

**The second agent program** (``agent_kind`` ``codex-app-server``, ADR-1027; the owner's decision of 2026-12-14 that it
runs every session kind of the first one, checkpoint restore and failover successor included) takes exactly this path
with its own conversation: the rollout file of its thread below the program's state directory
(``sandbox.unit.CODEX_STATE_DIR``), ``sessions/YYYY/MM/DD/rollout-<time>-<thread id>.jsonl``, where
``claude_session_id`` is the thread ID (``CODEX_KIND``). The export finds that one file (``rollout``: dated directories
and the file name of the program's own layout, a regular file of the session user, never through a link) and nothing
else of the state directory - neither its configuration and model catalog (root's) nor its logs or databases, so a
session plants no configuration into its successor either. The settle rule is the same with the program's records: a
``response_item`` message of the ``user`` and of the ``assistant`` make a turn, and a final answer is an assistant
message with no tool call after it (``codex_facts``). The rollout holds its pictures in its own items - an
``input_image`` of a message or of a tool's ``function_call_output`` -, so its lines are written without them by
``rollout_without_pictures``: each such item becomes an ``input_text`` item with the order's ``image_placeholder``, and
each data URL of a picture left in a text the placeholder. ``context.json`` names ``agent_kind``
``codex-app-server`` and lists the rollout relative to the state directory; the staging admits only that one rollout
of ``claude_session_id`` below ``transcript/sessions/`` (``_check_rollout``), and the restore moves it into the same
place of the new state directory, hands only ``sessions/`` to the session user (the root-owned configuration stays
root's) and the program continues the thread with ``thread/resume`` (``codex_stdio.ThreadConfig.resume_thread_id``)."""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import json
import os
import posixpath
import re
import shutil
import stat
import tarfile
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import IO, Any, cast

from agent_guest import files, fscrypt, shown, transcript
from agent_guest.driver import AGENT_KIND
from agent_guest.files import FilesError
from agent_guest.journal import canonical
from agent_guest.sandbox.unit import CODEX_STATE_DIR
from agent_guest.state import Session
from agent_guest.transcript import cwd_key

VERSION = 1
CONTEXT_FILE = "context.json"
TRANSCRIPT = "transcript"
WORK = "work"
"""The workspace in a staged archive: only a checkpoint sealed before 2026-12-12 holds it (see the module docstring)."""
WORKSPACE_NONE = "none"
"""``context.json`` ``workspace`` of an export for a runner that sends ``trees``: no workspace member."""
WORKSPACE_UNCOUNTED = "omitted_too_large"
"""``context.json`` ``workspace`` of an export without ``trees``: no workspace member and nothing counted - a value
every runner reads as "not restored, not counted" (never ``empty``, a complete state for an older runner)."""
TRASH = ".replaced"
TRANSCRIPT_TOPS = frozenset({"projects", "todos", "file-history"})
STAGE_DIR = ".contexts"
NEW_PREFIX = ".new-"
"""An unfinished extraction: ``.new-<session>.<hex>`` (``stage``)."""
REPLACE_PREFIX = ".replace-"
"""The new content of a transcript file until it takes the file's place: ``.replace-<random>`` (``replace_bytes``)."""
MAX_STAGE_BYTES = 16 * 1024 * 1024 * 1024
MAX_CONTEXT_JSON = 1024 * 1024
MAX_LINK = 4096
STAGE_TTL_SECONDS = 6 * 3600
MEMBER_MODE = 0o644
EXEC_MODE = 0o755
DIR_MODE = 0o755
END = b"\0" * (2 * tarfile.BLOCKSIZE)
SETTLE_SECONDS = 1.0
SETTLE_POLL_SECONDS = 0.1
SETTLE_MAX_SECONDS = 20.0
TAIL_BYTES = 8 * 1024 * 1024
TURN_KINDS = frozenset({"user", "assistant"})
MARK_OVERLAP = 16
"""The bytes of one read kept for the next, so a picture mark across two reads is found (``add_other``)."""
UNSETTLED_STATES = frozenset({"agent_starting", "prompt_delivering", "working"})
"""States whose transcript is written all the time: exported at once (the periodic checkpoint)."""
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CONVERSATION_ID_RE = _UUID_RE
"""The form of every conversation ID an archive names (``claude_session_id``, ``check_context``)."""
CODEX_KIND = "codex-app-server"
"""``agent_kind`` of an archive of the second agent program (module docstring)."""
KINDS = frozenset({AGENT_KIND, CODEX_KIND})
"""The agent kinds an archive may name."""
CODEX_TOP = "sessions"
"""The directory of the second program's rollouts in its state directory."""
_DATE_PARTS = (re.compile(r"\d{4}"), re.compile(r"\d{2}"), re.compile(r"\d{2}"))
"""The dated directories of a rollout below ``sessions/`` (year, month, day)."""
_ROLLOUT_RE = re.compile(
    r"rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-"
    r"(?P<id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl"
)
CODEX_CALLS = frozenset({"function_call", "custom_tool_call", "local_shell_call", "web_search_call"})
"""Rollout items of a tool call: the turn goes on after them (``codex_facts``)."""


@dataclass(frozen=True)
class Exclude:
    """What an export into the hub's storage leaves out, as the order names it (``exclude`` of
    ``contracts/guest/session-context-export.request.json`` and of the files export; the hub sends it as
    ``contexts.exclude`` of the desired state, ADR-072 addendum 2026-12-12: the hub stores no pictures). The guest
    decides none of it."""

    screenshot_dirs: tuple[str, ...]
    download_dir: str
    picture_suffixes: frozenset[str]
    image_placeholder: str
    screenshot_files: frozenset[str] = frozenset()
    """The workspace paths a screenshot tool of the order's ``screenshot_tools`` wrote (``screenshots.recorded``)."""

    def picture_path(self, path: str) -> bool:
        """A workspace path the order leaves out: below a screenshot directory, a file below the download directory
        whose suffix is a picture suffix, or a file a listed screenshot tool wrote."""
        if path in self.screenshot_files:
            return True
        if any(path == top or path.startswith(f"{top}/") for top in self.screenshot_dirs):
            return True
        return (
            path.startswith(f"{self.download_dir}/") and posixpath.splitext(path)[1].casefold() in self.picture_suffixes
        )


def exclude_of(rule: dict[str, Any], written: Iterable[tuple[str, str]] = ()) -> Exclude:
    """The ``Exclude`` of an order's checked ``exclude`` object, with the files of ``written`` (``(tool, path)``, what
    the guest recorded) whose tool the order lists."""
    tools = frozenset(rule["screenshot_tools"])
    return Exclude(
        screenshot_dirs=tuple(rule["screenshot_dirs"]),
        download_dir=rule["download_dir"],
        picture_suffixes=frozenset(suffix.casefold() for suffix in rule["picture_suffixes"]),
        image_placeholder=rule["image_placeholder"],
        screenshot_files=frozenset(path for tool, path in written if tool in tools),
    )


# -- export --------------------------------------------------------------------------------------------------------


def complete_length(fd: int, size: int) -> int:
    """Length of the first ``size`` bytes of ``fd`` up to and including their last line feed (0 without one)."""
    end = size
    while end > 0:
        start = max(0, end - files.CHUNK)
        data = os.pread(fd, end - start, start)
        found = data.rfind(b"\n")
        if found >= 0:
            return start + found + 1
        end = start
    return 0


class _Reader:
    """``read`` of exactly ``length`` bytes of ``fd`` for ``tarfile``; a file that became shorter meanwhile (it was
    replaced or truncated) is ``unavailable`` - the runner tries the checkpoint again later."""

    def __init__(self, fd: int, length: int) -> None:
        self._fd, self._left = fd, length

    def read(self, size: int = -1) -> bytes:
        size = self._left if size < 0 else min(size, self._left)
        data = os.read(self._fd, size) if size else b""
        if len(data) != size:
            raise FilesError("unavailable", cause="file_changed")
        self._left -= size
        return data


@dataclass
class _ContextExport(files._Export):
    """The walk of ``files._Export`` over the transcript with the context rules (see the module docstring): execute
    bits are kept, every ``.jsonl`` is cut after its last line feed and written without its pictures, and every entry
    left out is counted (``omitted``)."""

    exclude: Exclude | None = None
    """The order's rule of what stays out (``export_context`` always gives it)."""
    rollout: bool = False
    """The conversation is the second program's rollout, with pictures in its own items
    (``rollout_without_pictures``)."""
    omitted: int = 0

    @property
    def rule(self) -> Exclude:
        """The order's ``exclude`` (``export_context`` always gives it)."""
        assert self.exclude is not None
        return self.exclude

    def skip(self, path: str, reason: str) -> None:
        super().skip(path, reason)
        self.omitted += 1

    def add_file(self, fd: int, path: str) -> None:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            self.skip(path, "special")
            return
        if info.st_uid != self.session.uid:
            self.skip(path, "unreadable")
            return
        mode = EXEC_MODE if info.st_mode & 0o111 else MEMBER_MODE
        if path.endswith(".jsonl"):
            # a conversation file: its complete lines without pictures (a file that shrinks meanwhile is `unavailable`)
            os.lseek(fd, 0, os.SEEK_SET)
            length = self.add_conversation(_Reader(fd, complete_length(fd, info.st_size)), path, mode)
        elif posixpath.splitext(path)[1].casefold() in self.rule.picture_suffixes:
            self.skip(path, "picture")  # a picture file among the conversation's files: never in a checkpoint
            return
        else:
            # any other file as far as it can be read now (the session may be writing it), without its pictures
            with tempfile.SpooledTemporaryFile(max_size=files.SPOOL_MEMORY, dir=self.stage) as spool:
                found = self.add_other(fd, path, spool)
                if found is None:
                    return
                length = found
                self.archive.addfile(files.member_info(self.prefix + path, length, mode), spool)
        self.bytes += length
        self.added.add(path)
        self.files.append({"path": path, "size": length})

    def add_other(self, fd: int, path: str, spool: IO[bytes]) -> int | None:
        """Copy the file ``fd`` (no ``.jsonl``: a tool result saved in the companion directory, a todo list) into
        ``spool``, without its pictures (``transcript.companion_without_pictures``), and rewind it; its length, or None
        when it is left out - unreadable, or naming a picture above ``transcript.COMPANION_CLEAN_MAX``, which is not
        cleaned in memory. The transcript limit applies to what the checkpoint holds: the file without its pictures,
        so a file is measured at the end without its pictures; one above ``COMPANION_CLEAN_MAX`` and the limit is only
        scanned on, not kept (a mark that still comes leaves it out, else it is ``size_exceeded``)."""
        length, marked, over, tail = 0, False, False, b""
        while True:
            try:
                data = os.read(fd, files.CHUNK)
            except OSError:
                self.skip(path, "unreadable")
                return None
            if not data:
                break
            length += len(data)
            marked = marked or transcript.companion_marked(tail + data)
            tail = data[-MARK_OVERLAP:]
            if marked and length > transcript.COMPANION_CLEAN_MAX:
                self.skip(path, "picture")
                return None
            over = over or (length > transcript.COMPANION_CLEAN_MAX and self.bytes + length > self.limit)
            if not over:
                spool.write(data)
        if over:
            raise FilesError("size_exceeded")
        spool.seek(0)
        if marked:
            cleaned = transcript.companion_without_pictures(spool.read(), self.rule.image_placeholder)
            spool.seek(0)
            spool.truncate()
            spool.write(cleaned)
            spool.seek(0)
            length = len(cleaned)
        if self.bytes + length > self.limit:
            raise FilesError("size_exceeded")
        return length

    def add_conversation(self, reader: _Reader, path: str, mode: int) -> int:
        """The complete lines of a conversation file without pictures (``transcript.without_pictures``; for the second
        program's rollout ``rollout_without_pictures``) as the member ``path``; returns its length."""
        placeholder = self.rule.image_placeholder
        clean = rollout_without_pictures if self.rollout else transcript.without_pictures
        with tempfile.SpooledTemporaryFile(max_size=files.SPOOL_MEMORY, dir=self.stage) as spool:
            length = 0
            for line in complete_lines(reader):
                data = clean(line, placeholder)
                length += len(data)
                if self.bytes + length > self.limit:
                    raise FilesError("size_exceeded")
                spool.write(data)
            spool.seek(0)
            self.archive.addfile(files.member_info(self.prefix + path, length, mode), spool)
        return length

    def entry(self, parent: int, name: str, path: str, depth: int) -> None:
        if path in self.added:
            return
        if not files.path_ok(path):
            self.added.add(path)
            self.omitted += 1
            return
        super().entry(parent, name, path, depth)


def complete_lines(reader: _Reader) -> Iterator[bytes]:
    """The lines of ``reader`` (complete lines only, see ``complete_length``), each with its line feed."""
    carry = b""
    while data := reader.read(files.CHUNK):
        *lines, carry = (carry + data).split(b"\n")
        for line in lines:
            yield line + b"\n"


def inside_target(workspace: str, path: str, target: str) -> str | None:
    """The relative target of the link ``path`` (relative to the workspace) when ``target`` stays inside the
    workspace; None otherwise."""
    if not target or len(target) > MAX_LINK:
        return None
    if target.startswith("/"):
        if not target.startswith(f"{workspace}/"):
            return None
        target = posixpath.relpath(target, posixpath.join(workspace, posixpath.dirname(path)))
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    if resolved == ".." or resolved.startswith("../"):
        return None
    return target


def _record(line: bytes) -> dict[str, Any] | None:
    """A transcript line as an object, None when it does not parse (Claude Code tolerates such lines)."""
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _lines_forward(fd: int, length: int) -> Iterator[bytes]:
    """The complete lines of the first ``length`` bytes of ``fd``, from the start."""
    carry = b""
    offset = 0
    while offset < length:
        data = carry + os.pread(fd, min(files.CHUNK, length - offset), offset)
        offset += files.CHUNK
        *lines, carry = data.split(b"\n")
        yield from lines


def _lines_backward(fd: int, length: int, budget: int) -> Iterator[bytes]:
    """The complete lines of the first ``length`` bytes of ``fd``, from the end, reading at most ``budget`` bytes; a
    line that does not fit into the budget ends the iteration."""
    end = length
    carry = b""
    while end > 0 and length - end < budget:
        start = max(0, end - files.CHUNK, length - budget)
        data = os.pread(fd, end - start, start) + carry
        end = start
        first, *lines = data.split(b"\n")
        yield from reversed(lines)
        carry = first
    if end == 0:
        yield carry


def has_turn(lines: Iterable[bytes]) -> bool:
    """A ``user`` and an ``assistant`` record among ``lines`` (stops reading once both were seen)."""
    seen: set[str] = set()
    for line in lines:
        kind = (_record(line) or {}).get("type")
        if isinstance(kind, str) and kind in TURN_KINDS:
            seen.add(kind)
            if seen == TURN_KINDS:
                return True
    return False


def turn_ended(lines_from_end: Iterable[bytes]) -> bool:
    """The last conversation record (``user``/``assistant``, side chains left out) is a final assistant answer: an
    ``assistant`` record without a ``tool_use`` block."""
    for line in lines_from_end:
        record = _record(line)
        if record is None or record.get("type") not in TURN_KINDS or record.get("isSidechain") is True:
            continue
        if record["type"] != "assistant":
            return False
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        blocks = content if isinstance(content, list) else []
        return not any(isinstance(block, dict) and block.get("type") == "tool_use" for block in blocks)
    return False


def codex_facts(line: bytes) -> tuple[str | None, bool | None]:
    """One rollout line of the second program (module docstring): ``(role, role == "assistant")`` for a
    ``response_item`` message of the ``user`` or the ``assistant``, ``(None, False)`` for a tool call (the turn goes
    on), ``(None, None)`` for every other line and one that does not parse."""
    record = _record(line)
    payload = None if record is None or record.get("type") != "response_item" else record.get("payload")
    if not isinstance(payload, dict):
        return None, None
    kind = payload.get("type")
    if kind in CODEX_CALLS:
        return None, False
    role = payload.get("role")
    if kind != "message" or not isinstance(role, str) or role not in TURN_KINDS:
        return None, None
    return role, role == "assistant"


ROLLOUT_IMAGE = "input_image"
"""The content item of a picture in the second program's rollout (a user message's picture, a tool's screenshot in a
``function_call_output``): ``{"type": "input_image", "image_url": "data:image/...;base64,..."}``."""
MCP_IMAGE = "image"
"""An MCP content item of a picture, ``{"type": "image", "data": <base64>, "mimeType": ...}`` (the guest's MCP server,
``mcp._lifted``): the pinned version keeps a tool's raw MCP result in its records - the completed ``McpToolCall`` item
of ``event_msg`` ``item_completed`` (recorded from 0.166.0 for Review 2 of #1072) and ``mcp_tool_call_end`` of the
legacy history."""
IMAGE_GENERATION = "image_generation_call"
"""A generated picture, its ``result`` raw base64 (the feature is off, ``codex_runtime.DISABLED_FEATURES``)."""
PICTURE_SIGNATURES = (b"iVBORw0KGgo", b"/9j/", b"R0lGOD", b"UklGR")
"""How base64 of a PNG, JPEG, GIF and WebP picture starts."""
_ROLLOUT_PICTURE_MARKS = (
    ROLLOUT_IMAGE.encode(),
    transcript.DATA_URL_MARK,
    transcript.PICTURE_MARK,
    IMAGE_GENERATION.encode(),
    *PICTURE_SIGNATURES,
)
_DATA_URL = r"data:image/[A-Za-z0-9.+-]{1,64};base64,[A-Za-z0-9+/=]*"
_DATA_URL_TEXT_RE = re.compile(_DATA_URL)
_DATA_URL_RE = re.compile(_DATA_URL.encode())
"""A data URL of a picture in base64, the first program's rule (ADR-072 addendum 2026-12-12 point 2): the bare mark
``data:image/`` - prose about data URLs, an inline SVG that is no base64 - is no picture."""
_PICTURE_RUN = rb"(?:iVBORw0KGgo|/9j/|R0lGOD|UklGR)[A-Za-z0-9+/]{32,}={0,2}"
_PICTURE_RUN_RE = re.compile(_PICTURE_RUN)
_PICTURE_RUN_TEXT_RE = re.compile(_PICTURE_RUN.decode())
"""Base64 of a picture in any text - a truncated text preview of an oversized result, a field no rule names - with at
least 32 characters after its signature."""


def _clean_text(value: str, placeholder: str) -> tuple[str, bool]:
    """A text without the pictures written into it: data URLs and base64 runs of a picture become ``placeholder``."""
    cleaned = _PICTURE_RUN_TEXT_RE.sub(placeholder, _DATA_URL_TEXT_RE.sub(placeholder, value))
    return cleaned, cleaned != value


def _rollout_clean(value: Any, placeholder: str) -> tuple[Any, bool]:
    """``value`` of a rollout record without pictures and whether it changed, in the program's own shapes (so
    ``thread/resume`` reads it): an ``input_image`` item becomes an ``input_text`` item with ``placeholder``, an MCP
    ``image`` item with a payload a ``text`` item with it, the ``result`` of an ``image_generation_call`` the
    placeholder, and in every other text each data URL and base64 run of a picture becomes ``placeholder``
    (``_clean_text``) - whatever record holds it, also one of a kind no rule names."""
    if isinstance(value, dict):
        kind = value.get("type")
        if kind == ROLLOUT_IMAGE:
            return {"type": "input_text", "text": placeholder}, True
        if kind == MCP_IMAGE and any(key in value for key in transcript.PICTURE_PAYLOADS):
            return {"type": "text", "text": placeholder}, True
        changed = False
        if kind == IMAGE_GENERATION and isinstance(value.get("result"), str):
            value["result"], changed = placeholder, True
        for key, item in list(value.items()):
            value[key], found = _rollout_clean(item, placeholder)
            changed = changed or found
        return value, changed
    if isinstance(value, list):
        changed = False
        for index, item in enumerate(value):
            value[index], found = _rollout_clean(item, placeholder)
            changed = changed or found
        return value, changed
    if isinstance(value, str):
        return _clean_text(value, placeholder)
    return value, False


def rollout_without_pictures(line: bytes, placeholder: str) -> bytes:
    """A rollout ``line`` of the second program (with its line feed) without pictures, for a context checkpoint
    (ADR-072 addendum 2026-12-12: a checkpoint holds no picture; ``placeholder`` is the order's ``image_placeholder``):
    ``_rollout_clean``, the line written again as compact JSON; a line without a mark of a picture is returned as it
    is. Fail closed: a line that names a picture but is no JSON, or that still holds a data URL or base64 run of a
    picture in base64 after the cleaning (in a key, say), is left out (``b""``) - its bytes cannot be made safe, and
    the program tolerates a missing record of its own history. A line that only mentions ``data:image/`` (prose, an
    inline SVG that is no base64) keeps its record, as with the first program's rule."""
    if not any(mark in line for mark in _ROLLOUT_PICTURE_MARKS):
        return line
    try:
        cleaned, changed = _rollout_clean(json.loads(line), placeholder)
    except (ValueError, RecursionError):
        return b""
    if not changed:
        return b"" if _holds_picture(line) else line
    written = json.dumps(cleaned, ensure_ascii=True, separators=(",", ":")).encode("ascii") + b"\n"
    return b"" if _holds_picture(written) else written


def _holds_picture(data: bytes) -> bool:
    """A base64 run of a picture or a data URL of a picture in base64 (``_DATA_URL_RE``) in ``data``."""
    return _PICTURE_RUN_RE.search(data) is not None or _DATA_URL_RE.search(data) is not None


def codex_has_turn(lines: Iterable[bytes]) -> bool:
    """A ``user`` and an ``assistant`` message among the rollout ``lines`` (stops once both were seen)."""
    seen: set[str] = set()
    for line in lines:
        role, _ = codex_facts(line)
        if role is not None:
            seen.add(role)
            if seen == TURN_KINDS:
                return True
    return False


def codex_turn_ended(lines_from_end: Iterable[bytes]) -> bool:
    """The last message or tool call of the rollout is a final answer: an assistant message."""
    for line in lines_from_end:
        _, ended = codex_facts(line)
        if ended is not None:
            return ended
    return False


def _owned_file(directory: int, name: str, uid: int, *, strict: bool) -> bool:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        if strict:
            raise
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == uid


def _absent(error: FilesError | OSError) -> bool:
    """``files.walk`` found that a directory is not there, instead of failing to tell."""
    return isinstance(error, FilesError) and error.code == "not_found"


def _rollouts(directory: int, thread_id: str, uid: int, parts: list[str], *, strict: bool) -> list[str]:
    """The rollout files of ``thread_id`` below the open directory at ``sessions/<parts...>`` (module docstring);
    ``strict`` as in ``rollout``."""
    found: list[str] = []
    for name in sorted(os.listdir(directory)):
        if len(parts) == len(_DATE_PARTS):
            match = _ROLLOUT_RE.fullmatch(name)
            if match is not None and match["id"] == thread_id and _owned_file(directory, name, uid, strict=strict):
                found.append("/".join([CODEX_TOP, *parts, name]))
            continue
        if not _DATE_PARTS[len(parts)].fullmatch(name):
            continue
        try:
            child = files.walk(directory, [name])
        except (FilesError, OSError) as error:
            if strict and not _absent(error):
                raise
            continue  # a link or a file where a dated directory belongs: never followed
        try:
            found.extend(_rollouts(child, thread_id, uid, [*parts, name], strict=strict))
        finally:
            os.close(child)
    return found


def rollout(base: int, thread_id: str, uid: int, *, strict: bool = False) -> str | None:
    """The rollout of the second program's thread ``thread_id`` in the session directory ``base`` relative to its
    state directory (``sessions/YYYY/MM/DD/rollout-...-<thread_id>.jsonl``), the newest when there are several; None
    when there is none. A directory of the search that is there but cannot be opened and a matching file that cannot
    be looked at count as none as well, unless ``strict``: then the error is raised at every level, so None says for
    certain that the thread has no rollout."""
    try:
        top = files.walk(base, [CODEX_STATE_DIR, CODEX_TOP])
    except (FilesError, OSError) as error:
        if strict and not _absent(error):
            raise
        return None
    try:
        found = _rollouts(top, thread_id, uid, [], strict=strict)
    finally:
        os.close(top)
    return max(found) if found else None


def _open_rollout(base: int, relative: str | None, uid: int) -> int | None:
    """The rollout file ``relative`` of the state directory, read-only and never through a link; None without one."""
    if relative is None:
        return None
    *parents, name = relative.split("/")
    try:
        directory = files.walk(base, [CODEX_STATE_DIR, *parents])
    except (FilesError, OSError):
        return None
    try:
        fd = os.open(name, files.READ_FLAGS, dir_fd=directory)
    except OSError:
        return None
    finally:
        os.close(directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
        os.close(fd)
        return None
    return fd


ROLLOUT_LINE = 8 * 1024 * 1024
"""The most ``rollout_holds`` reads of a rollout line at once: more than any prompt takes (``codex_stdio.MAX_LINE``)."""


def _session_rollout(session: Session) -> int | None:
    """The open rollout of the second program's ``session``; None only when it certainly has none, else an error."""
    if session.claude_session_id is None:
        return None
    base = os.open(os.path.dirname(session.workspace), files.DIR_FLAGS)
    try:
        relative = rollout(base, session.claude_session_id, session.uid, strict=True)
        fd = _open_rollout(base, relative, session.uid)
    finally:
        os.close(base)
    if fd is None and relative is not None:
        raise OSError(errno.EIO, "rollout not readable")
    return fd


def rollout_length(session: Session) -> int | None:
    """The bytes of the session's rollout now, 0 without one; None when that cannot be told."""
    try:
        fd = _session_rollout(session)
    except (FilesError, OSError):
        return None
    if fd is None:
        return 0
    try:
        return os.fstat(fd).st_size
    finally:
        os.close(fd)


def rollout_holds(session: Session, text: str, after: int) -> bool:
    """Whether the program recorded ``text`` as a user message behind the first ``after`` bytes of the session's
    rollout; False also when it cannot be read."""
    try:
        fd = _session_rollout(session)
        if fd is None:
            return False
        with os.fdopen(fd, "rb") as handle:
            handle.seek(after)
            for line in iter(lambda: handle.readline(ROLLOUT_LINE), b""):
                if codex_facts(line)[0] != "user":
                    continue
                content = json.loads(line)["payload"].get("content")
                if any(isinstance(item, dict) and item.get("text") == text for item in content or ()):
                    return True
    except (FilesError, OSError, TypeError):
        return False
    return False


@dataclass(frozen=True)
class Conversation:
    """The conversation file of a program as ``settle`` reads it: how it is opened below the session directory and
    the rules of a complete and of an ended turn."""

    open: Callable[[int], int | None]
    has_turn: Callable[[Iterable[bytes]], bool]
    turn_ended: Callable[[Iterable[bytes]], bool]


def claude_conversation(session: Session, slug: str) -> Conversation:
    """The first program's conversation file of ``session`` (``projects/<slug>/<id>.jsonl`` below ``home/.claude``)."""
    claude_session_id = str(session.claude_session_id)
    return Conversation(
        lambda base: _open_conversation(base, slug, claude_session_id, session.uid), has_turn, turn_ended
    )


def codex_conversation(relative: str | None, uid: int) -> Conversation:
    """The second program's rollout ``relative`` of its state directory (``rollout``)."""
    return Conversation(lambda base: _open_rollout(base, relative, uid), codex_has_turn, codex_turn_ended)


def waits_for_input(session: Session, quiet_seconds: float, wall: Callable[[], float] = time.time) -> bool:
    """The session's conversation ends with a final answer (``turn_ended``) and was not written for ``quiet_seconds``
    (``control_routes.control.end_turn``); False without a conversation file."""
    if session.uid < 0 or session.claude_session_id is None:
        return False
    try:
        base = os.open(os.path.dirname(session.workspace), files.DIR_FLAGS)
    except OSError:
        return False
    try:
        slug = cwd_key(shown.work(session.workspace))
        fd = _open_conversation(base, slug, session.claude_session_id, session.uid)
    finally:
        os.close(base)
    if fd is None:
        return False
    try:
        info = os.fstat(fd)
        if wall() - info.st_mtime < quiet_seconds:
            return False
        return turn_ended(_lines_backward(fd, complete_length(fd, info.st_size), TAIL_BYTES))
    finally:
        os.close(fd)


def _open_conversation(base: int, slug: str, claude_session_id: str, uid: int) -> int | None:
    """The conversation file of the session user (read-only, never through a link); None when there is none."""
    try:
        project = files.walk(base, ["home", ".claude", "projects", slug])
    except (FilesError, OSError):
        return None
    try:
        fd = os.open(f"{claude_session_id}.jsonl", files.READ_FLAGS, dir_fd=project)
    except OSError:
        return None
    finally:
        os.close(project)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != uid:
        os.close(fd)
        return None
    return fd


@dataclass
class Settle:
    """The clocks and the session state of ``settle`` (injected by tests)."""

    state: Callable[[], str | None]
    wall: Callable[[], float] = time.time
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


def settle(base: int, session: Session, slug: str, clock: Settle, conversation: Conversation | None = None) -> None:
    """Wait until the conversation file is quiet (see the module docstring); raises ``state_conflict`` when it then
    holds no complete turn. ``conversation``: the program's file and rules, the first program's by default."""
    found = conversation or claude_conversation(session, slug)
    deadline = clock.monotonic() + SETTLE_MAX_SECONDS
    while True:
        fd = found.open(base)
        if fd is None:
            return  # no conversation file: the export answers `state_conflict` itself
        try:
            info = os.fstat(fd)
            length = complete_length(fd, info.st_size)
            state = clock.state()
            quiet = state in UNSETTLED_STATES or clock.wall() - info.st_mtime >= SETTLE_SECONDS
            ended = state != "idle" or found.turn_ended(_lines_backward(fd, length, TAIL_BYTES))
            if (quiet and ended) or clock.monotonic() >= deadline:
                if not found.has_turn(_lines_forward(fd, length)):
                    raise FilesError("state_conflict")
                return
        finally:
            os.close(fd)
        clock.sleep(SETTLE_POLL_SECONDS)


def _transcript(export: _ContextExport, base: int, claude_session_id: str, slug: str) -> None:
    try:
        claude = files.walk(base, ["home", ".claude"])
    except FilesError:
        raise FilesError("state_conflict") from None
    try:
        name = f"projects/{slug}/{claude_session_id}.jsonl"
        export.listed(claude, name)
        if name not in {item["path"] for item in export.files}:
            raise FilesError("state_conflict")
        export.listed(claude, f"projects/{slug}/{claude_session_id}")
        for todo in _todos(claude, claude_session_id):
            export.listed(claude, f"todos/{todo}")
    finally:
        os.close(claude)


def _rollout_transcript(export: _ContextExport, base: int, relative: str | None) -> None:
    """The second program's rollout ``relative`` of its state directory (module docstring); ``state_conflict``
    without it."""
    if relative is None:
        raise FilesError("state_conflict")
    try:
        state = files.walk(base, [CODEX_STATE_DIR])
    except FilesError:
        raise FilesError("state_conflict") from None
    try:
        export.listed(state, relative)
        if relative not in {item["path"] for item in export.files}:
            raise FilesError("state_conflict")
    finally:
        os.close(state)


def _todos(claude: int, claude_session_id: str) -> list[str]:
    try:
        todos = files.walk(claude, ["todos"])
    except FilesError:
        return []
    try:
        names = os.listdir(todos)
    finally:
        os.close(todos)
    return sorted(name for name in names if name.startswith(claude_session_id))


@dataclass
class _UnsavedWalk(files._Export):
    """The walk of ``files._Export`` over the workspace without an archive: every regular file of the session user is
    read once to count what git does not hold (``Unsaved``), nothing of it is kept (see the module docstring). A
    symbolic link counts like a file whose content is its target (git keeps a link that way); an entry the walk cannot
    read - a special file, a file of another owner, an unreadable file or directory, a directory deeper than
    ``files.MAX_DEPTH`` - is counted as ``unread`` with its path, and one whose path ``files.path_ok`` refuses as
    ``unread`` without it (``unnamed``), so nothing is lost silently."""

    counter: Unsaved | None = None

    def skip(self, path: str, reason: str) -> None:
        super().skip(path, reason)
        assert self.counter is not None
        self.counter.unread_entry(path)

    def entry(self, parent: int, name: str, path: str, depth: int) -> None:
        if not files.path_ok(path):
            self.unnamed(path)
            return
        if path not in self.added:
            try:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                return
            if stat.S_ISLNK(info.st_mode):
                self.link(parent, name, path)
                return
        super().entry(parent, name, path, depth)

    def unnamed(self, path: str) -> None:
        """An entry whose path breaks the rules of ``files.path_ok`` (a control character, DEL, a backslash, a name
        that is no UTF-8, a path longer than ``files.MAX_PATH``): the walk neither reads it nor enters it, so it is
        counted as ``unread`` - without its path, which no ``rel_path`` of the contract can carry. A path with a
        protected name (``files.PROTECTED``) is never counted, like everywhere else."""
        if any(part.casefold() in files.PROTECTED for part in path.split("/")):
            return
        assert self.counter is not None
        self.counter.unread_entry(path, named=False)

    def link(self, parent: int, name: str, path: str) -> None:
        """A symbolic link: its target is its content (the blob git keeps of it)."""
        try:
            target = os.readlink(name, dir_fd=parent).encode("utf-8", "surrogateescape")
        except OSError:
            self.skip(path, "unreadable")
            return
        assert self.counter is not None
        tree = self.counter.tree_of(path)
        blob = None
        if tree is not None:
            digest = hashlib.new(tree.algorithm)
            digest.update(f"blob {len(target)}\0".encode("ascii") + target)
            blob = digest.hexdigest()
        self.added.add(path)
        self.counter.file(path, blob)

    def add_file(self, fd: int, path: str) -> None:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != self.session.uid:
            self.skip(path, "special")
            return
        assert self.counter is not None
        tree = self.counter.tree_of(path)
        blob = None
        if tree is not None:
            digest = hashlib.new(tree.algorithm)
            digest.update(f"blob {info.st_size}\0".encode("ascii"))
            size = 0
            try:
                while data := os.read(fd, files.CHUNK):
                    size += len(data)
                    digest.update(data)
            except OSError:
                self.skip(path, "unreadable")  # counted as unread, the checkpoint goes on (`files._Export`)
                return
            blob = digest.hexdigest() if size == info.st_size else None  # a file that changed meanwhile: changed
        self.bytes += info.st_size
        self.added.add(path)
        self.files.append({"path": path})
        self.counter.file(path, blob, executable=files.git_mode(info.st_mode) == files.MODE_EXEC)

    def directory(self, parent: int, name: str, path: str, depth: int) -> None:
        assert self.counter is not None
        if depth <= files.MAX_DEPTH:
            try:
                os.close(files.open_dir(parent, name))
            except (FilesError, OSError):
                # a directory that does not open (`open_dir` raises a plain OSError for EACCES, EIO, ENOKEY): its
                # content is unread - also an unreadable repository directory, whose tracked paths are then never
                # reported deleted (it is not `present`)
                self.skip(path, "unreadable")
                return
        self.counter.present(path)
        super().directory(parent, name, path, depth)


@dataclass(frozen=True)
class Tree:
    """A repository directory of the workspace with the ``{path: blob}`` of its newest commit (the request's
    ``trees``), the hash of its object format and its ``executable`` files - None when the request names none: then
    only contents are compared."""

    dir: str
    files: dict[str, str]
    algorithm: str
    executable: frozenset[str] | None = None


REBUILDABLE = frozenset(
    {"node_modules", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox"}
)
"""Directory names whose content installing or running the tools builds again (``agent_runner.contexts.gitpart``):
not counted as unsaved unless git tracks a file below."""
RESTORE_REFERENCES = "restore-references.txt"
"""The workspace file the runner's restore writes with every repository to check out (references only,
``agent_runner.contexts.gitpart.REFERENCES_FILE``): not counted as unsaved - it is no work of the session."""
UNSAVED_PATHS = 50
"""The most paths ``unsaved`` names (sorted); the counts are complete."""


class Unsaved:
    """What of the workspace git does not hold - the rules of ``agent_runner.contexts.gitpart.UnsavedCount``: a file of
    a repository directory whose blob is not the one of its path in the tree, or that git does not track (an untracked
    ``REBUILDABLE`` directory excepted), is ``changed``, and so is one with the same blob whose execute bit differs or
    that is a link by now, where the request names the tree's ``executable`` files (ADR-4681 section 8); a path of the
    tree the directory no longer has is ``deleted``; a file outside every repository directory is ``outside``
    (``bundles/<owner>/<name>/git.bundle`` of ``github.bundle`` and ``REBUILDABLE`` directories excepted); an entry the
    walk could not read is ``unread`` (a tracked one is never ``deleted``)."""

    def __init__(self, trees: list[Tree]) -> None:
        self.trees = {tree.dir: tree for tree in trees}
        self.tracked = {
            tree.dir: {
                "/".join(path.split("/")[:depth]) for path in tree.files for depth in range(1, path.count("/") + 1)
            }
            for tree in trees
        }
        self.seen: dict[str, set[str]] = {tree.dir: set() for tree in trees}
        self.found: set[str] = set()
        self.changed = self.outside = self.unread = 0
        self.paths: list[str] = []

    def unread_entry(self, path: str, *, named: bool = True) -> None:
        """An entry the walk could not read (``_UnsavedWalk.skip``, ``_UnsavedWalk.unnamed``): unsaved as far as anyone
        can tell, never deleted; ``named`` False counts it without adding its path to ``paths``."""
        owned = self._owner(path)
        if owned is not None:
            self.found.add(owned[0])
            self.seen[owned[0]].add(owned[1])
            prefix = owned[1] + "/"  # an unreadable directory: the tracked paths below it are not deleted either
            self.seen[owned[0]].update(rel for rel in self.trees[owned[0]].files if rel.startswith(prefix))
        self.unread += 1
        if named:
            self.paths.append(path)

    def _owner(self, path: str) -> tuple[str, str] | None:
        for directory in self.trees:
            if path.startswith(directory + "/"):
                return directory, path[len(directory) + 1 :]
        return None

    def tree_of(self, path: str) -> Tree | None:
        owned = self._owner(path)
        return None if owned is None else self.trees[owned[0]]

    def present(self, path: str) -> None:
        if path in self.trees:
            self.found.add(path)

    def file(self, path: str, blob: str | None, *, executable: bool | None = None) -> None:
        """A file the walk read: ``executable`` its execute bit as git keeps it, None for a link (the trees hold regular
        files only, so a link where one was is a changed file)."""
        parts = path.split("/")
        if (len(parts) == 4 and parts[0] == "bundles" and parts[3] == "git.bundle") or path == RESTORE_REFERENCES:
            return
        owned = self._owner(path)
        if owned is None:
            if not any(part in REBUILDABLE for part in parts[:-1]):
                self.outside += 1
                self.paths.append(path)
            return
        directory, rel = owned
        self.found.add(directory)
        self.seen[directory].add(rel)
        tree, modes = self.trees[directory].files, self.trees[directory].executable
        if blob is not None and tree.get(rel) == blob and (modes is None or executable is (rel in modes)):
            return
        if rel not in tree and self._rebuildable(directory, rel):
            return
        self.changed += 1
        self.paths.append(path)

    def _rebuildable(self, directory: str, rel: str) -> bool:
        parts = rel.split("/")
        tracked = self.tracked[directory]
        return any(
            parts[depth - 1] in REBUILDABLE and "/".join(parts[:depth]) not in tracked for depth in range(1, len(parts))
        )

    def result(self) -> dict[str, Any]:
        deleted = 0
        for directory in sorted(self.found):
            for rel in sorted(set(self.trees[directory].files) - self.seen[directory]):
                deleted += 1
                self.paths.append(f"{directory}/{rel}")
        paths = sorted(self.paths)[:UNSAVED_PATHS]
        found = {"changed": self.changed, "deleted": deleted, "outside": self.outside, "unread": self.unread}
        return {**found, "paths": paths}


def executable_of(text: str, paths: Iterable[str]) -> frozenset[str]:
    """The executable files a tree's ``executable_bits`` name (``CONTEXT-MODE-BITS``, b64u): bit ``n % 8`` of byte
    ``n // 8`` belongs to the path at place ``n`` in code point order. A bit set of another length, or with a bit
    behind the last path, was made for another tree: ``request_invalid``."""
    listed = sorted(paths)
    try:
        bits = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        raise FilesError("request_invalid") from None
    if len(bits) != (len(listed) + 7) // 8 or int.from_bytes(bits, "little") >> len(listed):
        raise FilesError("request_invalid")
    return frozenset(path for place, path in enumerate(listed) if bits[place // 8] >> place % 8 & 1)


def trees_of(request: list[dict[str, Any]]) -> list[Tree]:
    """The request's ``trees`` (checked by the route's contract): a directory or path that breaks the segment rules
    (``files.path_ok``: ``..``, ``.git``, ...) is ``request_invalid``; a protected name a repository tracks
    (``AGENTS.md``, ``CLAUDE.md``) is left out of its tree - the walk never reads it, so it is neither changed nor
    deleted. A tree with neither ``executable`` nor ``executable_bits`` (its modes are not known) is compared by
    contents only; one with both is ``request_invalid``."""
    found: list[Tree] = []
    for item in request:
        directory, paths = str(item["dir"]), dict(item["files"])
        if not files.path_ok(directory) or any(".." in path.split("/") for path in paths):
            raise FilesError("request_invalid")
        kept = {path: blob for path, blob in paths.items() if files.path_ok(f"{directory}/{path}")}
        named, bits = item.get("executable"), item.get("executable_bits")
        if named is not None and bits is not None:
            raise FilesError("request_invalid")
        executable = None if named is None else frozenset(map(str, named))
        if bits is not None:
            executable = executable_of(str(bits), paths)  # over the paths as sent, the protected names included
        found.append(Tree(directory, kept, "sha256" if item.get("format") == "sha256" else "sha1", executable))
    return found


def unsaved(session: Session, stage: str, trees: list[Tree]) -> tuple[dict[str, Any] | None, int, int]:
    """``unsaved`` of ``context.json`` (None when the walk exceeded its entry limit: not counted), with the number and
    the bytes of the workspace's files. Nothing of a file is written anywhere."""
    walk = _UnsavedWalk(session, stage, cast(tarfile.TarFile, None), counter=Unsaved(trees))
    try:
        root = files.open_workspace(session)
    except FilesError:
        return {"changed": 0, "deleted": 0, "outside": 0, "unread": 0, "paths": []}, 0, 0
    try:
        walk.children(root, "", 0)
    except FilesError as error:
        if error.code != "size_exceeded":
            raise
        return None, len(walk.files), walk.bytes
    except OSError:
        # an entry that failed between its check and its read (a directory listing the kernel refuses): the walk is
        # not complete, so nothing is counted - the checkpoint is still taken (`git_unsaved`, not counted)
        return None, len(walk.files), walk.bytes
    finally:
        os.close(root)
    assert walk.counter is not None
    return walk.counter.result(), len(walk.files), walk.bytes


NO_TRANSCRIPT = frozenset({"state_conflict", "size_exceeded"})
"""The refusals of an export for its conversation alone: they say nothing about the workspace."""
WORKSPACE_CLEAN, WORKSPACE_UNSAVED = "workspace_clean", "workspace_unsaved"
"""The causes ``_counted`` names (``contracts/guest/error.response.json``)."""


def _counted(session: Session, stage: str, trees: list[Tree] | None, error: FilesError) -> FilesError:
    """The refusal of an export for its conversation (``NO_TRANSCRIPT``) with what ``trees`` say of the workspace as
    its cause (ADR-4681 section 8): whether a close of the task loses files does not depend on the conversation. Any
    other refusal, one without ``trees`` and a workspace that could not be counted stay as they are."""
    if trees is None or error.code not in NO_TRANSCRIPT or error.cause is not None:
        return error
    try:
        found = unsaved(session, stage, trees)[0]
    except (FilesError, OSError):
        return error
    if found is None:
        return error
    clean = not any(found[name] for name in ("changed", "deleted", "outside", "unread"))
    return FilesError(error.code, cause=WORKSPACE_CLEAN if clean else WORKSPACE_UNSAVED)


def _part(stage: str, name: str) -> tuple[str, tarfile.TarFile]:
    path = os.path.join(stage, name)
    return path, tarfile.open(path, mode="w", format=tarfile.PAX_FORMAT)


def export_context(
    session: Session,
    *,
    task_id: str,
    agent_version: str,
    created_at: str,
    workspace_max: int,
    transcript_max: int,
    exclude: Exclude,
    clock: Settle | None = None,
    trees: list[Tree] | None = None,
    agent_kind: str = AGENT_KIND,
) -> files.Stream:
    """The context archive of ``session`` as a stream (see the module docstring), its conversation without the pictures
    the order's ``exclude`` replaces; ``clock`` (the session's current state and the clocks) lets the export wait for a
    quiet transcript - without it the session counts as ``working``. ``trees``: the repositories the runner names,
    against which ``unsaved`` is counted (None: a runner that sends none - the causes in the module docstring,
    05-runner.md section 3.6 -, which gets ``workspace`` ``omitted_too_large`` and no ``unsaved``: not counted).
    ``workspace_max`` is no longer used: no workspace is exported. ``agent_kind``: the session's program,
    ``CODEX_KIND`` for the second one (its thread's rollout). A conversation that cannot be exported (none, no complete
    turn, over ``transcript_max``) is refused with what ``trees`` say of the workspace as its cause (``_counted``).
    """
    del workspace_max  # the request still names it (contract), but nothing of the workspace is exported
    claude_session_id = session.claude_session_id
    if session.uid < 0:
        raise FilesError("state_conflict")
    try:
        stage = files.make_stage(session)
    except FileNotFoundError:
        raise FilesError("state_conflict" if claude_session_id is None else "not_found") from None
    try:
        if claude_session_id is None:
            raise FilesError("state_conflict")
        # the work directory as the program names it: the conversation lies under its key, and the archive names it
        seen = shown.work(session.workspace)
        base = os.open(os.path.dirname(session.workspace), files.DIR_FLAGS)
        codex = agent_kind == CODEX_KIND
        try:
            relative = rollout(base, claude_session_id, session.uid) if codex else None
            conversation = codex_conversation(relative, session.uid) if codex else None
            settle(base, session, cwd_key(seen), clock or Settle(state=lambda: "working"), conversation)
        except BaseException:
            os.close(base)
            raise
        transcript_path, archive = _part(stage, "transcript.tar")
        try:
            with archive:
                part = _ContextExport(
                    session,
                    stage,
                    archive,
                    prefix=f"{TRANSCRIPT}/",
                    limit=transcript_max,
                    mode=MEMBER_MODE,
                    exclude=exclude,
                    rollout=codex,
                )
                if codex:
                    _rollout_transcript(part, base, relative)
                else:
                    _transcript(part, base, claude_session_id, cwd_key(seen))
                transcript_end = archive.offset
        finally:
            os.close(base)
        context: dict[str, Any] = {
            "v": VERSION,
            "agent_kind": CODEX_KIND if codex else AGENT_KIND,
            "agent_version": agent_version,
            "claude_session_id": claude_session_id,
            "session_id": session.id,
            "task_id": task_id,
            "cwd": seen,
            "created_at": created_at,
            "transcript_files": sorted(item["path"] for item in part.files),
            # no trees (the causes in the module docstring, 05-runner.md section 3.6): nothing was counted;
            # `omitted_too_large` makes an older runner name the loss and hold a golden switch, never a silent `empty`
            "workspace": WORKSPACE_UNCOUNTED,
            "workspace_files": 0,
            "workspace_bytes": 0,
        }
        if trees is not None:
            # the hub stores no copies of code: only paths and counts of what git does not hold (ADR-072 addendum)
            found, count, size = unsaved(session, stage, trees)
            context.update(workspace=WORKSPACE_NONE, workspace_files=count, workspace_bytes=size)
            if found is not None:
                context["unsaved"] = found
        head = files.member_bytes(CONTEXT_FILE, canonical(context).encode("utf-8"), MEMBER_MODE)
        parts: list[tuple[str, int | None]] = [(transcript_path, transcript_end)]
    except FilesError as error:
        refused = _counted(session, stage, trees, error)
        files.remove_stage(stage)
        raise refused from None
    except BaseException:
        files.remove_stage(stage)
        raise
    return files.Stream(head, parts, stage, END)


# -- staging -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Staged:
    """A staged context: its directory and its ``context.json``."""

    path: str
    context: dict[str, Any]


def stage_root(sessions_root: str) -> str:
    return f"{sessions_root}/{STAGE_DIR}"


def _ensure_root(sessions_root: str) -> str:
    root = stage_root(sessions_root)
    os.makedirs(sessions_root, mode=0o755, exist_ok=True)
    with contextlib.suppress(FileExistsError):
        os.mkdir(root, 0o700)
    if not stat.S_ISDIR(os.lstat(root).st_mode):
        raise FilesError("unavailable", cause="stage_root_invalid")
    os.chmod(root, 0o700)
    return root


def prune(sessions_root: str, now: float, ttl: float = STAGE_TTL_SECONDS) -> list[str]:
    """Remove stagings (and unfinished extractions) older than ``ttl`` seconds; returns their names."""
    root = stage_root(sessions_root)
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    removed = []
    for name in names:
        path = f"{root}/{name}"
        try:
            age = now - os.lstat(path).st_mtime
        except OSError:
            continue
        if age > ttl:
            drop(sessions_root, path, _staged_session(name))
            removed.append(name)
    return removed


def _staged_session(name: str) -> str:
    """The session of a staging's name: the session ID, or `.new-<session>.<hex>` of an unfinished extraction."""
    return name.removeprefix(NEW_PREFIX).split(".", 1)[0]


def drop(sessions_root: str, path: str, session_id: str) -> bool:
    """Remove a staging (or an unfinished extraction) of ``session_id`` and its folder key (ADR-776 section 4,
    ``fscrypt.drop``) - the key stays while the session's own directory, encrypted with the same key, exists: the
    session's purge removes it then. False when the kernel kept the key."""
    return fscrypt.drop(sessions_root, path, keep_key=os.path.isdir(f"{sessions_root}/{session_id}"))


def drop_session(sessions_root: str, session_id: str) -> bool:
    """``drop`` the staging of ``session_id`` (the ID is a checked UUID)."""
    return drop(sessions_root, f"{stage_root(sessions_root)}/{session_id}", session_id)


def check_context(data: bytes) -> dict[str, Any]:
    """The checked ``context.json`` of a staged archive (``request_invalid`` otherwise)."""
    try:
        value = json.loads(data)
    except (ValueError, RecursionError):
        raise FilesError("request_invalid") from None
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != VERSION:
        raise FilesError("request_invalid")
    for key in ("claude_session_id", "session_id", "task_id"):
        if not isinstance(value.get(key), str) or not _UUID_RE.fullmatch(value[key]):
            raise FilesError("request_invalid")
    cwd = value.get("cwd")
    if not isinstance(cwd, str) or not cwd.startswith("/") or not files.path_ok(cwd[1:]):
        raise FilesError("request_invalid")
    if value.get("agent_kind", AGENT_KIND) not in KINDS:
        raise FilesError("request_invalid")
    return value


def staged_mode(path: str, member: tarfile.TarInfo) -> int:
    """Workspace files keep their execute bit (``0755``/``0644``); transcript files are ``0600``."""
    if not path.startswith(f"{WORK}/"):
        return files.FILE_MODE
    return EXEC_MODE if member.mode & 0o111 else MEMBER_MODE


def staged_link_ok(path: str, target: str) -> bool:
    """A staged link: only below ``work/``, with a relative target that stays inside it."""
    if not path.startswith(f"{WORK}/") or target.startswith("/"):
        return False
    return inside_target(f"/{WORK}", path.removeprefix(f"{WORK}/"), target) is not None


def _entries(path: str) -> Iterator[os.DirEntry[str]]:
    with os.scandir(path) as found:
        yield from list(found)


def _is_dir(entry: os.DirEntry[str]) -> bool:
    return entry.is_dir(follow_symlinks=False)


def _is_file(entry: os.DirEntry[str]) -> bool:
    return entry.is_file(follow_symlinks=False)


def _check_dated(path: str, cid: str, depth: int) -> None:
    """Below ``transcript/sessions/``: only dated directories and, in a day's directory, rollouts of ``cid``."""
    for item in _entries(path):
        if depth == len(_DATE_PARTS):
            match = _ROLLOUT_RE.fullmatch(item.name)
            if match is None or match["id"] != cid or not _is_file(item):
                raise FilesError("request_invalid")
            continue
        if not _DATE_PARTS[depth].fullmatch(item.name) or not _is_dir(item):
            raise FilesError("request_invalid")
        _check_dated(item.path, cid, depth + 1)


def _check_rollout(path: str, cid: str) -> None:
    """Only the rollout of the second program's thread ``cid`` (see the module docstring)."""
    for top in _entries(path):
        if top.name != CODEX_TOP or not _is_dir(top):
            raise FilesError("request_invalid")
        _check_dated(top.path, cid, 0)


def _check_transcript(path: str, context: dict[str, Any]) -> None:
    """Only the files of the conversation ``claude_session_id`` (see the module docstring)."""
    cid = context["claude_session_id"]
    if context.get("agent_kind") == CODEX_KIND:
        _check_rollout(path, cid)
        return
    for top in _entries(path):
        if top.name not in TRANSCRIPT_TOPS or not _is_dir(top):
            raise FilesError("request_invalid")
        for item in _entries(top.path):
            if top.name == "projects":
                if item.name != cwd_key(context["cwd"]) or not _is_dir(item):
                    raise FilesError("request_invalid")
                for found in _entries(item.path):
                    jsonl = found.name == f"{cid}.jsonl" and _is_file(found)
                    if not jsonl and not (found.name == cid and _is_dir(found)):
                        raise FilesError("request_invalid")
            elif top.name == "todos":
                if not item.name.startswith(cid) or not _is_file(item):
                    raise FilesError("request_invalid")
            elif item.name != cid or not _is_dir(item):
                raise FilesError("request_invalid")


def _check_tree(tree: str) -> dict[str, Any]:
    names = {entry.name: entry for entry in _entries(tree)}
    found = names.pop(CONTEXT_FILE, None)
    if found is None or not _is_file(found) or found.stat(follow_symlinks=False).st_size > MAX_CONTEXT_JSON:
        raise FilesError("request_invalid")
    with open(found.path, "rb") as source:
        context = check_context(source.read())
    for name, entry in names.items():
        if name not in (TRANSCRIPT, WORK) or not _is_dir(entry):
            raise FilesError("request_invalid")
    if TRANSCRIPT in names:
        _check_transcript(names[TRANSCRIPT].path, context)
    return context


def _target_base(sessions_root: str, session_id: str, context: dict[str, Any]) -> str:
    """The session directory as the program of the session ``session_id`` will name it once the archive of ``context``
    is restored (``agent_guest.shown``): a sandbox that exists keeps the text it is shown under; a new one takes the
    text the archive's conversation was written with when that names a session directory of this guest
    (``shown.root_of``), and its own otherwise."""
    base = f"{sessions_root}/{session_id}"
    if os.path.isdir(base):
        return shown.base(base)
    root = shown.root_of(str(context["cwd"]), sessions_root)
    return base if root is None else f"{sessions_root}/{root}"


def staged_base(found: Staged, base: str) -> str:
    """The sandbox ``base`` as the staged conversation names it: beside it under the root the staging recorded, and
    ``base`` itself for a staging without a record (one a guest before that record staged, whose paths it rewrote to
    the session's own)."""
    root = shown.read_root(found.path)
    return base if root is None else f"{os.path.dirname(base)}/{root}"


def keeps_path(found: Staged, base: str) -> bool:
    """Whether the staged conversation names the existing sandbox ``base`` as that sandbox is shown to its program; a
    staging written for another text is not restored into it (``sessions.SessionManager``)."""
    return staged_base(found, base) == shown.base(base)


def _rewrite(tree: str, context: dict[str, Any], base: str) -> None:
    """The path rewrite and the transcript baseline of the module docstring, inside the staging ``tree``; ``base`` is
    the session directory the restored program will name (``_target_base``), recorded in the staging. An archive whose
    conversation names only ``base`` is left byte for byte as it is. The archived session's own directory is a second
    name its conversation can hold when that session was itself restored (the runner names a file it placed for the
    window by it): the next unit does not bind that name, so it becomes ``base`` too."""
    old_cwd = str(context["cwd"])
    old_key, new_key = cwd_key(old_cwd), cwd_key(f"{base}/work")
    pairs = [
        (f"{os.path.dirname(old_cwd)}/".encode(), f"{base}/".encode()),
        (old_key.encode(), new_key.encode()),
        (f"{os.path.dirname(base)}/{context['session_id']}/".encode(), f"{base}/".encode()),
    ]
    staged_transcript = f"{tree}/{TRANSCRIPT}"
    conversations: list[str] = []
    if os.path.isdir(staged_transcript):
        _rename_inside(staged_transcript, old_key, new_key)
        for path in _tree(staged_transcript):
            if os.path.isfile(path):
                replace_bytes(path, pairs)
        project = f"{staged_transcript}/projects/{new_key}"
        conversations = sorted(
            f"{project}/{name}"
            for name in (os.listdir(project) if os.path.isdir(project) else ())
            if name.endswith(".jsonl") and os.path.isfile(f"{project}/{name}")
        )
    transcript.write_baseline(tree, transcript.baseline_keys(conversations))
    shown.write_root(tree, os.path.basename(base))


def stage(
    sessions_root: str, session_id: str, stream: files.Readable, *, now: float, key: bytes | None = None
) -> dict[str, int]:
    """Stage the context archive ``stream`` for ``session_id`` (see the module docstring); ``{files, bytes}``. With
    the session's folder ``key`` the staging directory is encrypted with it before anything is written (ADR-776
    section 4, `fscrypt`): the restore moves its files into the session directory, encrypted with the same key."""
    root = _ensure_root(sessions_root)
    prune(sessions_root, now)
    temporary = f"{root}/{NEW_PREFIX}{session_id}.{uuid.uuid4().hex}"
    os.mkdir(temporary, 0o700)
    try:
        if key is not None:
            _encrypt_staging(sessions_root, temporary, session_id, key)
        tree = os.open(temporary, files.DIR_FLAGS)
        try:
            owner = files.Owner(os.getuid(), os.getgid())
            done = files._extract(stream, tree, owner, MAX_STAGE_BYTES, modes=staged_mode, link_ok=staged_link_ok)
        finally:
            os.close(tree)
        context = _check_tree(temporary)
        _rewrite(temporary, context, _target_base(sessions_root, session_id, context))
        target = f"{root}/{session_id}"
        shutil.rmtree(target, ignore_errors=True)
        os.rename(temporary, target)
    except BaseException:
        drop(sessions_root, temporary, session_id)
        raise
    return {"files": done.files, "bytes": done.bytes}


def _encrypt_staging(sessions_root: str, temporary: str, session_id: str, key: bytes) -> None:
    """The empty ``temporary`` encrypted with the session's folder ``key``; a refusal is ``FilesError unavailable``,
    and a key added before the refusal leaves the kernel again (unless the session's directory uses it)."""
    identifier = None
    try:
        identifier = fscrypt.add_key(sessions_root, key)
        fscrypt.set_policy(temporary, identifier)
    except fscrypt.FscryptError:
        if identifier is not None and not os.path.isdir(f"{sessions_root}/{session_id}"):
            with contextlib.suppress(fscrypt.FscryptError):
                fscrypt.remove_key(sessions_root, identifier)
        raise FilesError("unavailable") from None


def staged(sessions_root: str, session_id: str) -> Staged | None:
    """The staging of ``session_id``, or None when there is none (or it is unreadable)."""
    path = f"{stage_root(sessions_root)}/{session_id}"
    try:
        with open(f"{path}/{CONTEXT_FILE}", "rb") as source:
            return Staged(path, check_context(source.read(MAX_CONTEXT_JSON + 1)))
    except (OSError, FilesError):
        return None


def discard(found: Staged) -> None:
    """Remove a staging after its use (``drop``: its key goes with it unless the session's directory exists)."""
    root = os.path.dirname(found.path)
    drop(os.path.dirname(root), found.path, os.path.basename(found.path))


# -- restore -------------------------------------------------------------------------------------------------------


def replace_bytes(path: str, pairs: Sequence[tuple[bytes, bytes]]) -> None:
    """Replace every occurrence of each ``old`` by its ``new`` in the file ``path`` (streamed; a match across two
    reads is found because the last ``len(old) - 1`` bytes are carried into the next read). A file without a match is
    not written. The new content goes to a file of its own beside ``path`` first (``mkstemp``: a random name, created
    exclusively, no link followed, 0600), so no file of the conversation is overwritten whatever its name is; a
    failure removes it and leaves ``path`` as it was."""
    pairs = [(old, new) for old, new in pairs if old != new]
    if not pairs:
        return
    keep = max(len(old) for old, _ in pairs) - 1
    if not _holds_any(path, [old for old, _ in pairs], keep):
        return
    descriptor, temporary = tempfile.mkstemp(prefix=REPLACE_PREFIX, dir=os.path.dirname(path))
    try:
        with open(descriptor, "wb") as target, open(path, "rb") as source:
            carry = b""
            while chunk := source.read(files.CHUNK):
                data = carry + chunk
                for old, new in pairs:
                    data = data.replace(old, new)
                cut = max(0, len(data) - keep)
                target.write(data[:cut])
                carry = data[cut:]
            target.write(carry)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _holds_any(path: str, texts: Sequence[bytes], keep: int) -> bool:
    """Whether the file ``path`` holds one of ``texts``, the longest of which has ``keep + 1`` bytes (streamed)."""
    with open(path, "rb") as source:
        carry = b""
        while chunk := source.read(files.CHUNK):
            data = carry + chunk
            if any(text in data for text in texts):
                return True
            carry = data[max(0, len(data) - keep) :]
    return False


def _rename_inside(path: str, old: str, new: str) -> None:
    """Names below ``path`` that contain ``old`` get ``new`` instead (deepest first)."""
    for directory, names, file_names in os.walk(path, topdown=False):
        for name in names + file_names:
            if old in name:
                os.rename(os.path.join(directory, name), os.path.join(directory, name.replace(old, new)))


def _ensure_dir(path: str) -> None:
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)


def _tree(path: str) -> Iterator[str]:
    """``path`` and everything below it, links included but never followed."""
    yield path
    for directory, names, file_names in os.walk(path):
        for name in sorted(names) + sorted(file_names):
            yield os.path.join(directory, name)


Chown = Callable[[int, str], None]
"""``chown(parent, name)``: hand the entry ``name`` of the open directory ``parent`` to the session user without
following a link."""


def _walk(root: int, parts: Sequence[str], *, create: bool = False) -> int:
    """The directory ``root/parts...`` as a new descriptor, never through a link (``files.walk``); with ``create`` a
    missing one is made (``0700``, root's until the hand-over). A link or a file there is ``NotADirectoryError``, a
    missing directory ``FileNotFoundError``: the restore fails and the caller fails the sandbox."""
    try:
        return files.walk(root, parts, create=files.Owner(os.getuid(), os.getgid()) if create else None)
    except FilesError as error:
        if error.code == "not_found":
            raise FileNotFoundError(errno.ENOENT, error.code, "/".join(parts)) from None
        raise NotADirectoryError(errno.ENOTDIR, error.code, "/".join(parts)) from None


def _check(claude: int, inner: Sequence[str]) -> None:
    """Refuse a link or a file at a part of ``inner`` below the open Claude directory without creating anything; a
    missing part is created later."""
    with contextlib.suppress(FileNotFoundError):
        os.close(_walk(claude, inner))


def _move_into(source: str, target: int, name: str, trash: str) -> None:
    """The root-owned ``source`` becomes ``name`` below the open directory ``target``; an existing entry of that name
    (file, directory or link) is moved into ``trash`` first."""
    try:
        os.stat(name, dir_fd=target, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        os.rename(name, f"{trash}/{uuid.uuid4().hex}", src_dir_fd=target)
    os.rename(source, name, dst_dir_fd=target)


def _hand_over(parent: int, name: str, chown: Chown) -> None:
    """``name`` below ``parent`` and everything below it to the session user: every directory is opened relative to
    its parent without following a link, so a link is handed over itself and never entered. At most
    ``files.MAX_DEPTH`` levels below ``name`` are entered (one descriptor each), as deep as an export, and so a staged
    context, reaches; a directory below that is handed over itself and not entered."""
    chown(parent, name)
    levels: list[tuple[int, list[str]]] = []
    try:
        _enter(parent, name, levels)
        while levels:
            directory, names = levels[-1]
            if not names:
                levels.pop()
                os.close(directory)
                continue
            child = names.pop()
            chown(directory, child)
            if len(levels) <= files.MAX_DEPTH:
                _enter(directory, child, levels)
    finally:
        for directory, _ in levels:
            os.close(directory)


def _enter(parent: int, name: str, levels: list[tuple[int, list[str]]]) -> None:
    """Push the directory ``name`` below ``parent`` with its names (the first one last) onto ``levels``; a link or
    anything else that is no directory is not entered."""
    try:
        opened = _walk(parent, [name])
    except (NotADirectoryError, FileNotFoundError):
        return
    levels.append((opened, []))
    levels[-1][1].extend(sorted(os.listdir(opened), reverse=True))


def _claude_into(found: Staged, base: str, home: int, trash: str) -> None:
    """The first program's transcript files into ``home/.claude`` (see the module docstring)."""
    transcript_dir = f"{found.path}/{TRANSCRIPT}"
    claude = _walk(home, [".claude"])
    targets: list[tuple[str, int]] = []
    try:
        # every target is checked before the first directory is made and the first entry moves: a refused
        # one leaves the sandbox as it was
        tops = sorted(os.listdir(transcript_dir)) if os.path.isdir(transcript_dir) else []
        key = cwd_key(f"{staged_base(found, base)}/{WORK}")
        inners = [["projects", key] if top == "projects" else [top] for top in tops]
        for inner in inners:
            _check(claude, inner)
        for inner in inners:
            targets.append(("/".join([transcript_dir, *inner]), _walk(claude, inner, create=True)))
        for source, target in targets:
            for name in sorted(os.listdir(source)) if os.path.isdir(source) else ():
                _move_into(f"{source}/{name}", target, name, trash)
    finally:
        for _, target in targets:
            os.close(target)
        os.close(claude)


def _rollout_into(found: Staged, state: int, trash: str) -> bool:
    """The second program's rollout into the same place of the open state directory ``state`` (module docstring);
    whether a rollout was moved. Every target is checked before the first directory is made."""
    transcript_dir = f"{found.path}/{TRANSCRIPT}"
    if not os.path.isdir(transcript_dir):
        return False
    moved = [path for path in _tree(transcript_dir) if os.path.isfile(path) and not os.path.islink(path)]
    inners = [os.path.relpath(os.path.dirname(path), transcript_dir).split("/") for path in moved]
    for inner in inners:
        _check(state, inner)
    for path, inner in zip(moved, inners, strict=True):
        target = _walk(state, inner, create=True)
        try:
            _move_into(path, target, os.path.basename(path), trash)
        finally:
            os.close(target)
    return bool(moved)


def _work_into(found: Staged, root: int, trash: str) -> None:
    """The staged workspace replaces ``work``, and the baseline file and the record of the root the conversation's
    paths name (``shown.ROOT_FILE``; a staging of a guest before that record has none) go to the session directory."""
    staged_work = f"{found.path}/{WORK}"
    if os.path.isdir(staged_work):
        _move_into(staged_work, root, WORK, trash)
        work = _walk(root, [WORK])
        try:
            os.fchmod(work, 0o700)
        finally:
            os.close(work)
    _move_into(f"{found.path}/{transcript.BASELINE_FILE}", root, transcript.BASELINE_FILE, trash)
    if os.path.isfile(f"{found.path}/{shown.ROOT_FILE}"):
        _move_into(f"{found.path}/{shown.ROOT_FILE}", root, shown.ROOT_FILE, trash)


def restore(found: Staged, base: str, chown: Chown) -> None:
    """Move the staged context into the sandbox ``base`` (see the module docstring). ``home`` and everything below it
    belong to the session user, so every step there runs relative to directory descriptors opened without following
    a link (``files.walk``); a link where the restore needs a directory is an ``OSError``. An archive of the second
    program puts its rollout into the program's state directory and hands only ``sessions/`` over."""
    trash = f"{found.path}/{TRASH}"
    _ensure_dir(trash)
    codex = found.context.get("agent_kind") == CODEX_KIND
    root = os.open(base, files.DIR_FLAGS)
    try:
        owner = _walk(root, [CODEX_STATE_DIR] if codex else ["home"])
        try:
            moved = _rollout_into(found, owner, trash) if codex else True
            if not codex:
                _claude_into(found, base, owner, trash)
            _work_into(found, root, trash)
            if moved:
                _hand_over(owner, CODEX_TOP if codex else ".claude", chown)
        finally:
            os.close(owner)
        _hand_over(root, WORK, chown)
    finally:
        os.close(root)
