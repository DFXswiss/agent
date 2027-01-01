"""U-HUB-pull-records (docs/platform/pull-request-records.md, "The Agent API";
contracts/changes/PULL-RECORDS-REVIEW.md): the records of a pull request through the Agent API, only while the switch
`pull_records` is on - the counts and the records at the head in `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`,
the records of a pull request newest first in pages of 50 (`.../records`, cursor `before` = time and ID) and the
findings of one record (`/v1/orgs/{org}/records/{record}/findings`); members only, also for a public repository; with
the switch off the new routes answer as unknown routes and the pull request's answer is the one of before."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.features import Switches
from agent_hub.pulls import read, review_carry
from agent_hub.records import lists, store
from agent_hub.records.store import Finding, NewRecord
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orders import both_orders
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

Json = dict[str, Any]
RECORDS_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS, features.RECORDS_DECIDE})
"""A hub with every feature on but the records."""
records_off = pytest.mark.parametrize("switches", [RECORDS_OFF], ids=["records-off"])
REPO = "example-org/app"


@pytest.fixture
def seed(desk: Desk) -> Seed:
    return Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())


def pull_path(desk: Desk, number: int = 1, repo: str = REPO) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/{repo}/{number}"


def findings_path(desk: Desk, record: str) -> str:
    return f"/v1/orgs/{desk.scene.org}/records/{record}/findings"


def get(desk: Desk, path: str, status: int = 200, actor: Any = None, **params: str) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(path, params=params, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


class World:
    """A coordinated core repository with pull request #1 at `SHA_A` and the records written into it."""

    def __init__(self, desk: Desk, seed: Seed, *, private: bool = False) -> None:
        self.desk, self.seed = desk, seed
        self.org = UUID(str(desk.scene.org))
        self.repo = UUID(seed.repo(REPO, read_at=seed.now, reconciled_at=seed.now, private=private))
        seed.pull(str(self.repo), 1, head_sha=SHA_A)
        # the giver's task is a task of the organization (`store.insert_record` checks it, `not_found` otherwise)
        self.session = UUID(uuid7())
        self.task = UUID(seed.task(str(desk.scene.wg), str(desk.scene.writer.id), session=None))

    def write(self, new: NewRecord) -> store.Record:
        with self.desk.hub.pool.connection() as connection, connection.transaction():
            return store.insert_record(connection, new).record

    def review(self, run: int, *findings: Finding, head: str = SHA_A, seconds: int = 0) -> store.Record:
        return self.write(
            NewRecord(
                org=self.org,
                wg=UUID(str(self.desk.scene.wg)),
                repo=self.repo,
                number=1,
                kind="review",
                head=head,
                session=self.session,
                task=self.task,
                at=self.seed.now + timedelta(seconds=seconds),
                run=run,
                passes=1,
                models=("model-a", "model-b"),
                findings=findings,
            )
        )

    def notice(self, seconds: int, head: str = SHA_A, *, at: datetime | None = None) -> store.Record:
        return self.write(
            NewRecord(
                org=self.org,
                wg=UUID(str(self.desk.scene.wg)),
                repo=self.repo,
                number=1,
                kind="notice",
                head=head,
                session=None,
                task=None,
                at=self.seed.now + timedelta(seconds=seconds) if at is None else at,
            )
        )


def pages(desk: Desk, path: str) -> list[list[str]]:
    """The IDs of every page of `path`, following `next` until it is null."""
    found: list[list[str]] = []
    before: str | None = None
    while True:
        page = get(desk, path) if before is None else get(desk, path, before=before)
        found.append([item["id"] for item in page["records"]])
        before = page["next"]
        if before is None:
            return found


def test_the_pull_request_names_its_counts_and_the_records_at_its_head(desk: Desk, seed: Seed) -> None:
    world = World(desk, seed)
    empty = get(desk, pull_path(desk))
    # no field of agreement between a comment and a record (contract change PULL-RECORDS-NO-COMPARISON)
    assert empty["counts"] == {"open_blockers": 0, "todos_left": 0, "contained_open_todos": 0}
    assert empty["head_records"] == []
    assert empty["review_carry"] == []
    first = world.review(1, Finding("merge_blocker", "security"), Finding("hint"), seconds=1)
    world.review(1, Finding("task_todo"), head=SHA_B, seconds=2)  # another head: not at the head
    second = world.review(2, seconds=3)
    world.notice(4)
    newest = world.notice(5)
    answer = get(desk, pull_path(desk))
    assert answer["counts"]["open_blockers"] == 1
    assert [item["id"] for item in answer["head_records"]] == [str(first.id), str(second.id), str(newest.id)]
    assert answer["head_records"][0] == first.api()
    assert answer["head_records"][0]["review"]["counts"] == {"merge_blocker": 1, "task_todo": 0, "hint": 1}
    # the fields of before are all still there: the new ones only add to the answer
    assert set(empty) - {"counts", "head_records", "review_carry"} <= set(answer)
    # the head moved: the merge blockers are those of the new head's review records, never the kept count of the old
    moving = "UPDATE hub.core_pull SET head_sha = %(head)s WHERE repo_id = %(repo)s"
    seed.run(moving, {"head": SHA_B, "repo": world.repo})
    moved = get(desk, pull_path(desk))
    assert moved["counts"]["open_blockers"] == 0
    assert [(item["kind"], item["head_sha"]) for item in moved["head_records"]] == [("review", SHA_B)]


def test_the_pull_request_names_a_review_carried_over_and_one_that_lapsed(desk: Desk, seed: Seed) -> None:
    """ADR-2930: the hub compared the head with the two heads its reviews name and kept what it found."""
    world = World(desk, seed)
    seed.branch(str(world.repo), "develop")  # the working branch, from which a stored review reads `counted` again
    seed.pull(str(world.repo), 2, head_sha=SHA_A)
    first, second = world.review(1, head=SHA_B), world.review(2, head=SHA_B, seconds=1)
    found = (review_carry.Judged("lists", None, "1" * 40, "2" * 40), review_carry.Judged(reason="own_change"))
    with desk.hub.pool.connection() as connection, connection.transaction():
        for record, judged in zip((first, second), found, strict=True):
            assert record.run is not None
            due = review_carry.Due(world.org, world.repo, REPO, 1, "develop", SHA_A, record.run, record.id, SHA_B)
            carried_over = review_carry.keep(connection, due, judged, switches=desk.hub.config.features, now=seed.now)
            assert carried_over is (judged.proof is not None)
    answer = get(desk, pull_path(desk))
    (carried,) = answer["head_records"]
    assert (carried["kind"], carried["head_sha"], carried["review"]["run"]) == ("review", SHA_A, 1)
    assert carried["review"]["carried"] == {"record_id": str(first.id), "head_sha": SHA_B, "proof": "lists"}
    assert [(item["run"], item["proof"], item["reason"], item["record_id"]) for item in answer["review_carry"]] == [
        (1, "lists", None, str(first.id)),
        (2, None, "own_change", str(second.id)),
    ]
    assert get(desk, pull_path(desk, 2))["review_carry"] == []  # another pull request at the same head


def test_the_records_of_a_pull_request_newest_first_in_pages(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(desk, seed)
    written = [world.notice(seconds) for seconds in range(5)]
    written.append(world.review(1, Finding("hint"), head=SHA_B, seconds=5))
    path = pull_path(desk) + "/records"
    whole = get(desk, path)
    assert [item["id"] for item in whole["records"]] == [str(item.id) for item in reversed(written)]
    assert whole["next"] is None
    assert whole["records"][0] == written[-1].api()
    monkeypatch.setattr(lists, "PAGE", 2)
    assert pages(desk, path) == [[str(item.id) for item in reversed(written)][i : i + 2] for i in (0, 2, 4)]
    refusals = (
        "17",
        "",
        "2026-12-23T10:00:00.000000Z",
        f"2026-13-40T10:00:00.000000Z,{written[0].id}",
        f"2026-12-23T10:00:00.000Z,{written[0].id}",  # milliseconds only: the cursor keeps the exact time
    )
    for value in refusals:
        refused = get(desk, path, status=400, before=value)
        assert refused == {"error": "request_invalid", "detail": {"pointers": ["/before"]}}, value


def test_a_page_boundary_inside_one_millisecond_skips_no_record(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cursor keeps the exact stored time (microseconds), the time the range compares: three records of the same
    millisecond, one a page, are all listed in order; a cursor cut to the millisecond would skip the two older ones."""
    world = World(desk, seed)
    base = seed.now.replace(microsecond=0) + timedelta(seconds=10)
    written = [world.notice(0, at=base + timedelta(microseconds=micros)) for micros in (100, 200, 300)]
    monkeypatch.setattr(lists, "PAGE", 1)
    path = pull_path(desk) + "/records"
    first = get(desk, path)
    assert first["next"] == f"{base.astimezone(UTC):%Y-%m-%dT%H:%M:%S}.000300Z,{written[-1].id}"
    assert pages(desk, path) == [[str(item.id)] for item in reversed(written)]


def test_a_page_of_the_records_holds_the_named_limit_and_the_total_of_every_page(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`limit` bounds the page and `total` counts the records of every page, the same on each, up to the bound of the
    count, which then says more than `RECORDS_TOTAL_MAX`; without `limit` the page is the one of before."""
    world = World(desk, seed)
    path = pull_path(desk) + "/records"
    assert get(desk, path) == {"records": [], "next": None, "total": 0}
    written = [str(world.notice(seconds).id) for seconds in range(5)][::-1]
    first = get(desk, path, limit="2")
    assert ([item["id"] for item in first["records"]], first["total"]) == (written[:2], 5)
    second = get(desk, path, limit="2", before=first["next"])
    assert ([item["id"] for item in second["records"]], second["total"]) == (written[2:4], 5)
    last = get(desk, path, limit="2", before=second["next"])
    assert ([item["id"] for item in last["records"]], last["next"], last["total"]) == (written[4:], None, 5)
    whole = get(desk, path)
    assert ([item["id"] for item in whole["records"]], whole["next"], whole["total"]) == (written, None, 5)
    assert get(desk, path, limit="5")["next"] is None  # exactly the last record: no page follows
    monkeypatch.setattr(lists, "RECORDS_TOTAL_MAX", 3)
    assert get(desk, path, limit="1")["total"] == 4
    for value in ("0", "51", "-1", "01", "x", "", "9" * 5000):
        refused = get(desk, path, status=400, limit=value)
        assert refused == {"error": "request_invalid", "detail": {"pointers": ["/limit"]}}, value[:9]


def test_a_page_of_the_records_and_its_total_are_one_snapshot(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record that commits on another connection between the page and the count is in neither of them; the next read
    has it in both."""
    world = World(desk, seed)
    written = [str(world.notice(seconds).id) for seconds in range(2)][::-1]
    path = pull_path(desk) + "/records"
    original = store.records_of_pull
    meanwhile: list[str] = []

    def written_between(connection: Any, *args: Any, **kwargs: Any) -> store.Page:
        execute = connection.execute

        def then_write(query: Any, *more: Any, **named: Any) -> Any:
            found = execute(query, *more, **named)
            if query == store.RECORDS_OF_PULL:
                meanwhile.append(str(world.notice(9).id))
            return found

        with monkeypatch.context() as patch:
            patch.setattr(connection, "execute", then_write)
            return original(connection, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(store, "records_of_pull", written_between)
        answer = get(desk, path)
    assert len(meanwhile) == 1
    assert ([item["id"] for item in answer["records"]], answer["total"]) == (written, 2)
    after = get(desk, path)
    assert ([item["id"] for item in after["records"]], after["total"]) == ([*meanwhile, *written], 3)


def test_the_records_of_the_earlier_heads_leave_the_current_head_out(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`heads=earlier` answers the records of every other head, on both sides of the current one in the order of the
    index, and its total counts only those; the current head is the one the hub holds when it answers."""
    world = World(desk, seed)
    low, high = "0" * 40, "f" * 40
    earlier = [world.notice(1, low), world.notice(2, high), world.notice(4, SHA_B)]
    current = [world.notice(3), world.notice(5)]
    path = pull_path(desk) + "/records"
    wanted = [str(item.id) for item in reversed(earlier)]
    whole = get(desk, path, heads="earlier")
    assert ([item["id"] for item in whole["records"]], whole["next"], whole["total"]) == (wanted, None, 3)
    first = get(desk, path, heads="earlier", limit="2")
    assert ([item["id"] for item in first["records"]], first["total"]) == (wanted[:2], 3)
    second = get(desk, path, heads="earlier", limit="2", before=first["next"])
    assert ([item["id"] for item in second["records"]], second["next"], second["total"]) == (wanted[2:], None, 3)
    assert get(desk, path)["total"] == 5
    monkeypatch.setattr(lists, "RECORDS_TOTAL_MAX", 1)
    assert get(desk, path, heads="earlier")["total"] == 2
    monkeypatch.undo()
    moving = "UPDATE hub.core_pull SET head_sha = %(head)s WHERE repo_id = %(repo)s"
    seed.run(moving, {"head": high, "repo": world.repo})
    moved = get(desk, path, heads="earlier")
    assert [item["id"] for item in moved["records"]] == [
        str(item.id) for item in (current[1], earlier[2], current[0], earlier[0])
    ]
    assert moved["total"] == 4
    for value in ("current", "", "EARLIER"):
        refused = get(desk, path, status=400, heads=value)
        assert refused == {"error": "request_invalid", "detail": {"pointers": ["/heads"]}}, value


def test_the_records_come_in_both_orders(desk: Desk, seed: Seed) -> None:
    """LISTS-VIEWS-TIMES: the first record first with `sort=oldest`, of every head and of the earlier ones, also among
    records of one moment; a cursor of it belongs to the heads it was asked with."""
    world = World(desk, seed)
    written = [world.notice(seconds, head) for seconds, head in ((1, SHA_B), (1, SHA_B), (2, SHA_A), (3, SHA_B))]
    path, browser = pull_path(desk) + "/records", desk.scene.reader.browser
    earlier = {"heads": "earlier"}
    whole = both_orders(browser, path, "records", following="next", beside=earlier)
    assert whole == get(desk, path)["records"]
    old = both_orders(browser, path, "records", following="next", heads="earlier")
    assert old == [item for item in whole if item["head_sha"] == SHA_B]
    cursor = get(desk, path, sort="oldest", heads="earlier", limit="1")
    assert (cursor["records"][0], cursor["total"]) == (whole[-1], 3)
    assert {item["id"] for item in whole[-2:]} == {str(item.id) for item in written[:2]}
    refusal = get(desk, path, status=400, sort="oldest", before=cursor["next"])
    assert refusal == {"error": "request_invalid", "detail": {"pointers": ["/before"]}}
    # the cursor of the older order names a place alone, so the list of the other heads goes on behind it
    orders: list[Json] = [{}, {"sort": "newest"}]
    for order in orders:
        place = get(desk, path, limit="2", **order)["next"]
        assert get(desk, path, heads="earlier", before=place, **order)["records"] == whole[2:]
        place = get(desk, path, heads="earlier", limit="1", **order)["next"]
        assert get(desk, path, before=place, **order)["records"] == whole[1:]


REVIEW_ROW = (
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result, defects,"
    " author, at, read_at) VALUES (%(id)s, %(org)s, %(repo)s, 1, %(comment)s, %(record)s, %(run)s, %(head)s,"
    " 'defects', 1, %(author)s, %(at)s, %(at)s)"
)


def test_the_reviews_of_the_pull_request_are_its_comments_only(desk: Desk, seed: Seed) -> None:
    """`reviews` serves the review comments only (rows with a comment ID): a row whose source is a review record is
    no comment; the record itself is served as a record (`head_records`)."""
    _comments_only(desk, seed)


@records_off
def test_with_the_switch_off_the_reviews_are_the_comments_only_too(desk: Desk, seed: Seed) -> None:
    _comments_only(desk, seed)


def _comments_only(desk: Desk, seed: Seed) -> None:
    world = World(desk, seed)
    record = world.review(1, Finding("hint"), seconds=1)
    row = {"org": world.org, "repo": world.repo, "run": 1, "head": SHA_A, "at": seed.now}
    seed.run(REVIEW_ROW, {**row, "id": uuid7(), "comment": 71, "record": None, "author": "reviewer"})
    seed.run(REVIEW_ROW, {**row, "id": uuid7(), "comment": None, "record": record.id, "author": "record"})
    answer = get(desk, pull_path(desk))
    assert [(item["comment_id"], item["author"]) for item in answer["reviews"]] == [(71, "reviewer")]


def test_the_records_are_those_of_the_head_the_answer_names(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push that moves the head between the route's read of the pull request and the read of its records: the
    records and counts are those of the head the answer names (`pull_extension` takes it from the route's read), never
    the records of the new head beside the old one."""
    world = World(desk, seed)
    old = world.review(1, Finding("merge_blocker", "security"), seconds=1)
    world.review(1, head=SHA_B, seconds=2)
    original = read.pull

    def read_then_push(*args: Any, **kwargs: Any) -> dict[str, Any]:
        found = original(*args, **kwargs)
        # the push commits on another connection after the route's read returned
        moving = "UPDATE hub.core_pull SET head_sha = %(head)s WHERE repo_id = %(repo)s"
        seed.run(moving, {"head": SHA_B, "repo": world.repo})
        return found

    monkeypatch.setattr(read, "pull", read_then_push)
    answer = get(desk, pull_path(desk))
    assert answer["head_sha"] == SHA_A
    assert [item["id"] for item in answer["head_records"]] == [str(old.id)]
    assert answer["counts"]["open_blockers"] == 1


def test_the_findings_of_a_record(desk: Desk, seed: Seed) -> None:
    world = World(desk, seed)
    record = world.review(1, Finding("merge_blocker", "data"), Finding("task_todo"), Finding("hint"), seconds=1)
    answer = get(desk, findings_path(desk, str(record.id)))
    assert answer["record"] == record.api()
    assert [(item["position"], item["class"], item["harm"]) for item in answer["findings"]] == [
        (1, "merge_blocker", "data"),
        (2, "task_todo", None),
        (3, "hint", None),
    ]
    assert get(desk, findings_path(desk, str(world.notice(2).id)))["findings"] == []
    get(desk, findings_path(desk, str(uuid7())), status=404)
    get(desk, findings_path(desk, "not-an-id"), status=404)


def test_the_findings_of_a_record_in_pages(desk: Desk, seed: Seed) -> None:
    """`limit` and `after` page the findings, by position or by class with the merge blockers first; `total` is the
    record's findings on every page, and without a parameter the answer holds every finding by position."""
    world = World(desk, seed)
    classes = [Finding("hint"), Finding("task_todo"), Finding("merge_blocker", "data"), Finding("hint")]
    record = world.review(1, *classes, Finding("merge_blocker", "build"), seconds=1)
    path = findings_path(desk, str(record.id))

    def walk(**params: str) -> list[list[int]]:
        found: list[list[int]] = []
        while True:
            page = get(desk, path, 200, **params)
            assert (page["record"], page["total"]) == (record.api(), 5)
            found.append([item["position"] for item in page["findings"]])
            if page["next"] is None:
                return found
            params["after"] = str(page["next"])

    assert walk() == [[1, 2, 3, 4, 5]]
    assert walk(order="position", limit="2") == [[1, 2], [3, 4], [5]]
    assert walk(order="class") == [[3, 5, 2, 1, 4]]
    assert walk(order="class", limit="2") == [[3, 5], [2, 1], [4]]
    assert walk(limit="5") == [[1, 2, 3, 4, 5]]  # exactly the last finding: no page follows
    refusals = {
        "limit": ("0", "51", "x", "", "9" * 5000),
        "order": ("harm", ""),
        "after": ("6", "0", "01", "x", "", "9" * 5000),
    }
    for name, values in refusals.items():
        for value in values:
            refused = get(desk, path, status=400, **{name: value})
            assert refused == {"error": "request_invalid", "detail": {"pointers": [f"/{name}"]}}, (name, value[:9])
    empty = get(desk, findings_path(desk, str(world.notice(2).id)), limit="10")
    assert (empty["findings"], empty["next"], empty["total"]) == ([], None, 0)


OUT_OF_SCOPE = {
    "not-coordinated": "UPDATE hub.core_repo SET coordinated = false WHERE id = %(repo)s",
    "unlisted": "UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %(repo)s",
}
"""A repository the hub reads only for the overview, and one it no longer lists."""


@pytest.mark.parametrize("change", list(OUT_OF_SCOPE.values()), ids=list(OUT_OF_SCOPE))
def test_the_findings_answer_only_where_the_records_of_the_pull_request_do(desk: Desk, seed: Seed, change: str) -> None:
    """Review 2 of #2293, hint 3: a record of a repository the hub no longer lists or does not coordinate is unknown by
    its ID as well, as the records of its pull request are (`store.pull_of`)."""
    world = World(desk, seed)
    record = world.review(1, Finding("hint"), seconds=1)
    assert get(desk, findings_path(desk, str(record.id)))["record"]["id"] == str(record.id)
    seed.run(change, {"repo": world.repo})
    get(desk, pull_path(desk) + "/records", status=404)
    get(desk, findings_path(desk, str(record.id)), status=404)


@pytest.mark.parametrize("private", [False, True], ids=["public", "private"])
def test_records_are_for_members_only(desk: Desk, seed: Seed, private: bool) -> None:
    """Members only, also for a public repository (owner decision of 2026-12-23): a stranger reads nothing, and a
    record or pull request of another organization is unknown."""
    world = World(desk, seed, private=private)
    record = world.review(1, Finding("hint"), seconds=1)
    stranger = desk.scene.stranger
    for path in (pull_path(desk), pull_path(desk) + "/records", findings_path(desk, str(record.id))):
        assert stranger.browser.get(path, extensions=NOT_CONTRACT).status_code == 404, path
    other = seed.id()
    elsewhere = seed.repo("example-org/other", org=other)
    seed.pull(elsewhere, 1, org_id=other)
    with desk.hub.pool.connection() as connection, connection.transaction():
        foreign = store.insert_record(
            connection,
            NewRecord(
                org=UUID(other),
                wg=UUID(uuid7()),
                repo=UUID(elsewhere),
                number=1,
                kind="notice",
                head=SHA_A,
                session=None,
                task=None,
                at=seed.now,
            ),
        ).record
    get(desk, findings_path(desk, str(foreign.id)), status=404)
    get(desk, pull_path(desk, repo="example-org/other") + "/records", status=404)
    get(desk, pull_path(desk, number=2) + "/records", status=404)
    get(desk, pull_path(desk, number=0) + "/records", status=404)


@records_off
def test_with_the_switch_off_the_routes_do_not_exist_and_the_pull_request_answers_as_before(
    desk: Desk, seed: Seed
) -> None:
    world = World(desk, seed)
    record = world.review(1, Finding("hint"), seconds=1)
    answer = get(desk, pull_path(desk))
    assert "counts" not in answer
    assert "head_records" not in answer
    for path in (pull_path(desk) + "/records", findings_path(desk, str(record.id))):
        assert desk.scene.reader.browser.get(path, extensions=NOT_CONTRACT).status_code == 404, path
