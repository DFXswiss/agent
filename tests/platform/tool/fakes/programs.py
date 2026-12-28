"""The login of each agent program as the tool sends and shows it (the owner's order of 2026-12-27: one login for both):
the same commands and options, so a test runs once per program (`BOTH`) and names here what differs - the option that
chooses the program, the request kind, the page's step and the command that follows it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from ..hubfake import HubFake, Json
from .subscriptions import KIND, PROGRAM_KIND, state_of


@dataclass(frozen=True)
class Program:
    kind: str
    request: str
    flag: tuple[str, ...]
    authorize: Json
    written_first: bool
    """The record is written before the login (the first program's, with its mailbox and use)."""

    def root(self, record_id: str, *, mode: str = "manual", side: bool = True, **fields: Any) -> Json:
        """The sealed root of a login, `side`: to a device that takes the options."""
        named: Json = {"subscription_id": record_id, **fields}
        if self.kind == PROGRAM_KIND:
            named["kind"] = PROGRAM_KIND
        if side or self.kind == KIND:
            named["mode"] = mode
        if side:
            named["extended"] = True
        return named

    def follow(self, request_id: str) -> str:
        """The command `next` of `authorize` names: the first program's code goes back, the second one's does not."""
        end = "--code" if self.kind == KIND else "--wait 120"
        return f"agent-platform subscriptions login --request {request_id} {end}"

    def entry(self, **fields: Any) -> Json:
        """An entry of `add-many`."""
        return {**fields, "program": True} if self.kind == PROGRAM_KIND else fields


FIRST = Program(
    KIND, "claude.login", (), {"step": "authorize", "url": "https://claude.ai/oauth/authorize?x=1"}, written_first=True
)
SECOND = Program(
    PROGRAM_KIND,
    "program.login",
    ("--program",),
    {"step": "authorize", "url": "https://auth.example.com/codex/device", "user_code": "ABCD-1234"},
    written_first=False,
)
BOTH = pytest.mark.parametrize("program", [FIRST, SECOND], ids=["first", "second"])


def runs_both(hub: HubFake, device: str, *, side: bool = True) -> None:
    """The device runs the logins of both programs, with `side` with every option; the hub has `multi_agent` on."""
    hub.features = {**(hub.features or {}), "multi_agent": True}
    state_of(hub).programs.add(device)
    if side:
        state_of(hub).parallel.add(device)
        state_of(hub).options.add(device)
