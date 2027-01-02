"""U-HUB-contexts (contracts/changes/PR-LINK-CREATOR.md): the link of a pull request another session adopted first
becomes its creator's, whichever of the creator's two requests comes when the hub has its row, and what was read of the
link before changes nothing any more."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.contexts import involvement, linkstates, same, store
from agent_hub.crypto import context
from agent_hub.operations import limits
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import completion, hub_booking, obligations
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import Checkpoints, error, job_context, link_pass, stored_states
from tests.platform.hub.contexts.test_pr_link_same import KEYS, REPO, aliases, contended, resolve, rotate, tag
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix

NOT_YET = (404, {"error": "not_found"})
REFUSED = (409, {"error": "id_conflict"})
NEW = (200, {"replayed": False})
REPLAYED = (200, {"replayed": True})
MERGED_AT = "2026-11-30T09:15:00.000Z"


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Full budgets, and no link another test of this process left to the next pass."""
    monkeypatch.setattr(linkstates, "ASKED", linkstates.Asked())
    monkeypatch.setattr(linkstates, "MARKED", linkstates.Asked())
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def sealed(ops: Ops, session: str, epoch: int = 1, number: int = 4212, *, adopted: bool = False) -> str:
    """The body a device seals for the pull request of `session`, as the session's adoption or its creation."""
    task, wg = ops.scene.sessions[session]
    return context.seal_pr_link(
        context.pr_link_body_key(KEYS[epoch]),
        wg_id=wg,
        epoch=epoch,
        tag=tag(epoch, number),
        task_id=task,
        origin=f"device:{session}",
        repo=REPO,
        number=number,
        adopted=adopted,
    )


def finished(ops: Ops, session: str) -> str:
    """A `github.create_pull_request` of the session that ended."""
    operation, _answer = ops.decide(session, "github.create_pull_request")
    ops.finish(operation)
    return operation


def row(
    ops: Ops, session: str, role: str, epoch: int = 1, *, number: int = 4212, operation: str | None = None
) -> tuple[int, Any]:
    """The device registers the session's row of the pull request (`POST /v1/device/pr-involvement`)."""
    sent: dict[str, Any] = {
        "session_id": session,
        "operation_id": operation or finished(ops, session),
        "epoch": epoch,
        "tag": tag(epoch, number),
        "role": role,
        "sealed": sealed(ops, session, epoch, number, adopted=role == "adopted"),
    }
    if epoch > 1:
        sent["aliases"] = aliases(*range(1, epoch), number=number)
    return error(ops.fleet.client(ops.device).post("/v1/device/pr-involvement", json=sent))


def link(ops: Ops, session: str, epoch: int = 1, *, adopted: bool = False) -> tuple[int, Any]:
    """The device registers the session's link of the pull request (`POST /v1/device/pr-links`)."""
    sent: dict[str, Any] = {"session_id": session, "epoch": epoch, "tag": tag(epoch)}
    sent["sealed"] = sealed(ops, session, epoch, adopted=adopted)
    if epoch > 1:
        sent["aliases"] = aliases(*range(1, epoch))
    return error(ops.fleet.client(ops.device).post("/v1/device/pr-links", json=sent))


def found(ops: Ops, session: str, epoch: int = 1) -> bool:
    """Whether the hub takes the merge the session's device reports (`POST /v1/device/pr-outcomes`)."""
    ops.hub.clock.advance(1)
    item = {"session_id": session, "epoch": epoch, "tag": tag(epoch), "outcome": "merged", "at": MERGED_AT}
    status, body = error(ops.fleet.client(ops.device).post("/v1/device/pr-outcomes", json={"items": [item]}))
    assert status == 200, body
    return bool(body["items"][0]["found"])


def holder(ops: Ops, epoch: int = 1, number: int = 4212) -> tuple[str, str]:
    """The task and session that hold the pull request's link."""
    [(task, session)] = ops.desk.rows(
        "SELECT task_id::text, session_id::text FROM hub.pr_link WHERE epoch = %s AND tag = %s",
        epoch,
        tag(epoch, number),
    )
    return task, session


def told_as_adopted(ops: Ops) -> bool:
    """What the CI controller of a device reads of the link (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`): whether its
    session adopted the pull request."""
    status, answer = error(ops.fleet.client(ops.device).get(f"/v1/device/pr-links/{ops.scene.wg}/1/{tag(1)}"))
    assert status == 200, answer
    repo, number, adopted = context.open_pr_link_body(
        context.pr_link_body_key(KEYS[1]),
        context.pr_link_key(KEYS[1]),
        wg_id=ops.scene.wg,
        epoch=1,
        tag=tag(1),
        task_id=answer["task_id"],
        origin=f"device:{answer['session_id']}",
        sealed=answer["sealed"],
    )
    assert (repo, number) == (REPO, 4212)
    return adopted


def two(ops: Ops, *, same_task: bool = False) -> tuple[str, str]:
    """An adopter and a creator: of two tasks, or the creator a subagent of the adopter."""
    task, adopter = ops.session()
    _other, creator = ops.session()
    if same_task:
        ops.desk.execute(
            "UPDATE hub.session SET task_id = %s, parent_session_id = %s, depth = 1, agent_path = '1' WHERE id = %s",
            task,
            adopter,
            creator,
        )
        ops.scene.sessions[creator] = (task, ops.scene.wg)
    return adopter, creator


def given_back(ops: Ops, adopter: str) -> None:
    """The adopter holds the link although the creator's row is stored: what a hub from before the take-over left, and
    the state a take-over by the creator's link starts from."""
    ops.desk.execute(
        "UPDATE hub.pr_link SET task_id = %s, session_id = %s, sealed = %s WHERE epoch = 1 AND tag = %s",
        ops.scene.sessions[adopter][0],
        adopter,
        sealed(ops, adopter, adopted=True),
        tag(1),
    )


# --- each order of the creator's row and its link ---------------------------------------------------------------------


@pytest.mark.parametrize("order", ["row first", "link first"])
@pytest.mark.parametrize("same_task", [True, False])
def test_the_creator_holds_the_link_in_either_order_and_reports_its_outcome(
    ops: Ops, order: str, *, same_task: bool
) -> None:
    """The adoption came first. A link before the creator's row is `404`, which every runner sends again, never `409`,
    which an older one keeps for good; the row takes the link over, and the link after it is there."""
    adopter, creator = two(ops, same_task=same_task)
    assert row(ops, adopter, "adopted") == NEW
    if order == "link first":
        assert [link(ops, creator) for _again in range(2)] == [NOT_YET] * 2
        assert holder(ops) == (ops.scene.sessions[adopter][0], adopter)  # refused: nothing changed
    assert row(ops, creator, "created") == NEW
    assert link(ops, creator) == REPLAYED
    assert holder(ops) == (ops.scene.sessions[creator][0], creator)
    assert not told_as_adopted(ops)
    assert not found(ops, adopter)
    assert found(ops, creator)


@pytest.mark.parametrize("same_task", [True, False])
def test_a_link_takes_over_what_the_row_stored_before_did_not(ops: Ops, *, same_task: bool) -> None:
    """The creator's row was stored by a hub that gave it nothing; its link, sent again by the updated runner or for the
    first time, takes the adoption's link over, audited and once."""
    adopter, creator = two(ops, same_task=same_task)
    assert row(ops, adopter, "adopted") == NEW
    assert row(ops, creator, "created") == NEW
    given_back(ops, adopter)
    before = len(audit_rows(ops.desk, store.LINKED))
    assert link(ops, creator) == NEW
    assert holder(ops) == (ops.scene.sessions[creator][0], creator)
    assert not told_as_adopted(ops)
    assert link(ops, creator) == REPLAYED
    assert [one[3] for one in audit_rows(ops.desk, store.LINKED)[before:]] == [{"epoch": 1, "replaced": True}]


@pytest.mark.parametrize("same_task", [True, False])
def test_a_second_adopter_is_asked_to_come_again_for_a_day_only(ops: Ops, *, same_task: bool) -> None:
    """Its own row may still change to `created`; a day after that row it is an adopter for good, and its link answers
    as for every link of another session: refused in another task, there already in the same one."""
    adopter, second = two(ops, same_task=same_task)
    for session in (adopter, second):
        assert row(ops, session, "adopted") == NEW
    assert link(ops, second, adopted=True) == NOT_YET
    ops.desk.execute(
        "UPDATE hub.pr_involvement SET created_at = created_at - %s WHERE session_id = %s", store.CREATOR_WAIT, second
    )
    assert link(ops, second, adopted=True) == (REPLAYED if same_task else REFUSED)
    assert holder(ops)[1] == adopter


@pytest.mark.parametrize("first", ["adopted", "resolved"])
def test_an_adopter_that_worked_on_the_pull_request_gives_the_link_up_too(ops: Ops, first: str) -> None:
    """The adopter also brought the base in, before its adoption was registered or after it: its link is an adopter's
    all the same."""
    adopter, creator = two(ops)
    if first == "adopted":
        assert row(ops, adopter, "adopted") == NEW
    assert resolve(ops, adopter, 1) == NEW
    if first == "resolved":
        assert row(ops, adopter, "adopted") == NEW
    assert holder(ops)[1] == adopter
    assert row(ops, creator, "created") == NEW
    assert holder(ops)[1] == creator


@pytest.mark.parametrize("order", ["row first", "link first"])
@pytest.mark.parametrize("same_task", [True, False])
def test_the_link_of_later_work_registered_first_is_the_creator_s_too(ops: Ops, order: str, *, same_task: bool) -> None:
    """The creator's device could not reach the hub, so the row of another session that only brought the base in came
    first and made the link. The creator gets it in either order of its two requests, as an adoption's, and every
    device reads it as the creator's; the other session's later work changes nothing."""
    worker, creator = two(ops, same_task=same_task)
    assert resolve(ops, worker, 1) == NEW
    assert holder(ops)[1] == worker
    if order == "link first":
        assert [link(ops, creator) for _again in range(2)] == [NOT_YET] * 2
        assert holder(ops)[1] == worker
    before = len(audit_rows(ops.desk, store.LINKED))
    assert row(ops, creator, "created") == NEW
    assert [one[3] for one in audit_rows(ops.desk, store.LINKED)[before:]] == [{"epoch": 1, "replaced": True}]
    assert link(ops, creator) == REPLAYED
    assert resolve(ops, worker, 1) == NEW
    assert holder(ops) == (ops.scene.sessions[creator][0], creator)
    assert opened_as(ops, 1) == ["created"]
    assert not told_as_adopted(ops)
    assert found(ops, creator)


def test_later_work_and_a_creation_at_once_leave_the_link_to_the_creator(ops: Ops) -> None:
    """The row of a `github.merge_base` holds the workgroup's lock of `same` while the creator's row comes: that one
    waits, sees the link and takes it over."""
    worker, creator = two(ops)
    creation = finished(ops, creator)
    worked, _answer = ops.decide(worker, "github.merge_base")
    ops.finish(worked)

    later = registers(ops, creator, creation, "created")
    contended(ops, registers(ops, worker, worked, "resolved_conflicts"), later)
    assert holder(ops) == (ops.scene.sessions[creator][0], creator)


def registers(ops: Ops, session: str, operation: str, role: str) -> Callable[[Any], None]:
    """The registration of the session's row on a connection of the test, which decides when it commits."""

    def run(connection: Any) -> None:
        replayed = involvement.register(
            connection,
            cast(Any, _View()),
            UUID(ops.device.id),
            session_id=session,
            operation_id=operation,
            epoch=1,
            tag=tag(1),
            role=role,
            sealed=sealed(ops, session),
            now=ops.hub.clock(),
            effects=Effects(),
        )
        assert not replayed

    return run


@pytest.mark.parametrize("role", sorted(involvement.LINKING))
def test_every_row_that_links_waits_for_the_workgroup_s_lock(ops: Ops, role: str) -> None:
    """Nothing but the workgroup's lock of `same` is held here, so a row that did not ask for it would not wait: each
    role that may make the link asks for it before it reads the link."""
    _task, session = ops.session()
    kind = "github.merge_base" if role == "resolved_conflicts" else "github.create_pull_request"
    operation, _answer = ops.decide(session, kind)
    ops.finish(operation)
    wg = UUID(ops.scene.wg)
    contended(ops, lambda connection: same.serialize(connection, wg), registers(ops, session, operation, role))
    assert holder(ops)[1] == session


def test_an_adopter_s_own_link_under_a_newer_key_is_the_creator_s_as_well(ops: Ops) -> None:
    """The adopter's row carries the tag of the old key, its own link the tag of the new one: the creator's requests
    under the new key name both."""
    adopter, creator = two(ops)
    assert row(ops, adopter, "adopted") == NEW
    rotate(ops, 2)
    assert link(ops, adopter, 2, adopted=True) == NEW
    assert link(ops, creator, 2) == NOT_YET
    assert row(ops, creator, "created", 2) == NEW
    assert holder(ops, 2)[1] == creator
    assert link(ops, creator, 2) == REPLAYED
    assert found(ops, creator, 2)


# --- a session whose own adoption turns out to be its creation --------------------------------------------------------


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("again", ["same operation", "another operation"])
def test_a_session_that_adopted_first_is_the_creator_with_its_row(ops: Ops, again: str, *, linked: bool) -> None:
    """The link was sealed as adopted, by the row alone or by the adoption's own link too. The row that says `created`
    seals it again, so what the CI controller reads before any further link names the session as the creator."""
    _task, session = ops.session()
    operation = finished(ops, session)
    assert row(ops, session, "adopted", operation=operation) == NEW
    if linked:
        assert link(ops, session, adopted=True) == REPLAYED
    assert told_as_adopted(ops)
    before = len(audit_rows(ops.desk, store.RESEALED))
    assert row(ops, session, "created", operation=operation if again == "same operation" else None) == NEW
    assert not told_as_adopted(ops)
    assert [one[3] for one in audit_rows(ops.desk, store.RESEALED)[before:]] == [{"epoch": 1}]
    assert holder(ops)[1] == session


# --- how a link's session came to the pull request (contracts/changes/PR-LINK-OPENED-AS.md) ---------------------------


def opened_as(ops: Ops, *epochs: int) -> list[str | None]:
    """What the device read of each epoch's link says of its session."""
    said: list[str | None] = []
    for epoch in epochs:
        status, answer = error(
            ops.fleet.client(ops.device).get(f"/v1/device/pr-links/{ops.scene.wg}/{epoch}/{tag(epoch)}")
        )
        assert status == 200, answer
        said.append(answer["opened_as"])
    return said


def test_later_work_under_a_newer_key_keeps_the_adoption_known(ops: Ops) -> None:
    """The session adopted the pull request, the key rotated, and bringing the base in made a link under the new key:
    both links say adopted, by the row under the old one."""
    _task, session = ops.session()
    assert row(ops, session, "adopted") == NEW
    rotate(ops, 2)
    assert resolve(ops, session, 2, aliases=aliases(1)) == NEW
    assert holder(ops, 2)[1] == session
    assert opened_as(ops, 1, 2) == ["adopted", "adopted"]


@pytest.mark.parametrize("worked", [True, False])
def test_an_adoption_decided_to_be_the_creation_after_a_rotation_says_created(ops: Ops, *, worked: bool) -> None:
    """The operation's row keeps the tag of the old key and its role becomes `created`: every link of the session says
    so, also where the session worked on the pull request in between."""
    _task, session = ops.session()
    operation = finished(ops, session)
    assert row(ops, session, "adopted", operation=operation) == NEW
    rotate(ops, 2)
    if worked:
        assert resolve(ops, session, 2, aliases=aliases(1)) == NEW
    assert row(ops, session, "created", 2, operation=operation) == NEW
    assert opened_as(ops, 1, 2) == ["created", "created"]


def test_a_session_that_only_worked_on_the_pull_request_says_so(ops: Ops) -> None:
    """Nothing linked the pull request before. Another session's creation under another key is not this link's, and a
    link without a row of its session says nothing."""
    _task, session = ops.session()
    _other, creator = ops.session()
    assert resolve(ops, session, 1) == NEW
    assert opened_as(ops, 1) == ["worked"]
    rotate(ops, 2)
    assert row(ops, creator, "created", 2) == NEW
    assert (holder(ops)[1], holder(ops, 2)[1]) == (session, creator)
    assert opened_as(ops, 1, 2) == ["worked", "created"]
    ops.desk.execute("DELETE FROM hub.pr_involvement WHERE session_id = %s", session)
    assert opened_as(ops, 1, 2) == [None, "created"]


@pytest.mark.parametrize(
    ("before", "after", "said"),
    [
        (7001, 7002, "adopted"),  # the repository was made anew under its name: another pull request of the number
        (7001, 7001, "created"),  # the session's own pull request, found open again by an older runner
        (None, 7002, "created"),  # an older device named no ID: as before the IDs were kept
        (7001, None, "created"),
    ],
)
@pytest.mark.parametrize("first", ["created", "adopted"])
def test_a_creation_counts_only_for_the_pull_request_it_opened(
    ops: Ops, before: int | None, after: int | None, said: str, first: str
) -> None:
    """The tags name a repository and a number, so a pull request of a repository made anew has those of the old one.
    The session created one and later adopted another of the same number, and brought its base in under a newer key: the
    hub tells the two by GitHub's ID. A creation after an adoption is the newer pull request's and counts."""
    _task, session = ops.session()
    second = "adopted" if first == "created" else "created"
    for role, pull_id in ((first, before), (second, after)):
        operation = finished(ops, session)
        assert row(ops, session, role, operation=operation) == NEW
        named(ops, operation, pull_id)
        ops.hub.clock.advance(60)
    rotate(ops, 2)
    assert resolve(ops, session, 2, aliases=aliases(1)) == NEW
    assert opened_as(ops, 1, 2) == [said if first == "created" else "created"] * 2


def created_then_adopted(ops: Ops, session: str, before: int | None, after: int | None) -> None:
    """The session created the pull request of GitHub's ID `before` and adopted that of `after` under the same tag."""
    for role, pull_id in (("created", before), ("adopted", after)):
        operation = finished(ops, session)
        assert row(ops, session, role, operation=operation) == NEW
        named(ops, operation, pull_id)
        ops.hub.clock.advance(60)


IDS = pytest.mark.parametrize(
    ("before", "after", "anew"), [(7001, 7002, True), (7001, 7001, False), (None, 7002, False), (7001, None, False)]
)
"""GitHub's IDs of a session's creation and its later adoption, and whether they show a repository made anew."""


@IDS
def test_the_creation_of_an_older_pull_request_protects_no_link(
    ops: Ops, before: int | None, after: int | None, *, anew: bool
) -> None:
    """The holder of the link created the pull request of the number in the old repository and only adopted the one of
    the new repository: the link is the creator's of that one. Without two different IDs its creation counts."""
    holding, creator = two(ops)
    created_then_adopted(ops, holding, before, after)
    assert holder(ops)[1] == holding
    assert link(ops, creator) == (NOT_YET if anew else REFUSED)
    assert row(ops, creator, "created") == NEW
    assert holder(ops)[1] == (creator if anew else holding)


@IDS
def test_the_creation_of_an_older_pull_request_takes_no_link(
    ops: Ops, before: int | None, after: int | None, *, anew: bool
) -> None:
    """The other way round: the session that asks for the link created the old repository's pull request only, so it
    does not take the link of another adopter of the new one."""
    adopter, asking = two(ops)
    created_then_adopted(ops, asking, before, after)
    assert row(ops, adopter, "adopted") == NEW
    given_back(ops, adopter)
    assert link(ops, asking) == (NOT_YET if anew else NEW)
    assert holder(ops)[1] == (adopter if anew else asking)


def late_creation(ops: Ops, session: str, before: int | None, after: int | None) -> None:
    """The session created the pull request of GitHub's ID `before` and then adopted that of `after`; its device
    registers the adoption first and the creation, with its task link, only now."""
    creation = finished(ops, session)
    ops.hub.clock.advance(60)
    adoption = finished(ops, session)
    assert row(ops, session, "adopted", operation=adoption) == NEW
    named(ops, adoption, after)
    task, _wg = ops.scene.sessions[session]
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at, pull_id) SELECT o.id, r.org_id, r.id, 4212, %s, %s, o.id, 'created', 'operation', o.finished_at, %s"
        " FROM hub.operation o, hub.core_repo r WHERE o.id = %s AND r.full_name = %s",
        task,
        session,
        before,
        creation,
        REPO.lower(),
    )
    assert row(ops, session, "created", operation=creation) == NEW


@IDS
def test_a_creation_registered_after_a_later_adoption_takes_no_link(
    ops: Ops, before: int | None, after: int | None, *, anew: bool
) -> None:
    """The row of the old repository's pull request comes only after the session adopted the new one's: it takes the
    link of another adopter as little as the creation registered in time."""
    adopter, asking = two(ops)
    assert row(ops, adopter, "adopted") == NEW
    late_creation(ops, asking, before, after)
    assert holder(ops)[1] == (adopter if anew else asking)


@IDS
def test_a_creation_registered_after_a_later_adoption_leaves_the_own_link_an_adoption_s(
    ops: Ops, before: int | None, after: int | None, *, anew: bool
) -> None:
    """The same row, where the session itself holds the link: its body stays sealed as adopted. The creation's own link
    request replaces that body, which the hub cannot read, and the device's read still says how the session came to the
    pull request."""
    _task, session = ops.session()
    late_creation(ops, session, before, after)
    assert holder(ops)[1] == session
    assert told_as_adopted(ops) == anew
    assert link(ops, session) == REPLAYED
    assert not told_as_adopted(ops)
    assert opened_as(ops, 1) == ["adopted" if anew else "created"]


@IDS
def test_the_links_the_hub_holds_count_where_the_request_names_none_of_them(
    ops: Ops, before: int | None, after: int | None, *, anew: bool
) -> None:
    """The holder created the old repository's pull request under the first key and adopted the new one's under the
    second. The creator of the new one knows the first key only and names no alias: what the holder is, its rows under
    both links decide."""
    holding, creator = two(ops)
    creation = finished(ops, holding)
    assert row(ops, holding, "created", operation=creation) == NEW
    named(ops, creation, before)
    ops.hub.clock.advance(60)
    rotate(ops, 2)
    adoption = finished(ops, holding)
    assert row(ops, holding, "adopted", 2, operation=adoption) == NEW
    named(ops, adoption, after)
    assert (holder(ops)[1], holder(ops, 2)[1]) == (holding, holding)
    assert link(ops, creator) == (NOT_YET if anew else REFUSED)
    assert row(ops, creator, "created") == NEW
    assert holder(ops)[1] == (creator if anew else holding)


def named(ops: Ops, operation: str, pull_id: int | None) -> None:
    """The task link of the operation's row in a listed core repository, with GitHub's ID of its pull request, as
    `pulls.tasks.link_operation` keeps it."""
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (gen_random_uuid(), %s, %s, now(), 'ok', 60) ON CONFLICT DO NOTHING",
        ops.scene.org,
        REPO.lower(),
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at, pull_id) SELECT i.id, r.org_id, r.id, 4212, i.task_id, i.session_id, i.id, i.role, 'operation', i.at, %s"
        " FROM hub.pr_involvement i, hub.core_repo r WHERE i.id = %s AND r.full_name = %s",
        pull_id,
        operation,
        REPO.lower(),
    )


# --- what the lists of the two tasks count ----------------------------------------------------------------------------


def test_the_next_pass_counts_a_link_that_ended_for_its_new_task(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """A pass looks at the links that go on and at a piece of those that ended. The link taken over ended and lies
    behind that piece: the pass the take-over woke works it out by its name, so the totals of both tasks are right
    after it alone."""
    adopter, creator = two(ops)
    numbers = range(4212, 4216)
    for number in numbers:
        assert row(ops, adopter, "adopted", number=number) == NEW
    stored_states(ops)
    ops.desk.execute("UPDATE hub.pr_link_pull SET state = 'closed'")
    link_pass(ops)
    states = ops.desk.rows("SELECT tag, state FROM hub.pr_link_state ORDER BY wg_id, epoch, tag")
    assert [state for _tag, state in states] == ["ended"] * len(numbers)
    last = next(number for number in numbers if tag(1, number) == states[-1][0])
    linkstates.ASKED.take()
    monkeypatch.setattr(linkstates, "WALK", 1)
    assert row(ops, creator, "created", number=last) == NEW
    linkstates.LinkStates()(job_context(ops))
    totals = {str(task): links for task, links in ops.desk.rows("SELECT task_id, links FROM hub.pr_link_task_total")}
    assert [totals[ops.scene.sessions[one][0]] for one in (adopter, creator)] == [len(numbers) - 1, 1]


# --- a take-over between the read of a link and its lock --------------------------------------------------------------


class _View:
    """A device view that reads every workgroup and is a member of no organization."""

    orgs: tuple[object, ...] = ()

    def reads_wg(self, _wg: object) -> bool:
        return True


def overtaken(ops: Ops, creator: str, writer: Callable[[Any], None]) -> None:
    """The creator's link takes the adoption's link over while `writer`, which read the link before, waits for it. The
    take-over holds the link's row first and asks for the audit lock only once `writer` waits: a writer that held that
    lock by then would end both in a deadlock."""
    hub, wg = ops.hub, UUID(ops.scene.wg)
    failed: list[BaseException] = []

    def run() -> None:
        try:
            with hub.pool.connection() as connection, connection.transaction():
                writer(connection)
        except BaseException as exc:  # reported by the test's thread
            failed.append(exc)

    thread = threading.Thread(target=run)
    with hub.pool.connection() as connection:
        with connection.transaction():
            same.serialize(connection, wg)
            connection.execute("SELECT 1 FROM hub.pr_link WHERE wg_id = %s AND tag = %s FOR UPDATE", (wg, tag(1)))
            thread.start()
            until_waiting(hub.pool, what="the writer of the outcome")
            replayed = store.link_pr(
                connection,
                cast(Any, _View()),
                UUID(ops.device.id),
                session_id=creator,
                epoch=1,
                tag=tag(1),
                sealed=sealed(ops, creator),
                now=hub.clock(),
                effects=Effects(),
            )
            assert not replayed
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert not failed, failed


@pytest.fixture
def adoption(ops: Ops) -> tuple[str, str]:
    """An adopter that holds the link while the creator's row is stored: the creator's link takes it over."""
    adopter, creator = two(ops)
    assert row(ops, adopter, "adopted") == NEW
    assert row(ops, creator, "created") == NEW
    given_back(ops, adopter)
    return adopter, creator


def outcomes(ops: Ops) -> list[tuple[Any, ...]]:
    """The audited outcomes of the pull request, with the task each was booked for."""
    query = "SELECT task_id::text, detail->>'outcome' FROM hub.audit WHERE action = 'pr.outcome' AND target_id = %s"
    return list(ops.desk.rows(query, tag(1)))


def debts(ops: Ops) -> tuple[int, int]:
    """The kept review facts and the obligations of the pull request."""
    [(facts, owed)] = ops.desk.rows(
        "SELECT (SELECT count(*) FROM hub.merge_review WHERE tag = %s),"
        " (SELECT count(*) FROM hub.merge_obligation WHERE tag = %s)",
        tag(1),
        tag(1),
    )
    return facts, owed


def test_a_report_of_a_link_taken_over_meanwhile_finds_nothing_and_changes_nothing(
    ops: Ops, adoption: tuple[str, str]
) -> None:
    """The adopter's device reports the merge, with reviews missing. The report read the link before the take-over and
    got its lock after it: the item is not found, the link keeps no outcome, neither task owes a review and nothing is
    audited. The other link of the same page is booked."""
    adopter, creator = adoption
    assert row(ops, adopter, "adopted", number=4213) == NEW
    now, missing = ops.hub.clock(), obligations.Facts("missing", "missing")
    items = [
        completion.Item(adopter, 1, tag(1), "merged", now, reviews=missing),
        completion.Item(adopter, 1, tag(1, 4213), "closed", now),
    ]
    answers: list[dict[str, Any]] = []

    def report(connection: Any) -> None:
        view = cast(Any, _View())
        answers.append(completion.report(connection, view, UUID(ops.device.id), items, now=now, effects=Effects()))

    overtaken(ops, creator, report)
    [answer] = answers
    assert answer["items"][0] == {"epoch": 1, "tag": tag(1), "found": False}
    assert answer["items"][1]["found"] is True
    assert ops.desk.rows("SELECT outcome FROM hub.pr_link WHERE tag = %s", tag(1)) == [(None,)]
    assert ops.desk.rows("SELECT outcome FROM hub.pr_link WHERE tag = %s", tag(1, 4213)) == [("closed",)]
    assert (outcomes(ops), debts(ops)) == ([], (0, 0))
    # the same report of the creator's device is the link's
    items[:] = [completion.Item(creator, 1, tag(1), "merged", now, reviews=missing)]
    with ops.hub.pool.connection() as connection, connection.transaction():
        report(connection)
    assert answers[1]["items"][0]["found"] is True
    assert outcomes(ops) == [(ops.scene.sessions[creator][0], "merged")]
    assert debts(ops)[0] > 0


def test_an_outcome_of_the_watch_is_not_booked_for_the_task_that_lost_the_link(
    ops: Ops, adoption: tuple[str, str]
) -> None:
    """The job that books what the watch read named the link with the adopter's task: taken over meanwhile, it books
    nothing in this run and for the creator's task in the next one."""
    adopter, creator = adoption
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, 'merged', now(), now())",
        ops.scene.wg,
        tag(1),
    )

    def named() -> list[tuple[UUID, int, str, UUID]]:
        with ops.hub.pool.connection() as connection:
            return completion.watched_outcomes(connection)

    wanted = named()
    assert [str(one[3]) for one in wanted] == [ops.scene.sessions[adopter][0]]
    verdicts: list[Any] = []
    overtaken(
        ops,
        creator,
        lambda connection: verdicts.append(
            completion.settle_watched(connection, wanted[0], ops.hub.clock(), Effects())
        ),
    )
    assert (verdicts, outcomes(ops)) == ([None], [])
    wanted = named()
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert completion.settle_watched(connection, wanted[0], ops.hub.clock(), Effects()) is not None
    assert outcomes(ops) == [(ops.scene.sessions[creator][0], "merged")]


def test_the_hub_s_own_booking_books_for_the_task_that_holds_the_link_now(ops: Ops, adoption: tuple[str, str]) -> None:
    """The booking of the hub's own state waits for the link before it locks the link's task, so it books for the
    creator's."""
    _adopter, creator = adoption
    now, booked = ops.hub.clock(), list[bool]()
    key = (UUID(ops.scene.wg), 1, tag(1))
    overtaken(
        ops,
        creator,
        lambda connection: booked.append(
            hub_booking.book(connection, key, ("merged", now - timedelta(minutes=1)), now, Effects())
        ),
    )
    assert booked == [True]
    assert outcomes(ops) == [(ops.scene.sessions[creator][0], "merged")]
