"""U-HUB-automerge (ADR-1660 section 3, ADR-695 section 10): while the hub's merge executor runs with its merge App
(`merging.policy.hands_over`), an attempt auto-merge orders for a pull request of the executor's mandate goes into the
executor's queue instead of to the device: the answer and the assignment name no attempt, and the executor's outcome
settles the link at its next report. A freeze, another side's live request and a busy pull request order nothing that
round; another refusal of the hub's own queue is counted as unclear; nothing is ever handed to the device, and a
repository outside the mandate keeps the device's way."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from agent_hub.automerge import store as automerge_store
from agent_hub.errors import HubError
from agent_hub.merging import policy
from agent_hub.merging import requests as merge_requests
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import (
    OTHER_FACTS,
    assignment,
    decided,
    events,
    facts,
    merge_item,
    ready,
    shown,
)
from tests.platform.hub.contexts.support import Checkpoints


@pytest.fixture(autouse=True)
def handing_over() -> Iterator[None]:
    yield
    policy.set_hand_over(False)


def core_repo(checkpoints: Checkpoints, name: str = "dfxswiss/agent") -> None:
    """The link's core repository under the name of a repository of the executor's mandate: a first report that orders
    nothing (the guard pending) maps the link to it, then it is renamed."""
    assert decided(checkpoints, merge_item(facts(guard="pending")))[0]["reason"] == "guard"
    policy.set_hand_over(True)  # after the hub's start, which sets it from its configuration
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET full_name = %s WHERE full_name = 'invented-org/invented-core'", name
    )


def attempt_of(checkpoints: Checkpoints) -> str:
    [(attempt,)] = checkpoints.outbox.desk.rows("SELECT attempt::text FROM hub.auto_merge_state")
    return str(attempt)


def request_of(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(
        "SELECT id, origin, actor_kind, state, idempotency_key, repo, number, base FROM hub.merge_request"
    )
    return tuple(row)


def test_an_order_goes_to_the_executor_and_its_merge_ends_the_link(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    attempt = attempt_of(checkpoints)
    ident, origin, kind, state, key, repo, _number, base = request_of(checkpoints)
    assert (origin, kind, state, key, repo, base) == (
        "auto_merge",
        "hub",
        "queued",
        f"auto-{attempt}",
        "dfxswiss/agent",
        "develop",
    )
    found = assignment(checkpoints)  # the device carries nothing out and reports nothing for it
    assert found["attempt"] is None
    assert "pending_attempt" not in found
    # while the executor works, a report changes nothing
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'merged', merge_sha = %s, ended_at = now() WHERE id = %s", "c" * 40, ident
    )
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merged", "reason": None, "attempt": None}]
    assert shown(checkpoints)["state"] == "merged"
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting", "ordered", "merged"]


@pytest.mark.parametrize(
    ("ended", "reason", "state", "shown_reason"),
    [
        ("refused", "github_refused", "waiting", "refused"),  # a refusal of exactly the head: facts kept
        ("cancelled", "cancelled", "waiting", "refused"),  # a person's cancel counts against the head
        # unclear: counted against the head, and the same facts may be ordered again (ADR-695), so it is handed again
        ("failed", "attempts_exhausted", "merging", None),
        ("refused", "assessment_failed", "merging", None),  # a stop of the hub's side, never a refusal of the head
        ("refused", "switch_off", "merging", None),  # outdated, refuses nothing: handed again while it is a candidate
    ],
)
def test_the_executors_other_ends_settle_the_attempt(
    checkpoints: Checkpoints, ended: str, reason: str, state: str, shown_reason: str | None
) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = %s, reason = %s, ended_at = now() WHERE id = %s", ended, reason, ident
    )
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (state, shown_reason, None)


def test_a_freeze_orders_nothing_and_never_reaches_the_device(
    checkpoints: Checkpoints,
) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    # an emergency freeze orders nothing: no attempt, no event, decided again once it is lifted
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": "outdated", "attempt": None}]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting"]
    # every further report while the freeze lasts writes nothing: the link's row stays as it is
    before = desk.rows("SELECT * FROM hub.auto_merge_state")
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": "outdated", "attempt": None}]
    assert desk.rows("SELECT * FROM hub.auto_merge_state") == before
    desk.execute("UPDATE hub.merge_freeze SET frozen = false")
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1


def test_a_repository_outside_the_mandate_and_a_hub_without_its_app_keep_the_devices_way(
    checkpoints: Checkpoints,
) -> None:
    ready(checkpoints)
    [found] = decided(checkpoints, merge_item(facts()))  # `invented-org/invented-core`: not one of the eight
    assert found["attempt"] is not None
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is not None


def test_without_the_hand_over_the_device_carries_the_order_out(checkpoints: Checkpoints) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(False)
    [found] = decided(checkpoints, merge_item(facts()))
    assert found["attempt"] is not None
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []


def test_a_handed_attempt_is_stopped_when_the_hand_over_ends(checkpoints: Checkpoints) -> None:
    """The executor stopped (or its App or D-7 went): the queued request ends, and the device gets the order again."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    policy.set_hand_over(False)
    [found] = decided(checkpoints, merge_item(facts()))
    assert found["attempt"] is not None  # decided again on the same report, now for the device
    [(state,)] = checkpoints.outbox.desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", ident)
    assert state == "cancelled"


def test_a_handed_attempt_is_stopped_when_the_facts_change_and_a_running_one_only_marked(
    checkpoints: Checkpoints,
) -> None:
    """New facts of the hub (an approval dismissed, a check re-run red): a running request is only marked, the
    executor lets it go before its write; the link waits for the executor's end."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = now() + interval '1 minute', claim_id = %s"
        " WHERE id = %s",
        ident,
        ident,
    )
    [found] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))
    assert (found["state"], found["attempt"]) == ("merging", None)
    [(state, marked)] = desk.rows("SELECT state, cancel_requested FROM hub.merge_request WHERE id = %s", ident)
    assert (state, marked) == ("running", True)


def test_a_busy_pull_request_is_not_handed_over_this_round(checkpoints: Checkpoints) -> None:
    """A person's request (or the executor) holds the pull request's lock: the report waits at most
    `HAND_OVER_LOCK_TIMEOUT`, orders nothing this round and hands the attempt over at its next report."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    key = f"{desk.org}:dfxswiss/agent#{NUMBER}"
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (key,))
        assert decided(checkpoints, merge_item(facts())) == [
            {"state": "waiting", "reason": "outdated", "attempt": None}
        ]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting"]
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1


def test_a_live_request_of_another_side_orders_nothing_this_round(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person's live request (or another workgroup's) on the pull request is `duplicate`: nothing is ordered or
    counted, so the link never stops for a request that is not its own."""
    ready(checkpoints)
    core_repo(checkpoints)

    def duplicate(*_args: Any, **_kwargs: Any) -> None:
        raise HubError("conflict", detail={"reason": "duplicate"})

    with monkeypatch.context() as patched:
        patched.setattr(merge_requests, "enqueue_automatic", duplicate)
        for _ in range(4):
            assert decided(checkpoints, merge_item(facts())) == [
                {"state": "waiting", "reason": "outdated", "attempt": None}
            ]
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting"]
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"


def test_a_stop_of_the_hub_honoured_by_the_executor_is_no_refusal(checkpoints: Checkpoints) -> None:
    """The facts moved while the request ran: the executor ends the marked request `cancelled`, and the link takes it
    as the hub's own stop (`outdated`), never as a person's cancel that counts against the head - also when the facts
    are back to those the attempt was ordered on by then (`State.restarted`)."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.merge_request SET state = 'running', lease_until = now() + interval '1 minute', claim_id = %s"
        " WHERE id = %s",
        ident,
        ident,
    )
    decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))
    desk.execute(
        "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', ended_at = now(), claim_id = NULL,"
        " lease_until = NULL"
    )
    [found] = decided(checkpoints, merge_item(facts()))  # the check that went red is green again
    assert found["reason"] != "refused"
    assert "refused" not in [name for name, _reason, _code in events(checkpoints)]


def test_a_queued_request_after_an_unclear_write_is_only_marked(checkpoints: Checkpoints) -> None:
    """A queued request with an attempt may have merged already: the stop only marks it, so the executor reads
    whether GitHub merged it before it lets it go (`executor._retried`)."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.merge_request SET attempts = 1, reason = 'unclear' WHERE id = %s", ident)
    [found] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))
    assert (found["state"], found["attempt"]) == ("merging", None)
    [(state, marked)] = desk.rows("SELECT state, cancel_requested FROM hub.merge_request WHERE id = %s", ident)
    assert (state, marked) == ("queued", True)


def test_a_report_that_waited_once_hands_nothing_else_over(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A report waits for a busy pull request at most once (`Prefetched.waited`): its later hand-overs order nothing
    and are decided again at the next report, so the report route keeps ADR-1191's bound."""
    ready(checkpoints)
    core_repo(checkpoints)
    prefetch = automerge_store.prefetch

    def waited_once(*args: Any, **kwargs: Any) -> automerge_store.Prefetched:
        found = prefetch(*args, **kwargs)
        found.waited.append(True)
        return found

    with monkeypatch.context() as patched:
        patched.setattr(automerge_store, "prefetch", waited_once)
        assert decided(checkpoints, merge_item(facts())) == [
            {"state": "waiting", "reason": "outdated", "attempt": None}
        ]
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
