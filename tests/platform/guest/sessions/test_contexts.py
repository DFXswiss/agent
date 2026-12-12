"""U-GST-contexts: context export, staging and restore of a session (ADR-072 sections 2 and 7, 03-api.md section 7.1;
``contexts.py``, ``control_routes/context.py``, the ``restore`` of ``sessions.py`` and the transcript baseline; review
KOR-33 nos. 5, 9, 11, 13, 14 and 19).

The session user is the test user here (files it owns are exported); real users, ownership and a real Claude Code
resume run in the Linux suite (``guest_linux/test_contexts_linux.py``).
"""

from __future__ import annotations

import errno
import io
import json
import os
import shutil
import stat
import tarfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from agent_guest import contexts, files, screenshots, sessions, transcript
from agent_guest.control import ControlContext
from agent_guest.control_routes import context as context_route
from agent_guest.files import FilesError
from agent_guest.sandbox import unit
from agent_guest.scanner import WorkspaceScanner
from agent_guest.state import Session
from agent_guest.transcript import TranscriptFollower, cwd_key
from agent_hub.contexts.device_state import EXCLUDE
from tests.platform.guest.conftest import ControlClient
from tests.platform.guest.sessions.conftest import SESSION, TASK, VERSION, FakeSystem, request

OLD = "01a1ee56-5e00-7003-8f1b-340691d99fa0"
CID = "5d0c9a3e-7f61-4b6e-9a42-3c1d2e4f5a6b"
OBJECT = "01a1ee56-5e00-7009-8f1b-340691d99f09"
OLD_KEY = cwd_key(f"/srv/sessions/{OLD}/work")
RULE: dict[str, Any] = {key: list(value) if isinstance(value, list) else value for key, value in EXCLUDE.items()}
"""The hub's rule of what a checkpoint leaves out (``contexts.exclude`` of the desired state), as the runner sends
it."""
PLACEHOLDER = str(RULE["image_placeholder"])
RULED = contexts.exclude_of(RULE)
LIMITS = {"workspace_max_bytes": 1 << 30, "transcript_max_bytes": 1 << 30, "exclude": RULE}


@pytest.fixture(autouse=True)
def quiet_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The transcripts here are written just before the export: no settle time (``test_settle.py`` covers it)."""
    monkeypatch.setattr(contexts, "SETTLE_SECONDS", 0.0)


Entry = tuple[tuple[int, int], str]
"""An entry a restore hands over: (device and inode of its directory, its name)."""


def entry(path: Path) -> Entry:
    info = path.parent.stat()
    return (info.st_dev, info.st_ino), path.name


def recorder(seen: list[Entry]) -> contexts.Chown:
    """A ``chown`` of the restore that records what it is handed instead of changing an owner."""

    def chown(parent: int, name: str) -> None:
        info = os.fstat(parent)
        seen.append(((info.st_dev, info.st_ino), name))

    return chown


def line(value: dict[str, Any]) -> bytes:
    return json.dumps(value).encode() + b"\n"


def assistant(message_id: str, text: str, cwd: str) -> dict[str, Any]:
    message = {"id": message_id, "role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": message, "cwd": cwd, "sessionId": CID, "uuid": message_id}


def prompt(text: str, cwd: str) -> dict[str, Any]:
    return {"type": "user", "message": {"role": "user", "content": text}, "cwd": cwd, "uuid": f"u-{text}"}


def build_session(
    manager: sessions.SessionManager,
    context: ControlContext,
    session_id: str = OLD,
    *,
    state: str = "idle",
    claude: str | None = CID,
    uid: int | None = None,
    partial: bytes = b'{"type":"assist',
) -> Path:
    """A session of the test user with a transcript, companion files and a workspace; returns its base."""
    base = Path(manager.paths.sessions_root, session_id)
    work = base / "work"
    work.mkdir(parents=True)
    key = cwd_key(str(work))
    claude_dir = base / "home" / ".claude"
    project = claude_dir / "projects" / key
    (project / CID / "tool-results").mkdir(parents=True)
    lines = line(prompt("hello", str(work))) + line(assistant("msg_1", f"I read {work}/a.txt", str(work)))
    (project / f"{CID}.jsonl").write_bytes(lines + partial)
    (project / CID / "tool-results" / "r1.txt").write_text(f"result in {work}/a.txt")
    (project / CID / "subagents").mkdir()
    (project / CID / "subagents" / "agent-1.jsonl").write_bytes(b'{"type":"user"}\n{"type":"assi')
    (project / "other.jsonl").write_text("{}\n")
    (claude_dir / "todos").mkdir()
    (claude_dir / "todos" / f"{CID}-agent-{CID}.json").write_text("[]")
    (claude_dir / "todos" / "foreign.json").write_text("[]")
    (claude_dir / "file-history" / CID).mkdir(parents=True)
    (claude_dir / "file-history" / CID / "abc@v1").write_text("old")
    (claude_dir / "settings.json").write_text("{}")
    (claude_dir / ".claude.json").write_text("{}")
    (work / "a.txt").write_text("alpha\n")
    (work / "src").mkdir()
    (work / "src" / "b.py").write_text("x = 1\n")
    (work / "AGENTS.md").write_text("protected")
    (work / ".git").mkdir()
    (work / ".git" / "HEAD").write_text("ref")
    os.symlink("/etc/passwd", work / "link")
    (work / "run.sh").write_text("#!/bin/sh\n")
    (work / "run.sh").chmod(0o755)
    (work / "empty").mkdir()
    os.symlink("a.txt", work / "inside")
    os.symlink(f"{work}/src/b.py", work / "abs")
    os.symlink("src", work / "srclink")
    os.mkfifo(work / "pipe")
    session = Session(
        id=session_id,
        uid=os.getuid() if uid is None else uid,
        token_sha256="0" * 64,
        state=state,
        workspace=str(work),
        claude_session_id=claude,
        created_at="2026-11-21T10:00:00.000Z",
    )
    context.state.save_session(session)
    manager._write_meta(session_id, {"identity": {"task_id": TASK, "parent_session_id": None, "depth": 0}})
    return base


def export(client: ControlClient, session_id: str = OLD, **limits: int) -> Any:
    return client.request("POST", f"/v1/sessions/{session_id}/context/export", {**LIMITS, **limits})


def members(raw: bytes) -> dict[str, bytes]:
    """The regular files of an archive (owner 0, time 0, ``0644`` or - with an execute bit - ``0755``)."""
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive.getmembers():
            assert (member.uid, member.mtime) == (0, 0)
            if not member.isreg():
                continue
            assert member.mode in (0o644, 0o755)
            reader = archive.extractfile(member)
            assert reader is not None
            found[member.name] = reader.read()
    return found


def others(raw: bytes) -> dict[str, tuple[str, int]]:
    """Directories (``"dir"``) and links (their target) of an archive, with their modes."""
    found: dict[str, tuple[str, int]] = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        for member in archive.getmembers():
            if member.isdir():
                found[member.name] = ("dir", member.mode)
            elif member.issym():
                found[member.name] = (member.linkname, member.mode)
    return found


def stage_raw(client: ControlClient, raw: bytes, session_id: str = SESSION) -> Any:
    return client.request(
        "POST", f"/v1/contexts/{session_id}/stage", raw=raw, headers={"Content-Type": "application/x-tar"}
    )


def tar_of(*items: tuple[str, bytes | None], symlink: str | None = None) -> bytes:
    """A tar of ``items`` (content None: a directory) and a link ``symlink`` to ``/etc/passwd``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as out:
        for name, data in items:
            info = tarfile.TarInfo(name)
            info.type = tarfile.REGTYPE if data is not None else tarfile.DIRTYPE
            info.size = len(data or b"")
            out.addfile(info, io.BytesIO(data) if data is not None else None)
        if symlink is not None:
            info = tarfile.TarInfo(symlink)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            out.addfile(info)
    return buffer.getvalue()


def context_json(**changes: Any) -> bytes:
    value: dict[str, Any] = {
        "v": 1,
        "agent_kind": "claude-code",
        "agent_version": VERSION,
        "claude_session_id": CID,
        "session_id": OLD,
        "task_id": TASK,
        "cwd": f"/srv/sessions/{OLD}/work",
        "created_at": "2026-11-23T10:00:00.000Z",
        "transcript_files": [],
        "workspace": "empty",
        "workspace_files": 0,
        "workspace_bytes": 0,
    }
    value.update(changes)
    return json.dumps(value).encode()


# -- export --------------------------------------------------------------------------------------------------------


def test_export_holds_context_transcript_and_workspace(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    base = build_session(manager, context)
    reply = export(control_client)
    assert reply.status == 200
    assert reply.headers["Content-Type"] == "application/x-tar"
    found = members(reply.body)
    names = list(found)
    key = cwd_key(str(base / "work"))
    assert names[0] == "context.json"
    transcript_files = [
        f"projects/{key}/{CID}.jsonl",
        f"projects/{key}/{CID}/subagents/agent-1.jsonl",
        f"projects/{key}/{CID}/tool-results/r1.txt",
        f"todos/{CID}-agent-{CID}.json",
    ]
    assert names[1:] == [
        f"transcript/projects/{key}/{CID}.jsonl",
        f"transcript/projects/{key}/{CID}/subagents/agent-1.jsonl",
        f"transcript/projects/{key}/{CID}/tool-results/r1.txt",
        f"transcript/todos/{CID}-agent-{CID}.json",
        "work/a.txt",
        "work/run.sh",
        "work/src/b.py",
    ]
    assert json.loads(found["context.json"]) == {
        "v": 1,
        "agent_kind": "claude-code",
        "agent_version": context.info.claude_version,
        "claude_session_id": CID,
        "session_id": OLD,
        "task_id": TASK,
        "cwd": str(base / "work"),
        "created_at": json.loads(found["context.json"])["created_at"],
        "transcript_files": transcript_files,
        "workspace": "included",
        "workspace_files": 3,
        "workspace_bytes": 22,
        "workspace_omitted": 4,  # AGENTS.md, .git, the link to /etc/passwd, the FIFO
    }
    # review no. 5: execute bits, empty directories and links inside the workspace are kept
    with tarfile.open(fileobj=io.BytesIO(reply.body)) as archive:
        modes = {member.name: member.mode for member in archive.getmembers() if member.isreg()}
    assert (modes["work/run.sh"], modes["work/a.txt"]) == (0o755, 0o644)
    assert others(reply.body) == {
        "work/abs": ("src/b.py", 0o777),
        "work/empty": ("dir", 0o755),
        "work/inside": ("a.txt", 0o777),
        "work/src": ("dir", 0o755),
        "work/srclink": ("src", 0o777),
    }
    # review no. 13: the incomplete last line of every transcript file is cut, everything else is verbatim
    conversation = found[f"transcript/projects/{key}/{CID}.jsonl"]
    assert conversation.endswith(b"\n")
    assert b"assist" not in conversation.split(b"\n")[-1]
    assert len(conversation.splitlines()) == 2
    assert found[f"transcript/projects/{key}/{CID}/subagents/agent-1.jsonl"] == b'{"type":"user"}\n'
    assert not [p for p in base.iterdir() if p.name.startswith(".files-")]


def test_two_exports_of_an_unchanged_session_have_the_same_content_hash(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review no. 11 with the real export: only `created_at` differs, and the runner's hash ignores it."""
    from agent_runner.contexts import archive as runner_archive  # noqa: PLC0415

    build_session(manager, context)
    limits = runner_archive.limits_for(1 << 30, 1 << 30)
    first = export(control_client).body
    monkeypatch.setattr(context.journal.clock, "now", lambda: 1_900_000_000.0)
    second = export(control_client).body
    assert (
        json.loads(members(first)["context.json"])["created_at"]
        != json.loads(members(second)["context.json"])["created_at"]
    )
    found = [runner_archive.inspect(io.BytesIO(raw), limits) for raw in (first, second)]
    assert found[0].content_sha256 == found[1].content_sha256
    assert (found[0].workspace_state, found[0].workspace_omitted) == ("partial", 4)
    base = Path(manager.paths.sessions_root, OLD)
    (base / "work" / "run.sh").chmod(0o644)
    third = runner_archive.inspect(io.BytesIO(export(control_client).body), limits)
    assert third.content_sha256 != found[0].content_sha256


def test_an_unreadable_link_and_a_too_deep_directory_are_counted(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = build_session(manager, context)
    deep = base / "work" / "deep"
    (deep / "a" / "b").mkdir(parents=True)
    monkeypatch.setattr(files, "MAX_DEPTH", 2)
    real = os.readlink

    def readlink(path: Any, *args: Any, **kwargs: Any) -> str:
        if str(path) == "inside":
            raise PermissionError(path)
        return str(real(path, *args, **kwargs))

    monkeypatch.setattr(os, "readlink", readlink)
    session = context.state.session(OLD)
    assert session is not None
    stream = contexts.export_context(
        session,
        task_id=TASK,
        agent_version=VERSION,
        created_at="x",
        workspace_max=1 << 20,
        transcript_max=1 << 20,
        exclude=RULED,
    )
    raw = b"".join(stream)
    head = json.loads(members(raw)["context.json"])
    assert head["workspace_omitted"] == 4 + 1 + 1  # the unreadable link and `deep/a/b` (too deep)
    assert "work/inside" not in others(raw)
    assert others(raw)["work/deep/a"] == ("dir", 0o755)
    assert "work/deep/a/b" not in others(raw)


def test_entries_that_change_while_they_are_read_are_counted(
    manager: sessions.SessionManager, context: ControlContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = build_session(manager, context)
    session = context.state.session(OLD)
    assert session is not None
    stage = tmp_path / "stage"
    stage.mkdir()
    with tarfile.open(tmp_path / "t.tar", mode="w", format=tarfile.PAX_FORMAT) as archive:
        part = contexts._ContextExport(session, str(stage), archive, workspace=session.workspace, exclude=RULED)
        directory = os.open(base / "work" / "src", os.O_RDONLY)
        try:
            part.add_file(directory, "src")  # a directory where a file was seen
        finally:
            os.close(directory)
        real = os.read

        def broken(fd: int, size: int) -> bytes:
            raise OSError("gone")

        handle = os.open(base / "work" / "a.txt", os.O_RDONLY)
        try:
            monkeypatch.setattr(os, "read", broken)
            part.add_file(handle, "a.txt")
            monkeypatch.setattr(os, "read", real)
        finally:
            os.close(handle)
        root = os.open(base / "work", os.O_RDONLY)
        try:
            part.entry(root, "a.txt", "a.txt", 0)  # already handled: not again
        finally:
            os.close(root)
    assert part.omitted == 2
    assert part.files == []


def test_link_targets_inside_the_workspace() -> None:
    workspace = "/srv/sessions/x/work"
    assert contexts.inside_target(workspace, "a/link", "../b") == "../b"
    assert contexts.inside_target(workspace, "a/link", "../../b") is None
    assert contexts.inside_target(workspace, "a/link", f"{workspace}/c") == "../c"
    assert contexts.inside_target(workspace, "link", "/srv/sessions/x/other") is None
    assert contexts.inside_target(workspace, "link", "") is None
    assert contexts.inside_target(workspace, "link", "x" * 5000) is None
    assert contexts.staged_link_ok("work/a/link", "../b")
    assert not contexts.staged_link_ok("work/link", "/etc")
    assert not contexts.staged_link_ok("transcript/link", "a")
    assert not contexts.staged_link_ok("work/link", "../x")


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
"""The start of a PNG in base64: what no member of a checkpoint may hold (ADR-072 addendum 2026-12-12)."""


def picture_lines(cwd: str) -> list[dict[str, Any]]:
    """Transcript records with pictures in every place Claude Code writes them: a pasted image, a ``Read`` of an image
    (tool result block and ``toolUseResult``), an MCP screenshot (``toolUseResult`` as a list of MCP blocks)."""
    source = {"type": "base64", "media_type": "image/png", "data": PNG}
    return [
        {
            "type": "user",
            "uuid": "u-paste",
            "cwd": cwd,
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": "look"}, {"type": "image", "source": source}],
            },
        },
        {
            "type": "user",
            "uuid": "u-read",
            "cwd": cwd,
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "image", "source": source}]}
                ],
            },
            "toolUseResult": {
                "type": "image",
                "file": {"base64": PNG, "type": "image/png", "originalSize": 70, "dimensions": {"width": 1}},
            },
        },
        {
            "type": "user",
            "uuid": "u-shot",
            "cwd": cwd,
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t2", "content": [{"type": "text", "text": "ok"}]}],
            },
            "toolUseResult": [{"type": "image", "data": PNG, "mimeType": "image/png"}, {"type": "text", "text": "ok"}],
        },
    ]


def test_a_checkpoint_holds_no_picture_of_the_browser_or_the_screen(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """Owner decision of 2026-12-12 (the hub stores no pictures): the real export through the control route leaves the
    screenshot directories and picture downloads out of the workspace and every picture out of the conversation files,
    and the archive is still staged (a resumed session loads it)."""
    base = build_session(manager, context)
    work = base / "work"
    cwd = str(work)
    project = base / "home" / ".claude" / "projects" / cwd_key(cwd)
    conversation = project / f"{CID}.jsonl"
    keep = b'{"type":"user","uuid":"u-key","image":"a key named image, no picture"}\n'
    damaged = b'{"type":"image","source":{"data":"' + PNG.encode() + b'"\n'
    complete = conversation.read_bytes().rsplit(b"\n", 1)[0] + b"\n"
    conversation.write_bytes(
        complete + b"".join(line(record) for record in picture_lines(cwd)) + keep + damaged + b'{"type":"assi'
    )
    (project / CID / "subagents" / "agent-1.jsonl").write_bytes(line(picture_lines(cwd)[0]))
    for path, data in [
        (".browser/screenshots/br-0123456789ab-1.png", b"\x89PNG"),
        (".browser/screenshots/br-0123456789ab-2.png", b"\x89PNG"),
        (".workvm/screenshots/j-0123456789ab.png", b"\x89PNG"),
        (".browser/downloads/photo.JPG", b"\xff\xd8"),
        (".browser/downloads/report.pdf", b"%PDF"),
        ("notes.jsonl", line(picture_lines(cwd)[0])),
    ]:
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_bytes(data)
    reply = export(control_client)
    assert reply.status == 200
    found = members(reply.body)
    key = cwd_key(cwd)
    assert not [name for name in found if "screenshots" in name or name.endswith("photo.JPG")]
    assert "work/.browser/downloads/report.pdf" in found
    assert "work/.workvm" in others(reply.body)  # the directory itself, without its screenshots
    # a JSONL file of the workspace is no conversation: it stays as it is
    assert found["work/notes.jsonl"] == line(picture_lines(cwd)[0])
    head = json.loads(found["context.json"])
    assert head["workspace_omitted"] == 4 + 3  # the two screenshot directories and the picture download
    exported = found[f"transcript/projects/{key}/{CID}.jsonl"]
    assert PNG.encode() not in exported
    records = [json.loads(item) for item in exported.splitlines()]
    assert [record.get("uuid") for record in records] == ["u-hello", "msg_1", "u-paste", "u-read", "u-shot", "u-key"]
    placeholder = {"type": "text", "text": PLACEHOLDER}
    assert records[2]["message"]["content"] == [{"type": "text", "text": "look"}, placeholder]
    assert records[3]["message"]["content"][0]["content"] == [placeholder]
    assert records[3]["toolUseResult"]["file"] == {
        "base64": PLACEHOLDER,
        "type": "image/png",
        "originalSize": 70,
        "dimensions": {"width": 1},
    }
    assert records[4]["toolUseResult"][0] == {"type": "image", "data": PLACEHOLDER, "mimeType": "image/png"}
    # lines without a picture keep their bytes
    assert exported.startswith(complete)
    assert exported.endswith(keep)
    subagent = found[f"transcript/projects/{key}/{CID}/subagents/agent-1.jsonl"]
    assert PNG.encode() not in subagent
    assert json.loads(subagent)["message"]["content"][1] == placeholder
    # the archive is still a context archive: the stage takes it and the baseline reads the cleaned conversation
    assert stage_raw(control_client, reply.body).status == 200


def test_without_pictures_of_single_lines() -> None:
    plain = b'{"type":"user","message":{"content":"no picture"}}\n'
    assert transcript.without_pictures(plain, PLACEHOLDER) is plain
    named = b'{"type":"user","note":"image","image":{"type":"text"}}\n'
    assert transcript.without_pictures(named, PLACEHOLDER) is named
    assert transcript.without_pictures(b'{"type":"image","source"\n', PLACEHOLDER) == b""
    assert transcript.without_pictures(b"[" * 100_000 + b'"image"\n', PLACEHOLDER) == b""
    nested = json.dumps([{"type": "image", "url": "x", "list": [{"data": PNG}, PNG]}, "image"]).encode() + b"\n"
    assert json.loads(transcript.without_pictures(nested, PLACEHOLDER)) == [
        {"type": "image", "url": "x", "list": [{"data": PLACEHOLDER}, PNG]},
        "image",
    ]
    escaped = json.dumps({"type": "user", "t": "ä \ud800", "c": [{"type": "image", "source": {}}]}).encode() + b"\n"
    cleaned = transcript.without_pictures(escaped, PLACEHOLDER)
    assert cleaned.isascii()
    assert json.loads(cleaned) == {
        "type": "user",
        "t": "ä \ud800",
        "c": [{"type": "text", "text": PLACEHOLDER}],
    }


def test_picture_paths() -> None:
    for path in [
        ".browser/screenshots",
        ".browser/screenshots/a.png",
        ".workvm/screenshots",
        ".workvm/screenshots/deep/x.txt",
        ".browser/downloads/a.PNG",
        ".browser/downloads/sub/b.webp",
    ]:
        assert RULED.picture_path(path), path
    for path in [
        ".browser",
        ".browser/downloads",
        ".browser/downloads/a.pdf",
        ".browser/downloads/png",
        ".browser/screenshotsx/a.png",
        "screenshots/a.png",
        "src/logo.png",
    ]:
        assert not RULED.picture_path(path), path


def test_the_guest_applies_only_the_rule_of_the_order() -> None:
    """ADR-072 addendum 2026-12-12, ADR-820: what stays out is the order's rule, the guest keeps none of its own; the
    files a screenshot tool wrote count only for the tools the rule lists."""
    other = {**RULE, "screenshot_dirs": [], "picture_suffixes": [".PNG"], "screenshot_tools": ["workvm_browse"]}
    written = [("browser_screenshot", "shots/a.png"), ("workvm_browse", "docs/page.png"), ("workvm_browse", "x")]
    rule = contexts.exclude_of(other, written)
    assert rule.screenshot_files == frozenset({"docs/page.png", "x"})
    assert rule.picture_suffixes == frozenset({".png"})
    assert rule.image_placeholder == PLACEHOLDER
    assert rule.picture_path("docs/page.png")
    assert not rule.picture_path("shots/a.png")  # browser_screenshot is not listed by this rule
    assert not rule.picture_path(".browser/screenshots/a.png")  # no screenshot directory in this rule
    assert rule.picture_path(".browser/downloads/b.png")
    assert not rule.picture_path(".browser/downloads/b.jpg")
    assert contexts.exclude_of(RULE).screenshot_files == frozenset()


def test_an_export_order_without_the_rule_is_refused(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    build_session(manager, context)
    limits = {"workspace_max_bytes": 1 << 30, "transcript_max_bytes": 1 << 30}
    reply = control_client.request("POST", f"/v1/sessions/{OLD}/context/export", limits)
    assert (reply.status, reply.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": ["/exclude"], "cause": "decision_missing"}},
    )


def _screenshot(context: ControlContext, tool: str, result: dict[str, Any], status: str = "ok") -> None:
    """A forwarded call of ``tool`` and the runner's answer, as the control process stores them."""
    arguments = {"workvm_browse": {"url": "https://example.com/"}, "browser_click": {"target": "e1"}}.get(tool, {})
    pending_id = context.pending.create(OLD, "workvm", {"tool": tool, "arguments": arguments})
    answer: dict[str, Any] = {"status": status, "result": result} if status == "ok" else {"status": status}
    context.pending.answer(pending_id, answer)


def test_files_a_screenshot_tool_wrote_at_a_chosen_path_stay_out(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """The guest records the path each answer of ``browser_screenshot`` and ``workvm_browse`` names
    (``screenshots``); the export leaves those files out when the order's rule lists the tool."""
    base = build_session(manager, context)
    work = base / "work"
    for name in ("docs/shot.png", "pics/page.png", "pics/kept.png", "notes.txt"):
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_bytes(b"\x89PNG" if name.endswith(".png") else b"text")
    _screenshot(context, "browser_screenshot", {"file": {"path": "docs/shot.png", "name": "shot.png", "bytes": 4}})
    _screenshot(context, "workvm_browse", {"screenshot": "pics/page.png"})
    _screenshot(context, "workvm_browse", {"screenshot": None})  # a read: no file
    _screenshot(context, "browser_click", {"file": {"path": "pics/kept.png"}})  # no screenshot tool
    _screenshot(context, "browser_screenshot", {}, status="error")  # a failed call wrote nothing
    _screenshot(context, "browser_screenshot", {"file": {"path": "docs/shot.png", "name": "shot.png", "bytes": 4}})
    with context.journal.transaction() as db:
        assert screenshots.recorded(db, context.journal.sealer, OLD) == {
            ("browser_screenshot", "docs/shot.png"),
            ("workvm_browse", "pics/page.png"),
        }
    found = members(export(control_client).body)
    assert "work/docs/shot.png" not in found
    assert "work/pics/page.png" not in found
    assert found["work/pics/kept.png"] == b"\x89PNG"
    assert found["work/notes.txt"] == b"text"
    # a rule that lists no screenshot tool keeps them
    kept = members(export(control_client, exclude={**RULE, "screenshot_tools": []}).body)  # type: ignore[arg-type]
    assert kept["work/docs/shot.png"] == b"\x89PNG"
    assert kept["work/pics/page.png"] == b"\x89PNG"


def test_a_files_export_into_the_hubs_storage_leaves_out_what_the_rule_names(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """ADR-072 addendum 2026-12-12, point 5: the workspace copy of a handed-over run names the hub's rule; the entries
    it names - also the file a listed screenshot tool wrote at a chosen path - are neither sent nor listed, also for an
    export of a directory below the workspace. Without the rule the export is the plain one."""
    base = build_session(manager, context)
    work = base / "work"
    for name, data in [
        (".browser/screenshots/s.png", b"\x89PNG"),
        (".browser/downloads/photo.jpg", b"\xff\xd8"),
        (".browser/downloads/report.pdf", b"%PDF"),
        ("docs/shot.png", b"\x89PNG"),
        ("docs/logo.png", b"\x89PNG"),
    ]:
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_bytes(data)
    _screenshot(context, "browser_screenshot", {"file": {"path": "docs/shot.png", "name": "shot.png", "bytes": 4}})

    def exported(directory: str, **rule: Any) -> tuple[set[str], set[str]]:
        reply = control_client.request("POST", f"/v1/sessions/{OLD}/files/export", {"dir": directory, **rule})
        assert reply.status == 200, reply.body
        with tarfile.open(fileobj=io.BytesIO(reply.body)) as archive:
            found = {
                item.name: cast(io.BufferedReader, archive.extractfile(item)).read()
                for item in archive.getmembers()
                if item.isfile()
            }
        manifest = json.loads(found.pop(files.MANIFEST))
        counted.append(manifest.get("excluded"))
        listed = {item["path"] for item in manifest["files"]} | {item["path"] for item in manifest["skipped"]}
        return set(found), listed

    counted: list[int | None] = []
    sent, listed = exported(".", exclude=RULE)
    assert {"docs/logo.png", ".browser/downloads/report.pdf"} <= sent
    left = {".browser/screenshots/s.png", ".browser/downloads/photo.jpg", "docs/shot.png"}
    assert not (sent | listed) & left
    sent, listed = exported("docs", exclude=RULE)  # the rule names workspace paths, the export's paths are below
    assert (sent, "shot.png" in listed) == ({"logo.png"}, False)
    sent, _listed = exported("docs")  # an export that stays on the device: everything
    assert sent == {"logo.png", "shot.png"}
    # the manifest names how many entries the rule left out (the screenshot directory counts once), only with the rule
    assert counted == [3, 1, None]


def test_an_export_whose_screenshot_record_does_not_open_fails(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A record of the screenshot files that exists but does not open: the files it names are unknown, so neither the
    checkpoint nor a copy for the hub's storage goes out (``503 unavailable``, cause ``screenshots_unreadable``)."""
    build_session(manager, context)
    with context.journal.transaction() as db:
        screenshots.record(db, None, OLD, "workvm_browse", "a.png")

    class Shut:
        def opened(self, _session_id: str, _purpose: str, _stored: str) -> None:
            return None

    monkeypatch.setattr(context.journal, "sealer", Shut())
    expected = (503, {"error": "unavailable", "detail": {"cause": "screenshots_unreadable"}})
    reply = export(control_client)
    assert (reply.status, reply.json()) == expected
    reply = control_client.request("POST", f"/v1/sessions/{OLD}/files/export", {"dir": ".", "exclude": RULE})
    assert (reply.status, reply.json()) == expected


def test_the_screenshot_record_is_sealed_and_goes_with_the_purge(context: ControlContext) -> None:
    """The record is a ``guest_meta`` row sealed like a pending answer; one that does not open counts as none."""
    journal = context.journal

    class Sealing:
        """A sealer that marks what it seals; ``shut`` makes nothing open any more (a locked folder)."""

        shut = False

        def column(self, session_id: str, purpose: str, text: str) -> str:
            assert (session_id, purpose) == (OLD, screenshots.PURPOSE)
            return "S:" + text

        def opened(self, session_id: str, purpose: str, stored: str) -> str | None:
            assert (session_id, purpose) == (OLD, screenshots.PURPOSE)
            return None if self.shut else stored[2:]

    sealer: Any = Sealing()
    with journal.transaction() as db:
        screenshots.record(db, sealer, OLD, "workvm_browse", "a.png")
        screenshots.record(db, sealer, OLD, "browser_screenshot", "b.png")
        stored = db.execute("SELECT value FROM guest_meta WHERE key = ?", (screenshots.key(OLD),)).fetchone()[0]
        assert stored == 'S:[["browser_screenshot","b.png"],["workvm_browse","a.png"]]'
        assert screenshots.recorded(db, sealer, OLD) == {("workvm_browse", "a.png"), ("browser_screenshot", "b.png")}
        sealer.shut = True
        with pytest.raises(screenshots.Unreadable):  # a record that does not open is no empty record
            screenshots.recorded(db, sealer, OLD)
        screenshots.record(db, sealer, OLD, "workvm_browse", "c.png")  # and it is never overwritten
        again = db.execute("SELECT value FROM guest_meta WHERE key = ?", (screenshots.key(OLD),)).fetchone()[0]
        assert again == stored
        screenshots.forget(db, OLD)
        screenshots.record(db, None, OLD, "workvm_browse", "a.png")  # a session without a journal key: in clear
        assert screenshots.recorded(db, None, OLD) == {("workvm_browse", "a.png")}
        screenshots.forget(db, OLD)
        assert screenshots.recorded(db, None, OLD) == set()
    assert screenshots.written("workvm_browse", {"status": "ok", "result": "x"}) is None
    assert screenshots.written(None, {"status": "ok", "result": {}}) is None
    assert screenshots.written("browser_screenshot", {"status": "ok", "result": {"file": None}}) is None
    assert screenshots.written("browser_screenshot", {"status": "ok", "result": {"file": {"path": ""}}}) is None


def test_complete_lines_across_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "CHUNK", 3)
    path = tmp_path / "t"
    path.write_bytes(b"abcd\n\nefg\nhi")
    fd = os.open(path, os.O_RDONLY)
    try:
        assert list(contexts.complete_lines(contexts._Reader(fd, 10))) == [b"abcd\n", b"\n", b"efg\n"]
        assert list(contexts.complete_lines(contexts._Reader(fd, 0))) == []
    finally:
        os.close(fd)


def test_a_conversation_over_the_limit_after_its_pictures_left_is_refused(
    manager: sessions.SessionManager, context: ControlContext
) -> None:
    """The limit applies to what the checkpoint holds: the conversation without its pictures."""
    base = build_session(manager, context)
    cwd = str(base / "work")
    project = base / "home" / ".claude" / "projects" / cwd_key(cwd)
    turn = line(prompt("hello", cwd)) + line(assistant("msg_1", "seen", cwd))
    (project / f"{CID}.jsonl").write_bytes(turn + line(picture_lines(cwd)[0]))
    cleaned = turn + transcript.without_pictures(line(picture_lines(cwd)[0]), PLACEHOLDER)
    companions = len(b'{"type":"user"}\n') + len(f"result in {cwd}/a.txt") + len(b"[]")
    exact = len(cleaned) + companions
    assert len((project / f"{CID}.jsonl").read_bytes()) + companions > exact
    session = context.state.session(OLD)
    assert session is not None

    def head(limit: int) -> dict[str, Any]:
        stream = contexts.export_context(
            session,
            task_id=TASK,
            agent_version=VERSION,
            created_at="x",
            workspace_max=1 << 20,
            transcript_max=limit,
            exclude=RULED,
        )
        return dict(json.loads(members(b"".join(stream))["context.json"]))

    assert len(head(exact)["transcript_files"]) == 4
    with pytest.raises(FilesError) as error:
        head(len(cleaned) - 1)
    assert error.value.code == "size_exceeded"


def test_export_leaves_out_a_workspace_over_the_limit(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    build_session(manager, context)
    found = members(export(control_client, workspace_max_bytes=5).body)
    assert not [name for name in found if name.startswith("work/")]
    head = json.loads(found["context.json"])
    assert (head["workspace"], head["workspace_files"], head["workspace_bytes"]) == ("omitted_too_large", 0, 0)
    assert head["transcript_files"]


def test_a_jsonl_file_of_the_workspace_over_the_limit_leaves_the_workspace_out(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    """A JSONL file of the workspace is cut after its last line feed but not cleaned; over the limit it leaves the
    workspace out like any other file."""
    base = build_session(manager, context)
    (base / "work" / "a.txt").unlink()
    (base / "work" / "big.jsonl").write_bytes(b"{}\n" * 40 + b"{")
    found = members(export(control_client, workspace_max_bytes=100).body)
    assert json.loads(found["context.json"])["workspace"] == "omitted_too_large"
    found = members(export(control_client, workspace_max_bytes=200).body)
    assert found["work/big.jsonl"] == b"{}\n" * 40


def test_export_of_an_empty_or_missing_workspace(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    base = build_session(manager, context, state="stopped")
    shutil.rmtree(base / "home" / ".claude" / "todos")
    for path in sorted((base / "work").rglob("*"), reverse=True):
        path.unlink() if not path.is_dir() or path.is_symlink() else path.rmdir()
    assert json.loads(members(export(control_client).body)["context.json"])["workspace"] == "empty"
    (base / "work").rmdir()
    assert json.loads(members(export(control_client).body)["context.json"])["workspace"] == "empty"


@pytest.mark.parametrize("extra", [-1, 1])
def test_a_transcript_over_the_limit_is_refused(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, extra: int
) -> None:
    base = build_session(manager, context)
    conversation = base / "home" / ".claude" / "projects" / cwd_key(str(base / "work")) / f"{CID}.jsonl"
    complete = conversation.read_bytes().rsplit(b"\n", 1)[0] + b"\n"
    reply = export(control_client, transcript_max_bytes=len(complete) + extra)
    assert (reply.status, reply.json()) == (413, {"error": "size_exceeded"})
    assert not [p for p in base.iterdir() if p.name.startswith(".files-")]


def test_export_refusals(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    assert export(control_client).json() == {"error": "not_found"}
    base = build_session(manager, context, claude=None)
    assert (export(control_client).status, export(control_client).json()) == (409, {"error": "state_conflict"})
    other = "01a1ee56-5e00-7003-8f1b-340691d99fa1"
    build_session(manager, context, other, uid=-1)
    assert export(control_client, other).json() == {"error": "state_conflict"}
    unknown = "01a1ee56-5e00-7003-8f1b-340691d99fa2"
    build_session(manager, context, unknown)
    Path(manager.paths.meta_dir, f"{unknown}.json").unlink()
    assert export(control_client, unknown).json() == {"error": "state_conflict"}
    shutil.rmtree(base)
    context.state.save_session(
        Session(OLD, os.getuid(), "0" * 64, "stopped", str(base / "work"), CID, "2026-11-21T10:00:00.000Z")
    )
    assert export(control_client).json() == {"error": "not_found"}


@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        (FilesError("unavailable", cause="file_changed"), "file_changed"),
        (OSError(errno.ENOSPC, "No space left on device"), "enospc"),
        (OSError("no number"), "oserror"),
        (MemoryError(), "out_of_memory"),
    ],
)
def test_a_failed_export_names_its_cause(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    *,
    monkeypatch: pytest.MonkeyPatch,
    failure: BaseException,
    cause: str,
) -> None:
    """2026-12-03: eight exports answered a bare `unavailable` and nothing told why (`detail.cause`)."""
    build_session(manager, context)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise failure

    monkeypatch.setattr(contexts, "export_context", broken)
    reply = export(control_client)
    assert (reply.status, reply.json()) == (503, {"error": "unavailable", "detail": {"cause": cause}})


def test_waits_for_input(manager: sessions.SessionManager, context: ControlContext) -> None:
    """A conversation that ends with a final answer and was quiet long enough (`control.end_turn`)."""
    base = build_session(manager, context)
    session = context.state.session(OLD)
    assert session is not None
    conversation = base / "home" / ".claude" / "projects" / cwd_key(str(base / "work")) / f"{CID}.jsonl"
    written = conversation.stat().st_mtime
    assert contexts.waits_for_input(session, 60, wall=lambda: written + 61)
    assert not contexts.waits_for_input(session, 60, wall=lambda: written + 10)  # written to just now
    call = b'{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1"}]}}\n'
    conversation.write_bytes(line(prompt("hello", str(base / "work"))) + call)
    later = conversation.stat().st_mtime + 61
    assert not contexts.waits_for_input(session, 60, wall=lambda: later)  # a tool call runs
    assert not contexts.waits_for_input(replace(session, claude_session_id=None), 60, wall=lambda: later)
    assert not contexts.waits_for_input(replace(session, uid=-1), 60, wall=lambda: later)
    assert not contexts.waits_for_input(replace(session, claude_session_id=OLD), 60, wall=lambda: later)  # no file
    assert not contexts.waits_for_input(replace(session, workspace="/nowhere/work"), 60, wall=lambda: later)


@pytest.mark.parametrize("damage", ["no-claude", "no-project", "no-file", "a-directory", "foreign"])
def test_a_session_without_its_conversation_is_a_state_conflict(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, damage: str
) -> None:
    base = build_session(manager, context)
    claude = base / "home" / ".claude"
    project = claude / "projects" / cwd_key(str(base / "work"))
    if damage == "no-claude":
        shutil.rmtree(claude)
    elif damage == "no-project":
        shutil.rmtree(project)
    elif damage == "no-file":
        (project / f"{CID}.jsonl").unlink()
    elif damage == "a-directory":
        (project / f"{CID}.jsonl").unlink()
        (project / f"{CID}.jsonl").mkdir()
    else:
        session = context.state.session(OLD)
        assert session is not None
        context.state.save_session(Session(OLD, os.getuid() + 1, "0" * 64, "idle", session.workspace, CID, "x"))
    reply = export(control_client)
    assert (reply.status, reply.json()) == (409, {"error": "state_conflict"})


def test_complete_length_reads_backwards_over_chunks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "CHUNK", 4)
    path = tmp_path / "t"
    path.write_bytes(b"ab\ncdefghijk")
    fd = os.open(path, os.O_RDONLY)
    try:
        assert contexts.complete_length(fd, 12) == 3
        assert contexts.complete_length(fd, 2) == 0
        assert contexts.complete_length(fd, 0) == 0
    finally:
        os.close(fd)


def test_a_file_that_shrinks_while_it_is_read_is_unavailable(tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_bytes(b"abc")
    fd = os.open(path, os.O_RDONLY)
    try:
        reader = contexts._Reader(fd, 5)
        assert reader.read(2) == b"ab"
        with pytest.raises(FilesError) as error:
            reader.read()
        assert (error.value.code, error.value.cause) == ("unavailable", "file_changed")
        assert contexts._Reader(fd, 0).read(3) == b""
    finally:
        os.close(fd)


def test_a_failing_workspace_walk_fails_the_export(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = build_session(manager, context)

    original = files._Export.children

    def broken(self: files._Export, fd: int, prefix: str, depth: int) -> None:
        if self.prefix == "work/":
            raise FilesError("unavailable")
        original(self, fd, prefix, depth)

    monkeypatch.setattr(files._Export, "children", broken)
    session = context.state.session(OLD)
    assert session is not None
    with pytest.raises(FilesError):
        contexts.export_context(
            session,
            task_id=TASK,
            agent_version=VERSION,
            created_at="x",
            workspace_max=1,
            transcript_max=1 << 20,
            exclude=RULED,
        )
    assert not [p for p in base.iterdir() if p.name.startswith(".files-")]


def test_a_stream_part_shorter_than_its_length_ends_early(tmp_path: Path) -> None:
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "part").write_bytes(b"abc")
    stream = files.Stream(b"H", [(str(stage / "part"), 10)], str(stage), b"T")
    assert b"".join(stream) == b"HabcT"
    assert not stage.exists()


# -- staging ---------------------------------------------------------------------------------------------------------


def exported_archive(manager: sessions.SessionManager, context: ControlContext, client: ControlClient) -> bytes:
    build_session(manager, context)
    reply = export(client)
    assert reply.status == 200
    body: bytes = reply.body
    return body


def test_stage_takes_an_exported_archive(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    raw = exported_archive(manager, context, control_client)
    reply = stage_raw(control_client, raw)
    assert reply.status == 200
    assert reply.json() == {"files": 8, "bytes": reply.json()["bytes"]}
    root = Path(contexts.stage_root(manager.paths.sessions_root))
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    found = contexts.staged(manager.paths.sessions_root, SESSION)
    assert found is not None
    assert found.context["claude_session_id"] == CID
    # a second staging replaces the first; a refused one leaves it
    assert stage_raw(control_client, raw).status == 200
    assert stage_raw(control_client, b"garbage" * 100).json() == {"error": "request_invalid"}
    assert contexts.staged(manager.paths.sessions_root, SESSION) is not None
    assert sorted(p.name for p in root.iterdir()) == [SESSION]


@pytest.mark.parametrize(
    ("items", "symlink"),
    [
        ((("context.json", context_json()), ("other.txt", b"x")), None),
        ((("context.json", context_json()), ("transcript/settings.json", b"{}")), None),
        ((("context.json", context_json()), ("transcript/commands", None)), None),
        ((("context.json", context_json()), ("work", b"file")), None),
        ((("context.json", None),), None),
        ((("work", None),), None),
        ((("context.json", context_json()),), "work/link"),
        ((("context.json", context_json()),), "transcript/link"),
        ((("context.json", b"[" * 10),), None),
        ((("context.json", b"[" * 100_000),), None),
        # review no. 19: only the files of the conversation of `claude_session_id`
        ((("context.json", context_json()), (f"transcript/projects/{OLD_KEY}/other.jsonl", b"{}\n")), None),
        ((("context.json", context_json()), (f"transcript/projects/{OLD_KEY}/{CID}.jsonl/x", b"{}\n")), None),
        ((("context.json", context_json()), (f"transcript/projects/{OLD_KEY}/{CID}", b"file")), None),
        ((("context.json", context_json()), (f"transcript/projects/{OLD_KEY}", b"file")), None),
        ((("context.json", context_json()), ("transcript/projects/-elsewhere/a.jsonl", b"{}\n")), None),
        ((("context.json", context_json()), ("transcript/todos/foreign.json", b"[]")), None),
        ((("context.json", context_json()), (f"transcript/todos/{CID}-x", None)), None),
        ((("context.json", context_json()), ("transcript/file-history/other/a", b"x")), None),
        ((("context.json", context_json()), (f"transcript/file-history/{CID}", b"x")), None),
        ((("context.json", context_json()), ("transcript/projects", b"x")), None),
    ],
)
def test_stage_refuses_what_is_no_context_archive(
    manager: sessions.SessionManager,
    control_client: ControlClient,
    items: tuple[tuple[str, bytes | None], ...],
    symlink: str | None,
) -> None:
    reply = stage_raw(control_client, tar_of(*items, symlink=symlink))
    assert (reply.status, reply.json()) == (400, {"error": "request_invalid"})
    root = Path(contexts.stage_root(manager.paths.sessions_root))
    assert list(root.iterdir()) == []


def test_stage_accepts_damaged_transcript_lines_and_links_inside_the_workspace(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    """Review no. 13: integrity is the runner's AEAD, digest and manifest; Claude Code tolerates its own damaged
    lines. Review no. 5: links inside the workspace are staged as links."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as out:
        for name, data in (
            ("context.json", context_json()),
            (f"transcript/projects/{OLD_KEY}/{CID}.jsonl", b'{"a":1}\n{"b"\nnot json\n'),
            (f"transcript/todos/{CID}-agent.json", b"[]"),
            ("work/run.sh", b"#!/bin/sh\n"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") else 0o644
            out.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("work/inside")
        link.type = tarfile.SYMTYPE
        link.linkname = "run.sh"
        out.addfile(link)
    assert stage_raw(control_client, raw.getvalue()).status == 200
    staged = Path(contexts.stage_root(manager.paths.sessions_root), SESSION)
    assert os.readlink(staged / "work" / "inside") == "run.sh"
    assert stat.S_IMODE((staged / "work" / "run.sh").stat().st_mode) == 0o755
    assert stat.S_IMODE((staged / "transcript" / "todos" / f"{CID}-agent.json").stat().st_mode) == 0o600
    new_key = cwd_key(f"{manager.paths.sessions_root}/{SESSION}/work")
    assert (staged / "transcript" / "projects" / new_key / f"{CID}.jsonl").read_bytes().endswith(b"not json\n")


def test_stage_refuses_a_protected_name_and_a_big_context_file(
    manager: sessions.SessionManager, control_client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = stage_raw(control_client, tar_of(("context.json", context_json()), ("work/AGENTS.md", b"x")))
    assert (reply.status, reply.json()) == (400, {"error": "path_invalid"})
    monkeypatch.setattr(contexts, "MAX_CONTEXT_JSON", 10)
    reply = stage_raw(control_client, tar_of(("context.json", context_json())))
    assert reply.json() == {"error": "request_invalid"}


@pytest.mark.parametrize(
    "changes",
    [
        {"v": 2},
        {"v": True},
        {"claude_session_id": "x"},
        {"session_id": None},
        {"task_id": "01A1EE56-5E00-7005-8F1B-340691D99F05"},
        {"cwd": "relative/work"},
        {"cwd": "/srv/../etc"},
        {"cwd": 3},
    ],
)
def test_context_file_rules(changes: dict[str, Any]) -> None:
    with pytest.raises(FilesError) as error:
        contexts.check_context(context_json(**changes))
    assert error.value.code == "request_invalid"
    for bad in (b"not json", b"[1]"):
        with pytest.raises(FilesError):
            contexts.check_context(bad)
    assert contexts.check_context(context_json())["v"] == 1


def test_stage_size_limits(
    manager: sessions.SessionManager, control_client: ControlClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = control_client.request(
        "POST",
        f"/v1/contexts/{SESSION}/stage",
        raw=b"x",
        headers={"Content-Type": "application/x-tar", "Content-Length": str(contexts.MAX_STAGE_BYTES + 1)},
    )
    assert (reply.status, reply.json()) == (413, {"error": "size_exceeded"})
    monkeypatch.setattr(contexts, "MAX_STAGE_BYTES", 3)
    reply = stage_raw(control_client, tar_of(("context.json", context_json())))
    assert (reply.status, reply.json()) == (413, {"error": "size_exceeded"})


def test_stage_of_an_existing_session(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    raw = exported_archive(manager, context, control_client)
    assert stage_raw(control_client, raw, OLD).json() == {"error": "state_conflict"}
    session = context.state.session(OLD)
    assert session is not None
    context.state.save_session(Session(OLD, session.uid, "0" * 64, "suspended", session.workspace, CID, "x"))
    assert stage_raw(control_client, raw, OLD).status == 200


def test_prune_removes_old_stagings(
    manager: sessions.SessionManager, context: ControlContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = manager.paths.sessions_root
    assert contexts.prune(root, time.time()) == []
    stage = Path(contexts.stage_root(root))
    stage.mkdir(parents=True)
    for name in ("old", "young", "gone"):
        (stage / name).mkdir()
    past = time.time() - contexts.STAGE_TTL_SECONDS - 10
    os.utime(stage / "old", (past, past))
    real = os.lstat

    def lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if str(path).endswith("/gone"):
            raise FileNotFoundError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    assert contexts.prune(root, time.time()) == ["old"]
    monkeypatch.setattr(os, "lstat", real)
    os.utime(stage / "young", (past, past))
    manager.cleanup()
    assert sorted(p.name for p in stage.iterdir()) == ["gone"]


def test_a_staging_root_that_is_no_directory_is_unavailable(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    root = Path(contexts.stage_root(manager.paths.sessions_root))
    root.parent.mkdir(parents=True)
    root.write_text("x")
    reply = stage_raw(control_client, tar_of(("context.json", context_json())))
    assert (reply.status, reply.json()) == (503, {"error": "unavailable", "detail": {"cause": "stage_root_invalid"}})


def test_staged_of_a_missing_or_damaged_staging(manager: sessions.SessionManager) -> None:
    root = manager.paths.sessions_root
    assert contexts.staged(root, SESSION) is None
    path = Path(contexts.stage_root(root), SESSION)
    path.mkdir(parents=True)
    (path / "context.json").write_text("{}")
    assert contexts.staged(root, SESSION) is None


# -- restore ---------------------------------------------------------------------------------------------------------


def restore_request(**changes: Any) -> dict[str, Any]:
    body = request(restore={"claude_session_id": CID, "object_id": OBJECT}, initial_prompt=None, **changes)
    body.pop("initial_prompt")
    return body


def staged_from_export(
    manager: sessions.SessionManager, context: ControlContext, client: ControlClient
) -> tuple[Path, Path]:
    old = build_session(manager, context)
    reply = stage_raw(client, export(client).body)
    assert reply.status == 200, reply.body
    return old, Path(manager.paths.sessions_root, SESSION)


def test_restore_moves_transcript_and_workspace_into_the_new_sandbox(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    fake_system: FakeSystem,
    session_paths: sessions.Paths,
) -> None:
    old, base = staged_from_export(manager, context, control_client)
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    work = base / "work"
    key, old_key = cwd_key(str(work)), cwd_key(str(old / "work"))
    claude = base / "home" / ".claude"
    conversation = claude / "projects" / key / f"{CID}.jsonl"
    text = conversation.read_text()
    assert str(work) in text
    assert str(old) not in text
    assert json.loads(text.splitlines()[0])["cwd"] == str(work)
    assert stat.S_IMODE(conversation.stat().st_mode) == 0o600
    assert (claude / "projects" / key / CID / "tool-results" / "r1.txt").read_text() == f"result in {work}/a.txt"
    assert not (claude / "projects" / old_key).exists()
    assert (claude / "todos" / f"{CID}-agent-{CID}.json").exists()
    assert not (claude / "file-history").exists()  # never exported (ADR-072 addendum 2026-12-08)
    assert not (claude / "settings.json").exists()
    assert (work / "a.txt").read_text() == "alpha\n"
    assert (work / "src" / "b.py").exists()
    assert not (work / "AGENTS.md").exists()
    assert not (work / ".git").exists()
    assert stat.S_IMODE(work.stat().st_mode) == 0o700
    # review no. 5: execute bits, empty directories and links inside the workspace come back
    assert stat.S_IMODE((work / "run.sh").stat().st_mode) == 0o755
    assert stat.S_IMODE((work / "a.txt").stat().st_mode) == 0o644
    assert (work / "empty").is_dir()
    assert not list((work / "empty").iterdir())
    assert (os.readlink(work / "inside"), os.readlink(work / "abs"), os.readlink(work / "srclink")) == (
        "a.txt",
        "src/b.py",
        "src",
    )
    assert not (work / "link").exists()
    assert not (work / "pipe").exists()
    assert (claude / "projects" / key / CID / "subagents" / "agent-1.jsonl").read_bytes() == b'{"type":"user"}\n'
    uid = fake_system.users[unit.user_name(SESSION)]
    chowned = {(parent, name) for parent, name, owner in fake_system.chowned_at if owner == uid}
    assert {
        entry(conversation),
        entry(work / "src" / "b.py"),
        entry(work / "src"),
        entry(claude),
        entry(work / "inside"),
    } <= chowned
    assert json.loads((base / transcript.BASELINE_FILE).read_text()) == {
        "keys": ["session.output:msg_1"],
    }
    session = context.state.session(SESSION)
    assert session is not None
    assert session.claude_session_id == CID
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None
    assert sessions.credential_provisioned(context, SESSION)
    argv = json.loads(Path(session_paths.launch_dir, f"{SESSION}.json").read_text())["argv"]
    assert argv[argv.index("--resume") + 1] == CID
    manager.stop(SESSION)


def test_an_older_archive_with_a_file_history_is_still_staged_and_restored(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    """The export leaves `file-history/<id>/` out since 2026-12-08 (ADR-072 addendum); a checkpoint of an older guest
    still holds it and is staged and restored as before."""
    raw = tar_of(
        ("context.json", context_json()),
        (f"transcript/projects/{OLD_KEY}/{CID}.jsonl", b"{}\n"),
        (f"transcript/file-history/{CID}/abc@v1", b"old"),
    )
    assert stage_raw(control_client, raw).status == 200
    manager.create(restore_request())
    claude = Path(manager.paths.sessions_root, SESSION, "home", ".claude")
    assert (claude / "file-history" / CID / "abc@v1").read_text() == "old"
    manager.stop(SESSION)  # no capture thread outlives the test


def test_restored_files_are_the_scanner_baseline_and_no_chat_flood(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The capture's scanner and follower as ``sandbox_ready`` starts them, here with the test user as session user
    (the fake system's session UID owns no file; the Linux suite runs the real capture)."""
    _, base = staged_from_export(manager, context, control_client)
    monkeypatch.setattr(sessions, "session_events", dict)
    manager.create(restore_request())
    scanner = WorkspaceScanner(context.journal, SESSION, str(base), os.getuid())
    scanner.start()
    scanner.scan()
    follower = TranscriptFollower(context.journal, context.state, SESSION, str(base), os.getuid())
    follower.finish()
    found, _ = context.journal.read(after=0, limit=1000)
    kinds = [record["kind"] for record in found if record["session_id"] == SESSION]
    assert "session.file" not in kinds
    assert "session.output" not in kinds
    # what the resumed session does next is reported
    (base / "work" / "a.txt").write_text("beta\n")
    scanner.scan()
    conversation = base / "home" / ".claude" / "projects" / cwd_key(str(base / "work")) / f"{CID}.jsonl"
    with conversation.open("ab") as handle:
        handle.write(line(assistant("msg_2", "resumed", str(base / "work"))))
    follower.finish()
    found, _ = context.journal.read(after=0, limit=1000)
    bodies = [(r["kind"], r["body"]) for r in found if r["session_id"] == SESSION and r["kind"] != "session.state"]
    assert [kind for kind, _ in bodies] == ["session.file", "session.output"]
    assert bodies[1][1]["message_id"] == "msg_2"
    manager.stop(SESSION)  # no capture thread outlives the test


def test_restore_needs_a_matching_staging(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient
) -> None:
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()) == (409, {"error": "state_conflict"})
    assert context.state.session(SESSION) is None
    path = Path(contexts.stage_root(manager.paths.sessions_root), SESSION)
    path.mkdir(parents=True)
    (path / "context.json").write_bytes(context_json(claude_session_id="0" * 8 + CID[8:]))
    assert control_client.request("POST", "/v1/sessions", restore_request()).json() == {"error": "state_conflict"}
    found, _ = context.journal.read(after=0, limit=10)
    assert found == []


def test_restore_and_resume_together_are_invalid(manager: sessions.SessionManager) -> None:
    with pytest.raises(sessions.SessionError) as error:
        manager.create(restore_request(resume_claude_session_id=CID))
    assert error.value.code == "request_invalid"


def test_a_failed_restore_fails_the_sandbox_and_drops_the_staging(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, fake_system: FakeSystem
) -> None:
    staged_from_export(manager, context, control_client)
    fake_system.fail_add = True
    with pytest.raises(sessions.SessionError) as error:
        manager.create(restore_request())
    assert error.value.code == "sandbox_failed"
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None


def test_a_restore_with_an_incomplete_image_drops_the_staging(
    manager: sessions.SessionManager, context: ControlContext, control_client: ControlClient, session_paths: Any
) -> None:
    staged_from_export(manager, context, control_client)
    Path(session_paths.rules_file).unlink()
    with pytest.raises(sessions.SessionError) as error:
        manager.create(restore_request())
    assert error.value.code == "sandbox_failed"
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None


def test_restore_without_transcript_or_workspace(
    manager: sessions.SessionManager, control_client: ControlClient
) -> None:
    assert stage_raw(control_client, tar_of(("context.json", context_json()))).status == 200
    manager.create(restore_request())
    base = Path(manager.paths.sessions_root, SESSION)
    assert list((base / "work").iterdir()) == []
    assert json.loads((base / transcript.BASELINE_FILE).read_text()) == {"keys": []}
    manager.stop(SESSION)  # no capture thread outlives the test


def test_the_stage_rewrites_paths_and_names_and_the_restore_only_moves(tmp_path: Path) -> None:
    """Review no. 9: the byte rewrite and the baseline happen at the stage; the restore renames and replaces."""
    old_cwd = f"/srv/sessions/{OLD}/work"
    old_key = cwd_key(old_cwd)
    staging = tmp_path / "staging"
    project = staging / "transcript" / "projects" / old_key
    (project / CID / f"x-{old_key}").mkdir(parents=True)
    (project / f"{CID}.jsonl").write_text(json.dumps({"cwd": old_cwd}) + "\n")
    (project / "dir.jsonl").mkdir()
    base = tmp_path / "srv" / SESSION
    contexts._rewrite(str(staging), {"cwd": old_cwd}, str(base))
    new_key = cwd_key(str(base / "work"))
    staged_project = staging / "transcript" / "projects" / new_key
    assert json.loads((staged_project / f"{CID}.jsonl").read_text()) == {"cwd": str(base / "work")}
    assert (staged_project / CID / f"x-{new_key}").is_dir()
    assert json.loads((staging / transcript.BASELINE_FILE).read_text()) == {"keys": []}
    # the sandbox: an existing conversation file and a foreign project stay apart from what is replaced
    claude = base / "home" / ".claude"
    (base / "work").mkdir(parents=True)
    (claude / "projects" / "-elsewhere").mkdir(parents=True)
    (claude / "projects" / new_key).mkdir()
    (claude / "projects" / new_key / f"{CID}.jsonl").write_text("stale\n")
    (claude / "projects" / new_key / "unrelated.jsonl").write_text("kept\n")
    seen: list[Entry] = []
    contexts.restore(contexts.Staged(str(staging), {"cwd": old_cwd}), str(base), recorder(seen))
    assert json.loads((claude / "projects" / new_key / f"{CID}.jsonl").read_text()) == {"cwd": str(base / "work")}
    assert (claude / "projects" / new_key / "unrelated.jsonl").read_text() == "kept\n"
    assert (claude / "projects" / "-elsewhere").is_dir()
    assert (base / transcript.BASELINE_FILE).exists()
    assert entry(claude / "projects" / new_key / f"{CID}.jsonl") in seen


def link_staging(tmp_path: Path, base: Path) -> contexts.Staged:
    """A staged context for ``base``: a conversation file, a todo file, an empty file history and a workspace."""
    staging = tmp_path / "staging"
    project = staging / "transcript" / "projects" / cwd_key(str(base / "work"))
    project.mkdir(parents=True)
    (project / f"{CID}.jsonl").write_text("{}\n")
    (staging / "transcript" / "todos").mkdir()
    (staging / "transcript" / "todos" / f"{CID}-agent.json").write_text("[]")
    (staging / "transcript" / "file-history").mkdir()
    (staging / "work").mkdir()
    (staging / "work" / "readme.txt").write_text("dummy\n")
    (staging / transcript.BASELINE_FILE).write_text("{}")
    return contexts.Staged(str(staging), {"cwd": str(base / "work")})


def sandbox(tmp_path: Path) -> tuple[Path, Path]:
    """A sandbox ``base`` with ``work``, ``home`` and ``home/.claude``, and a directory ``outside`` next to it that
    holds one file."""
    base = tmp_path / "srv" / SESSION
    for sub in ("work", "home/.claude"):
        (base / sub).mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.conf").write_text("not the session's\n")
    return base, outside


def listing(base: Path) -> list[str]:
    """Every entry below ``base`` (links not followed)."""
    return sorted(
        os.path.relpath(os.path.join(directory, name), base)
        for directory, names, file_names in os.walk(base)
        for name in names + file_names
    )


@pytest.mark.parametrize("linked", ["home/.claude", "home/.claude/todos", "home/.claude/projects/KEY"])
def test_the_restore_refuses_a_link_where_it_needs_a_directory(tmp_path: Path, linked: str) -> None:
    """The session user owns ``home``: a link in place of a directory the restore writes into fails the restore, and
    nothing is created, moved or handed over through it."""
    base, outside = sandbox(tmp_path)
    found = link_staging(tmp_path, base)
    path = base / linked.replace("KEY", cwd_key(str(base / "work")))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        path.rmdir()
    path.symlink_to(outside)
    before = listing(base)
    seen: list[Entry] = []
    with pytest.raises(NotADirectoryError):
        contexts.restore(found, str(base), recorder(seen))
    assert sorted(os.listdir(outside)) == ["kept.conf"]
    assert seen == []
    # refused before the first directory is made and the first entry moves: the sandbox is as it was, all is staged
    assert listing(base) == before
    staged = Path(found.path)
    assert (staged / "transcript" / "projects" / cwd_key(str(base / "work")) / f"{CID}.jsonl").is_file()
    assert (staged / "transcript" / "todos" / f"{CID}-agent.json").is_file()
    assert (staged / "work" / "readme.txt").is_file()


def test_the_restore_refuses_a_missing_claude_directory(tmp_path: Path) -> None:
    base, _ = sandbox(tmp_path)
    (base / "home" / ".claude").rmdir()
    with pytest.raises(FileNotFoundError):
        contexts.restore(link_staging(tmp_path, base), str(base), recorder([]))
    assert not (base / "home" / ".claude").exists()


def test_the_restore_makes_the_project_directory_when_none_is_staged(tmp_path: Path) -> None:
    """A staged ``projects`` without the project directory still gets that directory, empty and handed over."""
    base, _ = sandbox(tmp_path)
    found = link_staging(tmp_path, base)
    key = cwd_key(str(base / "work"))
    shutil.rmtree(Path(found.path) / "transcript" / "projects" / key)
    seen: list[Entry] = []
    contexts.restore(found, str(base), recorder(seen))
    project = base / "home" / ".claude" / "projects" / key
    assert os.listdir(project) == []
    assert entry(project) in seen


def test_the_hand_over_never_enters_a_link(tmp_path: Path) -> None:
    """Links below ``home/.claude`` and in a kept workspace are handed over themselves and never entered."""
    base, outside = sandbox(tmp_path)
    found = link_staging(tmp_path, base)
    shutil.rmtree(Path(found.path) / "work")
    claude = base / "home" / ".claude"
    (claude / ".claude.json").write_text("{}\n")
    (claude / "projects").mkdir()
    (claude / "projects" / "zz-elsewhere").symlink_to(outside)
    (base / "work" / "linked").symlink_to(outside)
    (base / "work" / "dir").mkdir()
    (base / "work" / "dir" / "file.txt").write_text("kept\n")
    seen: list[Entry] = []
    contexts.restore(found, str(base), recorder(seen))
    key = cwd_key(str(base / "work"))
    assert (claude / "file-history").is_dir()
    assert (claude / "todos" / f"{CID}-agent.json").read_text() == "[]"
    assert (base / "work" / "dir" / "file.txt").read_text() == "kept\n"
    assert seen == [
        entry(claude),
        entry(claude / ".claude.json"),
        entry(claude / "file-history"),
        entry(claude / "projects"),
        entry(claude / "projects" / key),
        entry(claude / "projects" / key / f"{CID}.jsonl"),
        entry(claude / "projects" / "zz-elsewhere"),
        entry(claude / "todos"),
        entry(claude / "todos" / f"{CID}-agent.json"),
        entry(base / "work"),
        entry(base / "work" / "dir"),
        entry(base / "work" / "dir" / "file.txt"),
        entry(base / "work" / "linked"),
    ]
    assert sorted(os.listdir(outside)) == ["kept.conf"]


def test_the_hand_over_enters_at_most_the_depth_of_an_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base, _ = sandbox(tmp_path)
    found = link_staging(tmp_path, base)
    shutil.rmtree(Path(found.path) / "work")
    (base / "work" / "a" / "b").mkdir(parents=True)
    (base / "work" / "a" / "b" / "c.txt").write_text("deep\n")
    monkeypatch.setattr(files, "MAX_DEPTH", 1)
    seen: list[Entry] = []
    contexts.restore(found, str(base), recorder(seen))
    work = base / "work"
    assert [item for item in seen if item in {entry(work), entry(work / "a"), entry(work / "a" / "b")}] == [
        entry(work),
        entry(work / "a"),
        entry(work / "a" / "b"),
    ]
    assert entry(work / "a" / "b" / "c.txt") not in seen


def test_a_failed_hand_over_closes_its_directories(tmp_path: Path) -> None:
    base, _ = sandbox(tmp_path)
    found = link_staging(tmp_path, base)
    opened: list[int] = []
    real_open_dir = files.open_dir

    def open_dir(parent: int, name: str) -> int:
        fd = real_open_dir(parent, name)
        opened.append(fd)
        return fd

    def chown(_parent: int, name: str) -> None:
        if name == f"{CID}.jsonl":
            raise PermissionError(name)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(files, "open_dir", open_dir)
        with pytest.raises(PermissionError):
            contexts.restore(found, str(base), chown)
    for fd in opened:
        with pytest.raises(OSError, match="Bad file descriptor"):
            os.fstat(fd)


def test_create_with_restore_does_no_heavy_work(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review no. 9: no rewrite and no transcript parsing inside `POST /v1/sessions` (manager lock, create timeout)."""
    staged_from_export(manager, context, control_client)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("heavy work inside the create")

    monkeypatch.setattr(contexts, "replace_bytes", forbidden)
    monkeypatch.setattr(transcript, "baseline_keys", forbidden)
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    manager.stop(SESSION)


def test_a_suspended_session_restored_under_its_own_id_gets_the_staged_state(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    fake_system: FakeSystem,
) -> None:
    """Review no. 14 (A -> B -> A): the session ran here, moved away and comes back: its directories are replaced."""
    staged_from_export(manager, context, control_client)
    assert control_client.request("POST", "/v1/sessions", restore_request()).status == 200
    manager.stop(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(Session(SESSION, session.uid, "0" * 64, "suspended", session.workspace, CID, "x"))
    base = Path(manager.paths.sessions_root, SESSION)
    work = base / "work"
    (work / "a.txt").write_text("stale here\n")
    (work / "left-over.txt").write_text("from before\n")
    conversation = base / "home" / ".claude" / "projects" / cwd_key(str(work)) / f"{CID}.jsonl"
    conversation.write_text("stale\n")
    # what the session did elsewhere comes back as a context of its own ID
    raw = tar_of(
        ("context.json", context_json(session_id=SESSION, cwd=str(work))),
        (f"transcript/projects/{cwd_key(str(work))}/{CID}.jsonl", line(prompt("elsewhere", str(work)))),
        ("work/a.txt", b"from elsewhere\n"),
    )
    assert stage_raw(control_client, raw).status == 200
    reply = control_client.request("POST", "/v1/sessions", restore_request())
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body
    assert (work / "a.txt").read_text() == "from elsewhere\n"
    assert not (work / "left-over.txt").exists()
    assert json.loads(conversation.read_text())["message"]["content"] == "elsewhere"
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None
    resumed = context.state.session(SESSION)
    assert resumed is not None
    assert resumed.state == "sandbox_ready"
    # without a staging the restore of the suspended session is refused and nothing changes
    manager.stop(SESSION)
    context.state.save_session(Session(SESSION, session.uid, "0" * 64, "suspended", session.workspace, CID, "x"))
    assert control_client.request("POST", "/v1/sessions", restore_request()).json() == {"error": "state_conflict"}
    assert fake_system.users[unit.user_name(SESSION)] == session.uid


def test_a_suspended_session_whose_claude_directory_is_a_link_is_not_restored(
    manager: sessions.SessionManager,
    context: ControlContext,
    control_client: ControlClient,
    fake_system: FakeSystem,
    tmp_path: Path,
) -> None:
    """The session user owns ``home``: a restore into its existing sandbox never works through a link there."""
    staged_from_export(manager, context, control_client)
    assert control_client.request("POST", "/v1/sessions", restore_request()).status == 200
    manager.stop(SESSION)
    session = context.state.session(SESSION)
    assert session is not None
    context.state.save_session(Session(SESSION, session.uid, "0" * 64, "suspended", session.workspace, CID, "x"))
    base = Path(manager.paths.sessions_root, SESSION)
    work = base / "work"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.conf").write_text("not the session's\n")
    shutil.rmtree(base / "home" / ".claude")
    (base / "home" / ".claude").symlink_to(outside)
    raw = tar_of(
        ("context.json", context_json(session_id=SESSION, cwd=str(work))),
        (f"transcript/projects/{cwd_key(str(work))}/{CID}.jsonl", line(prompt("elsewhere", str(work)))),
        ("work/a.txt", b"from elsewhere\n"),
    )
    assert stage_raw(control_client, raw).status == 200
    handed_over = len(fake_system.chowned_at)
    with pytest.raises(sessions.SessionError) as error:
        manager.create(restore_request())
    assert error.value.code == "sandbox_failed"
    assert sorted(os.listdir(outside)) == ["kept.conf"]
    assert len(fake_system.chowned_at) == handed_over
    assert contexts.staged(manager.paths.sessions_root, SESSION) is None


def test_replace_bytes_across_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "CHUNK", 3)
    path = tmp_path / "f"
    path.write_bytes(b"xx/old/yy/old/z-key-")
    contexts.replace_bytes(str(path), [(b"/old/", b"/new/"), (b"-key-", b"-KEY-"), (b"same", b"same")])
    assert path.read_bytes() == b"xx/new/yy/new/z-KEY-"
    contexts.replace_bytes(str(path), [(b"a", b"a")])
    assert path.read_bytes() == b"xx/new/yy/new/z-KEY-"


# -- transcript baseline and task lookup -----------------------------------------------------------------------------


def test_transcript_baseline_files(tmp_path: Path) -> None:
    assert transcript.load_baseline(str(tmp_path)) == set()
    transcript.write_baseline(str(tmp_path), {"b", "a"})
    assert stat.S_IMODE((tmp_path / transcript.BASELINE_FILE).stat().st_mode) == 0o600
    assert transcript.load_baseline(str(tmp_path)) == {"a", "b"}
    for content in ("not json", "[]", '{"keys": 3}', '{"keys": ["x", 1]}'):
        (tmp_path / transcript.BASELINE_FILE).write_text(content)
        assert transcript.load_baseline(str(tmp_path)) == ({"x"} if "x" in content else set())


def test_baseline_keys_include_unfinished_tool_calls(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    use = {"type": "tool_use", "id": "toolu_1", "name": "Read", "input": {"file_path": "/a"}}
    message = {"id": "msg_1", "role": "assistant", "content": [use]}
    path.write_bytes(b"not json\n" + line({"type": "assistant", "message": message, "uuid": "1"}))
    assert transcript.baseline_keys([str(path)]) == {"session.tool:toolu_1"}


def test_task_of_a_session(manager: sessions.SessionManager) -> None:
    assert manager.task_id(SESSION) is None
    manager._write_meta(SESSION, {"identity": "x"})
    assert manager.task_id(SESSION) is None
    manager._write_meta(SESSION, {"identity": {"task_id": TASK}})
    assert manager.task_id(SESSION) == TASK


def test_route_module_lists_both_endpoints() -> None:
    assert [(route.method, route.path) for route in context_route.ROUTES] == [
        ("POST", "/v1/sessions/{id}/context/export"),
        ("POST", "/v1/contexts/{id}/stage"),
    ]
