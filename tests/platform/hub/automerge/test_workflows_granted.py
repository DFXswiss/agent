"""U-HUB-automerge (ADR-1759 section 3; finding 4 of Review 2 of #3831, finding 1 of Review 1 of #4101): a head the
executor's request ended refused for the missing permission `workflows` keeps its facts, so the same facts order nothing
again; once the job `dfx_app.verify` finds that the installation grants `workflows`, exactly that refusal is decided
again once (`automerge.granted`), and the hub orders the head again with the same head and the same kept facts, without
a person and without a read of GitHub. No facts key of any head depends on the grant, so nothing else moves: no other
refusal, no attempt handed over, no stopped link, no request of the merge coordinator. The ended request stays.

Red on the state of #3831: the facts key held a known lack, so states keyed before it and attempts handed over before
the first verification of a start were decided again or stopped as moved; red before it: the link waited `refused`
until a new head or new facts came. Red at a657b18d: a statement whose links were all left alone under their lock ended
the run, so the refusals after them waited (`test_a_link_left_alone_under_its_lock_ends_no_run_early`)."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from agent_hub.automerge import granted, hubdecide, hubfacts, store
from agent_hub.dfx_app import jobs as verify_jobs
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import Account, DfxAppProvider, Verified
from agent_hub.merging import policy
from agent_hub.pulls import told
from tests.platform.hub.automerge.test_decision import facts, ready
from tests.platform.hub.automerge.test_executor_handover import core_repo
from tests.platform.hub.automerge.test_hubdecide import finished, hub_pass, requests, state_of
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG

ACCOUNT = "dfxswiss"
"""The account of the repository of the seed's pull request (`dfxswiss/agent`)."""
MINUTE = timedelta(minutes=1)
MIGRATIONS = Path(__file__).resolve().parents[4] / "src" / "agent_hub" / "db" / "migrations"
WOKEN: list[list[str]] = [[]]
"""The jobs the current test woke, in order (`fresh_memory`)."""


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    woken: list[str] = []
    WOKEN[0] = woken
    monkeypatch.setattr(hubdecide, "wake", woken.append)
    monkeypatch.setattr(verify_jobs, "_PENDING", {})
    monkeypatch.setattr(verify_jobs, "_SEEN", {})
    hubdecide.TRIED.clear()
    yield woken
    hubdecide.TRIED.clear()
    told.TOLD.clear()
    policy.set_hand_over(False)
    policy.configure()


def at(checkpoints: Checkpoints, minutes: float) -> datetime:
    """The hub's clock and `minutes` more."""
    now: datetime = checkpoints.outbox.desk.hub.clock()
    return now + minutes * MINUTE


def ended(checkpoints: Checkpoints, reason: str, when: datetime) -> None:
    """The executor ends the link's open request refused with `reason` at `when` (`merging.executor._record`)."""
    checkpoints.outbox.desk.execute(
        "UPDATE hub.merge_request SET state = 'refused', reason = %s, ended_at = %s WHERE state = 'queued'",
        reason,
        when,
    )


def verified(checkpoints: Checkpoints, before: str | None, after: str | None, when: datetime) -> list[str]:
    """A pass of the job `dfx_app.verify` at `when` whose kept grant of the account's installation was `before` (absent
    with None: the first pass after a start) and is `after` now (`jobs._granted`); the jobs this pass woke (a pass of
    the hub wakes the executor's jobs as well, `hubdecide.wake_writers`)."""
    woken = WOKEN[0]
    mark = len(woken)
    context = SimpleNamespace(pool=checkpoints.outbox.desk.hub.pool, clock=lambda: when)
    verify_jobs._granted(context, {} if before is None else {ACCOUNT: before}, {ACCOUNT: after})
    return woken[mark:]


def requests_of(checkpoints: Checkpoints) -> list[tuple[Any, ...]]:
    """`(state, reason)` of the link's requests, the ended ones first by their end (the test's clock stands still, so
    two requests may share their creation)."""
    rows = checkpoints.outbox.desk.rows(
        "SELECT state, reason FROM hub.merge_request ORDER BY ended_at NULLS LAST, created_at, id"
    )
    return [tuple(row) for row in rows]


def kept_state(checkpoints: Checkpoints) -> tuple[Any, ...]:
    """`(state, reason, refusals, facts_key)` of the link."""
    [row] = checkpoints.outbox.desk.rows("SELECT state, reason, refusals, facts_key FROM hub.auto_merge_state")
    return tuple(row)


def kept_facts(checkpoints: Checkpoints) -> str:
    [(found,)] = checkpoints.outbox.desk.rows("SELECT facts::text FROM hub.core_pull_facts")
    return str(found)


def ordered(checkpoints: Checkpoints, workflows: bool | None = True) -> None:
    """The finished link of a head that changes a workflow file (`workflows`: the kept fact) goes to the executor."""
    ready(checkpoints)
    core_repo(checkpoints)
    finished(checkpoints, facts(**{hubfacts.WORKFLOWS: workflows}))
    assert hub_pass(checkpoints) == 1
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)


def refused(checkpoints: Checkpoints, reason: str, when: datetime) -> None:
    """The open request ends refused with `reason` at `when`, and the hub takes it; passes after it order nothing."""
    ended(checkpoints, reason, when)
    assert hub_pass(checkpoints) == 0
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    hubdecide.TRIED.clear()  # even without the memory of the hub: the same facts order nothing
    assert hub_pass(checkpoints) == 0


def ordered_again(checkpoints: Checkpoints) -> None:
    hubdecide.TRIED.clear()
    assert hub_pass(checkpoints) == 1
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)


def nothing_again(checkpoints: Checkpoints) -> None:
    hubdecide.TRIED.clear()
    assert hub_pass(checkpoints) == 0


@pytest.mark.parametrize("workflows", [True, None])
def test_a_new_grant_orders_the_refused_head_again_exactly_once_with_the_same_facts(
    checkpoints: Checkpoints, workflows: bool | None
) -> None:
    ordered(checkpoints, workflows)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    before, (_state, _reason, refusals, key) = kept_facts(checkpoints), kept_state(checkpoints)
    assert (refusals, key is not None) == (1, True)
    # the lack known: nothing moves, nothing is woken
    assert verified(checkpoints, None, None, at(checkpoints, 2)) == []
    nothing_again(checkpoints)
    # the organization granted it: decided again at once, not after the sweep's wait
    assert verified(checkpoints, None, "write", at(checkpoints, 3)) == [hubdecide.JOB]
    assert kept_state(checkpoints) == ("waiting", "refused", 1, None)  # only its facts key; still one refusal
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]  # the end stays
    assert kept_facts(checkpoints) == before  # the same head and the same kept facts
    # the same grant again, a pass that keeps it and one more that finds it after a start: nothing is ordered twice
    for was in ("write", None):
        verified(checkpoints, was, "write", at(checkpoints, 4))
        nothing_again(checkpoints)
    assert requests(checkpoints) == 2


def test_a_refusal_for_another_reason_and_its_facts_key_stay(checkpoints: Checkpoints) -> None:
    """A state refused for another reason, keyed before the lack was known: neither the known lack nor the grant moves
    its facts key, and nothing is ordered again on the same facts."""
    ordered(checkpoints)
    refused(checkpoints, "github_refused", at(checkpoints, 1))
    kept = kept_state(checkpoints)
    for before, after in ((None, None), (None, "write"), ("write", None), (None, "write")):
        verified(checkpoints, before, after, at(checkpoints, 2))
        nothing_again(checkpoints)
        assert kept_state(checkpoints) == kept
    assert requests_of(checkpoints) == [("refused", "github_refused")]


def test_an_attempt_handed_over_before_the_first_verification_stays_in_the_queue(checkpoints: Checkpoints) -> None:
    """An attempt handed over between a start and the first verification is not stopped as moved when the verification
    names the lack or the grant: its request stays queued (in GitHub's merge queue too), nothing is ordered twice."""
    ordered(checkpoints)
    kept = kept_state(checkpoints)
    for before, after in ((None, None), (None, "write"), ("write", None)):
        verified(checkpoints, before, after, at(checkpoints, 1))
        nothing_again(checkpoints)
        assert kept_state(checkpoints) == kept
        assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert requests_of(checkpoints) == [("queued", None)]


@pytest.mark.parametrize("granted_while_down", [False, True])
def test_a_restart_between_the_refusal_and_the_grant(checkpoints: Checkpoints, granted_while_down: bool) -> None:
    """The refusal is kept in the database, the grant only in memory: after a start the first verification knows no
    grant before it. A lack it finds orders nothing, a later grant orders the head again; a grant it finds itself counts
    as new (the hub cannot tell whether it came while the hub was down) and orders it again once as well."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    if granted_while_down:
        verified(checkpoints, None, "write", at(checkpoints, 2))
    else:
        verified(checkpoints, None, None, at(checkpoints, 2))
        nothing_again(checkpoints)
        verified(checkpoints, None, "write", at(checkpoints, 3))
    ordered_again(checkpoints)
    assert requests(checkpoints) == 2


def test_taken_away_and_granted_again_counts_towards_the_stop(checkpoints: Checkpoints) -> None:
    """Each new grant decides again the refusals before it once; a refusal after the grant waits for the next one. The
    refusals stay counted, so a head GitHub keeps refusing stops after `MAX_REFUSALS`, and a stopped link is never
    decided again by a grant. While the permission stays missing nothing is ordered, however many passes run."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    for _ in range(5):
        verified(checkpoints, None, None, at(checkpoints, 2))
        nothing_again(checkpoints)
    verified(checkpoints, None, "write", at(checkpoints, 3))
    ordered_again(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 4))  # refused again after the grant
    assert kept_state(checkpoints)[:3] == ("waiting", "refused", 2)
    verified(checkpoints, "write", "write", at(checkpoints, 5))  # the grant unchanged: waits
    nothing_again(checkpoints)
    verified(checkpoints, "write", "read", at(checkpoints, 6))  # taken away
    nothing_again(checkpoints)
    verified(checkpoints, "read", "write", at(checkpoints, 7))  # granted again
    ordered_again(checkpoints)
    ended(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 8))
    assert hub_pass(checkpoints) == 0
    assert kept_state(checkpoints)[:3] == ("stopped", "stopped", store.MAX_REFUSALS)
    verified(checkpoints, "read", "write", at(checkpoints, 9))
    nothing_again(checkpoints)
    assert kept_state(checkpoints)[:2] == ("stopped", "stopped")
    assert requests(checkpoints) == 3


def test_a_request_of_the_coordinator_is_not_decided_again(checkpoints: Checkpoints) -> None:
    """Only the hub's requests of auto-merge (origins `auto_merge`, `merge_order`) are decided again: a request of
    another origin with the same key, here the merge coordinator's, changes no state."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET origin = 'coordinator'")
    kept = kept_state(checkpoints)
    verified(checkpoints, None, "write", at(checkpoints, 2))
    nothing_again(checkpoints)
    assert kept_state(checkpoints) == kept


def test_a_failed_statement_is_repeated_at_the_next_pass(checkpoints: Checkpoints, fresh_memory: list[str]) -> None:
    """A new grant whose statement failed stays pending with the time of the pass that found it, and the next pass
    decides it again although it finds no new grant; a grant gone again before that is dropped."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    broken = SimpleNamespace(pool=None, clock=lambda: at(checkpoints, 2))
    mark = len(fresh_memory)
    with pytest.raises(AttributeError):
        verify_jobs._granted(broken, {ACCOUNT: None}, {ACCOUNT: "write"})
    assert {ACCOUNT: at(checkpoints, 2)} == verify_jobs._PENDING
    assert fresh_memory[mark:] == []  # nothing decided, nothing woken
    assert verified(checkpoints, "write", "write", at(checkpoints, 3)) == [hubdecide.JOB]
    assert verify_jobs._PENDING == {}
    ordered_again(checkpoints)
    # a pending grant taken away before its next pass is dropped
    with pytest.raises(AttributeError):
        verify_jobs._granted(broken, {ACCOUNT: None}, {ACCOUNT: "write"})
    verified(checkpoints, "write", None, at(checkpoints, 4))
    assert verify_jobs._PENDING == {}


def second_link(checkpoints: Checkpoints) -> None:
    """A second link (`OTHER`) refused for the missing permission like the first: its link, its state with an attempt
    of its own and the hub's refused request of that attempt, copied from the first."""
    desk, attempt = checkpoints.outbox.desk, str(uuid4())
    desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed, linked_by, outcome,"
        " outcome_at, outcome_seen_at, assignee_id, same_epoch, same_tag) SELECT wg_id, epoch, %s, task_id, session_id,"
        " created_at, sealed, linked_by, outcome, outcome_at, outcome_seen_at, assignee_id, same_epoch, same_tag"
        " FROM hub.pr_link WHERE tag = %s",
        OTHER,
        TAG,
    )
    desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, head_key, facts_key, attempt, refusals,"
        " updated_at, restarted, classed, dispatched, method, readied, told_key, ordered, reason_detail, head_sha,"
        " class_reason, handed, untold) SELECT wg_id, epoch, %s, state, reason, head_key, facts_key, attempt, refusals,"
        " updated_at, restarted, classed, dispatched, method, readied, told_key, %s::uuid, reason_detail, head_sha,"
        " class_reason, handed, untold FROM hub.auto_merge_state WHERE tag = %s",
        OTHER,
        attempt,
        TAG,
    )
    desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, order_id, policy_version, idempotency_key, state, reason, cancel_requested, attempts, lease_until,"
        " merge_sha, created_at, updated_at, ended_at, claim_id, enqueued_at, looked_at, blockers, person_act)"
        " SELECT gen_random_uuid(), org_id, wg_id, repo, number + 1, base, head_sha, actor_kind, actor_id, origin,"
        " grant_id, order_id, policy_version, %s, state, reason, cancel_requested, attempts, lease_until, merge_sha,"
        " created_at, updated_at, ended_at, claim_id, enqueued_at, looked_at, blockers, person_act"
        " FROM hub.merge_request WHERE state = 'refused'",
        f"auto-{attempt}",
    )


def test_a_link_left_alone_under_its_lock_ends_no_run_early(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A statement whose links were all left alone under their lock (their row changed while it waited) changed none,
    but more refusals follow: the run goes on after the last request it found and decides them, and ends when a
    statement finds fewer than `PER_STATEMENT`. Red before: the run ended at the first statement that changed none."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    second_link(checkpoints)
    monkeypatch.setattr(granted, "PER_STATEMENT", 1)  # one link per statement: the first finds only the locked one
    desk = checkpoints.outbox.desk
    [(first, other)] = desk.rows(
        "SELECT (array_agg(s.tag ORDER BY m.wg_id, m.idempotency_key))[1],"
        " (array_agg(s.tag ORDER BY m.wg_id, m.idempotency_key))[2] FROM hub.merge_request m"
        " JOIN hub.auto_merge_state s ON s.wg_id = m.wg_id AND textcat('auto-', s.ordered::text) = m.idempotency_key"
    )
    done: list[int | Exception] = []

    def run() -> None:
        try:
            done.append(granted.decide_again(desk.hub.pool, [ACCOUNT], at(checkpoints, 2)))
        except Exception as failed:  # reported by the assertion below
            done.append(failed)

    worker = threading.Thread(target=run, name="decide_again")
    with owner.transaction():
        # a report changes the first link meanwhile: the run's first statement finds it and waits for its lock
        owner.execute("UPDATE hub.auto_merge_state SET reason = 'checks' WHERE tag = %s", (first,))
        worker.start()
        # pg_locks is read live; pg_stat_activity would stay as it was first read in this transaction
        blocking = "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted AND %s = ANY(pg_blocking_pids(pid)))"
        deadline = time.monotonic() + 10
        while owner.execute(blocking, (owner.info.backend_pid,)).fetchone() != (True,):
            assert time.monotonic() < deadline, "the run never waited for the lock of the first link"
            time.sleep(0.001)
    worker.join(10)
    assert done == [1]  # the first link left alone under its lock, the second decided again
    rows = desk.rows("SELECT tag, reason, facts_key IS NULL FROM hub.auto_merge_state")
    assert sorted(tuple(row) for row in rows) == sorted([(first, "checks", False), (other, "refused", True)])


def test_a_refusal_taken_over_after_the_grants_run_is_decided_at_the_next_pass(checkpoints: Checkpoints) -> None:
    """The executor refused the request before the grant, but the link is still `merging` when the grant's run goes:
    the job keeps the account's grant, and once the hub's decision took the refusal over, the next pass decides the
    link again although it finds no new grant. Red before: the link waited `refused` until the next grant."""
    ordered(checkpoints)
    ended(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))  # the hub has not taken it over yet
    assert state_of(checkpoints)[0] == "merging"
    assert verified(checkpoints, None, "write", at(checkpoints, 2)) == []  # nothing to change yet: nothing woken
    assert ACCOUNT in verify_jobs._PENDING  # kept for the next pass
    assert hub_pass(checkpoints) == 0  # the hub takes the refusal over
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    assert verified(checkpoints, "write", "write", at(checkpoints, 3)) == [hubdecide.JOB]
    assert verify_jobs._PENDING == {}
    ordered_again(checkpoints)
    assert requests(checkpoints) == 2


def test_a_grant_without_a_link_in_transit_is_not_kept(checkpoints: Checkpoints) -> None:
    """Without a link still `merging` on a refused request the grant is not kept: an attempt still open (its request
    queued) keeps nothing, and a later pass without a new grant decides nothing."""
    ordered(checkpoints)
    verified(checkpoints, None, "write", at(checkpoints, 1))
    assert verify_jobs._PENDING == {}
    ended(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 2))  # refused after the grant
    assert hub_pass(checkpoints) == 0
    verified(checkpoints, "write", "write", at(checkpoints, 3))
    nothing_again(checkpoints)


def test_the_job_compares_with_the_grant_it_saw_last(checkpoints: Checkpoints) -> None:
    """A grant another path's verification kept between two passes of the job still counts as new: the job compares
    with the levels it saw at the end of its own last pass (`jobs._SEEN`), not with the provider's memory before it."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    levels: dict[str, str | None] = {ACCOUNT: None}
    provider = SimpleNamespace(
        key_fingerprint="k",
        identity=SimpleNamespace(app_id=1),
        verify=lambda: None,
        status=lambda: {"installation_id": 2},
        granted_levels=lambda _permission: dict(levels),
    )
    context = SimpleNamespace(pool=checkpoints.outbox.desk.hub.pool, clock=lambda: at(checkpoints, 2))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(shared, "current", lambda: provider)
        patch.setattr(verify_jobs, "_further", lambda _provider: None)
        patch.setattr(verify_jobs, "_head_read", lambda _context, _provider: None)
        assert verify_jobs.verify(context) == 1
        nothing_again(checkpoints)
        levels[ACCOUNT] = "write"  # kept by another verification before the job's next pass
        assert verify_jobs.verify(context) == 1
    ordered_again(checkpoints)


def test_a_failed_account_still_wakes_the_links_already_changed(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The statement of a later account fails: the links of the accounts before it are changed already, so the hub's
    decisions are woken all the same; the failed account stays pending."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    real = granted.decide_again

    def failing(pool: Any, accounts: Any, since: datetime) -> int:
        if list(accounts) == ["zz-later"]:
            raise RuntimeError("the statement failed")
        return real(pool, accounts, since)

    monkeypatch.setattr(granted, "decide_again", failing)
    woken = WOKEN[0]
    mark = len(woken)
    context = SimpleNamespace(pool=checkpoints.outbox.desk.hub.pool, clock=lambda: at(checkpoints, 2))
    with pytest.raises(RuntimeError):
        verify_jobs._granted(context, {}, {ACCOUNT: "write", "zz-later": "write"})
    assert woken[mark:] == [hubdecide.JOB]
    assert set(verify_jobs._PENDING) == {"zz-later"}
    ordered_again(checkpoints)


def test_decide_again_never_moves_updated_at_back(checkpoints: Checkpoints) -> None:
    """A grant found before the link's last change clears its facts key but keeps its newer `updated_at`."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.auto_merge_state SET updated_at = %s", at(checkpoints, 10))
    assert granted.decide_again(desk.hub.pool, [ACCOUNT], at(checkpoints, 2)) == 1
    [(updated, key)] = desk.rows("SELECT updated_at, facts_key FROM hub.auto_merge_state")
    assert (updated, key) == (at(checkpoints, 10), None)


def test_the_statement_names_the_reason_of_its_partial_index() -> None:
    """The statement names the executor's reason as a literal, as the predicate of `merge_request_workflows_refused`
    does (a parameter would prove no partial index), so both follow `merging.policy.WORKFLOWS_REFUSED`."""
    assert f"m.reason = '{policy.WORKFLOWS_REFUSED}'" in granted._REFUSED
    migration = MIGRATIONS / "20261228225500_auto_merge_state_refused.sql"
    assert f"reason = '{policy.WORKFLOWS_REFUSED}'" in migration.read_text(encoding="utf-8")


def test_the_grant_levels_come_from_the_kept_verifications_in_memory() -> None:
    """`DfxAppProvider.granted_levels` names the level of a permission for the provider's own installation and for each
    further one by its account in lower case, from memory: no request and no statement (KONZEPT E-93, ADR-1191)."""
    further = SimpleNamespace(account=Account(2, "Other"), permissions={"workflows": "read"})
    provider: Any = SimpleNamespace(
        _account=Account(1, "DFXswiss"),
        _verified=Verified(0.0, {"workflows": "write", "contents": "write"}),
        _further={9: further},
    )
    assert DfxAppProvider.granted_levels(provider, "workflows") == {"dfxswiss": "write", "other": "read"}
    provider._verified = None  # refused: nothing of the own installation is kept
    assert DfxAppProvider.granted_levels(provider, "workflows") == {"other": "read"}
