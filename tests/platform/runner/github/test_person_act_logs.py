"""`github.person_act` signed by an agent, while this device cannot read its logs anew (ADR-4749, C1): a hub that is not
reached refused nothing, so the act never ends as a refusal of the agent. Without a database: `_of_agent` alone."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import person_act


class Service:
    """The part of the request service `_of_agent` uses: one refresh, which ran through or not."""

    def __init__(self, complete: bool) -> None:
        self.complete = complete
        self.refresh_complete = True
        self.refreshes = 0

    async def refresh(self) -> None:
        self.refreshes += 1
        self.refresh_complete = self.complete


def asked(monkeypatch: pytest.MonkeyPatch, *, complete: bool, full_after: bool = False) -> tuple[Any, Service]:
    """The outcome of `_of_agent` for an agent no log names `full` before the refresh, and the service it asked."""
    service = Service(complete)
    monkeypatch.setattr(person_act, "_full", lambda _flow: full_after and service.refreshes > 0)
    flow = SimpleNamespace(body={"approval": None}, service=service)
    try:
        return asyncio.run(person_act._of_agent(flow)), service  # type: ignore[arg-type]
    except person_act.Ended as ended:
        return ended.outcome, service


def test_logs_that_could_not_be_read_refuse_no_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: `act_invalid`, the answer to an agent without full access, though no log was read."""
    outcome, service = asked(monkeypatch, complete=False)
    assert (outcome, service.refreshes) == (person_act.UNCLEAR, 1)


def test_logs_read_anew_that_name_no_full_access_refuse_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome, service = asked(monkeypatch, complete=True)
    assert (outcome, service.refreshes) == (person_act.INVALID, 1)


@pytest.mark.parametrize("complete", [True, False])
def test_an_access_the_logs_name_after_the_refresh_counts(monkeypatch: pytest.MonkeyPatch, complete: bool) -> None:
    """Also after a refresh that did not run through: what the verified logs hold is proven."""
    outcome, service = asked(monkeypatch, complete=complete, full_after=True)
    assert (outcome, service.refreshes) == ({"approval": None}, 1)
