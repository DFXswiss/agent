"""U-HUB-models (KONZEPT E-73, ADR-818 section 2): the order between the access kinds moved from the runner to the
hub **unchanged**. The proof is a frozen table: `walk-vectors.json` holds what the runner's walk of the base commit
(`agent_runner.model.access.walk` and `resolve`, removed by ADR-818) answered for every case of a grid - preference,
the state of each access, the crossing rules, the catalog of a required model, the release times, the hosted
orchestrator - and the hub's walk (`agent_hub.models.access.walk`, `pooled`, `order_of`) must answer every case the
same: which access is found, which are skipped with which release time and in which order, whether the choice of a
DFX access is offered, and what a main session and a subagent get, with credit and without.

`walk_vectors.py` generated the table from the base's sources and says how to do it again; it cannot run on this
branch, where the runner's walk no longer exists.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_hub.models import access
from agent_hub.models.access import Outcome, Settings, Step

from . import walk_vectors
from .walk_vectors import BASE_COMMIT, OWN_AT, PLATFORM_AT, POOL_AT, RECHECK_AT, SERVED, SITUATIONS

VECTORS = Path(__file__).with_name("walk-vectors.json")


def at(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def look_of(case: dict[str, str]) -> access.Look:
    """The access of each step as the hub's readers would describe the case."""
    until = {
        "subscription": OWN_AT[case["times"]],
        "api_key": RECHECK_AT,
        access.OPERATOR: POOL_AT,
        "platform": PLATFORM_AT,
    }
    states = {
        "subscription": case["subscription"],
        "api_key": case["api_key"],
        access.OPERATOR: case["operator"],
        "platform": case["platform"],
    }

    def look(step: str) -> Step:
        state = states[step]
        when = {access.USED_UP: until[step], access.UNUSABLE: RECHECK_AT}.get(state)
        source = access.SHARED if step == access.OPERATOR else None
        # a DFX access is offered while it would serve now (the runner's `_offered`)
        offered = step in access.DFX_STEPS and state == access.FREE
        return Step(state, source, None, None if when is None else at(when), offered)

    return look


def outcome(case: dict[str, str]) -> Outcome:
    served = SERVED[case["serves"]]

    def serves(step: str) -> bool:
        return access.KIND_OF[step] in served

    look = look_of(case)
    if case["hosted"] == "1":
        return access.pooled(serves, look)
    settings = Settings(
        own_to_dfx=case["crossing"] == "setting",
        operator_to_platform=case["otp"] == "1",
        consent=case["crossing"] == "consent",
    )
    return access.walk(case["pref"], settings, serves, look, duplicate=case["duplicate"] == "1")


def label(kind: str | None, source: str | None) -> str:
    """The runner's name of an ordered access: the organization's subscriptions are its step `operator`."""
    assert kind is not None
    return access.OPERATOR if kind == "subscription" and source != access.OWN else kind


def walked(case: dict[str, str], out: Outcome) -> str:
    if case["pref"] not in access.PREFERENCES:
        return "refused"  # the runner refused an unknown preference before its walk; the hub walks no step for it
    if out.found is not None:
        return f"found={out.found[0]}"
    releases = [f"{int(when.timestamp())}:{'-' if held is None else step}" for when, step, held in out.releases]
    return f"releases={','.join(releases)};choice={int(out.choice)}"


def ordered(out: Outcome, depth: int, credit_exhausted: bool) -> str:
    order = access.order_of(out, depth=depth, credit_exhausted=credit_exhausted)
    if order.kind is None:
        return f"!{order.reason}"
    found = label(order.kind, order.source)
    if order.wait_until is None:
        return found
    return f"{found}@{int(order.wait_until.timestamp())}+{int(order.dfx_choice)}"


def hub_answer(text: str) -> str:
    case = walk_vectors.read(text)
    out = outcome(case)
    orders = [ordered(out, depth, exhausted) for depth, exhausted in SITUATIONS]
    return walk_vectors.answer_of(walked(case, out), orders)


def frozen() -> dict[str, str]:
    """Case -> the answer of the former runner walk."""
    document = json.loads(VECTORS.read_text(encoding="utf-8"))
    assert document["base_commit"] == BASE_COMMIT
    assert document["generator"] == walk_vectors.GENERATOR
    return {case: answer for answer, listed in document["answers"].items() for case in listed}


def _refused(case: str) -> bool:
    """A case whose own subscription its provider refused (the state `r`)."""
    return case.split(":")[1][0] == "r"


def test_the_hub_walks_the_kinds_as_the_runner_did() -> None:
    """Every case but a refused own subscription: ADR-818 amendment 2026-12-16 departs from the runner's walk for that
    one state (next test)."""
    expected = {case: answer for case, answer in frozen().items() if not _refused(case)}
    differing = {case: (hub_answer(case), answer) for case, answer in expected.items() if hub_answer(case) != answer}
    assert differing == {}


def test_a_refused_own_subscription_departs_from_the_runner_walk() -> None:
    """ADR-818 amendment 2026-12-16: the runner's walk answered a refused own subscription like a free one, so the
    review children of the incident of 2026-12-16 were placed on it. The hub's walk never finds it and never waits on
    it, for a main session or a child, and answers the rest of the case as the runner did with the own subscription
    out of the way: like a missing record it bars no free subscription of the organization and no DFX access."""
    refused = [case for case in frozen() if _refused(case)]
    assert len(refused) > 1000
    for case in refused:
        walked, orders = hub_answer(case).split(" -> ")
        assert walked != "found=subscription", case
        assert ":subscription" not in walked, case
        assert "subscription@" not in orders, case
        assert orders.split("/")[0] != "subscription", case
    # where the runner found the free own subscription and another access would serve, the hub takes that one
    assert hub_answer("auto:rfff:s10:all:o0").startswith("found=api_key ")
    assert hub_answer("auto:rmff:s10:all:o0").startswith("found=operator ")
    # without the crossing setting as well (the owner's order of 2026-12-16): the refused record bars no free
    # subscription of the organization - but it opens no paid DFX access without the setting or the consent
    assert hub_answer("auto:rmff:n10:all:o0").startswith("found=operator ")
    assert hub_answer("auto:rmmf:n10:all:o0") == f"releases=;choice=1 -> !{access.UNAVAILABLE}"
    assert hub_answer("auto:rmmf:s10:all:o0").startswith("found=platform ")
    assert hub_answer("auto:rmmf:c10:all:o0").startswith("found=platform ")
    # with the setting or the consent it answers every case as the same case with the own subscription missing
    for case in refused:
        missing = case.replace(":r", ":m", 1)
        rules = missing.split(":")[2]
        if rules[2] == "0" and rules[0] in "sc":  # a missing record is never a duplicate one
            assert hub_answer(case) == hub_answer(missing), case
    # and without them never found on DFX access - unless the own subscription is one of the organization's
    # (`duplicate`, HOT-39), which the walk skips before it reads it, as it did before this amendment
    for case in refused:
        rules = case.split(":")[2]
        if rules[0] == "n" and rules[2] == "0":
            assert not hub_answer(case).startswith("found=platform "), case


def test_the_table_holds_the_whole_grid_and_every_kind_of_answer() -> None:
    expected = frozen()
    listed = walk_vectors.cases()
    assert len(listed) == len(set(listed)) > 7000
    assert set(expected) == set(listed), "the grid changed: generate walk-vectors.json again (walk_vectors.py)"
    assert all(walk_vectors.text_of(walk_vectors.read(case)) == case for case in listed)
    answers = set(expected.values())
    # the table is no empty proof: every step is found and waited on, a record that does not open is skipped, the
    # choice is offered and withheld without credit, a subagent fails where a main session waits
    for step in ("subscription", "api_key", access.OPERATOR, "platform"):
        assert any(answer.startswith(f"found={step} ") for answer in answers)
    for step in ("subscription", access.OPERATOR, "platform"):
        assert any(f" -> {step}@" in answer for answer in answers)
    assert any(":-" in answer for answer in answers)
    assert any("+1/" in answer and "+0/" in answer for answer in answers)
    assert any(answer.endswith(f"/!{access.QUOTA}/!{access.QUOTA}") for answer in answers)
    assert any(answer == f"refused -> !{access.UNAVAILABLE}" for answer in answers)
    # an own subscription its provider refused: the runner blocked token files only, so its walk answered every such
    # case as the same case with a free own subscription - and `hub_answer` gives the hub's walk the state `refused`,
    # which it answers otherwise (`test_a_refused_own_subscription_departs_from_the_runner_walk`)
    refused = [case for case in listed if _refused(case)]
    free = [case for case in listed if case.split(":")[1][0] == "f" and case.endswith("0")]  # without the hosted ones
    assert len(refused) == len(free) > 1000
    assert all(expected[case] == expected[case.replace(":r", ":f", 1)] for case in refused)
    assert look_of(walk_vectors.read(refused[0]))("subscription") == Step(access.REFUSED)
    hosted = {expected[case] for case in listed if case.endswith("1")}
    assert {answer.split(" ")[0] for answer in hosted} == {
        "found=operator",
        "releases=;choice=0",
        "releases=200:operator;choice=0",
    }


def test_the_generator_runs_only_on_the_base_sources() -> None:
    """On this branch the runner's walk is gone: the generator says which commit it needs instead of writing a table
    from other code."""
    with pytest.raises(SystemExit, match=BASE_COMMIT):
        walk_vectors.main()
