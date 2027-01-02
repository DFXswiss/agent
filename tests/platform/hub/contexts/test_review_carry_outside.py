"""U-HUB-review-carry outside the core repositories (ADR-2930): the hub carries a review over to a head that only takes
the base branch in for every pull request it keeps a row of (`hub.pull_record_pull`), with no list, file or switch that
names a repository. The comparison is that of `tests/platform/hub/pulls/test_review_carry.py`; here the pull request is
read first, and the carried record is what Ready, the hub's merge, a device's question, the start of the light checks
and the page read."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features, github_access
from agent_hub.jobs import wakes
from agent_hub.operations import limits
from agent_hub.pulls import device_reviews, review_carry
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.pulls.review_carry import LATER_SECONDS, PASS_SECONDS, Pace
from agent_hub.records import outside, outside_hold, outside_merge, store
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_ready_outside_hub import (  # noqa: F401 - fixtures of every test
    CLEAN,
    NUMBER,
    Installation,
    asked,
    context,
    installation,
    kept,
    read,
    refusal,
    target,
    writer,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, noted, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.measured import measured
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.pulls.test_review_carry import MAIN, OLD_BASE, App, file
from tests.platform.hub.statement_budget import fixture_setup

HUB_OFF = without(features.PULL_RECORDS_OUTSIDE_HUB)
"""Production's state: the hub keeps the pull requests outside the core repositories, its own Ready and merge there are
off."""
BASE = "trunk"
"""A default branch no list names."""


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


class Outside(App):
    """GitHub's answers for `REPO#544`, whose head `NEWER` merges `BASE` into the reviewed head `HEAD`."""

    repo = REPO.lower()
    number = NUMBER
    base = BASE

    def __init__(self) -> None:
        super().__init__()
        self.pull()
        self.commit(NEWER, HEAD, MAIN)
        self.compared(MAIN, MAIN, status="behind")
        self.compared(HEAD, OLD_BASE, file())
        self.compared(NEWER, MAIN, file())

    def pull(self, *, state: str = "open", base: str = BASE, default: str = BASE, **head: str) -> None:
        self.answers[f"pulls/{NUMBER}"] = {
            "state": state,
            "head": {"ref": "feature/own", "sha": NEWER, **head},
            "base": {"ref": base, "repo": {"default_branch": default}},
        }


class Scope:
    """The installation's scope (`github_access.Scope`)."""

    known = True

    def __init__(self, ops: Ops, *repos: str) -> None:
        self.org_id = str(ops.desk.org)
        self.repos = repos

    def reaches(self, repo: str) -> bool:
        return repo in self.repos


def judge(
    ops: Ops, app: App | None, pace: Pace, *, scope: Any = None, switches: features.Switches = HUB_OFF, later: float = 0
) -> int:
    ops.hub.clock.advance(later)
    context = SimpleNamespace(config=SimpleNamespace(features=switches), pool=ops.hub.pool, clock=ops.hub.clock)
    found = Scope(ops, REPO.lower()) if scope is None else scope
    return asyncio.run(review_carry.judge_outside(context, app, found, pace))  # type: ignore[arg-type]


def moved(ops: Ops, session: str) -> None:
    """The session pushed the merge of the base branch: the row names `NEWER`."""
    ops.hub.clock.advance(5)
    assert noted(ops, session, "github.push", "pushed", head=NEWER) == (200, {"replayed": False})


def comparisons(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT run, reviewed_head, proof, reason, repo_id IS NULL, pull_id IS NOT NULL FROM hub.pull_record_comparison"
        " ORDER BY run"
    )
    return found


def carried(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT run, head_sha, carried_head FROM hub.pull_record WHERE kind = 'carried_review' ORDER BY run"
    )
    return found


def facts(ops: Ops) -> Any:
    """What a device reads of the reviews of `NEWER` (`github.merge` and the checks of the device ask it)."""
    view: Any = SimpleNamespace(orgs=(SimpleNamespace(org_id=str(ops.desk.org), wgs=("wg",)),))
    with ops.hub.pool.connection() as connection:
        return device_reviews.device_reviews(connection, view, None, (REPO, NEWER, NUMBER), switches=HUB_OFF)


def words(ops: Ops) -> tuple[Any, Any]:
    """The Review 1 and Review 2 the hub's merge reads (`outside_merge.ROW`)."""
    with ops.hub.pool.connection() as connection:
        row = connection.execute(outside_merge.ROW, (UUID(str(ops.desk.org)), REPO.lower(), NUMBER)).fetchone()
    assert row is not None
    return row[11], row[12]


def page(ops: Ops) -> list[tuple[Any, Any]]:
    """The reviews of the head the first page of the pull request's records names, with their origin."""
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        row = store.outside_of(connection, org, REPO.lower(), NUMBER)
        assert row is not None
        found = [
            one.api()["review"] for one in store.head_records(connection, org, row.id, NUMBER, NEWER, outside=True)
        ]
    return [
        (one["run"], one.get("carried") and {key: one["carried"][key] for key in ("head_sha", "proof")})
        for one in found
    ]


def test_both_reviews_stay_valid_for_ready_the_merge_a_device_and_the_page(ops: Ops) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    read(ops, {**CLEAN, "head_sha": NEWER})
    assert asked(ops, session, target(head=NEWER)) == refusal("review1_missing")
    assert (words(ops), facts(ops)["review1"]) == ((None, None), None)
    app, pace, due = Outside(), Pace(), wakes(outside.READ_JOB)
    assert judge(ops, app, pace) == 2
    assert wakes(outside.READ_JOB) == due + 1  # the carried reviews made the row due for the hub's read
    assert comparisons(ops) == [(1, HEAD, "patch", None, True, True), (2, HEAD, "patch", None, True, True)]
    assert carried(ops) == [(1, NEWER, HEAD), (2, NEWER, HEAD)]
    assert app.asked.count(f"pulls/{NUMBER}") == 1
    assert words(ops) == (0, 0)
    found = facts(ops)
    assert (found["review1"]["clean"], found["review2"]["clean"]) == (True, True)
    assert page(ops) == [(1, {"head_sha": HEAD, "proof": "patch"}), (2, {"head_sha": HEAD, "proof": "patch"})]
    assert asked(ops, session, target(head=NEWER)) == {"state": "accepted", "ready_target": {"accepted": True}}
    assert judge(ops, app, pace, later=PASS_SECONDS) == 0
    assert app.asked.count(f"pulls/{NUMBER}") == 1  # each head once


def test_a_carried_review_holds_a_head_without_checks_and_a_later_blocker_ends_that(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5294 (KONZEPT E-105): the carried review that finishes a head woke nobody, so its hold came with
    the timed pass. A record of the head itself with a merge blocker counts instead and ends the hold."""
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    job = context(ops, features.Switches("local", frozenset(features.FEATURES)))

    def reason() -> Any:
        outside_merge.follow(job)
        return ops.desk.rows("SELECT hold FROM hub.pull_record_pull")[0][0]

    _task, session = kept(ops)
    moved(ops, session)
    facts = {**CLEAN, "head_sha": NEWER, "draft": False, "checks": "none", "base_ref": "develop", "guard_file": False}
    read(ops, facts)
    assert reason() is None
    woken = wakes(outside_hold.FOLLOW_JOB)
    assert judge(ops, Outside(), Pace()) == 2
    assert wakes(outside_hold.FOLLOW_JOB) > woken
    assert reason() == "held:no_checks"
    woken = wakes(outside_hold.FOLLOW_JOB)
    blocked = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=1, head_sha=NEWER)).json()
    assert told(blocked) == ACCEPTED
    assert wakes(outside_hold.FOLLOW_JOB) > woken
    assert reason() is None


@pytest.mark.parametrize("counted", [True, False], ids=["the hub read the head", "the comparison comes first"])
def test_a_head_without_a_change_inherits_no_review(ops: Ops, counted: bool) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    app, pace = Outside(), Pace()
    if counted:
        read(ops, {**CLEAN, "head_sha": NEWER, "no_change_yet": True})
    else:
        app.compared(HEAD, OLD_BASE)
        app.compared(NEWER, MAIN)
    assert judge(ops, app, pace) == 0
    assert comparisons(ops) == [(1, HEAD, None, "own_change", True, True), (2, HEAD, None, "own_change", True, True)]
    assert (carried(ops), words(ops)) == ([], (None, None))
    assert judge(ops, app, pace, later=PASS_SECONDS) == 0
    assert app.asked.count(f"pulls/{NUMBER}") == 1  # kept, so not read again


def test_a_review_of_the_head_itself_counts_instead(ops: Ops) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    assert judge(ops, Outside(), Pace()) == 2
    blocked = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=1, head_sha=NEWER)).json()
    assert told(blocked) == ACCEPTED
    assert words(ops) == (1, 0)
    assert (facts(ops)["review1"]["clean"], facts(ops)["review2"]["clean"]) == (False, True)
    assert page(ops) == [(1, None), (2, {"head_sha": HEAD, "proof": "patch"})]


def test_a_carried_review1_starts_the_light_checks_only_where_the_hub_acts(ops: Ops) -> None:
    lights = "SELECT light_head FROM hub.pull_record_pull"
    _task, session = kept(ops)
    moved(ops, session)
    assert judge(ops, Outside(), Pace()) == 2
    assert ops.desk.rows(lights) == [(HEAD,)]
    ops.hub.clock.advance(5)
    assert noted(ops, session, "github.push", "pushed", head="c" * 40) == (200, {"replayed": False})
    app = Outside()
    app.pull(sha="c" * 40)
    app.commit("c" * 40, NEWER, MAIN)
    app.compared("c" * 40, MAIN, file())
    assert judge(ops, app, Pace(), switches=features.Switches("local", frozenset(features.FEATURES))) == 2
    assert ops.desk.rows(lights) == [("c" * 40,)]
    # the third head was compared with the reviewed one again, not with the one the reviews were carried to
    assert {(run, came_from) for run, _head, came_from in carried(ops)} == {(1, HEAD), (2, HEAD)}
    assert len(carried(ops)) == 4


def test_a_head_that_only_adds_a_csv_file_keeps_both_reviews_and_its_light_checks_start(ops: Ops) -> None:
    """ADR-3588: the row of a measurement is a commit of the branch's own and no change."""
    _task, session = kept(ops)
    moved(ops, session)
    app = Outside()
    added = file("docs/new.csv", "@@ -0,0 +1 @@\n+a", "added")
    app.commit(NEWER, HEAD, files=(added,))
    app.compared(NEWER, OLD_BASE, file(), added)
    app.entries |= {("docs/new.csv", ref): None for ref in (OLD_BASE, HEAD)}
    assert judge(ops, app, Pace(), switches=features.Switches("local", frozenset(features.FEATURES))) == 2
    assert comparisons(ops) == [(1, HEAD, "lists", None, True, True), (2, HEAD, "lists", None, True, True)]
    assert words(ops) == (0, 0)
    assert ops.desk.rows("SELECT light_head FROM hub.pull_record_pull") == [(NEWER,)]


def test_another_own_change_lapses_and_names_why(ops: Ops) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    app = Outside()
    app.compared(NEWER, MAIN, file(patch="@@ -1 +1 @@\n-b\n+a conflict resolved"))
    for ref, text in ((OLD_BASE, "a\nb\n"), (HEAD, "a\nc\n"), (MAIN, "a\nb\n"), (NEWER, "a\na conflict resolved\n")):
        app.content("src/a.py", ref, text)
    assert judge(ops, app, Pace()) == 0
    assert comparisons(ops) == [(1, HEAD, None, "own_change", True, True), (2, HEAD, None, "own_change", True, True)]
    assert (carried(ops), words(ops)) == ([], (None, None))


@pytest.mark.parametrize(
    "pull",
    [
        {"state": "closed"},
        {"sha": "c" * 40},  # pushed past the platform
        {"base": "main", "default": "develop"},
        {"base": "staging"},
        {"ref": "develop"},
        {"ref": "staging", "base": "main"},
        {"base": "side"},  # its commits need no review of their own: nothing taken in from it is carried
        {"base": "develop", "default": "main"},
    ],
)
def test_a_closed_a_moved_and_a_pull_request_into_another_branch_are_asked_for_again_much_later(
    ops: Ops, pull: dict[str, str]
) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    app, pace = Outside(), Pace()
    app.pull(**pull)
    assert judge(ops, app, pace) == 0
    assert judge(ops, app, pace, later=LATER_SECONDS - 1) == 0
    assert app.asked == [f"pulls/{NUMBER}"]
    assert comparisons(ops) == []
    app.pull(base=BASE)
    assert judge(ops, app, pace, later=PASS_SECONDS) == 2


def test_the_default_branch_is_no_release_base(ops: Ops) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    app = Outside()
    app.pull(base="main", default="main")
    app.answers |= {key.replace(BASE, "main"): value for key, value in app.answers.items() if key.startswith("compare")}
    assert judge(ops, app, Pace()) == 2


def test_an_answer_of_another_form_is_no_proof_and_a_hold_ends_the_pass(ops: Ops) -> None:
    _task, session = kept(ops)
    moved(ops, session)
    app, pace = Outside(), Pace()
    app.answers[f"pulls/{NUMBER}"] = GitHubAppError("throttled")
    with pytest.raises(GitHubAppError):
        judge(ops, app, pace)
    app.answers[f"pulls/{NUMBER}"] = {"state": "open"}
    assert judge(ops, app, pace, later=PASS_SECONDS) == 0
    assert [row[3] for row in comparisons(ops)] == ["unreadable", "unreadable"]


@pytest.mark.parametrize(
    "case", ["same head", "blocked", "listed", "old", "unreached", "unknown scope", "no client", "comments", "off"]
)
def test_nothing_else_is_read(ops: Ops, case: str) -> None:
    _task, session = kept(ops, review1=case != "blocked", review2=False)
    if case == "blocked":
        assert told(ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=1)).json()) == ACCEPTED
    if case != "same head":
        moved(ops, session)
    if case == "listed":
        overview(ops)
    if case == "old":
        ops.hub.clock.advance(review_carry.OUTSIDE_WINDOW.total_seconds())
    scope: Any = Scope(ops, *(() if case == "unreached" else (REPO.lower(),)))
    scope.known = case != "unknown scope"
    switches = {
        "comments": without(features.RECORDS_DECIDE),
        "off": without(features.PULL_RECORDS_ALL_REPOSITORIES),
    }.get(case, HUB_OFF)
    app = Outside()
    assert judge(ops, None if case == "no client" else app, Pace(), scope=scope, switches=switches) == 0
    assert (app.asked, comparisons(ops)) == ([], [])


@pytest.fixture
def many(ops: Ops) -> Ops:
    """2000 pull requests moved within a day beside 20000 older ones, four records each."""
    with fixture_setup("many"):
        kept(ops)
        org = str(ops.desk.org)
        ops.desk.execute(
            "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
            " updated_at) SELECT gen_random_uuid(), p.org_id, p.wg_id, 'example-org/repo-' || (n %% 50), 1000 + n,"
            " lpad(to_hex(n), 40, '0'), p.task_id, p.head_at - CASE WHEN n <= 2000 THEN interval '1 hour' ELSE"
            " interval '9 days' END, p.created_at, p.updated_at FROM hub.pull_record_pull p, generate_series(1, 22000)"
            " n WHERE p.org_id = %s",
            org,
        )
        ops.desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), p.org_id, p.wg_id, p.id, p.number,"
            " 'review', lpad(to_hex(k), 40, 'f'), gen_random_uuid(), p.task_id, p.head_at, 1 + k %% 2, 1, ARRAY['m'],"
            " 0, 0, 0 FROM hub.pull_record_pull p, generate_series(1, 4) k WHERE p.number > 1000"
        )
        ops.desk.execute("ANALYZE hub.pull_record_pull, hub.pull_record, hub.pull_record_comparison")
    return ops


def test_the_statements_go_by_an_index_with_many_pull_requests(many: Ops) -> None:
    """ADR-1191: each statement goes by an index; its time, run once more after its plan, is printed and judged by no
    test (ADR-3753): the row `WORK review_carry.outside_statements` of the response times takes the slowest."""
    ops, org = many, str(many.desk.org)
    now = ops.hub.clock()
    params = {"org": org, "since": now - review_carry.OUTSIDE_WINDOW, "limit": review_carry.OUTSIDE_MAX}
    row = ops.desk.rows("SELECT id FROM hub.pull_record_pull WHERE number = %s", NUMBER)[0][0]
    with ops.hub.pool.connection() as connection:
        for name, query, values in (
            ("DUE_OUTSIDE", review_carry.DUE_OUTSIDE, params),
            ("LOCK_OUTSIDE", review_carry.LOCK_OUTSIDE, (row,)),
            ("outside.REVIEWS", outside.REVIEWS, (row, HEAD)),
            ("outside_merge.ROW", outside_merge.ROW, (org, REPO.lower(), NUMBER)),
        ):
            plan = "\n".join(line[0] for line in connection.execute("EXPLAIN (ANALYZE) " + query, values).fetchall())
            assert "Seq Scan on pull_record_pull" not in plan, plan
            assert "Seq Scan on pull_record " not in plan, plan
            started = time.perf_counter()
            connection.execute(query, values).fetchall()
            measured("review_carry.outside_statements", time.perf_counter() - started, name)
        assert len(review_carry.due_outside(connection, UUID(org), now)) == review_carry.OUTSIDE_MAX
    assert timedelta(days=1) == review_carry.OUTSIDE_WINDOW
