"""U-RUN-sessions (ADR-776 section 4): the runner opens a guest journal record sealed under the session's journal key,
which it derives from the task's key (`agent_runner.sessions.sealed`); what does not open is refused."""

from __future__ import annotations

import asyncio
import json
import secrets
from types import SimpleNamespace
from typing import Any

import pytest

from agent_guest import journalseal
from agent_runner.guestlink.client import JournalRecord
from agent_runner.sessions import records as session_records
from agent_runner.sessions import sealed
from agent_runner.taskwipe import folders

SESSION = "01a1ee56-5e00-7003-8f1b-340691d99f03"
TASK = "01a1ee56-5e00-7003-8f1b-340691d99f04"
TASK_KEY = secrets.token_bytes(32)
BODY = {"state": "working", "at": "2026-12-10T10:00:00.000Z"}


def record(body: Any, kind: str = "session.state", session_id: str | None = SESSION) -> JournalRecord:
    return JournalRecord(seq=1, ts="2026-12-10T10:00:00.000Z", session_id=session_id, kind=kind, body=body)


def sealed_body(plaintext: bytes, kind: str = "session.state", task_key: bytes = TASK_KEY) -> dict[str, str]:
    key = journalseal.journal_key(folders.session_key(task_key, SESSION))
    return journalseal.envelope(journalseal.seal(key, SESSION, kind, plaintext))


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    known: dict[str, Any] = {"sessions": {SESSION: SimpleNamespace(id=SESSION, task_id=TASK)}, "keys": {TASK: TASK_KEY}}

    async def get(_conn: Any, sid: str) -> Any:
        return known["sessions"].get(sid)

    async def task_key(task_id: str, *, create: bool = True) -> bytes | None:
        assert create is False  # opening never makes a key
        found: bytes | None = known["keys"].get(task_id)
        return found

    monkeypatch.setattr(session_records, "get", get)
    monkeypatch.setattr(sealed, "task_key", task_key)
    return known


def opened(found: JournalRecord, session: Any = None) -> JournalRecord:
    return asyncio.run(sealed.opened(None, found, session))  # type: ignore[arg-type]


def test_a_sealed_record_is_opened_with_the_key_of_its_task(store: dict[str, Any]) -> None:
    plain = record(BODY)
    assert opened(plain) is plain  # not sealed: as it is
    found = opened(record(sealed_body(json.dumps(BODY).encode())))
    assert (found.body, found.kind, found.seq) == (BODY, "session.state", 1)
    given = SimpleNamespace(id=SESSION, task_id=TASK)
    assert opened(record(sealed_body(json.dumps(BODY).encode())), given).body == BODY  # the lane's session


@pytest.mark.parametrize(
    "case",
    [
        "no-session",
        "unknown-session",
        "foreign-session",
        "no-key",
        "other-kind",
        "destroyed-key",
        "not-json",
        "not-object",
    ],
)
def test_a_sealed_record_that_does_not_open_is_refused(store: dict[str, Any], case: str) -> None:
    body = sealed_body(json.dumps(BODY).encode())
    given = None
    found = record(body)
    if case == "no-session":
        found = record(body, session_id=None)
    elif case == "unknown-session":
        found = record(body, session_id="01a1ee56-5e00-7003-8f1b-340691d99f98")
    elif case == "foreign-session":
        given = SimpleNamespace(id="01a1ee56-5e00-7003-8f1b-340691d99f99", task_id=TASK)
    elif case == "no-key":
        store["keys"].clear()  # the task was wiped: its key is gone
    elif case == "other-kind":
        found = record(sealed_body(json.dumps(BODY).encode(), kind="session.output"))
    elif case == "destroyed-key":
        found = record(sealed_body(json.dumps(BODY).encode(), task_key=secrets.token_bytes(32)))
    elif case == "not-json":
        found = record(sealed_body(b"\xff\xfe"))
    else:
        found = record(sealed_body(b"[1]"))
    with pytest.raises(sealed.SealedRecordInvalid):
        opened(found, given)
    assert issubclass(sealed.SealedRecordInvalid, ValueError)  # the journal loop skips it with its fact line
