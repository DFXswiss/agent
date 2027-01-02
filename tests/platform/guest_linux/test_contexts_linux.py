"""U-GST-contexts on Linux (marker ``linux``): context export as root with real session users, restore into a new
sandbox owned by its own user, the capture's real scanner taking the restored tree as baseline, and Claude Code
resuming a restored conversation (ADR-072 sections 2 and 7).
"""

from __future__ import annotations

import io
import json
import os
import pwd
import shutil
import stat
import tarfile
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_doubles.model import ModelDouble
from agent_guest import contexts, sessions, shown, tmux
from agent_guest.clock import uuid7
from agent_guest.sandbox import unit
from agent_guest.transcript import cwd_key
from agent_hub.contexts.exclude import EXCLUDE
from tests.platform.guest.sessions.conftest import request
from tests.platform.guest_linux import test_sessions_linux as rigs
from tests.platform.guest_linux.conftest import Guest, ldd_paths
from tests.platform.guest_linux.test_sessions_linux import LIMITS, Rig, create, new_id, states, stop, wait_for

# fixtures of the session suite, used by name
make_rig = rigs.make_rig
sleeper = rigs.sleeper
claude_binary = rigs.claude_binary
model_gateway = rigs.model_gateway

pytestmark = [pytest.mark.linux, pytest.mark.timeout(900)]

CID = "5d0c9a3e-7f61-4b6e-9a42-3c1d2e4f5a6b"
OBJECT = "01a1ee56-5e00-7009-8f1b-340691d99f09"
EXPORT_LIMITS: dict[str, Any] = {
    "workspace_max_bytes": 1 << 30,
    "transcript_max_bytes": 1 << 30,
    # the hub's rule of what a checkpoint leaves out: an order without it is refused (ADR-072 addendum 2026-12-12)
    "exclude": {key: list(value) if isinstance(value, list) else value for key, value in EXCLUDE.items()},
}


@pytest.fixture(autouse=True)
def no_staging_root_left() -> Any:
    """The staging root a stage creates is removed again: later suites expect an empty ``/srv/sessions``."""
    yield
    shutil.rmtree(contexts.stage_root(unit.SESSIONS_ROOT), ignore_errors=True)


def records(rig: Rig, session_id: str, kind: str) -> list[dict[str, Any]]:
    found, _ = rig.context.journal.read(after=0, limit=10000)
    return [r["body"] for r in found if r["kind"] == kind and r["session_id"] == session_id]


def export(rig: Rig, session_id: str, **extra: Any) -> bytes:
    reply = rig.client.request("POST", f"/v1/sessions/{session_id}/context/export", {**EXPORT_LIMITS, **extra})
    assert reply.status == 200, reply.body
    return reply.body


def stage_and_restore(rig: Rig, raw: bytes, target: str, claude_id: str, **changes: Any) -> None:
    reply = rig.client.request(
        "POST", f"/v1/contexts/{target}/stage", raw=raw, headers={"Content-Type": "application/x-tar"}
    )
    assert reply.status == 200, reply.body
    body = request(session_id=target, restore={"claude_session_id": claude_id, "object_id": OBJECT}, **changes)
    body.pop("initial_prompt")
    reply = rig.client.request("POST", "/v1/sessions", body)
    assert (reply.status, reply.json()["state"]) == (200, "sandbox_ready"), reply.body


def as_user(path: Path, uid: int, data: bytes | None = None) -> None:
    if data is None:
        path.mkdir(mode=0o700, exist_ok=True)
    else:
        path.write_bytes(data)
    os.chown(path, uid, uid)


def plant_workspace(work: Path, uid: int) -> None:
    """Files and links of the session user, a file of another owner and a link leaving the workspace."""
    as_user(work / "mine.txt", uid, b"mine\n")
    (work / "root.txt").write_bytes(b"foreign")  # owned by root: unread, never read
    os.symlink("/etc/shadow", work / "shadow")  # a link leaving the workspace: its target text only, never followed
    as_user(work / "run.sh", uid, b"#!/bin/sh\n")
    os.chmod(work / "run.sh", 0o755)
    as_user(work / "empty", uid)
    os.symlink("mine.txt", work / "inside")
    os.lchown(work / "inside", uid, uid)


def test_export_as_root_counts_the_workspace_without_it_and_restore_belongs_to_the_new_user(
    make_rig: Callable[[str, tuple[str, ...]], Rig], guest: Guest, sleeper: str
) -> None:
    """ADR-072 addendum 2026-12-12 (a checkpoint holds no workspace): the export as root with real session users carries
    the conversation and no member of the workspace. With the runner's trees (here none: no repository) it counts what
    git does not hold - the session user's files and links outside every repository, a link as the blob of its target,
    never followed; a file of another owner `unread` -, without trees it answers `omitted_too_large`, nothing counted.
    The restore makes an empty workspace owned by the new user."""
    rig = make_rig(sleeper, guest.exec_paths)
    old, new = new_id(), new_id()
    create(rig, old, limits=LIMITS)
    uid = pwd.getpwnam(unit.user_name(old)).pw_uid
    base = Path(unit.session_dir(old))
    claude = base / "home" / ".claude"
    as_user(claude / "projects", uid)
    project = claude / "projects" / cwd_key(str(base / "work"))
    as_user(project, uid)
    entry = {"type": "user", "message": {"role": "user", "content": "hi"}, "cwd": str(base / "work"), "uuid": "u1"}
    answer = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}]}}
    lines = json.dumps(entry).encode() + b"\n" + json.dumps(answer).encode() + b"\n"
    as_user(project / f"{CID}.jsonl", uid, lines)
    os.symlink("/etc", claude / "todos")  # a link the session planted: never followed by root
    plant_workspace(base / "work", uid)
    session = rig.context.state.session(old)
    assert session is not None
    rig.context.state.save_session(replace(session, claude_session_id=CID))
    transcript_only = ["context.json", f"transcript/projects/{project.name}/{CID}.jsonl"]

    raw = export(rig, old, trees=[])
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        names = archive.getnames()
        head = json.loads(archive.extractfile("context.json").read())  # type: ignore[union-attr]
    assert b"/etc/shadow" not in raw  # no link target
    assert b"mine\n" not in raw  # no content of the workspace
    assert names == transcript_only
    workspace = (head["workspace"], head["workspace_files"], head["workspace_bytes"])
    assert workspace == ("none", 2, len(b"mine\n#!/bin/sh\n"))
    assert head["unsaved"] == {
        "changed": 0,
        "deleted": 0,
        "outside": 4,  # mine.txt, run.sh and the two links (as the blob of their target): no repository holds them
        "unread": 1,  # root.txt: another owner
        "paths": ["inside", "mine.txt", "root.txt", "run.sh", "shadow"],
    }
    without = export(rig, old)  # a runner that sends no trees: nothing counted
    with tarfile.open(fileobj=io.BytesIO(without)) as archive:
        assert archive.getnames() == transcript_only
        plain = json.loads(archive.extractfile("context.json").read())  # type: ignore[union-attr]
    assert (plain["workspace"], plain["workspace_files"], plain["workspace_bytes"]) == ("omitted_too_large", 0, 0)
    assert "unsaved" not in plain

    stage_and_restore(rig, raw, new, CID, limits=LIMITS)
    new_uid = pwd.getpwnam(unit.user_name(new)).pw_uid
    new_base = Path(unit.session_dir(new))
    # the conversation keeps the work directory it was written with: the new sandbox is shown under that name
    restored = new_base / "home" / ".claude" / "projects" / cwd_key(str(base / "work")) / f"{CID}.jsonl"
    assert restored.read_bytes() == lines
    assert shown.read_root(str(new_base)) == old
    for path, mode in ((restored, 0o600), (restored.parent, 0o700), (new_base / "work", 0o700)):
        info = path.lstat()
        assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (new_uid, new_uid, mode), path
    assert list((new_base / "work").iterdir()) == []  # the code comes back from git, not from the checkpoint
    assert not Path(contexts.stage_root(unit.SESSIONS_ROOT), new).exists()
    # the capture's scanner started at sandbox_ready with the restored (empty) tree as its baseline
    time.sleep(6)
    assert records(rig, new, "session.file") == []
    as_user(new_base / "work" / "mine.txt", new_uid, b"mine\n")
    wait_for(lambda: records(rig, new, "session.file"), 20)
    assert [body["path"] for body in records(rig, new, "session.file")] == ["mine.txt"]


def test_claude_code_resumes_a_restored_conversation_in_another_sandbox(
    make_rig: Callable[[str, tuple[str, ...]], Rig], guest: Guest, claude_binary: str, model_gateway: ModelDouble
) -> None:
    ctypes_so = next(Path(guest.lib_dynload).glob("_ctypes.cpython-*.so"))
    rig = make_rig(claude_binary, tuple(ldd_paths(claude_binary, guest.python, str(ctypes_so))))
    old, new = new_id(), new_id()
    model = {"access": "platform", "model_id": "double-model", "env": {"ANTHROPIC_MODEL": "double-model"}}
    create(rig, old, model=model, initial_prompt={"prompt_id": uuid7(time.time()), "text": "What is 2+2?"})
    assert sessions.credential_provisioned(rig.context, old)
    wait_for(lambda: "2+2 is 4." in rig.pane(old), 90, lambda: rig.pane(old))
    wait_for(lambda: records(rig, old, "session.output"), 30)
    stop(rig, old)
    wait_for(lambda: not rig.tmux.has_session(tmux.session_name(old)), 20)
    session = rig.context.state.session(old)
    assert session is not None
    assert session.claude_session_id is not None

    stage_and_restore(rig, export(rig, old), new, session.claude_session_id, model=model)
    # KOR-33 E2E: a resumed model never reads the new harness file; the notice of the restore waits for its first hook
    pending = rig.manager._meta(new)["notice"]
    assert pending["sentences"] == [sessions.CONTINUED_SENTENCE]
    assert f"- Session ID: `{new}`" in pending["facts"]
    assert sessions.credential_provisioned(rig.context, new)
    # the resumed TUI shows the earlier turn of the same conversation (not a summary, not a fresh session)
    wait_for(lambda: "2+2 is 4." in rig.pane(new), 90, lambda: rig.pane(new))
    resumed = rig.context.state.session(new)
    assert resumed is not None
    assert resumed.claude_session_id == session.claude_session_id
    time.sleep(3)
    # the earlier turns are not posted again as output of the new session
    assert [body for body in records(rig, new, "session.output") if "2+2 is 4." in body["text"]] == []
    stop(rig, new)
    assert states(rig.context, new)[-1] == "stopped"
