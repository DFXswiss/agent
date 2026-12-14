"""What the direct message tests against the real hub share (`test_messages_realhub.py`,
`test_messages_answers_realhub.py`): an organization of three members, and a hook through which every hub call of an
account passes, so a test can change the real hub's answers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_platform.account import Account

from .support import RealHub, pair, person, run_ok

Call = Callable[..., dict[str, Any]]


def answering(monkeypatch: pytest.MonkeyPatch, change: Callable[[str, str, Call, Account, Any], Any]) -> None:
    """Every hub call of an account goes through `change(method, path, real_call, account, body)`."""
    real_call = Account.call

    def call(self: Account, method: str, path: str, body: object | None = None) -> dict[str, Any]:
        result: dict[str, Any] = change(method, path, lambda: real_call(self, method, path, body), self, body)
        return result

    monkeypatch.setattr(Account, "call", call)


def three_members(real: RealHub) -> tuple[Any, Any, Any, str]:
    """Ada, Bob and Carol, each paired, and the organization Acme Ada created and the other two joined."""
    ada, bob, carol = person(real, "Ada"), person(real, "Bob"), person(real, "Carol")
    for who in (ada, bob, carol):
        pair(real, who)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    for who, name in ((bob, "Bob"), (carol, "Carol")):
        invited = run_ok(ada.tool, "org", "invite", "--org", org)
        run_ok(who.tool, "org", "join", "--display-name", name, stdin=invited["invite_link"])
    return ada, bob, carol, org
