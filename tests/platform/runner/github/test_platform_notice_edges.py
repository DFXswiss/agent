"""U-RUN-github ADR-1316 P9a: the edges of what moved out of the branch keeper - the hand-over of a merge obligation's
instruction (`contexts.obligations.notify`, the keeper's `notify` before) and the identity of the background reads
(`github.stand_in.client_data`, the keeper's `_client_data` before); the paths through a real session are
`tests/platform/runner/prompts/test_platform_turns.py` and the watch's tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.billing import pause as credit
from agent_runner.contexts import obligations
from agent_runner.credentials import acting
from agent_runner.github import identity, stand_in
from agent_runner.guestlink.errors import GuestUnreachable
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed
from agent_runner.prompts import queue, speaker
from agent_runner.prompts.resume import RESUMED
from agent_runner.sessions import records
from agent_runner.sync.http import HubTransportError

SID = "01930005-0000-7000-8000-0000000000aa"


@dataclass
class Env:
    lines: list[str] = field(default_factory=list)
    context: Any = field(default_factory=SimpleNamespace)
    storage_key: bytes = b"k" * 32
    desired: dict[str, Any] = field(default_factory=dict)

    def log(self, text: str) -> None:
        self.lines.append(text)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield None

    @asynccontextmanager
    async def _guest(self) -> AsyncIterator[str]:
        yield "guest"

    async def client(self, _row: Any) -> Any:
        return self._guest()


@dataclass
class Deliverer:
    env: Env = field(default_factory=Env)
    wanted: set[str] = field(default_factory=set)
    answer: str = RESUMED
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def lock(self, session_id: str) -> asyncio.Lock:
        return self.locks.setdefault(session_id, asyncio.Lock())

    @property
    def resumer(self) -> Deliverer:
        return self

    async def wake(self, _session: Any, *, reason: str) -> str:
        assert reason == records.PLATFORM_WAKE
        return self.answer


def faked(monkeypatch: pytest.MonkeyPatch, *, state: str = "idle", registered: list[str]) -> None:
    session = SimpleNamespace(id=SID, task_id="t", state=state)

    async def get(_conn: Any, _sid: str) -> Any:
        return session

    async def nothing(*_args: Any, **_kwargs: Any) -> Any:
        return []

    async def no(*_args: Any) -> bool:
        return False

    async def running(_env: Any, _session: Any) -> Any:
        return SimpleNamespace(id="vm-1")

    async def register(_env: Any, guest: Any, **kwargs: Any) -> None:
        if not registered and kwargs["text"] == "refused":
            raise GuestUnreachable("down")
        registered.append(f"{guest} {kwargs['prompt_id']} {kwargs['line'] == obligations.LINE}")

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(queue, "open_rows", nothing)
    monkeypatch.setattr(queue, "unrouted_recent", no)
    monkeypatch.setattr(queue, "continuation_due", no)
    monkeypatch.setattr(credit, "deferred", lambda _env, _session: False)
    monkeypatch.setattr("agent_runner.contexts.obligations.vm_running", running)
    monkeypatch.setattr(acting, "continue_turn", nothing)
    monkeypatch.setattr(speaker, "register", register)


def test_the_instruction_is_handed_with_the_obligation_line(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: list[str] = []
    faked(monkeypatch, state="suspended", registered=registered)
    deliverer = Deliverer()
    assert asyncio.run(obligations.notify(deliverer, SID, "p-1", "Run the reviews.")) is True
    assert registered == ["guest p-1 True"]


@pytest.mark.parametrize("case", ["wanted", "not_resumed", "working", "refused", "before_the_lock", "in_the_lock"])
def test_the_instruction_gives_way(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """A person's prompt that waits (also one that arrives just before or inside the lock), a suspended session that
    does not come up, a session in a turn and one whose refused turn the platform still continues: nothing is handed,
    a later round tries again."""
    registered: list[str] = []
    faked(monkeypatch, state="working" if case == "working" else "suspended", registered=registered)
    deliverer = Deliverer(answer="not_resumed" if case == "not_resumed" else RESUMED)
    if case == "wanted":
        deliverer.wanted.add(SID)

    async def due(*_args: Any) -> bool:
        return True

    if case == "refused":
        monkeypatch.setattr(queue, "continuation_due", due)
    calls: list[int] = []

    async def waits(found: Any, session_id: str) -> bool:
        """The reads of `_waits`: free in `_vm`; a delivery queues for the lock while the second read runs
        (`before_the_lock`), or a person's prompt is there once the lock is held (`in_the_lock`)."""
        calls.append(1)
        if case == "before_the_lock" and len(calls) == 2:
            found.wanted.add(session_id)
        return case == "in_the_lock" and len(calls) == 3

    if case in ("before_the_lock", "in_the_lock"):
        monkeypatch.setattr(obligations, "_waits", waits)
    assert asyncio.run(obligations.notify(deliverer, SID, "p-1", "Run the reviews.")) is False
    assert registered == []
    assert len(calls) == {"before_the_lock": 2, "in_the_lock": 3}.get(case, 0)


def test_a_guest_that_cannot_take_it_is_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    registered: list[str] = []
    faked(monkeypatch, registered=registered)
    deliverer = Deliverer()
    assert asyncio.run(obligations.notify(deliverer, SID, "p-1", "refused")) is False
    assert deliverer.env.lines == [f"runner.contexts obligation_notice_failed session_id={SID} code=guest_unreachable"]


@pytest.mark.parametrize("failure", [CheckFailed("identity_unavailable"), HubTransportError("down"), None])
def test_an_identity_that_does_not_resolve_skips_the_read(
    monkeypatch: pytest.MonkeyPatch, failure: Exception | None
) -> None:
    """`stand_in.client_data`: a resolution that fails or finds no identity is `Skip("identity")`; one that resolves
    answers the stand-in for the task owner, the identity's data and the workgroup's settings."""
    settings = SimpleNamespace(protected_branches=[])

    async def load(*_args: Any) -> Any:
        return settings

    async def resolve(request: Any) -> Any:
        assert (request.operation.owner_id, request.operation.id) == ("owner", stand_in.NIL)
        if isinstance(failure, Exception):
            raise failure
        return None

    monkeypatch.setattr(workgroup_settings, "load", load)
    monkeypatch.setattr(identity, "resolve", resolve)
    session = SimpleNamespace(id=SID, wg_id="wg", task_id="t")
    with pytest.raises(stand_in.Skip, match="identity"):
        asyncio.run(stand_in.client_data(Env(), session, "owner"))  # type: ignore[arg-type]

    async def resolved(_request: Any) -> Any:
        return SimpleNamespace(data=lambda: {"github_identity": "i"})

    monkeypatch.setattr(identity, "resolve", resolved)
    operation, data, found = asyncio.run(stand_in.client_data(Env(), session, "owner"))  # type: ignore[arg-type]
    assert (operation.type, operation.task_id, operation.session_id, data) == (
        stand_in.STAND_IN_TYPE,
        "t",
        SID,
        {"github_identity": "i"},
    )
    assert found is cast(Any, settings)
