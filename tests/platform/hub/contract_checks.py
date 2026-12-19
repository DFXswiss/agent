"""When the test client's contract checks run (`tests/platform/hub/conftest.py`, `check_contract_request` and
`check_contract_response`): inside the call, or held back by `contracts_after` until the end of its block.

A module of its own, imported by its full name: pytest imports `tests/platform/hub/conftest.py` as the module
`conftest` (its directory is no package), while tests import it as `tests.platform.hub.conftest`, so a switch kept in
the conftest would exist twice and the hub's client would never see the block a test opened."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_HELD: ContextVar[list[Callable[[], None]] | None] = ContextVar("contracts_after", default=None)
"""The contract checks `contracts_after` holds back until its block ends; None outside such a block."""


@contextmanager
def contracts_after() -> Iterator[None]:
    """The client's contract checks of the requests and answers of the block run in full when the block ends, in their
    order, instead of inside the call.

    For timed calls (ADR-1191 section 2): the measure is the hub's, from the request it receives to the last byte of its
    answer; the client's check of a JSON schema is no part of it. Inside the call the check of an answer fell into the
    timed call only the first time its text was seen (`Contracts.validate_text` checks each text once), so the first of
    identical calls carried the client's work that the others skipped. A timed call ends inside the block, before its
    checks run; every check still runs, and a failing one fails the test there. A block left by an exception runs none
    of them: the exception already fails the test."""
    held: list[Callable[[], None]] = []
    token = _HELD.set(held)
    try:
        yield
    finally:
        _HELD.reset(token)
    for check in held:
        check()


def held(check: Callable[[], None]) -> bool:
    """Hold `check` back for the end of the open `contracts_after` block; False outside one."""
    found = _HELD.get()
    if found is None:
        return False
    found.append(check)
    return True
