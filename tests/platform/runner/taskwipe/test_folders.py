"""U-RUN-folders (ADR-776 section 4): the folder key of a session in the guest of its workgroup VM is derived from the
task's key, sent only to a guest that encrypts session folders, with every start and resume (`session_request`), and
ends with the task's key."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime
from typing import Any

import pytest

from agent_runner import taskkeys
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features
from agent_runner.taskwipe import folders, session_request

TASK = "01930060-0000-7000-8000-000000000001"
SESSION = "01930060-0000-7000-8000-000000000002"
OTHER = "01930060-0000-7000-8000-000000000003"


def session(vm_id: str | None = "vm-00000001", session_id: str = SESSION) -> LocalSession:
    return LocalSession(
        id=session_id,
        task_id=TASK,
        org_id="01930060-0000-7000-8000-000000000004",
        wg_id="01930060-0000-7000-8000-000000000005",
        vm_id=vm_id,
        parent_id=None,
        depth=0,
        state="working",
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=None,
        created_at=datetime(2026, 12, 9, tzinfo=UTC),
        ready_at=None,
        ended_at=None,
    )


@pytest.fixture
def guests(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Whether the guest of each VM has `GUEST-FSCRYPT`."""
    known: dict[str, bool] = {}

    async def current_guest(_db: Any, vm_id: str | None, feature: Any) -> bool:
        assert feature == guest_features.FSCRYPT
        return known.get(str(vm_id), False)

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    return known


def test_a_folder_key_is_64_bytes_of_the_task_key_and_the_session() -> None:
    key = bytes(range(32))
    first = folders.session_key(key, SESSION)
    assert len(first) == folders.KEY_BYTES == 64
    assert folders.session_key(key, SESSION) == first
    assert folders.session_key(key, OTHER) != first
    assert folders.session_key(bytes(32), SESSION) != first


def test_only_a_guest_that_encrypts_session_folders_gets_the_key(guests: dict[str, bool]) -> None:
    assert asyncio.run(folders.folder_key(None, session(vm_id=None))) is None
    assert asyncio.run(folders.folder_key(None, session())) is None  # an older guest: no key, the folder as before
    guests["vm-00000001"] = True
    text = asyncio.run(folders.folder_key(None, session()))
    assert text is not None
    task_key = taskkeys.current().key(TASK, create=False)
    assert task_key is not None  # made on its first use
    assert base64.urlsafe_b64decode(text + "==") == folders.session_key(task_key, SESSION)


def test_every_start_and_resume_carries_the_key(guests: dict[str, bool]) -> None:
    [amender] = session_request.AMENDERS
    assert amender.on_resume  # also a resume on the session's own VM, after a restart of the VM
    context = type("Context", (), {"pool": None})()
    request: dict[str, Any] = {}

    async def amend() -> None:
        await amender.amend(context, session(), request)

    asyncio.run(amend())
    assert request == {}
    guests["vm-00000001"] = True
    asyncio.run(amend())
    assert set(request) == {"fs_key"}
    assert len(request["fs_key"]) == 86


def test_the_wipe_s_destruction_of_the_task_key_ends_the_folder_key(guests: dict[str, bool]) -> None:
    guests["vm-00000001"] = True
    before = asyncio.run(folders.folder_key(None, session()))
    assert taskkeys.current().destroy(TASK)
    after = asyncio.run(folders.folder_key(None, session()))  # the task's next key: another folder key
    assert after is not None
    assert after != before
