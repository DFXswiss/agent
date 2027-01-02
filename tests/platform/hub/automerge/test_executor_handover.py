"""U-HUB-automerge (ADR-1660 section 3, ADR-695 section 10): while the hub's merge executor runs with the shared
provider of DFX Agent's one GitHub App and the workgroups' kept constraints (`merging.policy.hands_over`), an
attempt auto-merge orders for a pull request of its organization's authorized scope goes into the executor's queue
instead of to the device: the answer and the assignment name no attempt, and the executor's outcome settles the link
at its next report. A freeze, another side's live request and a busy pull request order nothing that round; another
refusal of the hub's own queue is counted as unclear; nothing is ever handed to a device (WP-29a, RG-04): a repository
outside the organization's authorized scope waits `out_of_scope`, a link whose workgroup's own constraints the executor
cannot pass `constraints_unjudged` (ADR-1316 D-7, decided per link and read once per report), and a hub that hands
nothing over or whose writer cannot write for the organization `executor_unavailable`."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import app
from agent_hub.audit import chain as audit_chain
from agent_hub.automerge import hubdecide
from agent_hub.automerge import store as automerge_store
from agent_hub.coordinator import noted
from agent_hub.crypto.ids import uuid7
from agent_hub.features import MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import constraints as wg_constraints
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.mergepolicy.kept import told
from agent_hub.merging import executor, policy
from agent_hub.merging import jobs as merging_jobs
from agent_hub.merging import requests as merge_requests
from agent_hub.merging.github_writer import WriterError
from tests.platform.hub import installation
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
    setting,
    shown,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import item, report
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.tasks.support import audit_rows


def merging_policy_configure(engine: Engine) -> None:
    """The assessor a request is pinned to and the executor decides with (the writer is passed to the pass)."""
    policy.configure(assessor=engine)


@pytest.fixture(autouse=True)
def handing_over() -> Iterator[None]:
    yield
    policy.set_hand_over(False)
    policy.configure()


def kept(
    checkpoints: Checkpoints,
    wg: Any = None,
    *,
    verdicts: int = 0,
    separate: bool = False,
    disputed: bool = False,
    green: bool = False,
    approvals: int = 0,
) -> None:
    """Merge constraints the hub keeps of `wg` (the scene's workgroup by default) for its newest settings event, the
    defaults unless named (ADR-1316 D-7, `mergepolicy.constraints`)."""
    desk = checkpoints.outbox.desk
    scope = desk.wg if wg is None else wg
    newest = desk.rows(
        "SELECT scope_seq, id FROM hub.event WHERE scope_id = %s AND kind = 'settings.workgroup'"
        " ORDER BY scope_seq DESC LIMIT 1",
        scope,
    )
    seq, event = newest[0] if newest else (0, None)
    desk.execute(
        "INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,"
        " checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by,"
        " published_at, disputed_at) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, '{}', 'user', %s, now(),"
        " CASE WHEN %s THEN now() END) ON CONFLICT (wg_id) DO UPDATE SET scope_seq = EXCLUDED.scope_seq,"
        " event_id = EXCLUDED.event_id, passed_verdicts = EXCLUDED.passed_verdicts,"
        " separate_duties = EXCLUDED.separate_duties, disputed_at = EXCLUDED.disputed_at,"
        " checks_green = EXCLUDED.checks_green, github_approvals = EXCLUDED.github_approvals",
        scope,
        desk.org,
        seq,
        event,
        verdicts,
        green,
        approvals,
        separate,
        checkpoints.scene.writer.id,
        disputed,
    )


def core_repo(checkpoints: Checkpoints, name: str = "dfxswiss/agent", *, keep: bool = True) -> None:
    """The link's core repository renamed to `name`, kept for the organization: a first report that orders nothing (the
    guard pending) maps the link to it, then it is renamed; the workgroup's defaults are kept, so the executor can
    judge its constraints."""
    assert decided(checkpoints, merge_item(facts(guard="pending")))[0]["reason"] == "guard"
    policy.set_hand_over(True)  # after the hub's start, which sets it from its configuration
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET full_name = %s WHERE full_name = 'invented-org/invented-core'", name
    )
    if keep:
        kept(checkpoints)


def attempt_of(checkpoints: Checkpoints) -> str:
    [(attempt,)] = checkpoints.outbox.desk.rows("SELECT attempt::text FROM hub.auto_merge_state")
    return str(attempt)


def request_of(checkpoints: Checkpoints) -> tuple[Any, ...]:
    [row] = checkpoints.outbox.desk.rows(
        "SELECT id, origin, actor_kind, state, idempotency_key, repo, number, base FROM hub.merge_request"
    )
    return tuple(row)


def test_an_order_goes_to_the_executor_and_its_merge_ends_the_link(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready(checkpoints)
    core_repo(checkpoints)
    woken: list[str] = []
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    assert woken == [merge_requests.EXECUTE_JOB]  # the device's report decided: the executor begins at once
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
        # the workgroup's own criteria refused exactly the head (ADR-1316 D-7): facts kept, as on the device's way
        ("refused", "approvals_missing", "waiting", "refused"),
        ("refused", "checks_not_green", "waiting", "refused"),
        ("refused", "branch_protected", "waiting", "refused"),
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


def test_an_outcome_a_report_takes_is_noted_for_the_coordinators_step(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: only a build of the facts or a sweep brought the step."""
    notes = noted.Noted()
    monkeypatch.setattr(noted, "NOTED", notes)
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    assert notes.take()[0] == []  # an order is no end
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.merge_request SET state = 'refused', reason = 'github_refused', ended_at = now()")
    assert decided(checkpoints, merge_item(facts()))[0]["reason"] == "refused"
    [(repo,)] = desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    assert notes.take()[0] == [(UUID(repo), NUMBER)]


@pytest.mark.parametrize("reason", sorted(merge_requests.PASSING_ENDS))
def test_an_end_without_an_answer_of_github_never_stops_the_link(checkpoints: Checkpoints, reason: str) -> None:
    """GitHub fails for a while and the executor's requests end `failed` without an answer, more often than
    `MAX_REFUSALS`: nothing counts against the head and the same facts are handed over again each time (red before: the
    third one stopped the link for good)."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    for _ in range(merge_requests_rounds()):
        desk.execute(
            "UPDATE hub.merge_request SET state = 'failed', reason = %s, ended_at = now() WHERE state = 'queued'",
            reason,
        )
        assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(0,)]
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == merge_requests_rounds() + 1


class Outage(Writer):
    """GitHub during an outage: a write gets no clear answer (`answer` `unclear`), then `unread` reads whether it merged
    fail, and the next read is answered: not merged. `answering` runs inside that answered read (a cancel meanwhile)."""

    unread = 0
    answering: Callable[[], None] | None = None

    def merged_at(self, request: policy.Pinned) -> str | None:
        if self.unread:
            self.unread -= 1
            raise WriterError("timeout")
        if self.answering is not None:
            self.answering()
        return super().merged_at(request)


def outlast(checkpoints: Checkpoints, engine: Engine, writer: Outage) -> tuple[Any, ...]:
    """The live request through the mixed sequence of an outage (follow-up of #4697): a write that timed out, two reads
    that failed and one that shows no merge, each once its wait ended; its state, reason and attempts. One write, and
    never more than `executor.MAX_ATTEMPTS` attempts."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    [(ident,)] = desk.rows("SELECT id FROM hub.merge_request WHERE state = 'queued'")
    found = []
    writes = len(writer.calls)
    writer.unread = 2
    for minutes in (0, 1, 2, 4):
        hub.clock.advance(60 * minutes + 1)
        assert executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 1
        [row] = desk.rows("SELECT state, reason, attempts FROM hub.merge_request WHERE id = %s", ident)
        found.append(tuple(row))
    assert found[:3] == [("queued", "unclear", 1), ("queued", "read_failed", 2), ("queued", "read_failed", 3)]
    assert len(writer.calls) == writes + 1  # never written again blindly
    assert executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 0  # ended: no further attempt
    return found[-1]


def cancelled_at_the_last_read(checkpoints: Checkpoints, engine: Engine, writer: Outage) -> None:
    """The live request through the same outage, cancelled while its last read runs, which shows no merge (Review 2 of
    #4825): it waits for the hub's facts and ends `cancelled` after that wait, never `failed` with `read_failed`."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    writer.answering = lambda: desk.execute(
        "UPDATE hub.merge_request SET cancel_requested = true WHERE state = 'running'"
    )
    assert outlast(checkpoints, engine, writer) == ("queued", executor.MERGE_UNCONFIRMED, executor.MAX_ATTEMPTS)
    hub.clock.advance(executor.CONFIRM_SECONDS + 1)
    assert executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 1
    ended = desk.rows("SELECT state, reason FROM hub.merge_request WHERE cancel_requested")
    assert ended == [("cancelled", "cancelled")]


def test_a_write_and_reads_that_failed_never_count_against_the_link(checkpoints: Checkpoints) -> None:
    """Follow-up of #4697: every cause of the end passes by itself - the write timed out, two reads failed -, and the
    last read shows no merge. Red before: the request ended `attempts_exhausted`, which counted against the head, and
    the third one stopped the link for good."""
    engine, writer = Engine(), Outage(answer="unclear")
    merging_policy_configure(engine)
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    for _ in range(merge_requests_rounds()):
        assert outlast(checkpoints, engine, writer) == ("failed", "read_failed", executor.MAX_ATTEMPTS)
        assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
        assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(0,)]
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == merge_requests_rounds() + 1


def test_a_cancel_during_the_last_answered_read_stops_the_link(checkpoints: Checkpoints) -> None:
    """Review 2 of #4825: two requests of the head ended counted, and the third one is cancelled while its last read
    runs (`cancelled_at_the_last_read`): the cancel counts, and the link stops. Red before: that request ended
    `read_failed`, which counts nothing, and the next report ordered the cancelled head again."""
    engine, writer = Engine(), Outage(answer="unclear")
    merging_policy_configure(engine)
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    for _ in range(automerge_store.MAX_REFUSALS - 1):
        desk.execute(
            "UPDATE hub.merge_request SET state = 'failed', reason = 'attempts_exhausted', ended_at = now()"
            " WHERE state = 'queued'"
        )
        assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    cancelled_at_the_last_read(checkpoints, engine, writer)
    for _ in range(2):  # and no later report orders the head again
        assert decided(checkpoints, merge_item(facts()))[0]["state"] == "stopped"
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == automerge_store.MAX_REFUSALS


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


def test_a_repository_outside_the_organizations_scope_waits_out_of_scope(
    checkpoints: Checkpoints,
) -> None:
    """The organization's scope decides, no list: a repository the hub keeps for the organization only for the
    overview (`coordinated` false) is no repository of its authorized scope, so the link waits `out_of_scope` and no
    device is ordered to merge it (WP-29a, RG-04)."""
    ready(checkpoints)
    # a first report that orders nothing (the guard pending) maps the link to its core repository
    assert decided(checkpoints, merge_item(facts(guard="pending")))[0]["reason"] == "guard"
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET coordinated = false WHERE full_name = 'invented-org/invented-core'"
    )
    kept(checkpoints)  # the workgroup's defaults are kept, so only the scope holds the link
    policy.set_hand_over(True)
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "out_of_scope", None)
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is None
    # decided again at the next report, still without an order and without a second audit row
    assert decided(checkpoints, merge_item(facts()))[0]["reason"] == "out_of_scope"
    reasons = [row[3]["reason"] for row in audit_rows(checkpoints.outbox.desk, automerge_store.AUDIT)]
    assert reasons.count("out_of_scope") == 1


def test_an_organizations_own_repository_goes_through_the_executor_to_the_writer(checkpoints: Checkpoints) -> None:
    """Allowed fixture, end to end: a repository of the organization's own scope with a name no list names
    (`invented-org/invented-core`) is handed to the executor, which writes it with the writer (a fake: nothing reaches
    GitHub), and the next report settles the link `merged`."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    ready(checkpoints)
    kept(checkpoints)  # the workgroup's defaults are kept, so the executor can judge its constraints
    policy.set_hand_over(True)
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merging", "reason": None, "attempt": None}]
    [(repo, state)] = checkpoints.outbox.desk.rows("SELECT repo, state FROM hub.merge_request")
    assert (repo, state) == ("invented-org/invented-core", "queued")
    hub = checkpoints.outbox.hub
    assert executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer) == 1
    assert len(writer.calls) == 1
    assert decided(checkpoints, merge_item(facts())) == [{"state": "merged", "reason": None, "attempt": None}]


def test_a_repository_that_left_the_organizations_scope_is_never_written(checkpoints: Checkpoints) -> None:
    """Denied fixture: after the hand-over the repository is no longer one the hub keeps for the organization, listed
    and coordinated (the hub unlisted it); the executor's revalidation right before the write finds no pull request of
    the organization's scope and writes nothing."""
    engine, writer = Engine(), Writer()
    merging_policy_configure(engine)
    ready(checkpoints)
    kept(checkpoints)
    policy.set_hand_over(True)
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"  # handed to the executor
    checkpoints.outbox.desk.execute(
        "UPDATE hub.core_repo SET unlisted_at = now() WHERE full_name = 'invented-org/invented-core'"
    )
    hub = checkpoints.outbox.hub
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert writer.calls == []
    [(state,)] = checkpoints.outbox.desk.rows("SELECT state FROM hub.merge_request")
    assert state != "merged"


def test_without_the_hand_over_the_link_waits_and_no_device_is_ordered(checkpoints: Checkpoints) -> None:
    """WP-29a (RG-04): without the hub's executor the hub orders no device either; the link waits
    `executor_unavailable` and is decided again at its next report."""
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(False)
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is None


def test_a_handed_attempt_is_stopped_when_the_hand_over_ends(checkpoints: Checkpoints) -> None:
    """The executor stopped (or the shared provider or D-7 went): the queued request ends, and the link waits with the
    reason; no device gets the order (WP-29a, RG-04)."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    policy.set_hand_over(False)
    [found] = decided(checkpoints, merge_item(facts()))
    # decided again on the same report: it waits, and nothing is ordered to a device
    assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "executor_unavailable", None)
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
    assert [list(read.values()) for read in prefetched.executed] == [[(UUID(attempt), "queued", None, False, False)]]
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
    (`pr.merge_request`), the attempt `outdated` and the link's new waiting reason (`pr.auto_merge`, WP-29a: no device
    order) - go into the chain in one append at the report's end (`agent_hub.contexts.watch.report`,
    `audit.chain.held`), in the order they were made, and the chain verifies (ADR-1191: three statements per row
    before)."""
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
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "executor_unavailable",
        None,
    )  # no device order (WP-29a)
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
        ("pr.auto_merge", "waiting"),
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
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "executor_unavailable",
        None,
    )  # no device order (WP-29a)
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
    its executor while it keeps no workgroup constraints (the executor would refuse every request), so its links wait
    (WP-29a: no device carries auto-merge out); once a check of the kept constraints is in place, it hands over;
    without the shared provider it never does."""
    on = installation.config(Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    provider = SimpleNamespace(
        token=lambda repo, permissions: "t", drop=lambda repo, permissions, token: None, installed=frozenset
    )
    with_tokens = SimpleNamespace(github_tokens=provider)
    shipped = merge_engine.WORKGROUP_CRITERIA  # the hub's check of the kept constraints (#1751)
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", merge_engine.no_kept_criteria)
    assert app._merging_started(with_tokens, cast(Any, on), run_jobs=False) is False
    assert policy.hands_over() is False
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", lambda _connection, _request: None)
    app._merging_started(with_tokens, cast(Any, on), run_jobs=False)
    assert policy.hands_over() is True
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", shipped)
    app._merging_started(with_tokens, cast(Any, on), run_jobs=False)
    assert policy.hands_over() is True  # the shipped check counts as kept constraints
    app._merging_started(SimpleNamespace(), cast(Any, on), run_jobs=False)
    assert policy.hands_over() is False
    # anything but a provider (here an object without `token` and `drop`) keeps the hand-over off as well
    app._merging_started(SimpleNamespace(github_tokens=object()), cast(Any, on), run_jobs=False)
    assert policy.hands_over() is False
    # ADR-1778: the shared provider's path needs nothing of the reader App - no `AGENT_HUB_GITHUB_APP_*`, provisioning
    # record or API setting - only the organization it acts for
    no_reader = installation.config(on.features, github_api_url=None)
    no_reader.github_app = None
    app._merging_started(with_tokens, cast(Any, no_reader), run_jobs=False)
    assert policy.hands_over() is True
    # without the organization the provider is not wired, so nothing is handed over
    unorganized = installation.config(on.features, org=None)
    app._merging_started(with_tokens, cast(Any, unorganized), run_jobs=False)
    assert policy.hands_over() is False
    # a provider that cannot say what its installation reaches has no scope: fail closed
    blind = SimpleNamespace(github_tokens=SimpleNamespace(token=provider.token, drop=provider.drop))
    app._merging_started(blind, cast(Any, on), run_jobs=False)
    assert policy.hands_over() is False
    # without the provider the organization's own installation hands over only with its record's `writer=yes`
    app._merging_started(
        SimpleNamespace(), cast(Any, installation.config(on.features, github_writer=True)), run_jobs=False
    )
    assert policy.hands_over() is True
    app._merging_stopped(installed=False)
    assert policy.hands_over() is False


def test_the_hand_over_reads_the_organizations_of_the_wired_token_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1751 with ADR-1778: auto-merge hands over only the organizations the executor's one token source
    (`merging.jobs.source_of`) can give a writer's token for now - the shared provider's own `organizations`, else the
    organization of its own installation with `writer=yes` -, and nothing without a source. The grant of `workflows`
    is watched only on the shared provider's path (`policy.grant_watched`, Review 2 of #4187 at 515e2272)."""
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", lambda _connection, _request: None)
    on = installation.config(Switches("prd", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    ready = [frozenset({"0193002d-0000-7000-8000-0000000000AA"})]
    provider = SimpleNamespace(
        token=lambda *a, **k: "t", drop=lambda *a, **k: None, installed=frozenset, organizations=lambda: ready[0]
    )
    app._merging_started(SimpleNamespace(github_tokens=provider), cast(Any, on), run_jobs=False)
    assert policy.hand_over_orgs() == frozenset({"0193002d-0000-7000-8000-0000000000aa"})
    # the job of the shared provider watches the grant of `workflows` (Review 2 of #4187 at 515e2272)
    assert policy.grant_watched() is True
    ready[0] = frozenset()  # the provider is not ready: no organization is handed over, read per report
    assert policy.hand_over_orgs() == frozenset()
    writer = installation.config(on.features, github_writer=True)
    app._merging_started(SimpleNamespace(), cast(Any, writer), run_jobs=False)
    assert policy.hand_over_orgs() == frozenset({installation.ORG_A})
    assert policy.grant_watched() is False  # the organization's own installation: nothing watches the grant
    assert merging_jobs.writable_of(SimpleNamespace(), on) is None  # no token source
    app._merging_started(SimpleNamespace(github_tokens=provider), cast(Any, on), run_jobs=False)
    app._merging_stopped(installed=False)
    assert policy.grant_watched() is False


def test_the_start_names_a_missing_writer_once(caplog: pytest.LogCaptureFixture) -> None:
    """ADR-1778: with the executor switched on and no token source the start writes one line with the reason, never a
    value; with a source, or with the executor off, it writes none."""
    on = installation.config(Switches("prd", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    off = installation.config(Switches("prd", frozenset()))
    provider = SimpleNamespace(token=lambda *a, **k: "t", drop=lambda *a, **k: None, installed=frozenset)
    cases = [
        (SimpleNamespace(), on, "merging.writer_not_wired reason=not_writer"),
        (
            SimpleNamespace(),
            installation.config(on.features, org=None),
            "merging.writer_not_wired reason=no_token_source",
        ),
        (SimpleNamespace(github_tokens=object()), on, "merging.writer_not_wired reason=provider_invalid"),
        (
            SimpleNamespace(github_tokens=provider),
            installation.config(on.features, org=None),
            "merging.writer_not_wired reason=provider_no_organization",
        ),
        (
            # a provider that cannot say what its installation reaches has no scope
            SimpleNamespace(github_tokens=SimpleNamespace(token=provider.token, drop=provider.drop)),
            on,
            "merging.writer_not_wired reason=provider_no_scope",
        ),
        (SimpleNamespace(github_tokens=provider), on, None),
        (SimpleNamespace(), off, None),
    ]
    for context, config, line in cases:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="agent_hub.merging"):
            app._merging_started(context, cast(Any, config), run_jobs=False)
        found = [record.getMessage() for record in caplog.records if record.name == "agent_hub.merging"]
        assert found == ([] if line is None else [line])
    app._merging_stopped(installed=False)


@pytest.mark.parametrize(
    "switched_on",
    [frozenset({MERGE_EXECUTOR}), frozenset({MERGE_CRITERIA_HUB}), frozenset()],
    ids=["criteria-off", "executor-off", "both-off"],
)
def test_the_hand_over_stays_off_while_a_switch_of_it_is_off(
    monkeypatch: pytest.MonkeyPatch, switched_on: frozenset[str]
) -> None:
    """The first step of the rollback of the auto-merge runbook (`merge_criteria_hub` off, ADR-1660 section 3): with the
    shared provider of DFX Agent's App and the workgroups' kept constraints both present, the hub hands nothing to its
    executor while `merge_criteria_hub` or `merge_executor` is off, so its links wait `executor_unavailable`; a hub
    that handed over before hands nothing over once a switch is off at its next start."""
    monkeypatch.setattr(merge_engine, "WORKGROUP_CRITERIA", lambda _connection, _request: None)
    # the provider says what its installation reaches and the configuration names its organization (ADR-1778)
    provider = SimpleNamespace(
        token=lambda repo, permissions: "t", drop=lambda repo, permissions, token: None, installed=frozenset
    )
    with_tokens = SimpleNamespace(github_tokens=provider)
    both = installation.config(Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB})))
    app._merging_started(with_tokens, cast(Any, both), run_jobs=False)
    assert policy.hands_over() is True
    off = installation.config(Switches("dev", switched_on))
    app._merging_started(with_tokens, cast(Any, off), run_jobs=False)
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


@pytest.mark.parametrize(
    ("workgroup", "cause"),
    [
        ({"verdicts": 1}, None),  # passed verdicts, which the hub never counts (`merge_verdicts_unread`)
        ({"separate": True}, None),  # separate duties, which the hub cannot show (`separate_duties_unread`)
        ({"disputed": True}, "disputed"),  # a dispute of the same settings event (`merge_criteria`)
        (None, "unpublished"),  # nothing kept for the workgroup
        ("stale", "stale"),  # kept for an older settings event than the newest
    ],
)
def test_a_workgroup_the_executor_cannot_judge_waits_constraints_unjudged(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, workgroup: Any, cause: str | None
) -> None:
    """ADR-1316 D-7: the hand-over is decided per link. A workgroup whose own constraints the executor would refuse
    whatever the head is never handed over: it waits `constraints_unjudged` (WP-29a: no device order), and the
    report read the workgroups once (`Prefetched.judged`). The link and its audit row name why the hub keeps no current
    constraints; settings that leave the merge to a person name no cause."""
    ready(checkpoints)
    core_repo(checkpoints, keep=workgroup is not None)
    desk = checkpoints.outbox.desk
    if workgroup is None:
        assert desk.rows("SELECT 1 FROM hub.wg_merge_constraints") == []
    elif workgroup == "stale":
        desk.execute(
            "INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, author_id, author_kind, kind, ref,"
            " epoch, ts, lh, header_text, ct, sig, size, received_at) SELECT %s, COALESCE(max(scope_seq), 0) + 1, %s,"
            " 'wg', %s, %s, %s, 'user', 'settings.workgroup', '', 1, now(), 0, '', '', %s, 0, now() FROM hub.event"
            " WHERE scope_id = %s",
            desk.wg,
            uuid7(),
            desk.org,
            desk.wg,
            checkpoints.scene.writer.id,
            bytes(64),
            desk.wg,
        )
    else:
        kept(checkpoints, **workgroup)
    seen = observe(monkeypatch)
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "constraints_unjudged",
        None,
    )  # no device order (WP-29a)
    assert desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is None
    assert [entry.judged for entry in seen] == [{str(desk.wg): False}]
    assert shown(checkpoints).get("detail") == (None if cause is None else told(cause))
    assert events(checkpoints)[-1] == ("waiting", "constraints_unjudged", cause)
    # the same wait again writes nothing and keeps its cause
    written = events(checkpoints)
    assert decided(checkpoints, merge_item(facts()))[0]["reason"] == "constraints_unjudged"
    assert events(checkpoints) == written
    assert shown(checkpoints).get("detail") == (None if cause is None else told(cause))


@pytest.mark.parametrize("change", [{"disputed": True}, {"verdicts": 1}, {"separate": True}])
def test_a_handed_attempt_is_stopped_when_its_workgroup_is_no_longer_judged(
    checkpoints: Checkpoints, change: dict[str, Any]
) -> None:
    """ADR-1316 D-7: the workgroup's kept constraints change after the hand-over (a dispute, passed verdicts, separate
    duties): the next report stops the queued request (`outdated`), counts nothing against the head, and the link
    waits `constraints_unjudged` (WP-29a: no device gets the order)."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    kept(checkpoints, **change)
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "constraints_unjudged",
        None,
    )  # no device order (WP-29a)
    assert desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", ident) == [("cancelled",)]
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1  # nothing handed over again
    assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(0,)]
    assert "refused" not in [name for name, _reason, _code in events(checkpoints)]
    assert assignment(checkpoints)["attempt"] is None


def test_an_assessment_failure_of_an_unjudged_workgroup_counts_nothing(checkpoints: Checkpoints) -> None:
    """The executor refused the handed request on the workgroup's own constraints (`assessment_failed`) before the
    report saw the change: the end is the hub's own stop, never a refusal counted against the head."""
    ready(checkpoints)
    core_repo(checkpoints)
    decided(checkpoints, merge_item(facts()))
    ident = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    kept(checkpoints, verdicts=1)
    desk.execute(
        "UPDATE hub.merge_request SET state = 'refused', reason = 'assessment_failed', ended_at = now() WHERE id = %s",
        ident,
    )
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "constraints_unjudged",
        None,
    )  # no device order (WP-29a)
    assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(0,)]
    assert "refused" not in [name for name, _reason, _code in events(checkpoints)]


@pytest.mark.parametrize(
    ("asked", "reason"), [({"approvals": 1}, "approvals_missing"), ({"green": True}, "checks_not_green")]
)
def test_a_refusal_of_a_judged_workgroups_criteria_waits_for_new_facts(
    checkpoints: Checkpoints, asked: dict[str, Any], reason: str
) -> None:
    """ADR-1316 D-7: a judged workgroup asks for an approval or green checks, and the executor refuses the handed
    request on them (`approvals_missing`, `checks_not_green`): a refusal of exactly the head, as on the device's way.
    The facts stay, no further report counts it again or stops the link, and new facts (the approval, the green
    checks) are handed over again and merge."""
    ready(checkpoints)
    core_repo(checkpoints)
    kept(checkpoints, **asked)
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"  # judged: handed over
    first = request_of(checkpoints)[0]
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.merge_request SET state = 'refused', reason = %s, ended_at = now() WHERE id = %s", reason, first
    )
    for _ in range(merge_requests_rounds()):
        [found] = decided(checkpoints, merge_item(facts()))
        assert (found["state"], found["reason"], found["attempt"]) == ("waiting", "refused", None)
    assert desk.rows("SELECT state, refusals FROM hub.auto_merge_state") == [("waiting", 1)]  # never stopped
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1  # nothing ordered on the same facts
    refused = [(name, code) for name, _reason, code in events(checkpoints) if name == "refused"]
    assert refused == [("refused", "rights_denied")]
    # the approval arrives (new facts): handed over again, and the executor's merge ends the link
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))[0]["state"] == "merging"
    [(second,)] = desk.rows("SELECT id FROM hub.merge_request WHERE state = 'queued'")
    assert second != first
    desk.execute(
        "UPDATE hub.merge_request SET state = 'merged', merge_sha = %s, ended_at = now() WHERE id = %s",
        "c" * 40,
        second,
    )
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))[0]["state"] == "merged"


def merge_requests_rounds() -> int:
    """More reports than `MAX_REFUSALS`: an unclear end would have stopped the link by then."""
    return automerge_store.MAX_REFUSALS + 1


def test_the_hand_over_is_decided_per_workgroup_in_one_read(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One statement answers every workgroup of a report (`constraints.judged`): a workgroup asking for passed verdicts
    and one without kept constraints wait `constraints_unjudged` while another workgroup's link is handed over, and the
    answer is kept for the report's later links."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    strict, without = UUID(str(uuid7())), UUID(str(uuid7()))
    kept(checkpoints, strict, verdicts=1)
    reads: list[set[UUID]] = []
    judged = wg_constraints.judged

    def counted(connection: Any, wgs: Any) -> set[UUID]:
        reads.append(set(wgs))
        return judged(connection, wgs)

    monkeypatch.setattr(wg_constraints, "judged", counted)
    scene_wg = UUID(str(desk.wg))
    keys = ((str(scene_wg), 1, "a"), (str(strict), 1, "b"), (str(without), 1, "c"))
    memo = automerge_store.Prefetched({}, {}, keys=keys)
    with hub.pool.connection() as connection:
        assert automerge_store._judged(connection, cast(Any, SimpleNamespace(wg_id=scene_wg)), memo) is True
        assert automerge_store._judged(connection, cast(Any, SimpleNamespace(wg_id=strict)), memo) is False
        assert automerge_store._judged(connection, cast(Any, SimpleNamespace(wg_id=without)), memo) is False
    assert reads == [{scene_wg, strict, without}]  # one read for the report
    assert memo.judged == {str(scene_wg): True, str(strict): False, str(without): False}
    # the scene's workgroup is judged: its link is handed over in the same hub
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    assert len(desk.rows("SELECT 1 FROM hub.merge_request")) == 1


def test_a_report_naming_a_handed_link_twice_gives_the_device_no_attempt(checkpoints: Checkpoints) -> None:
    """The hand-over keeps the attempt with the link's state (`State.handed`, `_hand_over`), so a later item of the
    same link in the same report sees `Link.handed` and the device never gets the handed attempt."""
    ready(checkpoints)
    core_repo(checkpoints)
    found = decided(checkpoints, merge_item(facts()), merge_item(facts()), merge_item(facts()))
    assert [(entry["state"], entry["attempt"]) for entry in found] == [("merging", None)] * 3
    assert len(checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request")) == 1


@dataclass
class OrgWriter(Writer):
    """The merge writer of the shared provider as the executor sees it: it writes only for `orgs` (`organizations`,
    empty while the provider is not ready)."""

    orgs: frozenset[str] = frozenset()

    def organizations(self) -> frozenset[str]:
        return self.orgs


def test_a_writer_of_another_organization_hands_nothing_over(checkpoints: Checkpoints) -> None:
    """Cross-organization denial: the shared provider writes for organization A only, so a link of organization B is
    never handed to the executor, which would never claim its request; it waits `executor_unavailable`."""
    ready(checkpoints)
    core_repo(checkpoints)
    policy.set_hand_over(True, writable=lambda: frozenset({str(uuid7())}))  # another organization's provider
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "executor_unavailable",
        None,
    )  # no device order (WP-29a)
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert assignment(checkpoints)["attempt"] is None


def test_a_writer_that_is_not_ready_hands_nothing_over(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the key arrives, after a failed delivery or a refusal the provider writes for no organization: nothing is
    handed over, and the set is read once per report from memory."""
    ready(checkpoints)
    core_repo(checkpoints)
    reads: list[int] = []

    def none_ready() -> frozenset[str]:
        reads.append(1)
        return frozenset()

    policy.set_hand_over(True, writable=none_ready)
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "executor_unavailable",
        None,
    )  # no device order (WP-29a)
    assert checkpoints.outbox.desk.rows("SELECT 1 FROM hub.merge_request") == []
    assert len(reads) == 1  # one read for the report, no statement


def test_a_handed_link_whose_organization_stops_being_writable_waits(
    checkpoints: Checkpoints,
) -> None:
    """The provider stops writing for the link's organization after the hand-over (a failed delivery, a refusal): the
    next report stops the queued request (`outdated`), counts nothing against the head and gives the device the
    order."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk = checkpoints.outbox.desk
    orgs = {str(desk.org)}
    policy.set_hand_over(True, writable=lambda: frozenset(orgs))
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    ident = request_of(checkpoints)[0]
    orgs.clear()
    [found] = decided(checkpoints, merge_item(facts()))
    assert (found["state"], found["reason"], found["attempt"]) == (
        "waiting",
        "executor_unavailable",
        None,
    )  # no device order (WP-29a)
    assert desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", ident) == [("cancelled",)]
    assert desk.rows("SELECT refusals FROM hub.auto_merge_state") == [(0,)]
    assert "refused" not in [name for name, _reason, _code in events(checkpoints)]
    assert assignment(checkpoints)["attempt"] is None


def test_a_link_of_the_writers_organization_is_merged_by_the_executor(checkpoints: Checkpoints) -> None:
    """The allowed way: the provider writes for the link's organization, the link is handed over, the executor claims
    the request with that writer and merges it, and the next report ends the link `merged`."""
    ready(checkpoints)
    core_repo(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    writer = OrgWriter(orgs=frozenset({str(desk.org)}))
    policy.set_hand_over(True, writable=writer.organizations)
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merging"
    [(ident, version)] = desk.rows("SELECT id, policy_version FROM hub.merge_request")
    engine = Engine(version_now=version)
    executor.run_pass(hub.pool, hub.clock, assessor=engine, writer=writer)
    assert desk.rows("SELECT state FROM hub.merge_request WHERE id = %s", ident) == [("merged",)]
    assert [call[0] for call in writer.calls] == [str(ident)]
    assert decided(checkpoints, merge_item(facts()))[0]["state"] == "merged"


def counted_decisions(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The facts each report decided a link on in full (`store._facts`); a link `_settled` skips adds nothing."""
    built: list[Any] = []
    decide_facts = automerge_store._facts

    def counted(decision: Any, link: Any, found: Any, now: Any, unread: Any = None, **options: Any) -> None:
        built.append(found)
        decide_facts(decision, link, found, now, unread, **options)  # `records` since #2440

    monkeypatch.setattr(automerge_store, "_facts", counted)
    return built


SAME_BUILD = {"facts": None, "attempt": None}
"""A report item that names no facts of its own: the hub decides on the build it keeps (`report` builds none)."""


def same_build(checkpoints: Checkpoints) -> dict[str, Any]:
    """A report on the build the hub keeps (no new build): the answer's state, reason and attempt."""
    status, body = report(checkpoints, item("clean", auto_merge=SAME_BUILD))
    assert status == 200, body
    found = body["items"][0]["auto_merge"]
    return {name: found[name] for name in ("state", "reason", "attempt")}


@pytest.mark.parametrize("obstacle", ["out_of_scope", "constraints_unjudged", "executor_unavailable"])
def test_a_wait_for_the_hand_over_is_skipped_on_the_same_build_until_its_obstacle_goes(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, obstacle: str
) -> None:
    """Review 2 of #1938 at d2ce784, ADR-1191: with the hand-over on, a link that waits `out_of_scope`,
    `constraints_unjudged` or `executor_unavailable` (an organization the writer cannot write for) is not decided anew
    on the same build while the same obstacle holds (`store._settled`, `_unhandable`); once the obstacle is gone the
    next report on the same build decides it in full and hands it over."""
    ready(checkpoints)
    desk = checkpoints.outbox.desk
    orgs: set[str] = set() if obstacle == "executor_unavailable" else {str(desk.org)}
    core_repo(checkpoints, keep=obstacle != "constraints_unjudged")
    policy.set_hand_over(True, writable=lambda: frozenset(orgs))
    if obstacle == "out_of_scope":
        desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE full_name = 'dfxswiss/agent'")
    built = counted_decisions(monkeypatch)
    held = {"state": "waiting", "reason": obstacle, "attempt": None}
    assert decided(checkpoints, merge_item(facts())) == [held]
    assert len(built) == 1
    # the same build, the same obstacle: the same wait without a decision of the facts
    assert same_build(checkpoints) == held
    assert len(built) == 1
    if obstacle == "out_of_scope":
        desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE full_name = 'dfxswiss/agent'")
    elif obstacle == "constraints_unjudged":
        kept(checkpoints)
    else:
        orgs.add(str(desk.org))
    # the obstacle went: decided in full on the same build, and handed over
    assert same_build(checkpoints) == {"state": "merging", "reason": None, "attempt": None}
    assert len(built) == 2
    assert request_of(checkpoints)[1] == "auto_merge"


def test_a_decision_that_is_no_wait_for_the_hand_over_or_has_no_kept_facts_is_forgotten(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`store._settle` forgets a link whose decision is no wait for the hand-over (a condition fails) and one whose
    report has no kept facts (the link no candidate any more and its facts gone), so neither is skipped later."""
    ready(checkpoints)
    monkeypatch.setattr(automerge_store, "SETTLED", {})
    assert decided(checkpoints, merge_item(facts()))[0]["reason"] == "executor_unavailable"
    assert len(automerge_store.SETTLED) == 1
    # a condition fails on a new build: no wait for the hand-over, forgotten
    checkpoints.outbox.hub.clock.advance(1)
    assert decided(checkpoints, merge_item(facts(review2="defects")))[0]["reason"] == "review2"
    assert automerge_store.SETTLED == {}
    # remembered again on the next build that holds every condition
    checkpoints.outbox.hub.clock.advance(1)
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))[0]["reason"] == "executor_unavailable"
    assert len(automerge_store.SETTLED) == 1
    # the link is no candidate any more and its kept facts are gone: its row stays as it was, and it is forgotten
    assert setting(checkpoints, "off")[0] == 200
    checkpoints.outbox.desk.execute("UPDATE hub.core_pull SET head_sha = %s", "0" * 40)  # its kept facts are stale
    assert same_build(checkpoints)["state"] == "waiting"
    assert automerge_store.SETTLED == {}


def test_the_memory_of_waits_is_bounded(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """`store.SETTLED_MAX`: a wait that would grow the memory beyond its bound empties it first, so it never holds more
    than the bound; the dropped links only cost a full decision."""
    ready(checkpoints)
    other = ("01a29a00-0000-7000-8000-000000000001", 1, "other")
    monkeypatch.setattr(automerge_store, "SETTLED", {other: ()})
    monkeypatch.setattr(automerge_store, "SETTLED_MAX", 1)
    assert decided(checkpoints, merge_item(facts()))[0]["reason"] == "executor_unavailable"
    assert other not in automerge_store.SETTLED
    assert len(automerge_store.SETTLED) == 1
    # the link's own entry is replaced in place, the bound reached
    checkpoints.outbox.hub.clock.advance(1)
    assert decided(checkpoints, merge_item(facts(facts_key=OTHER_FACTS)))[0]["reason"] == "executor_unavailable"
    assert len(automerge_store.SETTLED) == 1
