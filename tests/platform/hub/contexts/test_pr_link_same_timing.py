"""The workgroup's open list with the counted link of each pull request, and the member's route that names the tags of
one pull request, answer within the maximum (KONZEPT E-87, ADR-1191 section 6; contracts/changes/PR-LINK-SAME.md).

The volume of `test_pr_stale_people_timing` - 620 open links (400 older than 24 hours) over 1000 tasks beside 6000 links
that ended - with 100 of the open links marked with another open link of their pull request (`same_epoch`, `same_tag`),
so the open list counts 520. Measured: the first open page (rows, `counts` with `untold`, `stale_people`,
`open_people`), the same page of one responsible person, the first open page again once the first link of 50 of the
marked pull requests is booked `closed` (the job stores which link stands for a pull request and its age by the
links that have not ended), the first open page while the database has no statistics of `hub.pr_link` yet
(`unread`), and `POST /v1/workgroups/{wg}/pr-links/same` (a mark and an unchanged repeat in turn). Every case prints its
median, p95 and slowest call and the slowest statement the hub recorded.

On the same volume, the three writes this change makes take the workgroup's lock of `agent_hub.contexts.same` and the
links of a pull request (`test_the_writes_of_a_pull_requests_links_answer_within_the_maximum`):
`POST /v1/device/pr-links` with and without `aliases`, `POST /v1/device/pr-involvement` with `aliases`, and `DELETE
/v1/workgroups/{wg}/pr-links/{epoch}/{tag}`, each on the largest group of links one pull request can have, one link
under each of `EPOCHS` key epochs (a request names its own tag and at most `same.ALIASES_MAX` others): a registration
that marks the group, one that changes nothing, one that replaces a person's link that was the group's counted link,
the unlink of a counted link with the others marked with it, and a link alone. Each call gets a group of its own,
prepared before the test's call (`writes`), and each figure names the slowest statement the hub recorded for it. Each
of the three routes is measured as well while another call of the workgroup holds the lock (`contended`): a device's
link with `aliases` that marks a group of 65, the longest holder, runs in a second thread, and the measured call is sent
once the holder holds the lock, so it waits for it (`same.serialize`, counted by ADR-1191 section 2). The writes count
every measured call (`every`), and the member's route asserts its slowest statement too. Each request is built
before its clock starts (`Sender`): the tags of up to 65 keys are the client's work, not the hub's (ADR-1191
section 2).

The seed, its marks, the second key epoch, the links the routes name and the copies of the involvement rows'
operation are written by the fixtures `marked`, `pending` and `writes` before the test's call, as marked fixture setup
(`tests/platform/hub/statement_budget.py`): the test's own bulk SQL, reported with the test when it is slow, not hub
work. Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.contexts import same
from agent_hub.crypto import context
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, WK, Checkpoints, link_pass
from tests.platform.hub.contexts.test_pr_stale_people_timing import (
    BODY,
    BUDGET_MS,
    OLD,
    OPEN,
    RUNS,
    SEEDED,
    TAG,
    WARMUP,
    measured,
    report,
    seed,
)
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

MARKED = 100
"""Open links marked with the open link before them (`i` even, `i <= 2 * MARKED`): each pair is one pull request."""
PAIRS = 200
"""New pull requests of `pending`, each with a link under epoch 1 and one under epoch 2."""
SECOND_KEY = bytes(range(32, 64))


@pytest.fixture
def marked(checkpoints: Checkpoints, migrated_db: HubDatabase) -> str:
    """`seed` and the marks of `MARKED` open links before the test's call as marked fixture setup, in the shape of
    `test_pr_stale_people_timing.seeded`; the task a session opened."""
    with statement_budget.fixture_setup("marked"):
        task = seed_marked(checkpoints)
    link_pass(checkpoints)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return task


def seed_marked(checkpoints: Checkpoints) -> str:
    """`seed` and the marks of `MARKED` open links; the task a session opened."""
    task = seed(checkpoints)
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.pr_link l SET same_epoch = 1, same_tag = m.root FROM (SELECT {TAG} AS tag,"
        f" {TAG.replace('i::text', '(i - 1)::text').replace('(i + 7)', '(i + 6)')} AS root"
        " FROM generate_series(2, %s, 2) i) m WHERE l.wg_id = %s AND l.epoch = 1 AND l.tag = m.tag",
        2 * MARKED,
        checkpoints.scene.wg,
    )
    return task


@pytest.fixture
def unread(checkpoints: Checkpoints, migrated_db: HubDatabase) -> None:
    """The volume of `marked` in a `hub.pr_link` the database has no statistics of yet, as marked fixture setup: a
    table just filled, before the first autovacuum reaches it. Its autovacuum is off, so the test always meets that
    state and not only when it comes first; the other seeded tables are quiet. The hub's role does not own the table,
    so the `ANALYZE` of `seed` leaves it out."""
    with migrated_db.admin() as admin:
        admin.execute("ALTER TABLE hub.pr_link SET (autovacuum_enabled = off)")
    with statement_budget.fixture_setup("unread"):
        seed_marked(checkpoints)
    link_pass(checkpoints)
    quiet(migrated_db, *(table for table in SEEDED if table != "hub.pr_link"))


@pytest.fixture
def pending(checkpoints: Checkpoints, migrated_db: HubDatabase, marked: str) -> list[list[dict[str, Any]]]:
    """On top of `marked`, before the test's call as marked fixture setup: the workgroup's second key epoch and `PAIRS`
    new pull requests of the task, each with two links under epoch 1 and 2 as a person's client stores them; the places
    of each pair."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    pairs: list[list[dict[str, Any]]] = []
    with statement_budget.fixture_setup("pending"):
        desk.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('wg', %s, 2, %s)",
            scene.wg,
            checkpoints.outbox.hub.clock(),
        )
        for number in range(200_000, 200_000 + PAIRS):
            places = []
            for epoch, key in ((1, WK), (2, SECOND_KEY)):
                tag = context.pr_link_tag(context.pr_link_key(key), "o/r", number)
                desk.execute(
                    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, sealed, created_at)"
                    " VALUES (%s, %s, %s, %s, %s, %s, now() - make_interval(secs => %s))",
                    scene.wg,
                    epoch,
                    tag,
                    marked,
                    scene.writer.id,
                    BODY,
                    3 - epoch,
                )
                places.append({"epoch": epoch, "tag": tag})
            pairs.append(places)
    quiet(migrated_db, "hub.pr_link", "hub.scope_epoch")
    return pairs


@pytest.mark.timing
def test_the_open_list_of_counted_links_answers_within_the_maximum(checkpoints: Checkpoints, marked: str) -> None:
    scene = checkpoints.scene
    path = f"/v1/workgroups/{scene.wg}/pr-links"

    def read(**query: str) -> dict[str, Any]:
        response = scene.reader.browser.get(path, params={"state": "open", **query}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = read()
    assert (first["counts"]["open"], first["counts"]["stale"]) == (OPEN - MARKED, OLD - MARKED)
    person = first["open_people"][0]["person_id"]
    over: list[str] = []

    def case(name: str, call: Callable[[], object]) -> None:
        with recorded() as figures:
            took = every(lambda: call)
        longest = slowest(figures, "GET")
        report(name, took)
        print(f"{name}: slowest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
        if took[-1] > BUDGET_MS or longest.largest * 1000 > BUDGET_MS:
            over.append(f"{name}: a call up to {took[-1]:.1f} ms, a statement {longest.largest * 1000:.1f} ms")

    case("first open page, counted links", read)
    case("first open page of one person, counted links", lambda: read(person=person))
    # the first link of half the marked pull requests booked closed: each of them stands by its other link, with that
    # link's age (the job reads the links that have not ended)
    checkpoints.outbox.desk.execute(
        f"UPDATE hub.pr_link l SET outcome = 'closed', outcome_at = now(), outcome_seen_at = now() FROM (SELECT {TAG}"
        " AS tag FROM generate_series(1, %s, 4) i) m WHERE l.wg_id = %s AND l.epoch = 1 AND l.tag = m.tag",
        2 * MARKED,
        scene.wg,
    )
    link_pass(checkpoints)
    assert read()["counts"]["open"] == OPEN - MARKED
    case("first open page, half the first links closed", read)
    assert not over, over


@pytest.mark.timing
@pytest.mark.usefixtures("unread")
def test_the_open_list_before_the_first_statistics_answers_within_the_maximum(
    checkpoints: Checkpoints, migrated_db: HubDatabase
) -> None:
    """Without statistics the planner expects one open link in the workgroup. It must read the links of a pull request
    by their key all the same (`same.members`, the index `pr_link_root`), never every open link for each open one."""
    scene = checkpoints.scene
    statistics = "SELECT count(*) FROM pg_catalog.pg_stats WHERE schemaname = 'hub' AND tablename = 'pr_link'"

    def read() -> None:
        query = {"state": "open", "limit": "200"}
        response = scene.reader.browser.get(
            f"/v1/workgroups/{scene.wg}/pr-links", params=query, extensions=NOT_CONTRACT
        )
        assert response.status_code == 200, response.text
        assert response.json()["counts"]["open"] == OPEN - MARKED

    took: list[float] = []
    with recorded() as figures:
        for number in range(WARMUP + RUNS):
            start = time.perf_counter()
            read()
            last = (time.perf_counter() - start) * 1000
            if number >= WARMUP:  # each measured read counts, and the first one over the bound ends the test
                assert last <= BUDGET_MS, f"the first open page took {last:.1f} ms"
                took.append(last)
    took.sort()
    longest = slowest(figures, "GET")
    report("first open page without statistics", took)
    print(f"without statistics: slowest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    with migrated_db.admin() as admin:
        assert admin.execute(statistics).fetchone() == (0,), "the table was analyzed: another state was measured"
    assert longest.largest * 1000 <= BUDGET_MS, f"a statement over the bound: {longest}"


@pytest.mark.timing
def test_naming_the_tags_of_one_pull_request_answers_within_the_maximum(
    checkpoints: Checkpoints, pending: list[list[dict[str, Any]]]
) -> None:
    scene = checkpoints.scene
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    calls = itertools.cycle(range(2))
    current: list[list[dict[str, Any]]] = []
    changed: list[int] = []

    def name() -> None:
        # a mark of a new pull request, then the same request again (nothing to change), in turn
        if next(calls) == 0:
            current[:] = [pending.pop()]
        response = scene.writer.browser.post(f"{path}/same", json={"places": current[0]}, extensions=NOT_CONTRACT)
        assert response.status_code == 200, response.text
        changed.append(response.json()["changed"])

    with recorded() as figures:
        took = measured(name)
    report("POST pr-links/same", took)
    longest = slowest(figures, "POST")
    print(f"POST pr-links/same: slowest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    assert set(changed) == {0, 1}
    assert took[-1] <= BUDGET_MS, f"POST pr-links/same took up to {took[-1]:.1f} ms"
    assert longest.largest * 1000 <= BUDGET_MS, f"a statement of POST pr-links/same over the bound: {longest}"


EPOCHS = 1 + same.ALIASES_MAX
"""Key epochs of the largest group of links of one pull request a request names: its own tag and `ALIASES_MAX` others
(one link per epoch, since a pull request has one tag under each key)."""
CALLS = WARMUP + RUNS
"""Calls `every` makes: each call that changes something gets a group of its own."""
CONTENDED = 20
"""Calls of each route measured while another call of the workgroup holds the lock of `same` (`contended`)."""
WAITED = ("wait_mark", "wait_involve", "wait_unlink")
"""The cases of the calls that wait for the lock, one per route."""
_LOCKED = (
    "SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1"
    " AND ((classid::bigint << 32) | objid::bigint) = hashtextextended(%s, 0)"
)
"""The workgroup's lock of `same` (`same.serialize`) is held by a transaction."""
SERIALIZE = "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended("
"""The start of the statement of `same.serialize`, as the hub's figures name its shape."""


def every(ready: Callable[[], Callable[[], object]]) -> list[float]:
    """`WARMUP` calls, then `RUNS` measured calls in one round, sorted: every measured call counts, so no later round
    replaces a call over the bound (unlike `measured`). `ready` builds each call before its clock starts."""
    for _ in range(WARMUP):
        ready()()
    took = []
    for _ in range(RUNS):
        call = ready()
        start = time.perf_counter()
        call()
        took.append((time.perf_counter() - start) * 1000)
    return sorted(took)


LINK_KEYS = {
    epoch: context.pr_link_key(WK if epoch == 1 else hashlib.sha256(f"epoch {epoch}".encode()).digest())
    for epoch in range(1, EPOCHS + 1)
}
NUMBERS = itertools.count(300_000)
"""The numbers of the pull requests `writes` prepares, each used once."""


def pull_tag(epoch: int, number: int) -> str:
    """The tag of pull request `number` of `o/r` under the key of `epoch`, as a device computes it."""
    return context.pr_link_tag(LINK_KEYS[epoch], "o/r", number)


def places(epochs: range, number: int) -> list[dict[str, Any]]:
    """The tags of pull request `number` under `epochs`, as `aliases` name them."""
    return [{"epoch": epoch, "tag": pull_tag(epoch, number)} for epoch in epochs]


@dataclass
class Call:
    """One prepared call: the task and the device session that send it, its pull request and its operation."""

    task: str
    session: str
    number: int
    operation: str | None = None


@dataclass
class Writes:
    """The calls `writes` prepared, by case, and the scene's devices."""

    ops: Ops
    cases: dict[str, list[Call]] = field(default_factory=dict)


_ROWS = (
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at, same_epoch,"
    " same_tag) SELECT %s, e, t, k, s, b, %s, %s::timestamptz - make_interval(secs => a), se, st"
    " FROM unnest(%s::int[], %s::text[], %s::uuid[], %s::uuid[], %s::uuid[], %s::float8[], %s::int[], %s::text[])"
    " AS u(e, t, k, s, b, a, se, st)"
)
"""The links `writes` prepares, in one statement."""


@pytest.fixture
def writes(checkpoints: Checkpoints, migrated_db: HubDatabase, fleet: Fleet, marked: str) -> Writes:
    """On top of `marked`, before the test's call as marked fixture setup: `EPOCHS` key epochs of the workgroup and,
    for each case, `CALLS` calls, each with a task and a session of its own on the scene's device and the links its
    pull request has before the call (module docstring)."""
    ops = Ops(checkpoints.outbox, fleet)
    scene, desk, hub = checkpoints.scene, checkpoints.outbox.desk, checkpoints.outbox.hub
    found = Writes(ops)
    rows: list[tuple[Any, ...]] = []

    def link(epoch: int, number: int, task: str, *, session: str | None, age: float, root: int | None = None) -> None:
        """A link made `age` seconds before now, a device's (`session`) or else a person's, marked with `root`."""
        mark = (None, None) if root is None else (root, pull_tag(root, number))
        rows.append((epoch, pull_tag(epoch, number), task, session, None if session else scene.writer.id, age, *mark))

    def calls(case: str) -> list[Call]:
        count = CONTENDED * len(WAITED) if case == "hold" else CONTENDED if case in WAITED else CALLS
        made = [Call(*ops.session(), next(NUMBERS)) for _ in range(count)]
        found.cases[case] = made
        return made

    with statement_budget.fixture_setup("writes"):
        desk.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) SELECT 'wg', %s, e, %s"
            " FROM generate_series(2, %s) e",
            scene.wg,
            hub.clock(),
            EPOCHS,
        )
        # a pull request whose links under every other epoch an older runner stored unmarked, the links of a session
        # of another task: a device's link and an involvement row name them all (`aliases`); `hold` are the calls that
        # hold the workgroup's lock while a call of `WAITED` waits for it (`contended`)
        for case in ("mark", "involve", "hold", "wait_mark", "wait_involve"):
            for call in calls(case):
                older, other = ops.session()
                for epoch in range(1, EPOCHS):
                    link(epoch, call.number, older, session=other, age=(EPOCHS - epoch + 1) * 3600)
        # a pull request whose counted link is a person's link under the device's epoch, the links of every other
        # epoch marked with it: the device's link replaces the person's link, which takes the time of now
        for case in ("replace", "replace_plain"):
            for call in calls(case):
                older, other = ops.session()
                link(EPOCHS, call.number, older, session=None, age=(EPOCHS + 1) * 3600)
                for epoch in range(1, EPOCHS):
                    link(epoch, call.number, older, session=other, age=(EPOCHS - epoch) * 3600, root=EPOCHS)
        # a pull request nothing links yet
        calls("plain")
        # a person's counted link with the links of every other epoch marked with it, and a person's link alone
        for case in ("unlink", "wait_unlink"):
            for call in calls(case):
                link(1, call.number, call.task, session=None, age=(EPOCHS + 1) * 3600)
                for epoch in range(2, EPOCHS + 1):
                    link(epoch, call.number, call.task, session=call.session, age=(EPOCHS - epoch) * 3600, root=1)
        for call in calls("unlink_single"):
            link(1, call.number, call.task, session=None, age=3600)
        desk.execute(_ROWS, scene.wg, BODY, hub.clock(), *(list(column) for column in zip(*rows, strict=True)))
    # the succeeded `github.merge_base` of each involvement row's session: copies of one operation a session decided
    # through the hub's routes (requests, so outside the marker of fixture setup)
    involve = found.cases["involve"] + found.cases["wait_involve"]
    model, _answer = ops.decide(involve[0].session, "github.merge_base")
    ops.finish(model)
    with statement_budget.fixture_setup("writes"):
        for call in involve:
            call.operation = str(uuid7())
        desk.execute(
            "INSERT INTO hub.operation SELECT (jsonb_populate_record(NULL::hub.operation, to_jsonb(o)"
            " || jsonb_build_object('id', u.id, 'session_id', u.session, 'task_id', u.task))).*"
            " FROM hub.operation o, unnest(%s::uuid[], %s::uuid[], %s::uuid[]) AS u(id, session, task) WHERE o.id = %s",
            [call.operation for call in involve],
            [call.session for call in involve],
            [call.task for call in involve],
            model,
        )
    quiet(migrated_db, "hub.pr_link", "hub.scope_epoch", "hub.operation", "hub.session", "hub.task")
    return found


@contextlib.contextmanager
def recorded() -> Iterator[timing.Timings]:
    """The hub's own figures of every statement (`agent_hub.http.timing`), fresh for the calls inside."""
    kept = timing.TIMINGS
    timing.TIMINGS = figures = timing.Timings()
    try:
        yield figures
    finally:
        timing.TIMINGS = kept


@pytest.mark.timing
def test_the_writes_of_a_pull_requests_links_answer_within_the_maximum(
    checkpoints: Checkpoints, writes: Writes
) -> None:
    """ADR-1191 section 6: the three routes whose writes mark, re-root or lock the links of a pull request (module
    docstring), each case on the largest group of links one request names, every call within the bound, and the slowest
    statement the hub recorded for each case within it as well; then each route once more while a call on the largest
    group holds the workgroup's lock (`contended`), the waiting call, the holding call, the wait for the lock and the
    slowest statement within the bound."""
    sender = Sender(checkpoints, writes)
    cases: list[tuple[str, str, Callable[[], Send]]] = [
        ("POST /v1/device/pr-links with aliases, marks a group", "POST", sender.mark),
        ("POST /v1/device/pr-links with aliases, changes nothing", "POST", sender.again),
        ("POST /v1/device/pr-links without aliases, changes nothing", "POST", sender.again_plain),
        ("POST /v1/device/pr-links with aliases, replaces a person's counted link", "POST", sender.replace),
        ("POST /v1/device/pr-links without aliases, replaces a person's counted link", "POST", sender.replace_plain),
        ("POST /v1/device/pr-links without aliases, a new link", "POST", sender.plain),
        ("POST /v1/device/pr-involvement with aliases, marks a group", "POST", sender.involve),
        ("POST /v1/device/pr-involvement with aliases, changes nothing", "POST", sender.involve_again),
        ("DELETE .../pr-links/{epoch}/{tag} of a counted link with marked links", "DELETE", sender.unlink),
        ("DELETE .../pr-links/{epoch}/{tag} of a link alone", "DELETE", sender.unlink_single),
    ]
    over: list[str] = []
    for name, method, ready in cases:
        with recorded() as figures:
            took = every(ready)
        longest = slowest(figures, method)
        report(name, took)
        print(f"{name}: slowest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
        if took[-1] > BUDGET_MS or longest.largest * 1000 > BUDGET_MS:
            over.append(f"{name}: a call up to {took[-1]:.1f} ms, a statement {longest.largest * 1000:.1f} ms")
    # the call of each route that waits for the workgroup's lock while a call on the largest group holds it
    for name, case, owner in (
        ("POST /v1/device/pr-links with aliases, marks a group, waiting", "wait_mark", "/v1/device/pr-links"),
        (
            "POST /v1/device/pr-involvement with aliases, marks a group, waiting",
            "wait_involve",
            "/v1/device/pr-involvement",
        ),
        ("DELETE .../pr-links/{epoch}/{tag} of a counted link with marked links, waiting", "wait_unlink", "DELETE "),
    ):
        with recorded() as figures:
            waited, held, overlapped = contended(checkpoints, sender, case)
        statements = [kept for kept in figures.snapshot().statements if owner in kept.owner]
        longest = max(statements, key=lambda kept: kept.largest)
        lock = max(
            (kept for kept in statements if kept.shape.text.startswith(SERIALIZE)), key=lambda kept: kept.largest
        )
        report(name, waited)
        report(f"{name}: the holding calls", held)
        print(
            f"{name}: {overlapped} of {CONTENDED} sent while the holder held the lock; the wait for the lock up to"
            f" {lock.largest * 1000:.1f} ms; slowest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})"
        )
        assert overlapped == CONTENDED, f"{name}: only {overlapped} of {CONTENDED} calls waited for the lock"
        if max(waited[-1], held[-1]) > BUDGET_MS or max(longest.largest, lock.largest) * 1000 > BUDGET_MS:
            over.append(
                f"{name}: a waiting call up to {waited[-1]:.1f} ms, a holding call up to {held[-1]:.1f} ms,"
                f" a statement {longest.largest * 1000:.1f} ms, the lock {lock.largest * 1000:.1f} ms"
            )
    # the marks the calls left: the first group of each case has one counted link, the oldest that is left
    for case, epoch in (
        ("mark", 1),
        ("replace", 1),
        ("replace_plain", 1),
        ("involve", 1),
        ("unlink", 2),
        ("hold", 1),
        ("wait_mark", 1),
        ("wait_involve", 1),
        ("wait_unlink", 2),
    ):
        number = writes.cases[case][0].number
        counted = checkpoints.outbox.desk.rows(
            "SELECT epoch FROM hub.pr_link WHERE wg_id = %s AND tag = ANY(%s) AND same_tag IS NULL",
            checkpoints.scene.wg,
            [pull_tag(each, number) for each in range(1, EPOCHS + 1)],
        )
        assert [row[0] for row in counted] == [epoch], (case, counted)
    assert not over, over


READS = 300
"""Involvement rows of role `read` every pull request of `openings` has under the tag a request names."""


@pytest.fixture
def openings(checkpoints: Checkpoints, migrated_db: HubDatabase, fleet: Fleet, marked: str) -> Writes:
    """On top of `marked`, before the test's call as marked fixture setup: pull requests with a link under each of
    `EPOCHS` keys, all held by one session that did not create it and marked with the oldest, and `READS` reads; each
    such session's row has its task link, an adoption's with GitHub's ID. `early`: another session brought its base in
    (the first half of the calls) or adopted it, and the hub has no row of the calling one; `take`: the same with the
    row that says the calling session created it; `own`: the calling session adopted it itself, by the operation it
    registers again as its creation."""
    ops = Ops(checkpoints.outbox, fleet)
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    found = Writes(ops, {case: [Call(*ops.session(), next(NUMBERS)) for _ in range(CALLS)] for case in OPENINGS})
    model, _answer = ops.decide(found.cases["own"][0].session, "github.create_pull_request")
    ops.finish(model)
    links: list[tuple[Any, ...]] = []
    rows: list[tuple[Any, ...]] = []
    for case, calls in found.cases.items():
        for index, call in enumerate(calls):
            call.operation = str(uuid7())
            task, session = (call.task, call.session) if case == "own" else ops.session()
            role = "resolved_conflicts" if case != "own" and index < CALLS // 2 else "adopted"
            for epoch in range(1, EPOCHS + 1):
                mark = (None, None) if epoch == 1 else (1, pull_tag(1, call.number))
                age = (EPOCHS - epoch + 1) * 3600
                links.append((epoch, pull_tag(epoch, call.number), task, session, None, age, *mark))
            rows.append((call.operation, 1, pull_tag(1, call.number), task, session, role))
            newest = pull_tag(EPOCHS, call.number)
            if case == "take":
                rows.append((str(uuid7()), EPOCHS, newest, call.task, call.session, "created"))
            rows.extend((str(uuid7()), EPOCHS, newest, task, session, "read") for _ in range(READS))
    with statement_budget.fixture_setup("openings"):
        desk.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) SELECT 'wg', %s, e, %s"
            " FROM generate_series(2, %s) e",
            scene.wg,
            checkpoints.outbox.hub.clock(),
            EPOCHS,
        )
        desk.execute(_ROWS, scene.wg, BODY, checkpoints.outbox.hub.clock(), *map(list, zip(*links, strict=True)))
        desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " SELECT i, %s, e, t, k, s, r, %s, %s, %s"
            " FROM unnest(%s::uuid[], %s::int[], %s::text[], %s::uuid[], %s::uuid[], %s::text[])"
            " AS u(i, e, t, k, s, r)",
            scene.wg,
            BODY,
            *[checkpoints.outbox.hub.clock()] * 2,
            *map(list, zip(*rows, strict=True)),
        )
        desk.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
            " VALUES (gen_random_uuid(), %s, 'invented-org/openings', %s, 'ok', 60)",
            scene.org,
            checkpoints.outbox.hub.clock(),
        )
        desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role,"
            " source, at, pull_id) SELECT i.id, r.org_id, r.id, 1, i.task_id, i.session_id, i.id, i.role, 'operation',"
            " i.at, CASE WHEN i.role = 'adopted' THEN 7001 END FROM hub.pr_involvement i, hub.core_repo r"
            " WHERE i.id = ANY(%s::uuid[]) AND r.full_name = 'invented-org/openings'",
            [call.operation for calls in found.cases.values() for call in calls],
        )
        desk.execute(
            "INSERT INTO hub.operation SELECT (jsonb_populate_record(NULL::hub.operation, to_jsonb(o)"
            " || jsonb_build_object('id', u.id, 'session_id', u.session, 'task_id', u.task))).*"
            " FROM hub.operation o, unnest(%s::uuid[], %s::uuid[], %s::uuid[]) AS u(id, session, task) WHERE o.id = %s",
            [call.operation for call in found.cases["own"]],
            [call.session for call in found.cases["own"]],
            [call.task for call in found.cases["own"]],
            model,
        )
    changed = ("hub.pr_link", "hub.pr_involvement", "hub.scope_epoch", "hub.operation", "hub.session")
    quiet(migrated_db, *changed, "hub.core_pull_task")
    return found


OPENINGS = ("early", "take", "own")
"""The cases of `openings`."""


@pytest.mark.timing
def test_the_links_an_adoption_holds_answer_within_the_maximum(checkpoints: Checkpoints, openings: Writes) -> None:
    """ADR-1191 section 6, contracts/changes/PR-LINK-CREATOR.md and PR-LINK-OPENED-AS.md: a link of a session whose row
    has not come yet, the link that takes another session's over, the row that makes the session's own adoption its
    creation, and the device's read of such a link, each on the largest group of links one request names. Every call
    and every statement counts."""
    sender = Sender(checkpoints, openings)
    over: list[str] = []
    for name, method, ready in (
        ("POST /v1/device/pr-links before the creator's row, 404", "POST", sender.early),
        ("GET /v1/device/pr-links/{wg}/{epoch}/{tag} of an adoption", "GET", sender.read),
        ("POST /v1/device/pr-links takes an adoption's link over", "POST", sender.take),
        ("POST /v1/device/pr-involvement, the own adoption is the creation", "POST", sender.own),
    ):
        with recorded() as figures:
            took = every(ready)
        longest = slowest(figures, method)
        report(name, took)
        print(f"{name}: slowest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
        if took[-1] > BUDGET_MS or longest.largest * 1000 > BUDGET_MS:
            over.append(f"{name}: a call up to {took[-1]:.1f} ms, a statement {longest.largest * 1000:.1f} ms")
    holders = checkpoints.outbox.desk.rows(
        "SELECT l.session_id::text FROM hub.pr_link l JOIN unnest(%s::text[]) WITH ORDINALITY u(tag, n) USING (tag)"
        " WHERE l.wg_id = %s AND l.epoch = %s ORDER BY u.n",
        [pull_tag(EPOCHS, openings.cases[case][0].number) for case in OPENINGS],
        checkpoints.scene.wg,
        EPOCHS,
    )
    creators = [openings.cases[case][0].session for case in OPENINGS]
    assert [row[0] == creator for row, creator in zip(holders, creators, strict=True)] == [False, True, True]
    assert not over, over


def slowest(figures: timing.Timings, method: str) -> timing.StatementFigures:
    """The statement with the longest single run of the requests of `method` in the hub's figures."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner.startswith(f"{method} ")]
    assert statements, [kept.owner for kept in figures.snapshot().statements]
    return max(statements, key=lambda kept: kept.largest)


def contended(checkpoints: Checkpoints, sender: Sender, case: str) -> tuple[list[float], list[float], int]:
    """`CONTENDED` calls of `case`, each sent while a call on the largest group (`Sender.hold`, a device's link with
    `aliases` that marks 65 links, the longest holder of the lock) holds the workgroup's lock of `same` in another
    thread: the waiting calls' and the holding calls' milliseconds, sorted, and how many waiting calls were sent while
    the holder held the lock and had not answered (each of them waits for the lock, `same.serialize`). Both requests
    of a round are built before the holder starts."""
    desk, key = checkpoints.outbox.desk, f"pr_link_same:{checkpoints.scene.wg}"
    waited: list[float] = []
    held: list[float] = []
    overlapped = 0

    def hold(send: Send, failed: list[BaseException], done: threading.Event) -> None:
        start = time.perf_counter()
        try:
            send()
        except BaseException as error:  # asserted in the test's thread below
            failed.append(error)
        finally:
            held.append((time.perf_counter() - start) * 1000)
            done.set()

    for _ in range(CONTENDED):
        failed: list[BaseException] = []
        done = threading.Event()
        holding, waiting = sender.hold(), getattr(sender, case)()
        thread = threading.Thread(target=hold, args=(holding, failed, done), name="pr-link-same-holder")
        thread.start()
        deadline = time.monotonic() + 10
        while not done.is_set() and not desk.rows(_LOCKED, key):
            assert time.monotonic() < deadline, "the holding call never took the workgroup's lock"
        overlapped += not done.is_set()
        start = time.perf_counter()
        waiting()
        waited.append((time.perf_counter() - start) * 1000)
        thread.join()
        assert not failed, failed
    return sorted(waited), sorted(held), overlapped


Send = Callable[[], None]
"""A request that is built: calling it sends it and checks the answer."""


class Sender:
    """The calls of `test_the_writes_of_a_pull_requests_links_answer_within_the_maximum`, each on the next prepared call
    of its case (`writes`); a call that changes nothing repeats the last call of the case before it. Each method builds
    its request and answers what sends it (`Send`)."""

    def __init__(self, checkpoints: Checkpoints, writes: Writes) -> None:
        self.device = writes.ops.fleet.client(writes.ops.device)
        self.holding = writes.ops.fleet.client(writes.ops.device)  # the holder's own client, in its own thread
        self.browser = checkpoints.scene.writer.browser
        self.wg = checkpoints.scene.wg
        self.path = f"/v1/workgroups/{self.wg}/pr-links"
        self.next = {case: iter(calls).__next__ for case, calls in writes.cases.items()}
        self.last: dict[str, Call] = {}

    def _link(self, call: Call, *, aliases: bool, replayed: bool, holding: bool = False) -> Send:
        body: dict[str, Any] = {"session_id": call.session, "epoch": EPOCHS, "tag": pull_tag(EPOCHS, call.number)}
        body["sealed"] = BODY
        if aliases:
            body["aliases"] = places(range(1, EPOCHS), call.number)
        client = self.holding if holding else self.device
        return self._post(client, "/v1/device/pr-links", body, replayed)

    @staticmethod
    def _post(client: Any, path: str, body: dict[str, Any], replayed: bool) -> Send:
        def send() -> None:
            response = client.post(path, json=body, extensions=NOT_CONTRACT)
            assert response.status_code == 200, response.text
            assert response.json() == {"replayed": replayed}

        return send

    def early(self) -> Send:
        self.last["early"] = call = self.next["early"]()
        body: dict[str, Any] = {"session_id": call.session, "epoch": EPOCHS, "tag": pull_tag(EPOCHS, call.number)}
        body |= {"sealed": BODY, "aliases": places(range(1, EPOCHS), call.number)}

        def send() -> None:
            response = self.device.post("/v1/device/pr-links", json=body, extensions=NOT_CONTRACT)
            assert (response.status_code, response.json()) == (404, {"error": "not_found"})

        return send

    def read(self) -> Send:
        tag = pull_tag(EPOCHS, self.last["early"].number)
        path = f"/v1/device/pr-links/{self.wg}/{EPOCHS}/{tag}"

        def send() -> None:
            response = self.device.get(path, extensions=NOT_CONTRACT)
            assert (response.status_code, response.json()["opened_as"]) == (200, "adopted"), response.text

        return send

    def take(self) -> Send:
        return self._link(self.next["take"](), aliases=True, replayed=False)

    def own(self) -> Send:
        return self._involve(self.next["own"](), replayed=False, role="created")

    def _involve(self, call: Call, *, replayed: bool, role: str = "resolved_conflicts") -> Send:
        body = {
            "session_id": call.session,
            "operation_id": call.operation,
            "epoch": EPOCHS,
            "tag": pull_tag(EPOCHS, call.number),
            "role": role,
            "sealed": BODY,
            "aliases": places(range(1, EPOCHS), call.number),
        }
        return self._post(self.device, "/v1/device/pr-involvement", body, replayed)

    def _unlink(self, call: Call) -> Send:
        path = f"{self.path}/1/{pull_tag(1, call.number)}"

        def send() -> None:
            response = self.browser.delete(path, extensions=NOT_CONTRACT)
            assert response.status_code == 200, response.text

        return send

    def mark(self) -> Send:
        self.last["mark"] = self.next["mark"]()
        return self._link(self.last["mark"], aliases=True, replayed=False)

    def again(self) -> Send:
        return self._link(self.last["mark"], aliases=True, replayed=True)

    def again_plain(self) -> Send:
        return self._link(self.last["mark"], aliases=False, replayed=True)

    def replace(self) -> Send:
        return self._link(self.next["replace"](), aliases=True, replayed=False)

    def replace_plain(self) -> Send:
        return self._link(self.next["replace_plain"](), aliases=False, replayed=False)

    def plain(self) -> Send:
        return self._link(self.next["plain"](), aliases=False, replayed=False)

    def involve(self) -> Send:
        self.last["involve"] = self.next["involve"]()
        return self._involve(self.last["involve"], replayed=False)

    def involve_again(self) -> Send:
        return self._involve(self.last["involve"], replayed=True)

    def unlink(self) -> Send:
        return self._unlink(self.next["unlink"]())

    def unlink_single(self) -> Send:
        return self._unlink(self.next["unlink_single"]())

    def hold(self) -> Send:
        return self._link(self.next["hold"](), aliases=True, replayed=False, holding=True)

    def wait_mark(self) -> Send:
        return self._link(self.next["wait_mark"](), aliases=True, replayed=False)

    def wait_involve(self) -> Send:
        return self._involve(self.next["wait_involve"](), replayed=False)

    def wait_unlink(self) -> Send:
        return self._unlink(self.next["wait_unlink"]())
