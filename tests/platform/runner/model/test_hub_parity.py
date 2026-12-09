"""U-RUN-model and U-HUB-models (KONZEPT E-69, ADR-818 section 2): the order between the access kinds and the crossing
rules moved from the runner into the hub unchanged. A parity table: the runner's walk (`agent_runner.model.access.walk`,
as a probe, on the real store, credential records, pool files and limits) and the hub's walk
(`agent_hub.models.access.walk` with `order_of`) get the same inputs - the owner's preference, the crossing settings and
the task's consent, a duplicate own subscription, which accesses exist and which are used up until when - and must
name the same access, the same wait (release time and DFX choice) and the same access a waiting main session starts
on."""

from __future__ import annotations

import asyncio
import itertools
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_hub.models import access as hub
from agent_runner.model import access, limits
from agent_runner.model.limits import EXHAUSTED, Limit

from ..sessions.kit import desired
from .fallback_kit import AT, HOUR, T0, FKit, entry, fallback_kit, state
from .kit import ALICE, api_key_body, model_env, store_record
from .test_operator import pool_dir

OWN = limits.own_key(ALICE)
OWN_UNTIL = AT + 3 * HOUR
POOL_UNTIL = AT + HOUR
PREFERENCES = ("auto", "subscription", "api_key", "platform")
FLAGS = (
    # own_to_dfx, operator_to_platform, the task's consent
    (False, True, False),
    (True, True, False),
    (False, False, False),
    (False, True, True),
    (True, False, False),
)
Answer = tuple[str | None, tuple[float, bool] | None]
"""The access a session gets or starts waiting on (`subscription`, `api_key`, `operator`, `platform`; None: none) and
its wait (release time, DFX choice; None: it does not wait)."""


async def runner_answer(found: FKit, preference: str, flags: tuple[bool, bool, bool], duplicate: bool) -> Answer:
    own_to_dfx, to_platform, consent = flags
    listed = entry(1, own_to_dfx=own_to_dfx, to_platform=to_platform, consent=consent, model_access_pref=preference)
    found.set_desired(state(listed, subscriptions={"api": 5, "duplicates": [ALICE] if duplicate else []}))
    session = desired(1, model_access_pref=preference)
    env = found.kit.session_env
    walked = await access.walk(env, session, probe=True)
    if walked.found is not None:
        return walked.found.label, None
    wait = walked.wait(env.desired, session.org_id)
    build = walked.earliest()
    return None if build is None else (await build()).label, None if wait is None else (wait.until, wait.choice)


def moment(at: float) -> datetime:
    return datetime.fromtimestamp(at, UTC)


def hub_answer(
    held: tuple[bool, bool, bool],
    used: tuple[bool, bool],
    preference: str,
    flags: tuple[bool, bool, bool],
    duplicate: bool,
) -> Answer:
    (own, api_key, pool), (own_used, pool_used) = held, used
    free_pool = hub.Step(hub.FREE, hub.FILE, "operator:a", offered=True)
    steps = {
        "subscription": hub.Step(hub.USED_UP if own_used else hub.FREE, until=moment(OWN_UNTIL) if own_used else None),
        "api_key": hub.Step(hub.FREE if api_key else hub.MISSING),
        hub.OPERATOR: hub.Step(hub.USED_UP, hub.FILE, "operator:b", moment(POOL_UNTIL)) if pool_used else free_pool,
        "platform": hub.Step(hub.FREE, offered=True),
    }
    if not own:
        steps["subscription"] = hub.Step(hub.MISSING)
    if not pool:
        steps[hub.OPERATOR] = hub.Step(hub.MISSING)
    out = hub.walk(preference, hub.Settings(*flags), lambda _step: True, steps.__getitem__, duplicate=duplicate)
    order = hub.order_of(out, depth=0, credit_exhausted=False)
    label = hub.OPERATOR if order.source == hub.FILE else order.kind
    return label, None if order.wait_until is None else (order.wait_until.timestamp(), order.dfx_choice)


@pytest.mark.parametrize("held", list(itertools.product((True, False), repeat=3)))
def test_the_hub_walks_as_the_runner_does(store_dsn: str, tmp_path: Path, held: tuple[bool, bool, bool]) -> None:
    own, api_key, pool = held
    compared: list[Answer] = []

    async def body(found: FKit) -> None:
        if api_key:
            store_record(found.env, "anthropic_api_key", api_key_body())
        for own_used, pool_used in itertools.product(
            (False, True) if own else (False,), (False, True) if pool else (False,)
        ):
            await limits.release(found.context, [OWN, limits.operator_key("a"), limits.operator_key("b")])
            if own_used:
                await limits.mark(found.context, Limit(OWN, EXHAUSTED, OWN_UNTIL, True, T0))
            if pool_used:
                await limits.mark(found.context, Limit(limits.operator_key("a"), EXHAUSTED, AT + 2 * HOUR, True, T0))
                await limits.mark(found.context, Limit(limits.operator_key("b"), EXHAUSTED, POOL_UNTIL, True, T0))
            for preference, flags, duplicate in itertools.product(PREFERENCES, FLAGS, (False, True)):
                case = (held, (own_used, pool_used), preference, flags, duplicate)
                answer = await runner_answer(found, preference, flags, duplicate)
                assert hub_answer(*case) == answer, case
                compared.append(answer)

    async def main() -> None:
        directory = pool_dir(tmp_path) if pool else None
        async with model_env(store_dsn) as env, fallback_kit(env, directory, own=own) as found:
            await body(found)

    asyncio.run(main())
    assert len(compared) == 40 * (2 if own else 1) * (2 if pool else 1)
    # the table reaches every kind of answer its accesses allow, so the comparison is not empty
    labels = {label for label, _wait in compared}
    assert "platform" in labels
    assert ("subscription" in labels, "api_key" in labels, "operator" in labels) == held
    if own:
        assert any(wait is not None for _label, wait in compared)
