"""U-HUB-review-source (docs/platform/pull-request-records.md, "With the record deciding"): only the review rows of the
source the switch `records_decide` counts decide for the current head - the review records while it is on, the review
comments while it is off (`agent_hub.pulls.review_source`) - in every reader of `hub.core_review` and of the review
columns of `hub.core_pull` that decides: the coordinator's facts and its carry-over (`coordinator.store._REVIEWS`,
`carry.OWN`), the guard's Review 2 (`openpulls.store._REVIEW2`), the start of checks (`cistart.store.PULL`), the
reader's heal of the columns (`pulls.store.stored_pulls`, `reader._differs`), the merge's words of the columns
(`automerge.review_columns.COLUMNS`), the web's answers of the pull request's page, the list, its totals and the
task's glance (`pulls.read.PULL`, `pulls.read.pulls`, `pulls.read.summary`, `glance.read._PULLS`:
`review_source.SHOWN`) and the mirror's comparison (`ghmirror.compare.REVIEWS`).

The two directions end to end: a pull request open at the activation with two clean review comments at its current
head reads as not reviewed everywhere and gets its review job; one with two clean review records after the way back
the same. The supervision's reads are cased in `tests/platform/hub/supervision/test_supervision.py`, the guard's
decision in `tests/platform/hub/openpulls/test_review2_rerun.py`, the start route in
`tests/platform/hub/cistart/test_routes.py`.

Red on the old state: the coordinator counted the comments of the head while the records decided and closed the head
without its review jobs, the start of checks read the columns alone, the reader kept the columns of the
other source until the head moved, and the pages showed them as the state."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.automerge import hubfacts, review_columns
from agent_hub.automerge.rules import checks
from agent_hub.cistart import store as cistart
from agent_hub.coordinator import carry, machine, store
from agent_hub.evaluation import hold
from agent_hub.ghmirror import compare
from agent_hub.glance import read as glance_read
from agent_hub.openpulls import store as openpulls
from agent_hub.operations import readying
from agent_hub.prflow import facts as prflow_facts
from agent_hub.pulls import device_reviews, read, reader, review_carry, review_source
from agent_hub.pulls import store as pulls_store
from agent_runner.github import approval_gate, review_records, review_rule
from tests.platform.hub.automerge.test_conditions import NOW as DECIDED_AT
from tests.platform.hub.automerge.test_conditions import PASSING
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _now,
    _on,
    _pull,
    _review,
    _session,
    _set,
    _state,
    _sweep,
    comments_decide,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.decisions import JUDGE, judge, settle
from tests.platform.hub.pulls.routes.support import count
from tests.platform.hub.pulls.test_review_carry import CONFLICTS, App, rows_pushed, take_in

__all__ = ["comments_decide"]  # the fixture of the hub whose comments decide

REVIEWED: dict[str, Any] = {
    f"review{run}_{name}": value
    for run in (1, 2)
    for name, value in (("result", "no_defect"), ("head_sha", HEAD), ("on_head", True), ("count", 1))
}
"""The review columns of a head with both runs clean, as the reader wrote them from the source it counted then."""
READY: dict[str, Any] = {"merge_ready": True, "class": "merge_ready"}
"""What the reader writes with them once nothing else is open (`pulls.derive.derive` writes both together)."""
FIRST = UUID(int=0)
VIEWER = UUID(int=1)
"""The caller of the pull request's page; it ignores nothing."""


def test_the_condition_on_the_source_is_written_once() -> None:
    """`row` names the counted source by its column, `held` a run of the columns on a counted row of exactly the head
    and its result, and `stale` a run with a result at the head that no counted row holds."""
    assert (review_source.row(True), review_source.row(False)) == ("v.record_id IS NOT NULL", "v.record_id IS NULL")
    assert review_source.row(True, "w") == "w.record_id IS NOT NULL"
    for records in (False, True):
        held = review_source.held(2, records)
        assert "p.review2_head_sha = p.head_sha" in held
        assert "v.result = p.review2_result" in held
        assert review_source.row(records) in held
        columns = review_source.held_columns(records)
        for run in (1, 2):
            counted = f"v.run = {run} AND v.result = p.review{run}_result AND {review_source.row(records)}"
            assert counted in review_source.held(run, records)
            assert f"coalesce(bool_or({counted}), false) AS held{run}" in columns
    stale = review_source.stale("h")
    for run in (1, 2):
        at_head = f"p.review{run}_head_sha = p.head_sha"
        assert f"{at_head} AND NOT ({at_head} AND h.held{run})" in stale
    # the pages: the switch is the statement's parameter, each run tested once per row by the join
    assert "%(records)s" in review_source.counted()
    assert "coalesce(r.coordinated, false)" in review_source.counted()
    assert "coordinated" not in review_source.counted(None)
    joined = review_source.join()
    assert review_source.hidden(1) in joined
    assert review_source.hidden(2) in joined
    shown = review_source.SHOWN
    # what holds the merge is stored before the request (KONZEPT E-101): the pages read columns, the job judges
    stored = {"merge_ready": "p.shown_merge_ready", "merge_hold": "p.merge_hold", "class": "p.shown_class"}
    assert {name: shown[name] for name in stored} == stored
    assert review_source.join_once() in hold.READ
    assert review_source.params(True) == {"records": True}
    # the age of a decision's facts is the one the decision itself judges them by
    assert review_source.FACTS_MAX_AGE_S == hubfacts.MAX_AGE_S


def _head(ops: Ops, *, records: bool) -> tuple[str, str, str]:
    """A task in the mode whose pull request has both runs clean at its head, of review records (`records`) or of
    review comments, with the columns the reader wrote from them: task, session and repository. The reviews are the
    pull request's author's, as the guard counts them (`openpulls.store._REVIEW2`), so the source alone decides."""
    task, session = _on(ops)
    repo = _pull(ops, task, **READY, **REVIEWED)
    author = ops.desk.rows("SELECT author FROM hub.core_pull WHERE repo_id = %s", repo)[0][0]
    for run in (1, 2):
        given: dict[str, Any] = {"comment": None, "record": (task, session)} if records else {"comment": 700 + run}
        _review(ops, repo, run, "no_defect", at=_now(ops), author=author, **given)
    return task, session, repo


ROWS_GREEN = {checks.ROWS: "success"}
"""The kept facts of a head whose heavy runs have their rows (ADR-3478)."""


def _switches(ops: Ops, records: bool) -> features.Switches:
    """The test hub's switches with `records_decide` as `records`."""
    every = ops.hub.app.state.hub.config.features
    others = every.on - {features.RECORDS_DECIDE}
    return features.Switches(every.environment, others | {features.RECORDS_DECIDE} if records else others)


def _no_model(_base: str) -> str | None:
    """The policy names no Review 2 model for the base here (`reader._differs`' `model_of`)."""
    return None


def _shown(pull: dict[str, Any]) -> tuple[bool, bool, bool]:
    """Whether a page's pull request shows Review 1 and Review 2 without defects on the head and `merge_ready`, from
    the fields both answers carry (`on_head`, `result`; only the glance adds `done`)."""
    runs = (pull["review1"], pull["review2"])
    done = tuple(bool(run["on_head"]) and run["result"] == "no_defect" for run in runs)
    return (done[0], done[1], pull["merge_ready"])


def _reads(ops: Ops, task: str, repo: str, records: bool) -> dict[str, Any]:
    """What each reader makes of the head while `records_decide` is `records`; the hub's stored merge decision lets it
    merge, so the reviews alone decide what the pages show."""
    now: datetime = _now(ops)
    ops.desk.execute(JUDGE, *judge(now))
    with ops.hub.pool.connection() as connection, connection.transaction():
        settle(connection, now, records=records)
        count(connection, now, records=records)
    with ops.hub.pool.connection() as connection:
        found = store.facts(connection, UUID(task), _switches(ops, records), now)
        assert found is not None
        facts = found[0]
        own = {int(row[0]) for row in connection.execute(carry.OWN[records], (repo, NUMBER, HEAD)).fetchall()}
        review2 = connection.execute(openpulls._REVIEW2[records], (repo, NUMBER, HEAD)).fetchone()
        org, wg = UUID(str(ops.desk.org)), UUID(str(ops.desk.wg))
        started = cistart.pull(connection, org=org, wg=wg, repo=REPO, number=NUMBER, records=records)
        assert started is not None
        stored = pulls_store.stored_pulls(connection, cast(Any, SimpleNamespace(id=UUID(repo))), records=records)
        stale = stored[NUMBER].stale_source
        # a stale row is read again before anything of the list is compared (the list is not needed for it)
        differs = reader._differs(stored[NUMBER], cast(Any, None), None, _no_model, records=records) if stale else None
        columns = connection.execute(
            f"SELECT {review_columns.COLUMNS} FROM hub.core_pull p WHERE p.repo_id = %s", [repo]
        )
        words = review_columns.words(cast(tuple[Any, ...], columns.fetchone()))
        # the web's answers: the pull request's page, the list, its totals and the task's glance show the columns
        page = read.pull(connection, org, VIEWER, REPO, NUMBER, records=records)
        [listed] = read.pulls(connection, org, VIEWER, read.Filter(), records=records)["pulls"]
        totals = read.summary(connection, org, VIEWER)["totals"]
        glanced, _total = glance_read.pulls_of(connection, UUID(task), org, records=records)
    return {
        "page": _shown(page),
        "list": _shown(listed),
        "summary": (totals["open"], totals["merge_ready"]),
        "glance": _shown(glanced[0]),
        "facts": (facts.review1 is not None, facts.review2 is not None),
        "own": own,
        "review2": review2 is not None,
        "held": started.review1_held,
        "stale": stale,
        "differs": differs,
        "words": words,
    }


NOT_REVIEWED = {
    "facts": (False, False),
    "own": set(),
    "review2": False,
    "held": False,
    "stale": True,
    "differs": True,
    "page": (False, False, False),
    "list": (False, False, False),
    "summary": (1, 0),
    "glance": (False, False, False),
}
REVIEWED_READS = {
    "facts": (True, True),
    "own": {1, 2},
    "review2": True,
    "held": True,
    "stale": False,
    "differs": None,
    "page": (True, True, True),
    "list": (True, True, True),
    "summary": (1, 1),
    "glance": (True, True, True),
}


def _first_job(ops: Ops, task: str, session: str) -> machine.State:
    """The hub's sweep after the session's turn ended: the state with its job."""
    now = _now(ops)
    _session(ops, session, "working")
    assert _sweep(ops, now) == 0
    _session(ops, session, "idle")
    assert _sweep(ops, now) == 1  # a job: the head is not reviewed
    return _state(ops, task)


def test_a_review_carried_over_counts_for_the_new_head_and_a_lapsed_one_does_not(ops: Ops) -> None:
    """ADR-2930: while the hub still compares the head with the head of a clean review record, the run is named as
    compared; then the carried Review 1 is a review of the head, and the lapsed Review 2 is none."""
    task, session = _on(ops)
    repo, old = _pull(ops, task), "e" * 40
    for run in (1, 2):
        _review(ops, repo, run, "no_defect", at=_now(ops), comment=None, record=(task, session), head=old)

    def facts(records: bool = True) -> machine.Facts:
        with ops.hub.pool.connection() as connection:
            found = store.facts(connection, UUID(task), _switches(ops, records), _now(ops))
        assert found is not None
        return found[0]

    before = facts()
    assert (before.comparing, before.review1, before.review2) == (frozenset({1, 2}), None, None)
    assert facts(records=False).comparing == frozenset()
    judged = {
        1: review_carry.Judged("patch", None, "1" * 40, "2" * 40),
        2: review_carry.Judged(reason="own_change"),
    }
    with ops.hub.pool.connection() as connection, connection.transaction():
        due = review_carry.due(connection, [UUID(repo)])
        assert [found.run for found in due] == [1, 2]
        for found in due:
            review_carry.keep(connection, found, judged[found.run], switches=_switches(ops, True), now=_now(ops))
    after = facts()
    assert (after.comparing, after.review2) == (frozenset(), None)
    assert after.review1 is not None


def _asks(ops: Ops, repo: str) -> dict[str, Any]:
    """What each place that acts on the reviews still asks of the head: the hub's Ready, the merge conditions, and what
    a device makes of the hub's answer for `github.merge`, the label `ci` and the CI start (a clean Review 1) and the
    status `agent/approval`."""
    view: Any = SimpleNamespace(org=lambda _org: SimpleNamespace(wgs=("wg",)), orgs=())
    asked = (REPO, HEAD, NUMBER)
    with ops.hub.pool.connection() as connection:
        row = connection.execute(f"SELECT {review_columns.COLUMNS} FROM hub.core_pull p WHERE p.repo_id = %s", [repo])
        columns = cast(tuple[Any, ...], row.fetchone())
        answer = device_reviews.device_reviews(
            connection, view, str(ops.desk.org), asked, switches=_switches(ops, records=True)
        )
    merge = prflow_facts.assessment_of(
        prflow_facts.from_records(PASSING, (None,) * 13 + columns), DECIDED_AT, ROWS_GREEN
    )
    ready = replace(merge, review2_model_read=True, ready_hold={"state": "none"})
    device = review_records._parsed(answer, HEAD, NUMBER)
    assert device is not None
    rule = review_rule.from_records(device)
    assert rule is not None
    return {
        "ready": readying.refusal_of(ready),
        "merge": merge.merge_allowed,
        "device": (rule.review1, rule.review2),
        "start": device.clean(1),
        "approval": approval_gate.record_reasons(device),
    }


@pytest.mark.parametrize("conflict", [None, "rows", *CONFLICTS])
def test_nothing_asks_for_a_review_of_a_head_that_changed_nothing_that_counts(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, conflict: str | None
) -> None:
    """ADR-2930 and ADR-3588: develop was taken in and conflicted in nothing but a CSV and a Markdown file, or (`rows`,
    DFXswiss/agent#3406) one commit added a CSV file. Every reader takes both reviews of the
    head before as reviews of the new one - the page and the glance, the coordinator, the start of the checks, the
    guard, Ready, the merge and what a device decides on - and the hub orders no review. A file resolved or edited by
    hand beside it makes each of them ask for a new Review 1."""
    monkeypatch.setattr(pulls_store, "review2_model", lambda repo, base: None)
    task, session = _on(ops)
    kept = conflict not in CONFLICTS
    repo, old = _pull(ops, task, merge_ready=kept), "e" * 40
    # a stored review reads again whether the pull request goes into the working branch
    ops.desk.execute("UPDATE hub.core_repo SET default_branch = 'develop' WHERE id = %s", repo)
    author = ops.desk.rows("SELECT author FROM hub.core_pull WHERE repo_id = %s", repo)[0][0]
    for run in (1, 2):
        given = {"comment": None, "record": (task, session), "author": author}
        _review(ops, repo, run, "no_defect", at=_now(ops), head=old, **given)
    app: Any = App()
    app.number = NUMBER
    with ops.hub.pool.connection() as connection:
        due = review_carry.due(connection, [UUID(repo)])
    assert [found.run for found in due] == [1, 2]
    app.repo = due[0].repo
    if conflict == "rows":
        rows_pushed(app, reviewed=old, head=HEAD)
    else:
        take_in(app, old, HEAD, **CONFLICTS.get(conflict or "", {}))
    for found in due:
        judged = asyncio.run(review_carry.judge(app, found))
        with ops.hub.pool.connection() as connection, connection.transaction():
            review_carry.keep(connection, found, judged, switches=_switches(ops, True), now=_now(ops))
    _set(ops, repo, **(READY if kept else {"merge_ready": False}))
    reads, asks = _reads(ops, task, repo, records=True), _asks(ops, repo)
    now = _now(ops)
    _session(ops, session, "working")
    assert _sweep(ops, now) == 0
    _session(ops, session, "idle")
    for at in (now, now + machine.CARRY_WAIT + timedelta(minutes=1)):  # it waits for the reviewed head to name first
        _sweep(ops, at)
    order = _state(ops, task).order
    kind = None if order is None else order.kind
    if kept:
        assert {key: reads[key] for key in REVIEWED_READS} == REVIEWED_READS
        assert reads["words"] == ("clean", "clean")
        assert asks == {"ready": None, "merge": True, "device": ("ok", "clean"), "start": True, "approval": ()}
        assert kind not in ("review_1", "review_2")
    else:
        lapsed = {"facts": (False, False), "own": set(), "review2": False, "held": False}
        assert {key: reads[key] for key in lapsed} == lapsed
        assert (reads["page"], reads["glance"], reads["words"]) == ((False,) * 3, (False,) * 3, ("missing", "missing"))
        assert (asks["ready"], asks["merge"], asks["start"]) == ("review1_missing", False, False)
        assert asks["device"] == ("missing", "missing")
        assert approval_gate.RECORD1_MISSING in asks["approval"]
        assert kind == "review_1"


def test_a_pull_request_open_at_the_activation_with_clean_review_comments_reads_as_not_reviewed(ops: Ops) -> None:
    """The activation: two clean review comments at the current head and the columns the reader counted from them. With
    `records_decide` on every reader that decides reads the head as not reviewed - the coordinator's facts, its own
    runs, the guard's Review 2, the start of checks, the merge's words - the reader reads the pull request again
    to write its columns from the records, and the hub's flow gives the review job of Review 1 asking for the record,
    with no closing and no Ready; the same rows read as reviewed with the switch off (before the activation)."""
    task, session, repo = _head(ops, records=False)
    on = _reads(ops, task, repo, records=True)
    assert {key: on[key] for key in NOT_REVIEWED} == NOT_REVIEWED
    assert on["words"] == ("missing", "missing")  # the merge counts no run without a record of the head
    off = _reads(ops, task, repo, records=False)
    assert {key: off[key] for key in REVIEWED_READS} == REVIEWED_READS
    state = _first_job(ops, task, session)
    order = cast(machine.Order, state.order)
    assert (state.step, order.kind, order.head, order.records) == ("review_1", "review_1", HEAD, True)


@pytest.mark.usefixtures("comments_decide")
def test_a_pull_request_with_clean_review_records_after_the_way_back_reads_as_not_reviewed(ops: Ops) -> None:
    """The way back: two clean review records at the current head and the columns the records wrote. With
    `records_decide` off the records' rows count for nothing - every reader reads the head as not reviewed and the
    reader reads it again - and the hub's flow gives the review job of Review 1 asking for the comment; the same rows
    read as reviewed with the switch on, and the merge's words count both runs then."""
    task, session, repo = _head(ops, records=True)
    off = _reads(ops, task, repo, records=False)
    assert {key: off[key] for key in NOT_REVIEWED} == NOT_REVIEWED
    on = _reads(ops, task, repo, records=True)
    assert {key: on[key] for key in REVIEWED_READS} == REVIEWED_READS
    assert on["words"] == ("clean", "clean")
    state = _first_job(ops, task, session)
    order = cast(machine.Order, state.order)
    assert (state.step, order.kind, order.head, order.records) == ("review_1", "review_1", HEAD, False)


STALE_CASES: list[tuple[dict[str, Any], bool | None, bool | None]] = [
    ({}, False, True),
    ({"head_sha": None}, None, None),
    ({"head_sha": "0" * 40}, False, False),
    ({"result": None}, False, False),
]
"""The columns both runs differ in from `REVIEWED`, and `stale` with the records counted and with the comments."""


def test_a_run_rests_on_the_other_source_as_the_test_per_run_says(ops: Ops) -> None:
    """`stale` over the aggregate of the head's rows (`held_columns`) answers what the test of each run (`held`)
    answers, for a head whose rows are review records: a held run, one of the other source, a result of another head,
    no result, and a result without a head, which stays unknown although a counted row of the head has the result."""
    _task, _session_id, repo = _head(ops, records=True)
    counted = cast(Any, SimpleNamespace(id=UUID(repo)))
    for columns, *expected in STALE_CASES:
        _set(ops, repo, **REVIEWED)
        _set(ops, repo, **{f"review{run}_{name}": value for run in (1, 2) for name, value in columns.items()})
        for records, answer in zip((True, False), expected, strict=True):
            per_run = " OR ".join(
                f"(p.review{run}_result IS NOT NULL AND p.review{run}_head_sha = p.head_sha"
                f" AND NOT {review_source.held(run, records)})"
                for run in (1, 2)
            )
            with ops.hub.pool.connection() as connection:
                stored = pulls_store.stored_pulls(connection, counted, records=records)[NUMBER]
                row = connection.execute(
                    f"SELECT {per_run} FROM hub.core_pull p WHERE p.repo_id = %s", [repo]
                ).fetchone()
            assert (columns, records, stored.stale_source, cast(Any, row)[0]) == (columns, records, answer, answer)


def test_the_mirror_compares_the_comment_rows_alone(ops: Ops) -> None:
    """`ghmirror.compare.REVIEWS` pages the review rows of comments only: a row of a review record has no comment the
    mirror could hold, so it is no difference (`not_projected`)."""
    _task, _session_id, repo = _head(ops, records=True)
    _review(ops, repo, 1, "no_defect", comment=801, at=_now(ops))
    rows = ops.desk.rows("SELECT id::text, comment_id FROM hub.core_review WHERE repo_id = %s", repo)
    with ops.hub.pool.connection() as connection:
        paged = {str(row[0]) for row in connection.execute(compare.REVIEWS, (False, FIRST, 10_000)).fetchall()}
    assert sorted((row[0] in paged, row[1] or 0) for row in rows) == [(False, 0), (False, 0), (True, 801)]
