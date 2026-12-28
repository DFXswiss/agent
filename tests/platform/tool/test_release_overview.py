"""`agent-platform release overview` (ADR-1821 section 12, `agent_platform.release_overview`) as its user runs it
against the hub double: what the hub holds of the release and its one reason `lock`, in the hub's own words."""

from __future__ import annotations

import pytest

from .conftest import Tool
from .fakes.deploy import state_of
from .hubfake import HubFake, Json, User
from .seeding import default_wg

PULL = 1801
OVERVIEW: Json = {
    "pull": PULL,
    "head": "b" * 40,
    "base": "a" * 40,
    "read_at": "2026-12-24T09:00:00.000Z",
    "pulls": [{"number": 1800, "title": "A change"}],
    "pulls_total": 1,
    "migrations": [{"series": "hub", "names": ["20261224111936_release_page"]}, {"series": "runner", "names": []}],
    "switches": ["merge_requests"],
    "checks": [{"name": "platform / unit", "state": "failed", "run": 7}],
    "checks_state": "red",
    "open": ["platform / unit"],
    "exception": {"reason": "exception_not_admin", "checks": []},
    "lock": "checks_red",
}


def test_the_overview_is_the_hubs_answer(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    state_of(hub).overviews[(wg, PULL)] = OVERVIEW
    code, answer = tool.run("release", "overview", f"--wg={wg}", f"--pull={PULL}")
    assert (code, {name: answer[name] for name in OVERVIEW}) == (0, OVERVIEW)
    assert state_of(hub).queries[-1] == ("overview", {"repo": "DFXswiss/agent", "number": str(PULL)})


def test_the_persons_own_act_is_shown_and_null_from_an_older_hub(tool: Tool, hub: HubFake, account: User) -> None:
    """Red without the change: `response_invalid` for every overview of a hub that answers `own` (ADR-3726)."""
    wg = default_wg(hub, account)
    right = {"account_id": 101, "role": "admin", "read_at": "2026-12-28T12:30:00.000Z", "reason": None}
    own: Json = {"act": "merge", "refusal": None, "conditions": ["checks_red"], "right": right}
    for answered, shown in (({**OVERVIEW, "own": own}, own), (OVERVIEW, None)):
        state_of(hub).overviews[(wg, PULL)] = answered
        code, answer = tool.run("release", "overview", f"--wg={wg}", f"--pull={PULL}")
        assert (code, answer["own"]) == (0, shown)


def test_an_unknown_pull_request_and_a_wrong_number(tool: Tool, hub: HubFake, account: User) -> None:
    wg = default_wg(hub, account)
    code, refused = tool.run("release", "overview", f"--wg={wg}", f"--pull={PULL}")
    assert (code != 0, refused["hub_error"]) == (True, "not_found")
    assert tool.run("release", "overview", f"--wg={wg}", "--pull=0")[1]["reason"] == "pull"


@pytest.mark.parametrize(
    "change",
    [{"pull": PULL + 1}, {"more": 1}, {"read_at": None}, {"pulls": None}],
    ids=["pull", "more", "read", "part"],
)
def test_an_answer_out_of_form_is_not_shown(tool: Tool, hub: HubFake, account: User, change: Json) -> None:
    wg = default_wg(hub, account)
    state_of(hub).overviews[(wg, PULL)] = {**OVERVIEW, **change}
    assert tool.run("release", "overview", f"--wg={wg}", f"--pull={PULL}")[1]["reason"] == "response_invalid"
