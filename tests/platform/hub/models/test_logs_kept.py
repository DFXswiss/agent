"""U-HUB-models (ADR-775 section 3 as amended on 2026-12-23, KONZEPT E-73, ADR-818): production logs stay with the
permitted provider families in the hub's decision.

Once a task has read production logs - a log query of the task answered or has not finished (`hub.log_query`, the rule
of `logs_read` in the device state) - the hub's decision of a session's model access leaves every access outside the
one closed list (`combinations.LOG_PROVIDERS`: the first program's family `claude` and the second program's family
`openai` on their own kinds) - DFX access - out, whatever the owner's settings allow, offers it as no choice, and with
nothing else left the session gets no access with `model_quota_exhausted`. The order between the kinds moved from the
runner's walk (ADR-818 section 2), and with it this rule. A session pinned to the second program's family keeps its
steps after a read (`test_pinned`, `test_program_limits`, `test_review_child`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_hub.agents import combinations
from agent_hub.models import access
from agent_hub.models.access import FILE, FREE, OPERATOR, USED_UP, Order, Settings, Step
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import LATER, T0, _current, _decide, _log, _session, _settings
from tests.platform.hub.models.test_reported import _report
from tests.platform.hub.orgs.support import new_id


def _walk(
    steps: dict[str, Step],
    preference: str = "auto",
    *,
    logs: bool,
    serves: frozenset[str] | None = None,
    **options: Any,
) -> access.Outcome:
    allowed = frozenset(steps) if serves is None else serves
    return access.walk(preference, Settings(**options), allowed.__contains__, steps.__getitem__, logs=logs)


DFX_ONLY = {
    "subscription": Step(access.MISSING),
    "api_key": Step(access.MISSING),
    OPERATOR: Step(USED_UP, FILE, "operator:a", until=LATER, offered=True),
    "platform": Step(FREE, offered=True),
}


def test_the_one_closed_list_of_permitted_provider_families() -> None:
    """The owner's decision of 2026-12-23: the first and the second program's families alike, each on its own kinds;
    DFX access over OpenRouter, the relayed family and every unknown family stay outside (fail closed)."""
    assert frozenset({"claude", "openai"}) == combinations.LOG_PROVIDERS
    for kind in ("subscription", "api_key"):
        assert combinations.logs_permitted("claude", kind)
        assert combinations.logs_permitted("openai", kind)
        for family in ("openrouter", "google", "unknown", None):
            assert not combinations.logs_permitted(family, kind), family
    for family in ("claude", "openai", "openrouter"):
        assert not combinations.logs_permitted(family, "platform")
    assert not combinations.logs_permitted("openai", "unknown")
    # every family a combination names is judged; only the two of the list are inside
    inside = {item.family for item in combinations.ALLOWED if combinations.logs_permitted(item.family, item.kind)}
    assert inside == {"claude", "openai"}


@pytest.mark.parametrize(
    ("combination", "barred"),
    [
        (None, True),
        (combinations.Combination("codex-app-server", "openai", "subscription"), False),
        (combinations.Combination("codex-app-server", "openai", "api_key"), False),
        (combinations.Combination("claude-code", "claude", "subscription"), False),
        (combinations.Combination("antigravity-cli", "google", "api_key"), True),
        (combinations.Combination("claude-code", "openrouter", "platform"), True),
        (combinations.Combination("unknown-program", "unknown", "subscription"), True),
    ],
)
def test_a_pinned_step_is_left_out_only_outside_the_list(
    combination: combinations.Combination | None, barred: bool
) -> None:
    """`_logs_bar`: after a read only a pin outside the permitted provider families is left out (fail closed); a
    session without a pin keeps the walk's own rule (`walk` with `logs`). Before a read nothing is barred."""
    read = cast(access.Facts, SimpleNamespace(logs=True, pinned=combination))
    unread = cast(access.Facts, SimpleNamespace(logs=False, pinned=combination))
    assert access._logs_bar(read) is barred
    assert access._logs_bar(unread) is False


def test_the_walk_leaves_every_access_outside_the_permitted_families_out_after_a_read() -> None:
    assert _walk(DFX_ONLY, logs=False).found == ("platform", DFX_ONLY["platform"])
    kept = _walk(DFX_ONLY, logs=True)
    assert (kept.found, kept.logs) == (None, True)
    # what is left decides as for a used-up access: a main session waits on the organization's subscription
    assert access.order_of(kept, depth=0, credit_exhausted=False) == Order("subscription", FILE, "operator:a", LATER)
    assert access.order_of(kept, depth=1, credit_exhausted=False) == Order(wait_until=LATER, reason=access.QUOTA)
    # only DFX access would serve: no access, as on a used-up one - never `model_access_unavailable`
    only = _walk({"platform": Step(FREE, offered=True)}, "platform", logs=True)
    assert (only.found, only.releases, only.logs) == (None, [], True)
    assert access.order_of(only, depth=0, credit_exhausted=False) == Order(reason=access.QUOTA)
    # DFX access that would not serve the session's model is no access it leaves for the logs: nothing is used up
    unserved = _walk({"platform": Step(FREE, offered=True)}, "platform", logs=True, serves=frozenset())
    assert (unserved.found, unserved.logs) == (None, False)
    assert access.order_of(unserved, depth=0, credit_exhausted=False) == Order(reason=access.UNAVAILABLE)
    # the owner's own access is untouched, and DFX access barred by the crossing rule is offered as no choice - the
    # organization's subscriptions are of a permitted family and stay a choice
    pool = Step(FREE, FILE, "operator:a", offered=True)
    own = {**DFX_ONLY, "subscription": Step(USED_UP, until=LATER), OPERATOR: pool}
    barred = _walk(own, logs=True)
    assert (barred.choice, barred.offers, barred.logs) == (True, [OPERATOR], True)
    assert _walk(own, logs=False).offers == [OPERATOR, "platform"]
    # an access of a permitted family is never left out: nothing is marked
    free = _walk({**DFX_ONLY, "api_key": Step(FREE)}, logs=True)
    assert (free.found, free.logs) == (("api_key", Step(FREE)), False)


def _read(keys: Keys, session: str, outcome: str | None) -> None:
    """A log query of the session's task (`hub.log_query`), answered with `outcome` (None: it has not finished)."""
    keys.execute(
        "INSERT INTO hub.log_query (operation_id, attempt, org_id, wg_id, task_id, session_id, owner_id, device_id,"
        " logql, range_start, range_end, row_limit, direction, outcome, entries, started_at, finished_at)"
        " SELECT %s, 1, s.org_id, s.wg_id, s.task_id, s.id, s.owner_id, s.device_id, '{app=\"api\"}', %s, %s, 10,"
        " 'backward', %s, %s, %s, %s FROM hub.session s WHERE s.id = %s",
        new_id(),
        T0,
        LATER,
        outcome,
        None if outcome is None else 0,
        T0,
        None if outcome is None else T0,
        session,
    )


def test_the_decision_keeps_a_task_that_read_production_logs_off_dfx_access(keys: Keys) -> None:
    _settings(keys, "platform")
    keys.issuer_ready()
    keys.bill.add_prices()
    keys.issued()
    session = _session(keys)
    assert _decide(keys, session, T0) == Order("platform")
    # a query that failed reached no transcript: nothing changes
    _read(keys, session, "upstream_error")
    assert _decide(keys, session, T0) == Order("platform")
    # one that has not finished counts, and one that answered
    for outcome in (None, "ok"):
        other = _session(keys)
        _read(keys, other, outcome)
        assert _decide(keys, other, T0) == Order(reason=access.QUOTA)
        assert _log(keys, other)[-1][2:7] == (None, None, None, None, access.QUOTA)
    # a session decided again after its task read the logs leaves DFX access
    _read(keys, session, "ok")
    assert _decide(keys, session, T0, trigger=access.TIMER) == Order(reason=access.QUOTA)


def test_a_refusal_for_production_logs_bars_dfx_access_for_no_other_task(keys: Keys) -> None:
    """The runner refused a DFX order because the task read production logs (`access_refused` `logs_read`): a fact of
    that task, not of the access - the hub decides again for the session and keeps no limit, so the device's DFX
    access stays for every other task (a `runner_refused` limit would bar it for the whole device)."""
    _settings(keys, "platform")
    keys.issuer_ready()
    keys.bill.add_prices()
    keys.issued()
    read, other = _session(keys), _session(keys)
    assert _decide(keys, read, T0, applied=True) == Order("platform")
    keys.hub.clock.advance(61)
    _read(keys, read, "ok")  # a query on another device, which the runner's claim learned of
    refusal = ("access_refused", {"session_id": read, "seq": 1, "reason": "logs_read"})
    assert _report(keys, keys.device, refusal) == [("ok", None)]
    assert _current(keys, read)[:2] == (2, None)
    assert _log(keys, read)[-1][1] == "refusal"
    assert keys.rows("SELECT count(*) FROM hub.access_limit")[0][0] == 0
    assert _decide(keys, other, T0) == Order("platform")
    # an order the hub never made is refused as for every reason, and leaves nothing to decide
    unknown = ("access_refused", {"session_id": read, "seq": 99, "reason": "logs_read"})
    assert _report(keys, keys.device, unknown) == [("rejected", "not_found")]
    assert _current(keys, read)[0] == 2
