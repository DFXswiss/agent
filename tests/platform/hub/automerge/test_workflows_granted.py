"""U-HUB-automerge (ADR-1759 section 3; finding 4 of Review 2 of #3831, finding 1 of Review 1 of #4101): a head the
executor's request ended refused for the missing permission `workflows` keeps its facts, so the same facts order nothing
again; once a verification newer than that refusal shows that the installation grants `workflows`, the job
`dfx_app.verify` decides exactly that refusal again (`automerge.granted`), and the hub orders the head again with the
same head and the same kept facts, without a person and without a read of GitHub. No facts key of any head depends on
the grant, so nothing else moves: no other refusal, no attempt handed over, no stopped link, no request of the merge
coordinator. The ended request stays.

The job compares with nothing it saw before (Review 2 of #4187 at 3a67f86b): every pass decides again the refusals that
ended before a kept verification showing the grant, at most once per verification, so a revocation and grant between two
passes, a token exchange GitHub refused between two verifications that both show the grant, a restart of the hub, a
failed pass and a failed later page leave no refusal undecided, and a refusal GitHub repeats while the grant says
`write` is decided again once per newer verification; it counts nothing towards `store.MAX_REFUSALS`, so it never stops
the link (Review 2 of #4187 at 0e71c55e, finding 1b; Review 1 of #4332 at 36cf67d7). The placeholder is kept only where
the hub watches the grant (`policy.grant_watched`, Review 2 of #4187 at 515e2272, finding 2), and a link another
transaction holds is skipped for the next pass (finding 3). Red at 3a67f86b: the job only
acted on a change of the grant it saw (`jobs._SEEN`), so those heads stayed refused for good, and a failed second page
woke nothing.

Every pass here is the job's real pass (`jobs.verify`, with a provider of the test), its wake the real one up to the
loop of the woken job (`fresh_memory`), and the hub's next decision after it keeps what the hub remembers as the job's
wake left it (Review 2 of #4101, finding 7)."""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import threading
from collections.abc import Callable, Iterator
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
from agent_hub.jobs import runner as job_runner
from agent_hub.merging import policy
from agent_hub.merging.requests import EXECUTE_JOB
from agent_hub.pulls import told
from tests.platform.hub.automerge.test_decision import decided, facts, merge_item, ready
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
WAKES: dict[str, asyncio.Event] = {}
"""The event that ends the wait of each wakeable job of the current test (`fresh_memory`)."""


class Loop:
    """The running loop of a wakeable job as the real wake meets it (`agent_hub.jobs.runner.wake`, `_LOOPS`): what it is
    handed runs at once, and the job's name is noted in `woken`."""

    def __init__(self, name: str, woken: list[str]) -> None:
        self.name, self.woken = name, woken

    def call_soon_threadsafe(self, callback: Any, *args: Any) -> None:
        self.woken.append(self.name)
        callback(*args)


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Iterator[list[str]]:
    """The jobs the hub's decisions wake run in this process (`job_runner._LOOPS`), so every wake is the real one
    (`hubdecide.again`, `hubdecide.wake_writers`, `agent_hub.jobs.wake`) and its effect is seen (`WAKES`). The hub of
    a test starts first: its start without a token source names the grant unwatched (`app._merging_stopped`)."""
    if "checkpoints" in request.fixturenames:
        request.getfixturevalue("checkpoints")
    woken: list[str] = []
    WOKEN[0] = woken
    WAKES.clear()
    for name in (hubdecide.JOB, hubdecide.READY_JOB, EXECUTE_JOB):
        WAKES[name] = asyncio.Event()
        loop: Any = Loop(name, woken)  # stands in for the job's event loop
        monkeypatch.setitem(job_runner._LOOPS, name, (loop, WAKES[name]))
    hubdecide.WAITING.clear()
    policy.set_grant_watched(True)  # the shared provider's job watches the grant, as on the hub that runs it
    yield woken
    hubdecide.WAITING.clear()
    told.TOLD.clear()
    policy.set_hand_over(False)
    policy.set_grant_watched(False)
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


class Provider:
    """The shared provider the job `dfx_app.verify` verifies (`shared.current`): its own verification passes at the
    time `when` gives and keeps the level of each account (`levels`, replaced by `found` when named); `further` runs
    while the further installations are verified (`verify_further`), after the provider's own verification. What it
    keeps answers `granted_at` as `DfxAppProvider.granted_at` does: the time of the verification of every account whose
    level is the asked one."""

    key_fingerprint = "k"
    identity = SimpleNamespace(app_id=1)

    def __init__(
        self,
        levels: dict[str, str | None],
        when: Callable[[], datetime],
        further: Any = None,
        found: dict[str, str | None] | None = None,
    ) -> None:
        self.levels, self.when, self.further, self.found = levels, when, further, found
        self.verified_at: datetime | None = None

    def verify(self) -> None:
        """The provider's own verification passes at `when` and keeps what it `found`, when named."""
        self.verified_at = self.when()
        if self.found is not None:
            self.levels = dict(self.found)

    def status(self) -> dict[str, int]:
        return {"installation_id": 2}

    def granted_at(self, _permission: str, level: str) -> dict[str, float]:
        assert self.verified_at is not None
        return {account: self.verified_at.timestamp() for account, kept in self.levels.items() if kept == level}

    def granted_levels(self, _permission: str) -> dict[str, str | None]:
        """What the job read before Review 2 of #4187 at 3a67f86b, so the red run of these tests on that state fails on
        its rule and not on a missing name."""
        return dict(self.levels)

    def verify_further(self) -> dict[int, Any]:
        if self.further is not None:
            self.further()
        return {}


def job_pass(checkpoints: Checkpoints, provider: Provider, pool: Any = None) -> list[str]:
    """One real pass of the job `dfx_app.verify` (`jobs.verify`) with `provider`, on the hub's pool unless `pool` is
    named; the jobs this pass woke (a pass of the hub wakes the executor's jobs as well, `hubdecide.wake_writers`)."""
    woken = WOKEN[0]
    mark = len(woken)
    context = SimpleNamespace(
        pool=checkpoints.outbox.desk.hub.pool if pool is None else pool,
        clock=provider.when,
        config=SimpleNamespace(features=None),  # the switch of the head read installation is off
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(shared, "current", lambda: provider)
        assert verify_jobs.verify(context) == 1
    return woken[mark:]


def verified(checkpoints: Checkpoints, level: str | None, when: datetime, pool: Any = None) -> list[str]:
    """A pass of the job `dfx_app.verify` whose verification at `when` finds the account's level `level`, with a
    provider of its own, as after a start of the hub (`jobs.verify`); the jobs this pass woke."""
    return job_pass(checkpoints, Provider({ACCOUNT: level}, lambda: when), pool)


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
    hubdecide.WAITING.clear()  # even without the memory of the hub: the same facts order nothing
    assert hub_pass(checkpoints) == 0


def ordered_again(checkpoints: Checkpoints) -> None:
    """The hub's next pass orders the link again, with what the hub remembers (`hubdecide.WAITING`) as the job's wake
    left it (`hubdecide.again`): nothing here clears it."""
    assert hub_pass(checkpoints) == 1
    assert state_of(checkpoints)[:4] == ("merging", None, True, True)


def nothing_again(checkpoints: Checkpoints) -> None:
    hubdecide.WAITING.clear()
    assert hub_pass(checkpoints) == 0


@pytest.mark.parametrize("workflows", [True, None])
def test_a_grant_orders_the_refused_head_again_once_with_the_same_facts(
    checkpoints: Checkpoints, workflows: bool | None
) -> None:
    ordered(checkpoints, workflows)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    before, (_state, _reason, refusals, key) = kept_facts(checkpoints), kept_state(checkpoints)
    # a refusal about the installation counts nothing against the head; it waits for a new head or the grant
    assert (refusals, key) == (0, store.LACKING_FACTS)
    # the lack known: nothing moves, nothing is woken
    assert verified(checkpoints, None, at(checkpoints, 2)) == []
    nothing_again(checkpoints)
    # the hub leaves the link alone on the same build (Review 2 of #4101, finding 7: the real path from the job's pass
    # to the new decision, nothing clears that memory but the job's wake)
    [waiting] = hubdecide.WAITING.values()
    assert waiting.until is not None  # it waits on the same build (`hubdecide.TRIED_SECONDS`)
    assert not WAKES[hubdecide.JOB].is_set()
    # the organization granted it: decided again at once, not after the sweep's wait
    assert verified(checkpoints, "write", at(checkpoints, 3)) == [hubdecide.JOB]
    # the wake of the job's real pass (`hubdecide.again`): due now
    assert [entry.until for entry in hubdecide.WAITING.values()] == [None]
    assert WAKES[hubdecide.JOB].is_set()  # the real wake ended the wait of the sweep (`agent_hub.jobs.wake`)
    assert kept_state(checkpoints) == ("waiting", "refused", 0, None)  # only its facts key; no refusal counted
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]  # the end stays
    assert kept_facts(checkpoints) == before  # the same head and the same kept facts
    # more passes that show the grant, the same verification and newer ones: nothing is ordered twice
    for minutes in (3, 4, 5):
        assert verified(checkpoints, "write", at(checkpoints, minutes)) == []
        nothing_again(checkpoints)
    assert requests(checkpoints) == 2


def test_a_refusal_for_another_reason_and_its_facts_key_stay(checkpoints: Checkpoints) -> None:
    """A state refused for another reason: neither the known lack nor the grant moves its facts key, and nothing is
    ordered again on the same facts."""
    ordered(checkpoints)
    refused(checkpoints, "github_refused", at(checkpoints, 1))
    kept = kept_state(checkpoints)
    for minutes, level in ((2, None), (3, "write"), (4, None), (5, "write")):
        assert verified(checkpoints, level, at(checkpoints, minutes)) == []
        nothing_again(checkpoints)
        assert kept_state(checkpoints) == kept
    assert requests_of(checkpoints) == [("refused", "github_refused")]


def test_an_attempt_handed_over_stays_in_the_queue(checkpoints: Checkpoints) -> None:
    """An attempt handed over is not stopped as moved when a verification names the lack or the grant: its request stays
    queued (in GitHub's merge queue too), nothing is ordered twice."""
    ordered(checkpoints)
    kept = kept_state(checkpoints)
    for minutes, level in ((1, None), (2, "write"), (3, None)):
        assert verified(checkpoints, level, at(checkpoints, minutes)) == []
        nothing_again(checkpoints)
        assert kept_state(checkpoints) == kept
        assert state_of(checkpoints)[:4] == ("merging", None, True, True)
    assert requests_of(checkpoints) == [("queued", None)]


def started() -> None:
    """A start of the hub: the job's module loaded afresh, so nothing a pass before kept in it is left."""
    importlib.reload(verify_jobs)


@pytest.mark.parametrize("granted_while_down", [False, True])
def test_a_restart_between_the_refusal_and_the_grant(checkpoints: Checkpoints, granted_while_down: bool) -> None:
    """The refusal is kept in the database, the job keeps nothing: the first pass after a start whose verification shows
    the grant decides the refusal before it, whether the grant came while the hub was down or later."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    started()
    if granted_while_down:
        assert verified(checkpoints, "write", at(checkpoints, 2)) == [hubdecide.JOB]
    else:
        assert verified(checkpoints, None, at(checkpoints, 2)) == []
        nothing_again(checkpoints)
        assert verified(checkpoints, "write", at(checkpoints, 3)) == [hubdecide.JOB]
    ordered_again(checkpoints)
    assert requests(checkpoints) == 2


def test_a_refusal_after_the_first_pass_after_a_start_is_decided_again(checkpoints: Checkpoints) -> None:
    """Review 2 of #4187 at 3a67f86b: the hub starts while an attempt is open, the first pass shows the grant (nothing
    to decide yet), then GitHub refuses the merge for the missing permission (a token exchange answered `422`
    meanwhile), and the next pass shows the grant again: the refusal is decided again. Red at 3a67f86b: the first pass
    after the start kept `write` as the grant it saw (`jobs._SEEN`), the next saw no change, and the head stayed
    refused."""
    ordered(checkpoints)
    started()
    assert verified(checkpoints, "write", at(checkpoints, 1)) == []
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 2))
    assert job_pass(checkpoints, Provider({ACCOUNT: "write"}, lambda: at(checkpoints, 3))) == [hubdecide.JOB]
    ordered_again(checkpoints)
    assert requests(checkpoints) == 2


@pytest.mark.parametrize(
    "between",
    ["revoked_and_granted_between_passes", "exchange_refused_between_write_verifications", "another_unresolved"],
)
def test_a_refusal_between_two_passes_that_both_show_the_grant_is_decided_again(
    checkpoints: Checkpoints, between: str
) -> None:
    """Review 2 of #4187 at 3a67f86b: the job's pass shows `workflows: write`; before its next pass a scope's
    verification sees the grant taken back (while another installation's listing is unresolved), or GitHub answers the
    token exchange `422`, and the merge is refused `workflows_permission_missing`; the next pass shows `write` again.
    The job decides that refusal again, as its verification is newer than the refusal. Red at 3a67f86b: the job saw
    `write` before and after (`_SEEN`), found no change, and the head stayed refused for good."""
    ordered(checkpoints)
    levels: dict[str, str | None] = {ACCOUNT: "write"}
    if between == "another_unresolved":
        levels["zz-other"] = None  # another installation without a definite answer: nothing of it is decided
    now = [at(checkpoints, 1)]
    provider = Provider(levels, lambda: now[0])
    assert job_pass(checkpoints, provider) == []  # the attempt is open: nothing to decide
    if between == "revoked_and_granted_between_passes":
        provider.levels[ACCOUNT] = "read"  # a scope's verification between the passes sees it taken back
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 2))
    provider.levels[ACCOUNT] = "write"  # back before the job's next pass
    now[0] = at(checkpoints, 3)
    assert job_pass(checkpoints, provider) == [hubdecide.JOB]
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]


def test_a_refusal_github_repeats_while_the_grant_says_write_is_decided_once_per_verification_and_never_stops(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #4187 at 0e71c55e, finding 1b, kept by Review 1 of #4332 at 36cf67d7: GitHub keeps refusing a head
    while every verification shows the grant. The refusal says something about the installation, not about the head,
    so it counts nothing towards `MAX_REFUSALS` and never stops the link - a grant given later merges it at once: each
    refusal is decided again by the first verification after it, once - a second pass on the same verification and
    passes while the grant is missing order nothing, which is the pause -, and every attempt is a new request written
    at most once. Red at 36cf67d7: the third refusal stopped the link for good, also when GitHub had revoked the grant
    during a listing and granted it again later."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    for minutes in (2, 3):
        assert verified(checkpoints, None, at(checkpoints, minutes)) == []  # while it is missing: nothing
        nothing_again(checkpoints)
    assert verified(checkpoints, "write", at(checkpoints, 4)) == [hubdecide.JOB]
    ordered_again(checkpoints)
    for attempt in range(store.MAX_REFUSALS + 1):
        minutes = 5 + 2 * attempt
        refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, minutes))  # GitHub refuses again
        assert kept_state(checkpoints) == ("waiting", "refused", 0, store.LACKING_FACTS)
        assert verified(checkpoints, "write", at(checkpoints, minutes - 1)) == []  # the same verification: the pause
        nothing_again(checkpoints)
        assert verified(checkpoints, "write", at(checkpoints, minutes + 1)) == [hubdecide.JOB]  # the next one
        ordered_again(checkpoints)
    assert requests_of(checkpoints) == [
        *[("refused", policy.WORKFLOWS_REFUSED)] * (store.MAX_REFUSALS + 2),
        ("queued", None),
    ]
    refused(checkpoints, "github_refused", at(checkpoints, 20))  # a refusal for another reason still counts
    assert kept_state(checkpoints)[:3] == ("waiting", "refused", 1)


def test_without_a_watched_grant_new_facts_order_the_refused_head_again(checkpoints: Checkpoints) -> None:
    """Review 2 of #4187 at 515e2272, finding 2: the organization's own installation is the writer (`writer=yes`, no
    shared provider), so no job watches the grant of `workflows` (`policy.grant_watched`). A refusal for it keeps the
    facts of its attempt, not `store.LACKING_FACTS`, so new facts of the same head - here after the organization
    granted the permission and develop moved - order it again, as before #4187. Red at 515e2272: the refusal kept the
    placeholder, whose clearing job ends without a provider, and the head waited `refused` for good."""
    policy.set_grant_watched(False)
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    (_state, _reason, refusals, key) = kept_state(checkpoints)
    assert (refusals, key not in (None, store.LACKING_FACTS)) == (0, True)  # the facts of the attempt, not counted
    finished(checkpoints, facts(**{hubfacts.WORKFLOWS: True, "facts_key": "E" * 42 + "A"}))  # new facts of the head
    hubdecide.WAITING.clear()
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]


def test_a_placeholder_kept_under_a_watched_grant_is_ordered_again_without_one(checkpoints: Checkpoints) -> None:
    """Review 2 of #4332 at ac68ad7f, finding 4: the refusal for the missing permission `workflows` kept
    `store.LACKING_FACTS` while the hub watched the grant; after an upgrade, or the move to the organization's own
    installation, nothing watches it any more (`policy.grant_watched` false). New facts of the same head order it
    again, as for a refusal kept without a watcher. Red at ac68ad7f: the stored placeholder kept the head waiting
    `refused` for good, since no watcher would ever clear it."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    assert kept_state(checkpoints)[3] == store.LACKING_FACTS
    policy.set_grant_watched(False)
    finished(checkpoints, facts(**{hubfacts.WORKFLOWS: True, "facts_key": "F" * 42 + "A"}))  # new facts of the head
    hubdecide.WAITING.clear()
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]


def refusals_audited(checkpoints: Checkpoints) -> int:
    """The `pr.auto_merge` rows `refused` of the link: each one a refusal the task is told of."""
    [(count,)] = checkpoints.outbox.desk.rows(
        "SELECT count(*) FROM hub.audit WHERE action = %s AND detail ->> 'event' = 'refused'", store.AUDIT
    )
    return int(count)


def test_new_facts_of_the_same_head_order_nothing_while_the_permission_is_missing(checkpoints: Checkpoints) -> None:
    """Review 1 of #4187 at f012c1f7: while the hub watches the grant, new facts of the same head - develop moves, and
    the comparison of the base is part of the facts key - must not order a refusal for the missing permission
    `workflows` again: one attempt, one refusal told, however often develop moves while the
    permission is missing; once a verification shows the grant, the head is ordered again. Red at f012c1f7: every
    move of develop ordered the head again, GitHub refused it again, and the task heard one more `refused`, without an
    end."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    for moved in range(1, 4):
        # develop moved: the same head with new facts (`support.kept_facts` keys the test's facts key with them)
        finished(checkpoints, facts(**{hubfacts.WORKFLOWS: True, "facts_key": f"{'D' * 41}{moved}A"}))
        nothing_again(checkpoints)
        assert kept_state(checkpoints)[:3] == ("waiting", "refused", 0)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED)]
    assert refusals_audited(checkpoints) == 1
    assert verified(checkpoints, "write", at(checkpoints, 5)) == [hubdecide.JOB]
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]


def test_a_new_head_after_the_refusal_is_ordered_once_its_conditions_hold(checkpoints: Checkpoints) -> None:
    """Review 1 of #4187 at 947e4d6d: head A is refused for the missing permission `workflows`; head B, without a
    workflow file, first misses a condition (changes requested), then meets every one: B is ordered, without a grant.
    Red at 947e4d6d: the first report of B kept the placeholder `store.LACKING_FACTS` with B's head key, so at the next
    report B was no new head and waited `refused` for ever."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    head_b = {hubfacts.WORKFLOWS: False, "head_key": "N" * 42 + "A"}
    # a device's report decides B and keeps its waiting (the hub's own pass keeps only an order, `hubdecide`)
    decided(checkpoints, merge_item(facts(**head_b, facts_key="B" * 42 + "A", changes_requested=True)))
    assert state_of(checkpoints)[1] not in (None, "refused")  # B decided: it waits for the missing condition
    assert requests(checkpoints) == 1
    finished(checkpoints, facts(**head_b, facts_key="C" * 42 + "A"))
    hubdecide.WAITING.clear()
    ordered_again(checkpoints)
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]


def test_a_request_of_the_coordinator_is_not_decided_again(checkpoints: Checkpoints) -> None:
    """Only the hub's requests of auto-merge (origins `auto_merge`, `merge_order`) are decided again: a request of
    another origin with the same key, here the merge coordinator's, changes no state."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    checkpoints.outbox.desk.execute("UPDATE hub.merge_request SET origin = 'coordinator'")
    kept = kept_state(checkpoints)
    assert verified(checkpoints, "write", at(checkpoints, 2)) == []
    nothing_again(checkpoints)
    assert kept_state(checkpoints) == kept


def test_a_failed_pass_is_decided_by_the_next_one(checkpoints: Checkpoints, fresh_memory: list[str]) -> None:
    """A pass whose statement fails decides and wakes nothing; the next pass that shows the grant decides the refusal,
    with nothing the job kept."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    broken = SimpleNamespace()  # a pool without connections: the statement fails, the verification stands
    mark = len(fresh_memory)
    assert verified(checkpoints, "write", at(checkpoints, 2), broken) == []
    assert fresh_memory[mark:] == []
    assert verified(checkpoints, "write", at(checkpoints, 3)) == [hubdecide.JOB]
    ordered_again(checkpoints)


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


class SecondFails:
    """The hub's pool whose second connection of a run fails: the first statement of `decide_again` commits, the
    second one raises."""

    def __init__(self, pool: Any) -> None:
        self.pool, self.given = pool, 0

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        self.given += 1
        if self.given == 2:
            raise RuntimeError("the second statement failed")
        with self.pool.connection() as connection:
            yield connection


def test_a_failed_second_page_still_wakes_the_states_the_first_changed(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, fresh_memory: list[str]
) -> None:
    """`jobs.py:108-118` with `granted.py:149-152` (Review 2 of #4187 at 1b96196d): the first page of the run clears
    a state and commits, the second statement fails. The run raises `granted.Interrupted` with that count, so the pass
    wakes the hub's decisions for the state already cleared; the next pass decides the second. Red at 3a67f86b: the
    exception lost the count, the pass woke nothing, and the retry found nothing left to change on the first page."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    second_link(checkpoints)
    monkeypatch.setattr(granted, "PER_STATEMENT", 1)  # one refusal per statement: two pages
    pool = SecondFails(checkpoints.outbox.desk.hub.pool)
    assert verified(checkpoints, "write", at(checkpoints, 2), pool) == [hubdecide.JOB]
    [(cleared,)] = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.auto_merge_state WHERE facts_key IS NULL")
    assert cleared == 1
    assert verified(checkpoints, "write", at(checkpoints, 3)) == [hubdecide.JOB]
    [(cleared,)] = checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.auto_merge_state WHERE facts_key IS NULL")
    assert cleared == 2


def links_in_order(checkpoints: Checkpoints) -> tuple[str, str]:
    """The tags of the two links in the order the run probes their requests (the partial index's)."""
    [(first, other)] = checkpoints.outbox.desk.rows(
        "SELECT (array_agg(s.tag ORDER BY m.wg_id, m.idempotency_key))[1],"
        " (array_agg(s.tag ORDER BY m.wg_id, m.idempotency_key))[2] FROM hub.merge_request m"
        " JOIN hub.auto_merge_state s ON s.wg_id = m.wg_id AND textcat('auto-', s.ordered::text) = m.idempotency_key"
    )
    return str(first), str(other)


def run_beside(checkpoints: Checkpoints, grant: datetime) -> tuple[threading.Thread, list[granted.Run | Exception]]:
    """`decide_again` started in a thread of its own with the grant at `grant`; its result or its failure."""
    done: list[granted.Run | Exception] = []

    def run() -> None:
        try:
            done.append(granted.decide_again(checkpoints.outbox.desk.hub.pool, {ACCOUNT: grant}))
        except Exception as failed:  # reported by the assertion of the caller
            done.append(failed)

    worker = threading.Thread(target=run, name="decide_again")
    worker.start()
    return worker, done


def test_a_link_another_transaction_holds_is_skipped_and_taken_by_the_next_pass(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4187 at 515e2272, finding 3: a report holds the row of a matching link locked (here for as long as
    the run takes) while it keeps the facts of the refusal. The run never waits for it: it skips that link, goes on
    after the last request it probed, decides the second link, and ends; the next pass, once the lock is gone, decides
    the skipped one. Red at 515e2272: the statement waited for the lock (`FOR UPDATE` without `SKIP LOCKED`), so a row
    held for 120 ms made one statement take over the maximum, and here the run never ended while the lock stood."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    second_link(checkpoints)
    monkeypatch.setattr(granted, "PER_STATEMENT", 1)  # one link per statement: the first finds only the held one
    desk = checkpoints.outbox.desk
    first, other = links_in_order(checkpoints)
    with owner.transaction():
        owner.execute("SELECT 1 FROM hub.auto_merge_state WHERE tag = %s FOR UPDATE", (first,))  # held, unchanged
        worker, done = run_beside(checkpoints, at(checkpoints, 2))
        worker.join(5)
        assert not worker.is_alive(), "the run waited for the lock of the held link"
        assert done == [granted.Run(1, False)]  # the held link skipped, the second decided again
    keys = {row[0]: row[1] for row in desk.rows("SELECT tag, facts_key FROM hub.auto_merge_state")}
    assert (keys[first] is not None, keys[other]) == (True, None)
    assert granted.decide_again(desk.hub.pool, {ACCOUNT: at(checkpoints, 3)}) == granted.Run(1, False)  # the next pass
    assert desk.rows("SELECT count(*) FROM hub.auto_merge_state WHERE facts_key IS NULL") == [(2,)]


def test_a_link_changed_before_the_run_locks_it_is_left_alone_and_ends_no_run_early(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A statement whose links all changed before it locked them (a report took an outdated attempt: no facts of a
    refusal kept) changed none, but more refusals follow: the run goes on after the last request it probed and decides
    them, and ends when a statement finds fewer than `PER_STATEMENT`. Red before: the run ended at the first statement
    that changed none."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    second_link(checkpoints)
    monkeypatch.setattr(granted, "PER_STATEMENT", 1)  # one link per statement: the first finds only the changed one
    desk = checkpoints.outbox.desk
    first, other = links_in_order(checkpoints)
    desk.execute("UPDATE hub.auto_merge_state SET reason = 'outdated', facts_key = NULL WHERE tag = %s", first)
    assert granted.decide_again(desk.hub.pool, {ACCOUNT: at(checkpoints, 2)}) == granted.Run(1, False)
    reasons = {row[0]: row[1] for row in desk.rows("SELECT tag, reason FROM hub.auto_merge_state")}
    assert reasons == {first: "outdated", other: "refused"}
    [(cleared,)] = desk.rows("SELECT tag FROM hub.auto_merge_state WHERE facts_key IS NULL AND reason = 'refused'")
    assert cleared == other


def test_a_refusal_taken_over_after_a_pass_is_decided_at_the_next_pass(checkpoints: Checkpoints) -> None:
    """The executor refused the request before the verification, but the link is still `merging` when the pass runs:
    nothing changes yet; once the hub's decision took the refusal over, the next pass decides the link again."""
    ordered(checkpoints)
    ended(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))  # the hub has not taken it over yet
    assert state_of(checkpoints)[0] == "merging"
    assert verified(checkpoints, "write", at(checkpoints, 2)) == []  # nothing to change yet: nothing woken
    assert hub_pass(checkpoints) == 0  # the hub takes the refusal over
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    assert verified(checkpoints, "write", at(checkpoints, 3)) == [hubdecide.JOB]
    ordered_again(checkpoints)
    assert requests(checkpoints) == 2


def test_a_link_merging_for_good_orders_nothing(checkpoints: Checkpoints) -> None:
    """A link stays `merging` on a refusal (its pull request closed, the hub's decision never takes it over): every pass
    finds it and changes nothing, however long it stays."""
    ordered(checkpoints)
    ended(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))  # the hub never takes it over
    for minutes in (2, 60, 600):
        assert verified(checkpoints, "write", at(checkpoints, minutes)) == []
    assert state_of(checkpoints)[0] == "merging"
    assert requests(checkpoints) == 1


def test_a_refusal_behind_a_later_report_is_decided_again(checkpoints: Checkpoints) -> None:
    """Review 2 of #4101, finding 3: the hub took the refusal over before the grant, then a report shows another reason
    (a check runs again) while the link keeps the facts of the refusal. The grant clears them all the same, so when the
    same facts come back the head is ordered again. Red before: the statement matched only the reason `refused`, the
    grant was spent, and the same facts put the link back to `refused` for good (`store._facts`)."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    checkpoints.outbox.desk.execute("UPDATE hub.auto_merge_state SET reason = 'checks'")  # the report not read yet
    assert verified(checkpoints, "write", at(checkpoints, 2)) == [hubdecide.JOB]
    assert kept_state(checkpoints) == ("waiting", "checks", 0, None)
    ordered_again(checkpoints)  # the same facts again: ordered
    assert requests_of(checkpoints) == [("refused", policy.WORKFLOWS_REFUSED), ("queued", None)]


def test_a_refusal_after_the_verification_of_a_pass_waits_for_the_next_verification(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #4101, finding 4, under the rule of Review 2 of #4187 at 3a67f86b: a refusal counts against the
    verification it came after. One that ends later in the same pass (here while the further installations are
    verified) is not decided on that pass's verification, only on the next pass's, once."""
    ordered(checkpoints)
    now = [at(checkpoints, 2)]

    def refused_meanwhile() -> None:
        ended(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 3))
        now[0] = at(checkpoints, 4)

    # the provider's own verification of this pass finds the grant at 2; the refusal ends after it, in the same pass
    provider = Provider({ACCOUNT: None}, lambda: now[0], further=refused_meanwhile, found={ACCOUNT: "write"})
    assert job_pass(checkpoints, provider) == []
    provider.further = None
    assert hub_pass(checkpoints) == 0  # the hub takes the refusal over
    assert state_of(checkpoints)[:3] == ("waiting", "refused", False)
    now[0] = at(checkpoints, 5)
    assert job_pass(checkpoints, provider) == [hubdecide.JOB]
    ordered_again(checkpoints)
    assert requests(checkpoints) == 2


def test_decide_again_never_moves_updated_at_back(checkpoints: Checkpoints) -> None:
    """A verification before the link's last change clears its facts key but keeps its newer `updated_at`."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 1))
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.auto_merge_state SET updated_at = %s", at(checkpoints, 10))
    assert granted.decide_again(desk.hub.pool, {ACCOUNT: at(checkpoints, 2)}) == granted.Run(1, False)
    [(updated, key)] = desk.rows("SELECT updated_at, facts_key FROM hub.auto_merge_state")
    assert (updated, key) == (at(checkpoints, 10), None)


def test_each_account_counts_from_its_own_verification(checkpoints: Checkpoints) -> None:
    """The run pairs each account with the time of its own verification: an older verification of the account does not
    decide a refusal after it, whatever another account's says."""
    ordered(checkpoints)
    refused(checkpoints, policy.WORKFLOWS_REFUSED, at(checkpoints, 2))
    desk = checkpoints.outbox.desk
    older = {ACCOUNT: at(checkpoints, 1), "zz-other": at(checkpoints, 9)}
    assert granted.decide_again(desk.hub.pool, older) == granted.Run(0, False)
    assert granted.decide_again(desk.hub.pool, {"DFXswiss": at(checkpoints, 3)}) == granted.Run(1, False)


def test_the_statement_names_the_reason_of_its_partial_index() -> None:
    """The statement names the executor's reason as a literal, as the predicate of `merge_request_workflows_refused`
    does (a parameter would prove no partial index), so both follow `merging.policy.WORKFLOWS_REFUSED`."""
    assert f"m.reason = '{policy.WORKFLOWS_REFUSED}'" in granted._REFUSED
    migration = MIGRATIONS / "20261228225500_auto_merge_state_refused.sql"
    assert f"reason = '{policy.WORKFLOWS_REFUSED}'" in migration.read_text(encoding="utf-8")


def test_the_grant_times_come_from_the_kept_verifications_in_memory() -> None:
    """`DfxAppProvider.granted_at` names, per account in lower case whose kept verification grants the level, the time
    of that verification, for the provider's own installation and for each further one, from memory: no request and no
    statement (KONZEPT E-93, ADR-1191)."""
    further = SimpleNamespace(account=Account(2, "Other"), permissions={"workflows": "write"}, at=7.0)
    lacking = SimpleNamespace(account=Account(3, "Third"), permissions={"workflows": "read"}, at=8.0)
    provider: Any = SimpleNamespace(
        _account=Account(1, "DFXswiss"),
        _verified=Verified(5.0, {"workflows": "write", "contents": "write"}),
        _further={9: further, 10: lacking},
    )
    assert DfxAppProvider.granted_at(provider, "workflows", "write") == {"dfxswiss": 5.0, "other": 7.0}
    provider._verified = Verified(6.0, {"workflows": "read"})
    assert DfxAppProvider.granted_at(provider, "workflows", "write") == {"other": 7.0}
    provider._verified = None  # refused: nothing of the own installation is kept
    assert DfxAppProvider.granted_at(provider, "workflows", "write") == {"other": 7.0}
