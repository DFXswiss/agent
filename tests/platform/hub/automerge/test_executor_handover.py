"""U-HUB-automerge (ADR-1660 section 3, ADR-695 section 10): while the hub's merge executor runs with the shared
provider of DFX Agent's one GitHub App and the workgroups' kept constraints (`merging.policy.hands_over`), an
attempt auto-merge orders for a pull request of the executor's mandate goes into the executor's queue instead of to
the device: the answer and the assignment name no attempt, and the executor's outcome settles the link at its next
report. A freeze, another side's live request and a busy pull request order nothing that round; another refusal of
the hub's own queue is counted as unclear; nothing is ever handed to the device, and a repository outside the
mandate keeps the device's way."""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import app
from agent_hub.audit import chain as audit_chain
from agent_hub.automerge import store as automerge_store
from agent_hub.crypto.ids import uuid7
from agent_hub.features import MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.merging import policy
from agent_hub.merging import requests as merge_requests
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import (
    NEW_HEAD,
    OTHER_FACTS,
    UNCLASSED,
    assignment,
    decided,
    events,
    facts,
    merge_item,
    ordered,
    outcome,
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


def test_a_repository_outside_the_mandate_keeps_the_devices_way(
    checkpoints: Checkpoints,
) -> None:
    ready(checkpoints)
    policy.set_hand_over(True)  # the hub hands over, but not for a repository outside the mandate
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
    """The executor stopped (or the shared provider or D-7 went): the queued request ends, and the device gets the
    order again."""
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


def test_a_live_request_of_another_side_orders_nothing_this_round(checkpoints: Checkpoints) -> None:
    """Another live request on the pull request (here one of the coordinator's) makes the hub's queue answer
    `duplicate`: nothing is ordered or counted, so the link never stops for a request that is not its own."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, 'develop', %s,"
        " 'hub', 'coordinator', 'coordinator-live-1', 'queued', now(), now())",
        str(uuid7()),
        desk.org,
        desk.wg,
        NUMBER,
        "a" * 40,
    )
    for _ in range(4):
        assert decided(checkpoints, merge_item(facts())) == [
            {"state": "waiting", "reason": "outdated", "attempt": None}
        ]
    assert [name for name, _reason, _code in events(checkpoints)] == ["waiting"]
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1
    desk.execute("UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', ended_at = now()")
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"


def test_another_refusal_of_the_hubs_queue_is_counted_as_unclear(checkpoints: Checkpoints) -> None:
    """A refusal of the hub's queue that is neither a freeze nor another live request (here a release base the queue
    never takes) is counted as unclear against the head and never handed to the device."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_pull SET base = 'main' WHERE number = %s", NUMBER)
    [found] = decided(checkpoints, merge_item(facts()))
    assert found["attempt"] is None
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is None
    assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(1,)]  # counted against the head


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
    and wait for nothing, so the report route keeps ADR-1191's bound. A report naming the busy link twice waits once;
    the report's own `Prefetched` is only observed."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    seen: list[automerge_store.Prefetched] = []
    prefetch = automerge_store.prefetch

    def observed(*args: Any, **kwargs: Any) -> automerge_store.Prefetched:
        seen.append(prefetch(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(automerge_store, "prefetch", observed)
    key = f"{desk.org}:dfxswiss/agent#{NUMBER}"
    with hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (key,))
        found = decided(checkpoints, merge_item(facts()), merge_item(facts()))
    assert [entry["attempt"] for entry in found] == [None, None]
    assert [entry.waited for entry in seen] == [[True]]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"


def test_a_report_tries_at_most_its_hand_overs(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """During a freeze a report tries no hand-over at all: it reads the organization's freeze once
    (`Prefetched.frozen`), takes the first order back without a try, and the link it took back is not decided again
    while the freeze holds; the report's own `Prefetched` is only observed."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    seen: list[automerge_store.Prefetched] = []
    prefetch = automerge_store.prefetch

    def observed(*args: Any, **kwargs: Any) -> automerge_store.Prefetched:
        seen.append(prefetch(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(automerge_store, "prefetch", observed)
    items = automerge_store.HAND_OVERS_PER_REPORT + 2
    found = decided(checkpoints, *(merge_item(facts()) for _ in range(items)))
    assert [entry["attempt"] for entry in found] == [None] * items
    # no try at all, and the freeze read once for the report
    assert [(len(entry.tried), list(entry.frozen.values())) for entry in seen] == [(0, [True])]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    desk.execute("UPDATE hub.merge_freeze SET frozen = false")
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"


def test_a_held_pull_request_uses_no_turn(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another live request on the pull request is known before any try: the report reads the live requests of its
    pull requests once (`Prefetched.held`) and takes the held links back without a try, so held pull requests neither
    use up the budget of the report's later links nor add statements per link."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, 'develop', %s,"
        " 'hub', 'coordinator', 'coordinator-live-2', 'queued', now(), now())",
        str(uuid7()),
        desk.org,
        desk.wg,
        NUMBER,
        "a" * 40,
    )
    seen: list[automerge_store.Prefetched] = []
    prefetch = automerge_store.prefetch

    def observed(*args: Any, **kwargs: Any) -> automerge_store.Prefetched:
        seen.append(prefetch(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(automerge_store, "prefetch", observed)
    items = automerge_store.HAND_OVERS_PER_REPORT + 2
    found = decided(checkpoints, *(merge_item(facts()) for _ in range(items)))
    assert [entry["attempt"] for entry in found] == [None] * items
    # no try, and the live requests read once for the report's organization
    assert [(len(entry.tried), len(entry.held)) for entry in seen] == [(0, 1)]
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1


def observe(monkeypatch: pytest.MonkeyPatch) -> list[automerge_store.Prefetched]:
    """The report's own `Prefetched`, only observed."""
    seen: list[automerge_store.Prefetched] = []
    prefetch = automerge_store.prefetch

    def observed(*args: Any, **kwargs: Any) -> automerge_store.Prefetched:
        seen.append(prefetch(*args, **kwargs))
        return seen[-1]

    monkeypatch.setattr(automerge_store, "prefetch", observed)
    return seen


def test_a_freeze_since_the_reports_read_ends_its_tries(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager freezes the organization's merges after the report read the freeze (a real row, committed from another
    connection while the hub's queue checks the pull request): the queue refuses the try (`frozen`), the report keeps it
    as frozen, and its later links try nothing."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk

    def freezing(*args: Any, **kwargs: Any) -> Any:
        found = checked(*args, **kwargs)
        desk.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())"
            " ON CONFLICT (org_id) DO NOTHING",
            desk.org,
            checkpoints.scene.admin.id,
        )
        return found

    checked = merge_requests._checked_pull
    monkeypatch.setattr(merge_requests, "_checked_pull", freezing)
    seen = observe(monkeypatch)
    items = automerge_store.HAND_OVERS_PER_REPORT + 2
    found = decided(checkpoints, *(merge_item(facts()) for _ in range(items)))
    assert [entry["attempt"] for entry in found] == [None] * items
    assert [(len(entry.tried), list(entry.frozen.values())) for entry in seen] == [(1, [True])]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert "pending_attempt" not in assignment(checkpoints)  # nothing reached the device
    desk.execute("UPDATE hub.merge_freeze SET frozen = false")


def test_a_hold_since_the_reports_read_counts_its_try(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another side's live request written after the report read its pull requests' live requests (a real row,
    committed from another connection while the hub's queue checks the pull request): the queue refuses the try
    (`duplicate`), the try counts against the report's budget, and the report keeps the pull request as held, so its
    later links try nothing."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk

    def holding(*args: Any, **kwargs: Any) -> Any:
        found = checked(*args, **kwargs)
        desk.execute(
            "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
            " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/agent', %s, 'develop',"
            " %s, 'hub', 'coordinator', 'coordinator-live-3', 'queued', now(), now()) ON CONFLICT DO NOTHING",
            str(uuid7()),
            desk.org,
            desk.wg,
            NUMBER,
            "a" * 40,
        )
        return found

    checked = merge_requests._checked_pull
    monkeypatch.setattr(merge_requests, "_checked_pull", holding)
    seen = observe(monkeypatch)
    items = automerge_store.HAND_OVERS_PER_REPORT + 2
    found = decided(checkpoints, *(merge_item(facts()) for _ in range(items)))
    assert [entry["attempt"] for entry in found] == [None] * items
    assert [len(entry.tried) for entry in seen] == [1]
    assert desk.rows("SELECT idempotency_key FROM hub.merge_request") == [("coordinator-live-3",)]


def test_a_new_head_during_a_freeze_is_decided(checkpoints: Checkpoints) -> None:
    """A link the hub took back during a freeze stays as it is only while its head stays: a new head is decided on its
    facts (here its guard still runs), so a freeze stops merges and nothing else of the link."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        desk.org,
        checkpoints.scene.admin.id,
    )
    assert decided(checkpoints, merge_item(facts())) == [{"state": "waiting", "reason": "outdated", "attempt": None}]
    [found] = decided(checkpoints, merge_item(facts(head_key=NEW_HEAD, guard="pending")))
    assert (found["state"], found["reason"]) == ("waiting", "guard")
    desk.execute("UPDATE hub.merge_freeze SET frozen = false")


def test_a_report_reads_the_executors_requests_once(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """A report reads the executor's request of every handed attempt in one statement at its first handed link
    (`Prefetched.executed_of`), not one per link; a report without a handed link reads nothing for it (here the
    statement would fail); a link the report handed over again meanwhile (here its attempt ended unclear and the same
    facts are ordered again) reads its new attempt's request itself."""
    ready(checkpoints)
    core_repo(checkpoints)
    with monkeypatch.context() as patched:
        patched.setattr(automerge_store, "_EXECUTED_MANY", "SELECT 1 / 0")
        assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"  # ordered, nothing handed yet
    desk = checkpoints.outbox.desk
    first = request_of(checkpoints)[0]
    seen = observe(monkeypatch)
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    attempt = attempt_of(checkpoints)
    [prefetched] = seen
    assert [list(read.values()) for read in prefetched.executed] == [[(UUID(attempt), "queued", None, False)]]
    desk.execute(
        "UPDATE hub.merge_request SET state = 'failed', reason = 'attempts_exhausted', ended_at = now() WHERE id = %s",
        first,
    )
    found = decided(checkpoints, merge_item(facts()), merge_item(facts()))
    assert [(entry["state"], entry["attempt"]) for entry in found] == [("merging", None), ("merging", None)]
    assert attempt_of(checkpoints) != attempt  # handed again under a new attempt, whose request is queued
    assert sorted(state for (state,) in desk.rows("SELECT state FROM hub.merge_request")) == ["failed", "queued"]


def test_a_report_appends_its_audit_rows_in_one_append(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows of one report - here the stop of a handed attempt after the hand-over ended: the request's cancel
    (`pr.merge_request`), the attempt `outdated` and the device's new order (`pr.auto_merge`) - go into the chain in one
    append at the report's end (`agent_hub.contexts.watch.report`, `audit.chain.held`), in the order they were made,
    and the chain verifies (ADR-1191: three statements per row before)."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    [(before,)] = desk.rows("SELECT max(seq) FROM hub.audit")
    appended: list[int] = []
    append = audit_chain._append

    def counted(connection: Any, rows: Any, *, wait: bool) -> Any:
        appended.append(len(rows))
        return append(connection, rows, wait=wait)

    monkeypatch.setattr(audit_chain, "_append", counted)
    policy.set_hand_over(False)
    [found] = decided(checkpoints, merge_item(facts()))
    assert found["attempt"] is not None  # stopped and decided again on the same report, for the device
    [(state,)] = desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", ident)
    assert state == "cancelled"
    rows = desk.rows(
        "SELECT action, detail->>'event' FROM hub.audit WHERE seq > %s AND action IN ('pr.merge_request',"
        " 'pr.auto_merge') ORDER BY seq",
        before,
    )
    assert [tuple(row) for row in rows] == [
        ("pr.merge_request", "cancel"),
        ("pr.auto_merge", "outdated"),
        ("pr.auto_merge", "ordered"),
    ]
    assert appended.count(3) == 1, appended  # the report's three rows in one append
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert audit_chain.verify_chain(connection).ok


def test_a_report_decides_on_the_states_and_links_it_read_once(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 (`automerge.store.prefetch`): `decide` takes the link and its locked auto-merge state from the
    report's one read of all of them - here the reads per link (`_locked`, `_ENDED`) would fail -, and a stop and the
    device's new order come out as they do item by item."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    policy.set_hand_over(False)

    def per_link(*_args: Any) -> Any:
        raise AssertionError("a statement per link")

    with monkeypatch.context() as patched:
        patched.setattr(automerge_store, "_locked", per_link)
        patched.setattr(automerge_store, "_ENDED", "SELECT 1 / 0")
        [found] = decided(checkpoints, merge_item(facts()))
    assert found["attempt"] is not None  # stopped and ordered again for the device
    assert checkpoints.outbox.desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", ident) == [("cancelled",)]


def test_a_decision_on_facts_without_merge_methods_audits_no_method(checkpoints: Checkpoints) -> None:
    """`_audit` of a decision on the hub's facts whose merge methods it did not read (`merge_methods` None): the row
    carries the facts' flags and no `merge_method` (the arc of `_audit` this change keeps covered)."""
    ready(checkpoints)
    without = {name: value for name, value in facts().items() if name != "merge_methods"}
    decided(checkpoints, merge_item(without))
    [(detail,)] = checkpoints.outbox.desk.rows(
        "SELECT detail FROM hub.audit WHERE action = 'pr.auto_merge' ORDER BY seq DESC LIMIT 1"
    )
    assert "merge_method" not in detail
    assert set(automerge_store.FACT_FLAGS) <= set(detail)


def test_an_outcome_on_facts_now_in_no_class_audits_no_class(checkpoints: Checkpoints) -> None:
    """`_audit` of the events of a report whose outcome the device reports while the hub's facts of the head are in no
    class any more (no `change_class`): the report answers (no row with a null class, which the audit refuses), and
    neither the `refused` row nor the `not_eligible` row that follows names a `change_class`."""
    ready(checkpoints)
    attempt = ordered(checkpoints)
    found = decided(checkpoints, merge_item(UNCLASSED, outcome(attempt, "refused", "rights_denied")))
    assert (found[0]["state"], found[0]["reason"]) == ("waiting", "not_eligible")
    rows = checkpoints.outbox.desk.rows(
        "SELECT detail FROM hub.audit WHERE action = 'pr.auto_merge' ORDER BY seq DESC LIMIT 2"
    )
    assert [(detail["event"], detail["reason"], "change_class" in detail) for (detail,) in reversed(rows)] == [
        ("refused", "refused", False),
        ("waiting", "not_eligible", False),
    ]


def test_a_report_beyond_its_budget_orders_nothing(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """A report whose budget of hand-overs is used up (here none for the report) takes its ordered links back without a
    try; the next report with room hands the attempt over."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    with monkeypatch.context() as patched:
        patched.setattr(automerge_store, "HAND_OVERS_PER_REPORT", 0)
        assert decided(checkpoints, merge_item(facts())) == [
            {"state": "waiting", "reason": "outdated", "attempt": None}
        ]
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1


def test_a_marked_request_is_marked_once(checkpoints: Checkpoints) -> None:
    """A later report while the executor still holds the marked request marks nothing again and audits nothing."""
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
    before = desk.rows("SELECT updated_at, cancel_requested FROM hub.merge_request WHERE id = %s", ident)
    [found] = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))
    assert (found["state"], found["attempt"]) == ("merging", None)
    assert desk.rows("SELECT updated_at, cancel_requested FROM hub.merge_request WHERE id = %s", ident) == before


def test_the_hand_over_waits_for_the_workgroups_kept_constraints(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-1316 D-7: with every switch on and the shared provider of DFX Agent's App present, the hub hands nothing to
    its executor while it keeps no workgroup constraints (the executor would refuse every request), so the device keeps
    carrying auto-merge out; once a check of the kept constraints is in place, it hands over; without the shared
    provider it never does."""
    on = SimpleNamespace(features=Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    with_tokens = SimpleNamespace(github_tokens=object())
    assert app._merging_started(with_tokens, cast(Any, on), run_jobs=False) is False
    assert policy.hands_over() is False
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", lambda _connection, _request: None)
    app._merging_started(with_tokens, cast(Any, on), run_jobs=False)
    assert policy.hands_over() is True
    app._merging_started(SimpleNamespace(), cast(Any, on), run_jobs=False)
    assert policy.hands_over() is False
    app._merging_stopped(installed=False)
    assert policy.hands_over() is False


def test_a_drain_costs_no_statement_per_link(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the hand-over is off and the executor lets a marked request go (the runbook's drain), a report knows the
    request from its one read of the executor's requests (`_EXECUTED_MANY`): no read of its own and no stop
    statement for the link (here every per-link statement would fail)."""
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
    policy.set_hand_over(False)
    decided(checkpoints, merge_item(facts()))  # the hand-over went: marked for the executor
    assert desk.rows("SELECT cancel_requested FROM hub.merge_request WHERE id = %s", ident) == [(True,)]
    for name in ("_EXECUTED", "_STOP_QUEUED", "_STOP_LIVE"):
        monkeypatch.setattr(automerge_store, name, "SELECT 1 / 0")
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["attempt"]) == ("merging", None)


def test_a_stale_read_marks_a_request_once(checkpoints: Checkpoints) -> None:
    """A report that names a handed link twice after its facts moved, with the request running: the first item marks
    the request; the second still has the report's read (running, not marked), runs the stop of a live request, which
    finds nothing to mark, and audits nothing more."""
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
    audits = "SELECT count(*) FROM hub.audit WHERE action = 'pr.merge_request'"
    [(before,)] = desk.rows(audits)
    found = decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)), merge_item(facts(facts_key=OTHER_FACTS)))
    assert [(entry["state"], entry["attempt"]) for entry in found] == [("merging", None), ("merging", None)]
    assert desk.rows("SELECT state, cancel_requested FROM hub.merge_request WHERE id = %s", ident) == [
        ("running", True)
    ]
    assert desk.rows(audits) == [(before + 1,)]


def test_a_report_naming_a_handed_link_twice_gives_the_device_no_attempt(checkpoints: Checkpoints) -> None:
    """The hand-over keeps the attempt with the link's state (`State.handed`, `_hand_over`), so a later item of the
    same link in the same report sees `Link.handed` and the device never gets the handed attempt."""
    ready(checkpoints)
    core_repo(checkpoints)
    found = decided(checkpoints, merge_item(facts()), merge_item(facts()), merge_item(facts()))
    assert [(entry["state"], entry["attempt"]) for entry in found] == [("merging", None)] * 3
    assert len(checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request")) == 1
