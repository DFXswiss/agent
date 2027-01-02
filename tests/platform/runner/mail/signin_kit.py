"""The handler's view of one sign-in in phases (`agent_runner.requests.service.Flow`) for the suites of the device
requests `mailbox.signin` and `telegram.signin`: the root's body, its sender, follow-ups handed in by the test, every
answer checked against the kind's response contract, and the journal the handler writes."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent_guest.schema import SchemaSet
from agent_runner.crypto.ids import uuid7
from agent_runner.requests.service import RequestClosed

SCHEMAS = SchemaSet(Path(__file__).resolve().parents[4] / "contracts")
OWNER = "0190f000-0000-7000-8000-0000000000a1"
AGENT = "0190f000-0000-7000-8000-0000000000a2"
"""The owner's agent, which signed the root."""
OTHER = "0190f000-0000-7000-8000-0000000000a3"
"""Another principal of the same owner, whose follow-up the service routes to the flow as well."""


class Flow:
    """One root request of `kind` and what its handler did with it."""

    def __init__(
        self, kind: str, body: dict[str, Any], *, lifetime: float = 900.0, session_agent: bool = False
    ) -> None:
        self.kind = kind
        self.id = uuid7()
        self.user = OWNER
        self.requester = AGENT
        self.body = body
        self.session_agent = session_agent
        self.context = SimpleNamespace(log=io.StringIO())
        self.lifetime = lifetime
        self.follow_ups: asyncio.Queue[Any] = asyncio.Queue()
        self.answers: list[tuple[dict[str, Any], bool, str | None]] = []
        """Every answer: its body, whether it is final, and the follow-up it answers (None: the root)."""
        self.confirmed: list[str | None] = []
        self.closed = False
        """The hub no longer serves the request: `confirm` raises as `RequestService.confirm` does."""
        self.arrived = asyncio.Event()

    def remaining(self) -> float:
        return self.lifetime

    async def respond(self, body: dict[str, Any], *, final: bool = False, to: Any = None) -> None:
        assert SCHEMAS.errors(f"requests/{self.kind}.response.json", body) == [], body
        self.answers.append((dict(body), final, None if to is None else to.request.id))
        self.arrived.set()

    async def confirm(self, *, to: Any = None) -> None:
        self.confirmed.append(None if to is None else to.request.id)
        if self.closed:
            raise RequestClosed("not_found")

    async def wait_follow_up(self, seconds: float) -> Any:
        try:
            return await asyncio.wait_for(self.follow_ups.get(), timeout=max(seconds, 0.0))
        except TimeoutError:
            return None

    def follow(self, body: dict[str, Any], *, sender: str = AGENT) -> str:
        """Hand a follow-up in as the service does; its ID."""
        request = SimpleNamespace(id=uuid7(), user=sender, body=body)
        self.follow_ups.put_nowait(SimpleNamespace(request=request))
        return str(request.id)

    async def answered(self, count: int) -> dict[str, Any]:
        """The body of answer number `count`, once the handler gave it."""
        async with asyncio.timeout(30):
            while len(self.answers) < count:
                self.arrived.clear()
                await self.arrived.wait()
        return self.answers[count - 1][0]

    def journal(self) -> str:
        return str(self.context.log.getvalue())
