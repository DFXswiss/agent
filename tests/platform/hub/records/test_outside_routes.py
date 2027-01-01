"""U-HUB-records outside the core repositories (docs/platform/pull-request-records.md, "Order of the work", last step;
switch `pull_records_all_repositories`, `agent_hub.records.outside`): the records of a pull request of a repository the
organization does not list, stored against its row of `hub.pull_record_pull` - the first page of
`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/records` names the row (head, task, counts) and the records of its
head (`head_records`, also beyond the first page), the findings and the to-dos come through their routes, members
only; a repository listed for the overview only answers `404` also with a row from before; with the switch off every
such route answers `404` as before. The storage's statements read by key or one index range."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.pulls import device_reviews
from agent_hub.records import lists, outside, store
from agent_hub.records.store import Finding, NewRecord
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.conftest import desk, fresh_state, published
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orders import both_orders
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed
from tests.platform.hub.records.test_store import Explaining

Json = dict[str, Any]
REPO = "Example-Org/Outside"
OUTSIDE_OFF = without(features.PULL_RECORDS_ALL_REPOSITORIES)
"""Every feature on but the records outside the core repositories."""
HEAD_INDEXES = ("pull_record_outside_review", "pull_record_outside_head")
"""The two indexes that serve a probe of the review records of one row at one head: the unique one of its runs, or the
range of the head's records (both one index range of at most a few rows; the planner picks either on few rows)."""
outside_off = pytest.mark.parametrize("switches", [OUTSIDE_OFF], ids=["outside-off"])
"""Replaces the fixture `switches` of the test hub, which the credentials desk is built on (`desk` -> `hub` ->
`hub_config` -> `switches`); without the desk in this module the mark names an argument no fixture uses, and pytest
refuses to collect the module."""
__all__ = ["desk", "fresh_state", "published"]
"""The credentials desk with its fresh caches and recorded frames, as the suites without a conftest of their own take it
(`tests/platform/hub/central/conftest.py`)."""


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def path(desk: Desk, number: int = 3, repo: str = REPO) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/{repo}/{number}"


def get(desk: Desk, target: str, status: int = 200, actor: Any = None, **params: str) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(target, params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


class Outside:
    """Pull request #3 of `REPO`, which the organization does not list, noted at `SHA_A` for a task of it."""

    def __init__(self, desk: Desk, seed: Seed) -> None:
        self.desk, self.seed = desk, seed
        self.org, self.wg = UUID(str(desk.scene.org)), UUID(str(desk.scene.wg))
        self.task = UUID(seed.task(str(desk.scene.wg), str(desk.scene.writer.id), session=None))
        self.session = UUID(uuid7())
        assert self.note(SHA_A, seconds=0)
        found = self.row()
        assert found is not None
        self.id = found.id

    def note(self, head: str, *, seconds: int, task: UUID | None = None) -> bool:
        with self.desk.hub.pool.connection() as connection, connection.transaction():
            return outside.note(
                connection,
                org=self.org,
                wg=self.wg,
                task=task or self.task,
                pull=(REPO, 3),
                head=head,
                at=self.seed.now + timedelta(seconds=seconds),
                now=self.seed.now + timedelta(seconds=seconds),
            )

    def row(self) -> store.Outside | None:
        with self.desk.hub.pool.connection() as connection:
            return store.outside_of(connection, self.org, REPO.lower(), 3)

    def review(self, run: int, *findings: Finding, head: str = SHA_A, seconds: int = 1, todos: bool = False) -> Any:
        new = NewRecord(
            org=self.org,
            wg=self.wg,
            repo=self.id,
            number=3,
            kind="review",
            head=head,
            session=self.session,
            task=self.task,
            at=self.seed.now + timedelta(seconds=seconds),
            run=run,
            passes=1,
            models=("model-a", "model-b"),
            findings=findings,
            outside=True,
        )
        with self.desk.hub.pool.connection() as connection, connection.transaction():
            return store.insert_record(connection, new, todo_task=self.task if todos else None)


def test_the_row_follows_the_newest_registration_and_the_counts_follow_the_records(desk: Desk, seed: Seed) -> None:
    """`outside.note` writes the row, moves it to a newer head and task, and an older registration changes nothing; a
    review record holds the row, counts its merge blockers at the head and its to-dos; a new head counts the review
    records of that head (none), a return to the old head counts them again."""
    pull = Outside(desk, seed)
    first = pull.review(1, Finding("merge_blocker", "security"), Finding("task_todo"), Finding("hint"), todos=True)
    assert first.record.outside
    assert first.record.repo == pull.id
    assert len(first.opened) == 1
    row = pull.row()
    assert row is not None
    assert (row.head, row.open_blockers, row.todos_left) == (SHA_A, 1, 1)
    with pytest.raises(HubError) as error:
        pull.review(1)
    assert (error.value.detail or {}).get("reason") == "review_recorded"
    other = UUID(seed.task(str(desk.scene.wg), str(desk.scene.writer.id), session=None))
    assert pull.note(SHA_B, seconds=5, task=other)
    assert not pull.note("c" * 40, seconds=4)  # an older registration arriving later
    moved = pull.row()
    assert moved is not None
    assert (moved.head, moved.task, moved.open_blockers, moved.todos_left) == (SHA_B, other, 0, 1)
    assert pull.note(SHA_A, seconds=6)
    back = pull.row()
    assert back is not None
    assert (back.head, back.open_blockers) == (SHA_A, 1)
    # a record of another organization's row is `not_found`, nothing written
    with desk.hub.pool.connection() as connection, pytest.raises(HubError), connection.transaction():
        store.insert_record(
            connection,
            NewRecord(
                org=UUID(uuid7()),
                wg=pull.wg,
                repo=pull.id,
                number=3,
                kind="notice",
                head=SHA_A,
                session=None,
                task=None,
                at=seed.now,
                outside=True,
            ),
        )


def test_the_records_the_findings_and_the_todos_of_a_pull_request_outside(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    pull = Outside(desk, seed)
    first = pull.review(1, Finding("merge_blocker", "data"), Finding("task_todo"), todos=True, seconds=1)
    second = pull.review(2, Finding("hint"), seconds=2)
    answer = get(desk, path(desk) + "/records")
    assert [item["id"] for item in answer["records"]] == [str(second.record.id), str(first.record.id)]
    assert answer["records"][0] == second.record.api()
    assert answer["next"] is None
    assert answer["pull"] == {
        "repo": REPO.lower(),
        "number": 3,
        "head_sha": SHA_A,
        "task_id": str(pull.task),
        "counts": {"open_blockers": 1, "todos_left": 1},
        "created_at": answer["pull"]["created_at"],
        "updated_at": answer["pull"]["updated_at"],
        "hold": None,
    }
    assert answer["head_records"] == [first.record.api(), second.record.api()]
    # a later page names no row and no head records: the first page did
    monkeypatch.setattr(lists, "PAGE", 1)
    page = get(desk, path(desk) + "/records")
    assert "pull" in page
    later = get(desk, path(desk) + "/records", before=page["next"])
    assert [item["id"] for item in later["records"]] == [str(first.record.id)]
    assert "pull" not in later
    assert "head_records" not in later
    monkeypatch.undo()
    findings = get(desk, f"/v1/orgs/{desk.scene.org}/records/{first.record.id}/findings")
    assert findings["record"] == first.record.api()
    classes = [(item["class"], item["harm"]) for item in findings["findings"]]
    assert classes == [("merge_blocker", "data"), ("task_todo", None)]
    todos = get(desk, path(desk) + "/todos")
    assert [item["id"] for item in todos["todos"]] == [str(first.opened[0])]
    assert todos["todos"][0]["pull"] == {"repo": REPO.lower(), "number": 3}
    assert todos["next_before"] is None
    # members only, also here; an unknown number or another repository is unknown
    stranger = desk.scene.stranger
    for target in (path(desk) + "/records", path(desk) + "/todos"):
        assert stranger.browser.get(target, extensions=NOT_CONTRACT).status_code == 404, target
    get(desk, path(desk, number=4) + "/records", status=404)
    get(desk, path(desk, repo="example-org/unknown") + "/todos", status=404)


HOLD_SHOWN = (
    "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = 'develop', merge_facts = '{}', merge_failure = %s,"
    " merge_built_at = %s, facts = %s, state = %s, merge_by = %s"
)
"""A build of the hub on the row with its outcome, the hub's read, the state and who can merge."""


def seen(base: str = "develop") -> Jsonb:
    """The hub's read of the row's head into `base`."""
    return Jsonb({"head_sha": SHA_A, "base_ref": base})


@pytest.mark.parametrize(
    ("build", "hold"),
    [
        (("held:not_admin", "person"), ("not_admin", "person")),
        (("held:review2", "hub"), ("review2", "hub")),
        (("held:release_base", None), ("release_base", "person")),  # held by the hub code before the column
        (("moved", "person"), None),  # a build that failed is no hold
        ((None, None), None),
    ],
)
def test_the_first_page_names_why_the_hub_does_not_merge_and_who_can(
    desk: Desk,
    seed: Seed,
    owner: psycopg.Connection[Any],
    build: tuple[str | None, str | None],
    hold: tuple[str, str] | None,
) -> None:
    failure, by = build
    Outside(desk, seed)
    owner.execute(HOLD_SHOWN, (SHA_A, failure, seed.now, seen(), "open", by))
    named = None
    if hold is not None:
        named = {"reason": hold[0], "merged_by": hold[1], "at": format_time(seed.now)}
    assert get(desk, path(desk) + "/records")["pull"]["hold"] == named


@pytest.mark.parametrize("kept", [(SHA_B, "develop", "open"), (SHA_A, "main", "open"), (SHA_A, "develop", "closed")])
def test_the_hold_of_another_head_another_base_or_a_closed_pull_request_is_not_shown(
    desk: Desk, seed: Seed, owner: psycopg.Connection[Any], kept: tuple[str, str, str]
) -> None:
    head, base, state = kept
    Outside(desk, seed)
    owner.execute(HOLD_SHOWN, (head, "held:not_admin", seed.now, seen(base), state, "person"))
    assert get(desk, path(desk) + "/records")["pull"]["hold"] is None


def test_the_hold_is_shown_only_while_the_hub_merges_outside_the_core_repositories(desk: Desk, seed: Seed) -> None:
    Outside(desk, seed)
    with desk.hub.pool.connection() as connection:
        connection.execute(HOLD_SHOWN, (SHA_A, "held:not_admin", seed.now, seen(), "open", "person"))
        row = store.outside_of(connection, UUID(str(desk.scene.org)), REPO.lower(), 3)
        connection.rollback()
    assert row is not None
    assert row.api(holds=False)["hold"] is None
    assert row.api(holds=True)["hold"]["reason"] == "not_admin"


def test_the_head_records_come_from_the_head_beyond_the_first_page(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first page names the review records of the row's head by their own probe (`head_records`), also after a
    return to an earlier head whose reviews lie beyond the first page of the history."""
    pull = Outside(desk, seed)
    first = pull.review(1, Finding("hint"), seconds=1)
    second = pull.review(2, seconds=2)
    assert pull.note(SHA_B, seconds=3)
    later = pull.review(1, head=SHA_B, seconds=4)
    assert pull.note(SHA_A, seconds=5)
    monkeypatch.setattr(lists, "PAGE", 1)
    answer = get(desk, path(desk) + "/records")
    assert [item["id"] for item in answer["records"]] == [str(later.record.id)]
    assert answer["pull"]["head_sha"] == SHA_A
    assert answer["head_records"] == [first.record.api(), second.record.api()]


def test_the_records_outside_take_a_limit_the_earlier_heads_and_name_their_total(desk: Desk, seed: Seed) -> None:
    """A pull request outside the core repositories pages, filters and counts its records as a core one; the first page
    names its row and the records of its head under every parameter, a later page neither."""
    pull = Outside(desk, seed)
    old = [pull.review(1, seconds=1).record, pull.review(2, seconds=2).record]
    assert pull.note(SHA_B, seconds=3)
    current = pull.review(1, head=SHA_B, seconds=4).record
    whole = get(desk, path(desk) + "/records", limit="1")
    assert ([item["id"] for item in whole["records"]], whole["total"]) == ([str(current.id)], 3)
    first = get(desk, path(desk) + "/records", limit="1", heads="earlier")
    assert ([item["id"] for item in first["records"]], first["total"]) == ([str(old[1].id)], 2)
    assert first["pull"]["head_sha"] == SHA_B
    assert first["head_records"] == [current.api()]
    later = get(desk, path(desk) + "/records", limit="1", heads="earlier", before=first["next"])
    assert later == {"records": [old[0].api()], "next": None, "total": 2}
    # LISTS-VIEWS-TIMES: both orders, as for a core pull request
    target, earlier = path(desk) + "/records", {"heads": "earlier"}
    listed = both_orders(desk.scene.reader.browser, target, "records", following="next", beside=earlier)
    assert [item["id"] for item in listed] == [str(item.id) for item in (current, *old[::-1])]
    both_orders(desk.scene.reader.browser, target, "records", following="next", heads="earlier")


def test_a_repository_listed_only_for_the_overview_keeps_no_row(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A repository the organization lists only for the overview (`coordinated` false) is no repository outside: its
    review comments decide, so the records and the to-dos routes answer `404` for it even when a row and records exist
    from before it was listed, also for a later page, and the findings route for such a record by its ID."""
    pull = Outside(desk, seed)
    first = pull.review(1, Finding("hint"), seconds=1)
    pull.review(2, seconds=2)
    monkeypatch.setattr(lists, "PAGE", 1)
    page = get(desk, path(desk) + "/records")
    assert page["next"] is not None
    findings = f"/v1/orgs/{desk.scene.org}/records/{first.record.id}/findings"
    assert get(desk, findings)["record"] == first.record.api()
    seed.repo(REPO.lower(), coordinated=False)
    with desk.hub.pool.connection() as connection:
        assert outside.listed(connection, pull.org, REPO) is False
    get(desk, path(desk) + "/records", status=404)
    get(desk, path(desk) + "/records", status=404, before=page["next"])
    get(desk, path(desk) + "/todos", status=404)
    get(desk, findings, status=404)


@outside_off
def test_with_the_switch_off_a_pull_request_outside_is_unknown(desk: Desk, seed: Seed) -> None:
    pull = Outside(desk, seed)
    record = pull.review(1, Finding("hint"))
    for target in (
        path(desk) + "/records",
        path(desk) + "/todos",
        f"/v1/orgs/{desk.scene.org}/records/{record.record.id}/findings",
    ):
        get(desk, target, status=404)


def test_the_switch_acts_only_with_the_records() -> None:
    assert outside.on(features.Switches("local", frozenset(features.FEATURES)))
    assert not outside.on(OUTSIDE_OFF)
    assert not outside.on(without(features.PULL_RECORDS))
    assert not outside.on(features.Switches("stg"))


def test_every_statement_outside_reads_by_key_or_one_index_range(
    desk: Desk, seed: Seed, owner: psycopg.Connection[Any]
) -> None:
    """ADR-1191: the statements of a pull request outside the core repositories - the row's note, its lock and counts,
    the record and its to-dos, the reads of the routes - are each served by an index, no scan and no sort, with many
    rows of other pull requests of the same repository; `REVIEW_RECORDED_OUTSIDE` and the review probe of
    `OUTSIDE_COUNTS` may take either index of the row's head (`HEAD_INDEXES`), as `outside.REVIEWS` below."""
    pull = Outside(desk, seed)
    owner.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) SELECT gen_random_uuid(), %s, %s, %s, 100 + n, %s, %s, now(), now(), now()"
        " FROM generate_series(1, 400) AS n",
        (pull.org, pull.wg, REPO.lower(), SHA_A, pull.task),
    )
    owner.execute("ANALYZE hub.pull_record_pull")
    with desk.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            connection.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(connection)
        outside.listed(explaining, pull.org, REPO)
        outside.held(explaining, pull.org, REPO, 3)
        stored = store.insert_record(
            explaining,
            NewRecord(
                org=pull.org,
                wg=pull.wg,
                repo=pull.id,
                number=3,
                kind="review",
                head=SHA_A,
                session=pull.session,
                task=pull.task,
                at=seed.now,
                run=1,
                passes=1,
                models=("model-a",),
                findings=(Finding("task_todo"),),
                outside=True,
            ),
            todo_task=pull.task,
        )
        store.review_recorded_outside(explaining, pull.id, SHA_A, 1)
        store.outside_of(explaining, pull.org, REPO.lower(), 3)
        store.outside_names(explaining, [pull.id])
        page = store.records_of_pull(explaining, pull.org, pull.id, 3, outside=True)
        store.records_of_pull(explaining, pull.org, pull.id, 3, (page.rows[0].at, page.rows[0].id), outside=True)
        cursor = (page.rows[0].at, page.rows[0].id)
        store.records_of_pull(explaining, pull.org, pull.id, 3, outside=True, head=SHA_B)
        store.records_of_pull(explaining, pull.org, pull.id, 3, cursor, outside=True, head=SHA_B)
        store.head_records(explaining, pull.org, pull.id, 3, SHA_A, outside=True)
        store.todos_of_pull(explaining, pull.org, pull.id, 3, outside=True)
        store.todos_of_pull(explaining, pull.org, pull.id, 3, stored.opened[0], outside=True)
    plans = dict(explaining.plans)
    expected: dict[str, str | tuple[str, ...]] = {
        outside.LISTED: "core_repo_listed_name",
        outside.HELD: "pull_record_pull_key",
        store.LOCK_OUTSIDE: "pull_record_pull_pkey",
        store.OUTSIDE_COUNTS: "pull_record_pull_pkey",
        store.REVIEW_RECORDED_OUTSIDE: HEAD_INDEXES,
        store.OUTSIDE_PULL: "pull_record_pull_key",
        store.OUTSIDE_NAMES: "pull_record_pull_pkey",
        store.OUTSIDE_ORG: "pull_record_pull_pkey",
        store.RECORDS_OF_OUTSIDE: "pull_record_outside_by_pull",
        store.RECORDS_OF_OUTSIDE_BEFORE: "pull_record_outside_by_pull",
        store.RECORDS_OF_EARLIER_OUTSIDE: "pull_record_outside_by_pull",
        store.RECORDS_OF_EARLIER_OUTSIDE_BEFORE: "pull_record_outside_by_pull",
        store.TOTAL_OUTSIDE: "pull_record_outside_by_pull",
        store.TOTAL_EARLIER_OUTSIDE: "pull_record_outside_head",
        store.HEAD_RECORDS_OUTSIDE: "pull_record_outside_head",
        store.TODOS_OF_OUTSIDE: "task_todo_item_outside",
        store.TODOS_OF_OUTSIDE_BEFORE: "task_todo_item_outside",
    }
    assert set(expected) <= set(plans)
    for query, plan in explaining.plans:
        assert "Seq Scan" not in plan, plan
        assert "Sort" not in plan, plan
        assert "Index" in plan, plan
        if query in expected:
            named = expected[query]
            assert any(index in plan for index in ((named,) if isinstance(named, str) else named)), plan
    assert any(index in plans[store.OUTSIDE_COUNTS] for index in HEAD_INDEXES), plans[store.OUTSIDE_COUNTS]


def test_the_device_reads_of_the_review_facts_outside_read_by_key_or_one_index_range(
    desk: Desk, seed: Seed, owner: psycopg.Connection[Any]
) -> None:
    """ADR-1191: the statements of the device's review facts of a head outside the core list
    (`agent_hub.pulls.device_reviews`, #2433) are each served by their index, no scan and no sort, with many rows of
    other pull requests at the same head; `REVIEWS` may take either index of the row's head (the unique one of its
    runs, or the range of the head's records)."""
    pull = Outside(desk, seed)
    pull.review(1)
    owner.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) SELECT gen_random_uuid(), %s, %s, %s, 100 + n, %s, %s, now(), now(), now()"
        " FROM generate_series(1, 400) AS n",
        (pull.org, pull.wg, REPO.lower(), SHA_A, pull.task),
    )
    owner.execute("ANALYZE hub.pull_record_pull")
    name = REPO.lower()
    expected: dict[str, tuple[Any, tuple[str, ...]]] = {
        outside.LISTED: ((pull.org, name), ("core_repo_listed_name",)),
        outside.BY_NUMBER: ((pull.org, name, 3), ("pull_record_pull_key",)),
        outside.BY_HEAD: ((pull.org, name, SHA_A, 2), ("pull_record_pull_head",)),
        outside.REVIEWS: ((pull.id, SHA_A), HEAD_INDEXES),
    }
    several = {"orgs": [pull.org, UUID(uuid7())], "name": name, "number": 3, "head": SHA_A, "same": 2}
    expected[outside.SEVERAL_BY_NUMBER] = (several, ("pull_record_pull_key",))  # the listing by its key as well
    expected[outside.SEVERAL_BY_HEAD] = (several, ("pull_record_pull_head",))
    with desk.hub.pool.connection() as connection, connection.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            connection.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(connection)
        for statement, (params, _indexes) in expected.items():
            explaining.execute(statement, params)
    plans = dict(explaining.plans)
    for statement, (_params, indexes) in expected.items():
        assert "Sort" not in plans[statement], plans[statement]
        assert any(index in plans[statement] for index in indexes), plans[statement]


def test_the_row_of_another_organization_never_decides_for_the_asking_one(
    desk: Desk, seed: Seed, owner: psycopg.Connection[Any]
) -> None:
    """The device's review facts outside the core list (`agent_hub.pulls.device_reviews`, #2433) read only the rows of
    the asking task's organization: organization A lists `REPO` for the overview only, organization B keeps a row of
    the same pull request with a clean Review 1 record. A device of A alone keeps the comments (A lists it), a device of
    A and B keeps the comments as well (one of its organizations lists it, and a task of A may ask), a device of B alone
    reads B's row."""
    listing, keeping = UUID(str(desk.scene.org)), UUID(uuid7())
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated) VALUES (%s, %s, %s, now(), false)",
        (uuid7(), listing, REPO.lower()),
    )
    task = seed.task(str(desk.scene.wg), str(desk.scene.writer.id), session=None)
    row = UUID(uuid7())
    owner.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, 3, %s, %s, now(), now(), now())",
        (row, keeping, uuid7(), REPO.lower(), SHA_A, task),
    )
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, 3, 'review', %s, %s, %s, now(), 1, 1,"
        " ARRAY['model-a'], 0, 0, 0)",
        (uuid7(), keeping, uuid7(), row, SHA_A, uuid7(), task),
    )
    switches = features.Switches("local", frozenset(features.FEATURES))
    comments = {"records": False, "reason": "not_core"}
    for orgs, number in (((listing,), 3), ((listing,), None), ((listing, keeping), 3), ((listing, keeping), None)):
        assert _reviews(desk, orgs, number, switches) == comments, orgs
    found = _reviews(desk, (keeping,), 3, switches)
    assert found["pull"] == {"number": 3, "head_sha": SHA_A}
    assert found["review1"]["clean"] is True


def test_a_device_of_several_organizations_reads_the_record_of_the_one_that_keeps_the_pull_request(
    desk: Desk, seed: Seed, owner: psycopg.Connection[Any]
) -> None:
    """The case replayed: the pool device of the CI controller serves two organizations and asks for the pull request,
    not for a task; the records decide outside the core list, the organization of the pull request's task keeps its
    row with a clean Review 1 record at its head, the other one neither lists the repository nor keeps a row. The
    device reads the clean record, with and without the number, so the controller starts the held checks; a pull
    request without a row, a device of no workgroup and rows of the same pull request in both organizations keep the
    comments."""
    pull = Outside(desk, seed)
    pull.review(1)
    switches = features.Switches("local", frozenset(features.FEATURES))
    comments = {"records": False, "reason": "not_core"}
    other = UUID(uuid7())
    for number in (3, None):
        found = _reviews(desk, (pull.org, other), number, switches)
        assert (found["records"], found["pull"]) == (True, {"number": 3, "head_sha": SHA_A}), number
        assert (found["review1"]["clean"], found["review1"]["defects"], found["review2"]) == (True, 0, None), number
    assert _reviews(desk, (pull.org, other), 4, switches) == comments
    assert _reviews(desk, (), 3, switches) == comments
    task = seed.task(str(desk.scene.wg), str(desk.scene.writer.id), session=None)
    owner.execute(
        "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
        " updated_at) VALUES (%s, %s, %s, %s, 3, %s, %s, now(), now(), now())",
        (uuid7(), other, uuid7(), REPO.lower(), SHA_A, task),
    )
    for number in (3, None):
        assert _reviews(desk, (pull.org, other), number, switches) == comments, number
    assert _reviews(desk, (pull.org,), 3, switches)["review1"]["clean"] is True  # one organization reads its own


def _reviews(desk: Desk, orgs: tuple[UUID, ...], number: int | None, switches: features.Switches) -> Json:
    """The answer of `device_reviews` for a device of the organizations `orgs`, each with a workgroup."""
    view: Any = SimpleNamespace(orgs=tuple(SimpleNamespace(org_id=str(org), wgs=(str(org),)) for org in orgs))
    with desk.hub.pool.connection() as connection:
        return device_reviews.device_reviews(connection, view, None, (REPO, SHA_A, number), switches=switches)
