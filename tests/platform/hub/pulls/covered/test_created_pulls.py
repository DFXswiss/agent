"""The pull requests the platform created, in every repository (ADR-4675, `agent_hub.pulls.covered.created`), on a real
PostgreSQL with GitHub as a double: in a covered repository, in one without an owner webhook, in one no installation
reaches and in one GitHub refuses; how the ones from before are taken in, how one ends, and the bounds of a pass."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.github import webhooks
from agent_doubles.github.repos import Repo
from agent_hub.contexts import jobs as context_jobs
from agent_hub.contexts import watch
from agent_hub.pulls import store as core_store
from agent_hub.pulls.covered import created, delivery, reader, repos, store
from agent_hub.tasks import completion, hub_booking, hub_outcomes
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.pulls.covered.support import HEAD, HOME, ORG, OTHER_ORG, World, fact, until_blocked
from tests.platform.hub.pulls.covered.test_covered_reader import (
    NAME,
    QUIET,
    REVIEWED,
    STATE,
    Scene,
    broken_reads,
    ready,
    taken,
)
from tests.platform.hub.pulls.github_double import FakeRepo

FREE = "third-org/free"
"""A repository an installation reaches and no owner webhook covers."""
NONE = "fourth-org/none"
"""A repository no installation reaches."""
READY = ("open", False, "success", "clean", True, True, "no_defect", True, "no_defect", True)
SEALED = "I" * 378 + "Q"


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process that has walked over nothing yet, and no model policy of Review 2."""
    monkeypatch.setattr(created, "STATE", created._State())
    monkeypatch.setattr(core_store, "review2_model", lambda repo, base: None)


@pytest.fixture
def scene(world: World, key: rsa.RSAPrivateKey) -> Scene:
    """The covered world, read once, beside `FREE` with two open pull requests."""
    found = Scene(world, key)
    found.github.repos[FREE] = FakeRepo(github_id=91, pulls={21: ready(21), 22: ready(22)})
    world.reach(NAME, QUIET, FREE)
    found.run()
    return found


def made(world: World, name: str, number: int, tag: str, *, role: str = "created", named: bool = True) -> UUID:
    """A task's session created the pull request: its link with the name the device gave (`named`), and the
    involvement row of the operation; the ID of that row."""
    row, task = uuid4(), world.task(1000 + number)
    if named:
        world.linked(name, number, task, tag)
    world.writer.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, %s, %s, %s, %s)",
        (row, ORG, tag * 42 + "A", task, uuid4(), role, SEALED, world.clock(), world.clock()),
    )
    return row


def take(world: World) -> int:
    return created.run_job(world.context)


def kept(world: World) -> list[int]:
    """The numbers of the pull requests the hub keeps because the platform created them."""
    rows = world.writer.execute("SELECT number FROM hub.covered_pull WHERE platform ORDER BY number").fetchall()
    return [row[0] for row in rows]


def of(scene: Scene, name: str) -> list[tuple[str, int | None]]:
    """What the last pass asked GitHub of the repository."""
    short = name.partition("/")[2]
    return [(operation, number) for operation, repo, number in scene.asked() if repo == short]


def reason(world: World, number: int) -> str | None:
    (pull,) = world.pull(number, "id")
    return created.reasons(world.writer, [pull], world.clock()).get(pull)


def outcome(world: World, tag: str, said: str) -> None:
    """A device reported the end of the link."""
    now = world.clock()
    ended = "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = %s WHERE tag = %s"
    world.writer.execute(ended, (said, now, now, tag * 42 + "A"))


# --- the kinds of repositories


def test_one_in_a_repository_without_an_owner_webhook_is_kept_in_full(scene: Scene) -> None:
    world = scene.world
    made(world, FREE, 21, "b")
    assert take(world) == 1
    # before GitHub was asked: what the hub knew when it was created, never ready
    assert world.one("SELECT state, only_created FROM hub.covered_repo WHERE full_name = %s", FREE) == ("covered", True)
    assert world.pull(21, "state, merge_ready, title, head_sha, read_at, responsible_task") == (
        *("open", False, created.UNREAD_TITLE, "0" * 40, None),
        world.one("SELECT task_id FROM hub.pr_link WHERE tag = %s", "b" * 42 + "A")[0],
    )
    assert reason(world, 21) == "not_read_yet"
    # the next pass reads it alone: neither the list nor the other pull request of the repository
    scene.run(5)
    assert of(scene, FREE) == [("pull", 21)]
    assert world.pull(21, STATE) == READY
    assert world.pull(21, "title, head_sha") == (scene.github.repos[FREE].pulls[21].title, REVIEWED)
    assert reason(world, 21) is None
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE number = 22") == (0,)
    assert FREE not in dict(world.countable())
    # without a webhook the reader finds a change by itself, in the lanes of ADR-4518
    assert scene.lane(FREE) == (300, 300, True)
    scene.github.repos[FREE].pulls[21].mergeable = "CONFLICTING"
    scene.run(299)
    assert of(scene, FREE) == []
    scene.run(1)
    assert of(scene, FREE) == [("pull", 21)]
    assert world.pull(21, "mergeable, merge_ready") == ("conflict", False)


def test_one_in_a_covered_repository_counts_with_the_others_and_outlives_the_webhook(scene: Scene) -> None:
    world = scene.world
    made(world, NAME, 11, "b")
    assert take(world) == 1
    assert take(world) == 0
    assert kept(world) == [11]
    assert dict(world.countable())[NAME]
    assert world.pull(11, STATE) == READY  # the row of the reader is the same one
    # the owner's webhook ends: the repository is kept for this pull request alone, the other one is retired
    world.retire_hook("second-org")
    world.pass_(60)
    assert (world.states()[NAME], world.states()[QUIET]) == ("covered", "retired")
    scene.run()
    assert scene.asked() == [("pull", "app", 11)]
    # and it is listed again with a new webhook
    world.hook("second-org")
    world.pass_(60)
    scene.run()
    assert ("reconcile", None) in of(scene, NAME)
    assert dict(world.countable())[NAME]


def test_one_in_a_repository_no_installation_reaches_is_shown_until_a_device_says_its_end(scene: Scene) -> None:
    world = scene.world
    row = made(world, NONE, 31, "b", named=False)
    task = world.one("SELECT task_id FROM hub.pr_involvement WHERE id = %s", row)[0]
    record = world.recorded_pull(NONE, 31, task)
    world.writer.execute("UPDATE hub.pull_record_pull SET noted_by = %s WHERE id = %s", (row, record))
    assert take(world) == 1
    world.pass_(60)
    scene.run()
    assert of(scene, NONE) == []
    assert world.states()[NONE] == "not_installed"
    assert (NONE, "not_installed") in world.unreadable()
    # the head is the one the task registered
    assert world.pull(31, "state, merge_ready, head_sha, responsible_task") == ("open", False, HEAD, task)
    assert reason(world, 31) == "read_failed"
    world.linked(NONE, 31, task, "b")
    outcome(world, "b", "merged")
    take(world)
    assert world.pull(31, "state, merged_at, merge_ready") == ("merged", world.clock(), False)
    assert world.states()[NONE] == "retired"


@pytest.mark.parametrize(
    ("by", "named"),
    [("outcome", True), ("outcome", False), ("watch", True), ("read", True)],
    ids=["the outcome", "the outcome of a link the registration alone names", "the watch", "the hub's own read"],
)
def test_the_end_of_one_the_hub_cannot_read_is_taken_from_whoever_knows_it(
    scene: Scene, *, by: str, named: bool
) -> None:
    """#5838: merged, closed and still open in a repository no installation reaches. What a device reported as the
    link's outcome or its watch kept, and what the hub read of the link itself, ends its pull request; before, only an
    outcome of a link with a name in the clear did, so the others stayed open for ever. None of the three counts."""
    world, at = scene.world, scene.world.clock() - timedelta(days=7)
    for number, tag in ((31, "b"), (32, "c"), (33, "d")):
        row = made(world, NONE, number, tag, named=named)
        if not named:
            task = world.one("SELECT task_id FROM hub.pr_involvement WHERE id = %s", row)[0]
            record = world.recorded_pull(NONE, number, task)
            world.writer.execute("UPDATE hub.pull_record_pull SET noted_by = %s WHERE id = %s", (row, record))
            world.writer.execute(
                "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
                " VALUES (%s, 1, %s, %s, %s, %s)",
                (ORG, tag * 42 + "A", task, uuid4(), world.clock()),
            )
    assert take(world) == 3
    assert created.repositories(world.writer, UUID(ORG)) == []  # of none it is known that it is open
    for tag, said in (("b", "merged"), ("c", "closed")):
        if by == "outcome":
            change = "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = now() WHERE tag = %s"
        elif by == "read":
            change = "UPDATE hub.pr_link_pull SET state = %s, github_at = %s, read_at = now() WHERE tag = %s"
        else:
            change = (
                "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
                " SELECT l.wg_id, l.epoch, l.tag, %s, %s, now() FROM hub.pr_link l WHERE l.tag = %s"
            )
        world.writer.execute(change, (said, at, tag * 42 + "A"))
    take(world)
    assert [world.pull(number, "state, closed_at, merged_at") for number in (31, 32, 33)] == [
        ("merged", at, at),
        ("closed", at, None),
        ("open", None, None),
    ]
    assert created.repositories(world.writer, UUID(ORG)) == []
    assert reason(world, 33) == "read_failed"


def test_one_github_refuses_keeps_its_last_state_and_is_never_ready(scene: Scene) -> None:
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    scene.run(5)
    assert world.pull(21, STATE) == READY
    scene.github.errors[FREE] = "FORBIDDEN"
    scene.run(300)
    take(world)
    assert scene.failure(FREE) == ("forbidden", "forbidden", None)
    assert reason(world, 21) == "read_failed"
    title = scene.github.repos[FREE].pulls[21].title
    assert world.pull(21, "title, state, ci, mergeable, mergeable_current, merge_ready") == (
        *(title, "open", "success"),
        *("clean", False, False),
    )
    world.pass_(60)
    assert world.states()[FREE] == "forbidden"
    # the refusal ends: asked again in the slow lane, one pull request alone
    del scene.github.errors[FREE]
    scene.run(1800)
    scene.run()
    assert scene.failure(FREE) == ("covered", None, None)
    assert world.pull(21, STATE) == READY


def test_one_of_another_organization_is_shown_as_not_reached(scene: Scene) -> None:
    """The reader reads for the organization of the hub's own installation alone, so nothing would ever read it."""
    world = scene.world
    made(world, FREE, 21, "b")
    world.writer.execute("UPDATE hub.pr_link_pull SET org_id = %s WHERE number = 21", (OTHER_ORG,))
    world.reach(FREE, org=OTHER_ORG)
    assert take(world) == 1
    for _pass in range(2):
        assert world.states(OTHER_ORG) == {FREE: "not_installed"}
        assert reason(world, 21) == "read_failed"
        world.pass_(60)
    scene.run()
    assert of(scene, FREE) == []


def installed(world: World, org: str) -> None:
    """The organization named an installation of its own GitHub App on its company record."""
    record = uuid4()
    world.writer.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, now(), 'org', now(), false)",
        (record, org, b"\x00" * 28, b"\x00" * 64),
    )
    world.writer.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, installation_id, account_id)"
        " VALUES (%s, 9, 'invented-app', %s, now(), 91, 92)",
        (record, uuid4()),
    )


def test_an_installation_without_a_reader_is_told_from_no_installation(scene: Scene) -> None:
    """Another organization named an installation of its own, which this hub has no reader for."""
    world, other = scene.world, UUID(OTHER_ORG)
    made(world, FREE, 21, "b")
    world.writer.execute("UPDATE hub.pr_link_pull SET org_id = %s WHERE number = 21", (OTHER_ORG,))
    world.reach(FREE, org=OTHER_ORG)
    made(world, NONE, 31, "c")
    installed(world, ORG)  # the hub's own: no installation of it reaches the repository
    take(world)
    assert (scene.failure(FREE), scene.failure(NONE)) == (("not_installed", None, None),) * 2
    assert repos.unreadable(world.writer, other) == [(FREE, "not_installed")]
    installed(world, OTHER_ORG)
    take(world)
    for _pass in range(2):
        assert scene.failure(FREE) == ("not_installed", None, "not_configured")
        assert scene.failure(NONE) == ("not_installed", None, None)
        assert (repos.unreadable(world.writer, other), repos.totals(world.writer, other)) == ([], (0, 0))
        assert reason(world, 21) == "read_failed"
        world.pass_(60)
    # the organization takes it back
    world.writer.execute("UPDATE hub.github_app SET installation_id = NULL, account_id = NULL")
    take(world)
    assert scene.failure(FREE) == ("not_installed", None, None)


def test_a_hub_without_an_organization_of_its_own_reads_for_each_and_names_no_missing_reader(scene: Scene) -> None:
    """Review 1 of #5442 (to-do 01a2d3de-5295-7a40-b2d1-6bd1d660d9cc): one pass of the job in a process that reads
    with no installation of one organization (`github_access.scope_of` answers none). A repository an installation of
    any organization reaches is covered then, and the pass says of no repository that its organization's reader is
    missing (`created.READERLESS` is not asked). A hub of the first organization says it of the same row afterwards."""
    world = scene.world
    made(world, FREE, 21, "b")
    made(world, NONE, 31, "c")
    world.writer.execute("UPDATE hub.pr_link_pull SET org_id = %s WHERE number IN (21, 31)", (OTHER_ORG,))
    world.reach(FREE, org=OTHER_ORG)
    installed(world, OTHER_ORG)
    own, world.scope = world.scope, None
    assert take(world) == 2
    assert (scene.failure(FREE), scene.failure(NONE)) == (("covered", None, None), ("not_installed", None, None))
    assert take(world) == 0
    world.scope = own
    take(world)
    assert (scene.failure(FREE), scene.failure(NONE)) == (
        ("covered", None, None),
        ("not_installed", None, "not_configured"),
    )


def test_a_release_pull_request_without_a_link_is_kept(scene: Scene) -> None:
    """The CI controller of a device opened it, in a repository without an owner webhook: its registration keeps it at
    once, and nothing else names it."""
    world = scene.world
    for new in (True, False):
        assert created.keep(world.writer, UUID(ORG), (FREE, 21), HEAD, now=world.clock(), home=ORG) is new
    assert world.pull(21, "state, head_sha, read_at, responsible_task") == ("open", HEAD, None, None)
    assert reason(world, 21) == "not_read_yet"
    assert take(world) == 0
    scene.run(5)
    assert of(scene, FREE) == [("pull", 21)]
    assert world.pull(21, STATE) == READY


def kept_by_a_request(world: World, number: int, name: str = FREE) -> bool:
    """The registration of a release pull request of `name`, on a connection of its own as a request has it. It waits
    at most two seconds for a lock, so a test of a request that waits fails and does not hang."""
    with world.pool.connection() as request, request.transaction():
        request.execute("SET LOCAL lock_timeout = '2s'")
        return created.keep(request, UUID(ORG), (name, number), HEAD, now=world.clock(), home=ORG)


NEW = "second-org/new"
"""A repository of a covered owner the hub has no row of."""


def test_the_registration_waits_for_no_pass_that_adds_the_row_of_its_repository(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5442 (to-do 01a2d40d-5ea0-71b7-a2e6-7aef4a94a589): the job `pulls.covered_repos` added the row of
    a new name in the transaction in which it holds and writes the rows of the other repositories. A row that is added
    and not committed makes every other writer of the name wait, so the registration of a release pull request in that
    repository waited for the whole pass. The pass adds the rows of new names in transactions of their own before it
    takes a row. Two real connections: the pass is stopped while it holds the row it changes, and the request is
    answered. Red before: the request waited for the pass, here until its lock timeout."""
    world, look = scene.world, repos._others
    (quiet_id,) = world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", QUIET)
    world.facts = {QUIET: fact(github_id=quiet_id, archived=True, asked_at=world.clock.advance(1))}
    world.reach(NAME, QUIET, FREE, NEW)  # an installation reaches a repository the hub has no row of
    stopped, resume = threading.Event(), threading.Event()

    def stopping(*given: Any) -> Any:
        found = look(*given)
        stopped.set()
        assert resume.wait(30)
        return found

    monkeypatch.setattr(repos, "_others", stopping)
    thread = threading.Thread(target=world.pass_)
    thread.start()
    try:
        assert stopped.wait(30)
        assert kept_by_a_request(world, 5, NEW)
    finally:
        resume.set()
        thread.join(30)
    monkeypatch.setattr(repos, "_others", look)
    assert not thread.is_alive()
    assert world.pull(5, "platform, state, head_sha") == (True, "open", HEAD)
    assert (world.states()[NEW], world.states()[QUIET]) == ("covered", "archived")


def test_the_registration_waits_for_no_batch_that_adds_the_row_of_its_repository(scene: Scene) -> None:
    """The same to-do, for the other job: a batch of the job `pulls.covered_created` added the row of a new repository
    and took the rows of the others in one transaction, so it could wait for a holder of a later name with the new row
    not committed, and the registration of a release pull request in the new repository waited for both. The batch
    adds the rows of new repositories in a transaction of its own first. Three real connections: a writer holds the
    row of the later name, a backend of the batch is seen waiting for that writer (`until_blocked`), and the request is
    answered. Red before: the request waited for the batch, here until its lock timeout."""
    world = scene.world
    assert NONE < NAME
    made(world, NONE, 31, "b")  # in a repository the hub has no row of
    made(world, NAME, 11, "c")  # and in one whose row another writer holds
    workers, holder = world.lend(), world.writer.info.backend_pid
    thread = threading.Thread(target=take, args=(world,))
    try:
        with world.writer.transaction():
            store.hold(world.writer, world.repo(NAME))  # a write transaction of the reader, still open
            thread.start()
            until_blocked(world.writer, holder, workers, thread, "the batch")
            assert kept_by_a_request(world, 32, NONE)
    finally:
        if thread.ident is not None:  # the hold ended above, so the batch goes on
            thread.join(30)
    assert not thread.is_alive()
    assert kept(world) == [11, 31, 32]
    assert world.states()[NONE] == "not_installed"


def test_the_registration_waits_for_no_batch_of_deliveries_that_adds_the_row_of_its_repository(scene: Scene) -> None:
    """Review 1 of #5565 (to-do 01a2d43f-cc85-7092-9f32-e3bc1e032184): a batch of the stored deliveries of the job
    `pulls.covered_repos` added the rows of new names and wrote the rows of known ones in one statement (`repos.SEEN`),
    so it could wait for a holder of a later name with the new row not committed, and the registration of a release
    pull request in the new repository waited for both. The job adds the rows of new names in a transaction of its own
    first (`repos.unseen`, `repos.add_seen`). Three real connections: a writer holds the row of the later name, a
    backend of the batch is seen waiting for that writer (`until_blocked`), and the request is answered. Red before:
    the request waited for the batch, here until its lock timeout."""
    world = scene.world
    (hook,) = world.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")
    early, late = "second-org/a-new", "second-org/z-known"
    (world.seq,) = world.one("SELECT coalesce(max(seq), 0) FROM hub.github_delivery_raw")
    world.delivered(hook, late)
    world.pass_()
    assert world.states()[late] == "not_installed"
    world.delivered(hook, late, github_id=99)  # the batch learns GitHub's ID of a row another writer holds
    world.delivered(hook, early)  # and names a repository the hub has no row of
    held = "SELECT id FROM hub.covered_repo WHERE full_name = %s FOR NO KEY UPDATE"
    workers, holder = world.lend(), world.writer.info.backend_pid
    thread = threading.Thread(target=world.pass_, args=(60,))
    try:
        with world.writer.transaction():
            world.writer.execute(held, (late,))
            thread.start()
            until_blocked(world.writer, holder, workers, thread, "the batch")
            assert kept_by_a_request(world, 6, early)
    finally:
        if thread.ident is not None:  # the hold ended above, so the batch goes on
            thread.join(30)
    assert not thread.is_alive()
    assert world.pull(6, "platform, state, head_sha") == (True, "open", HEAD)
    assert world.states()[early] == "not_installed"
    assert world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", late) == (99,)


def test_a_batch_of_deliveries_whose_new_name_has_no_row_yet_keeps_its_place(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same to-do: the batch that holds rows adds none. Where the step before it added no row of a new name, as
    beside another hub that moved the cursor, the batch writes nothing and the cursor stays: the next pass takes the
    same deliveries."""
    world = scene.world
    (hook,) = world.one("SELECT id FROM hub.github_hook WHERE owner = 'second-org'")
    (world.seq,) = world.one("SELECT coalesce(max(seq), 0) FROM hub.github_delivery_raw")
    cursor = "SELECT max(seq) FROM hub.covered_cursor"
    before = world.one(cursor)
    world.delivered(hook, "second-org/a-new")
    look = repos.unseen
    monkeypatch.setattr(repos, "unseen", lambda *_given: [])
    world.pass_(60)
    assert "second-org/a-new" not in world.states()
    assert world.one(cursor) == before
    monkeypatch.setattr(repos, "unseen", look)
    world.pass_(60)
    assert world.states()["second-org/a-new"] == "not_installed"
    assert world.one(cursor) == (world.seq,)


def test_the_registration_of_a_release_pull_request_waits_for_no_holder_of_its_repository(scene: Scene) -> None:
    """Review 1 of #4914 (ADR-1191): the reader holds the row of a repository for a whole write transaction
    (`store.hold`), and the request took a lock of that row although it changed nothing of it. It adds the row of a
    repository the hub has none of and locks no row that exists. Red before: the request waited for the reader's
    transaction, here until its lock timeout."""
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)  # the hub has the row of the repository
    with world.writer.transaction():
        store.hold(world.writer, world.repo(FREE))  # a write transaction of the reader, still open
        assert kept_by_a_request(world, 23)
        assert not kept_by_a_request(world, 23)  # a replay
    assert world.pull(23, "state, platform, head_sha") == ("open", True, HEAD)
    assert world.states()[FREE] == "covered"


def test_a_retired_repository_a_request_kept_a_pull_request_in_is_brought_back_by_the_job(scene: Scene) -> None:
    """The request leaves the row of a retired repository as it is, also while another transaction holds it, and the
    job it wakes brings the repository back, once: as the job's own walks do for a registration."""
    world = scene.world
    closed(scene, 21)
    scene.github.repos[FREE].pulls[23] = ready(23)
    held = "SELECT id FROM hub.covered_repo WHERE full_name = %s FOR NO KEY UPDATE"
    with world.writer.transaction():
        world.writer.execute(held, (FREE,))
        assert kept_by_a_request(world, 23)
    assert (world.states()[FREE], kept(world)) == ("retired", [21, 23])
    assert take(world) == 0
    assert world.one("SELECT state, only_created, due_at FROM hub.covered_repo WHERE full_name = %s", FREE) == (
        *("covered", True),
        world.clock(),
    )
    scene.run(5)
    assert ("pull", 23) in of(scene, FREE)
    assert world.pull(23, STATE) == READY
    # a pull request GitHub was asked for, or one kept longer ago than the window, brings nothing back
    world.writer.execute("UPDATE hub.covered_repo SET state = 'retired' WHERE full_name = %s", (FREE,))
    take(world)
    assert world.states()[FREE] == "retired"
    world.writer.execute("UPDATE hub.covered_pull SET read_at = NULL, asked_at = NULL WHERE number = 23")
    world.clock.advance(created.KEPT_WINDOW.total_seconds())
    take(world)
    assert world.states()[FREE] == "retired"


def test_the_registration_waits_for_no_archive_delivery_of_its_repository(scene: Scene) -> None:
    """Review 1 of #4914 (to-do 01a2cf8d-56a1-76f0-920d-efc551f2c708, ADR-1191): the relay's transaction of a
    `repository` delivery held the rows of the repository with the lock of a key change and went on to store the row
    of the repositories outside the figures. The insert of a pull request needs the row of its repository to stay (its
    foreign key), so the registration of a release pull request waited for that transaction. Red before: it waited,
    here until its lock timeout."""
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    ident = world.one("SELECT github_id FROM hub.covered_repo WHERE full_name = %s", FREE)[0] or 75
    told = webhooks.repository(Repo("Third-Org", "free", ident, ident, "Organization", True, "main", None, 0))
    with world.writer.transaction():
        at = world.clock()
        assert delivery.repository_told(world.writer, "archived", told, at, at) == [UUID(ORG)]  # still open
        assert kept_by_a_request(world, 23)
    assert world.pull(23, "state, platform, head_sha") == ("open", True, HEAD)
    assert world.states()[FREE] == "archived"


def read_before_and_not_the_platforms(scene: Scene, number: int) -> None:
    """The release pull request `number` of the retired `FREE`, which no registration names, is open, read and not one
    of the platform: as one the hub read while a webhook covered its repository, which is retired since."""
    world = scene.world
    closed(scene, 21)
    scene.github.repos[FREE].pulls[number] = ready(number)
    assert kept_by_a_request(world, number)
    take(world)
    scene.run(5)
    assert world.pull(number, "read_at IS NOT NULL, asked_at IS NOT NULL") == (True, True)
    world.writer.execute("UPDATE hub.covered_pull SET platform = false, due_at = NULL WHERE number = %s", (number,))
    world.writer.execute("UPDATE hub.covered_repo SET state = 'retired' WHERE full_name = %s", (FREE,))
    take(world)
    assert world.states()[FREE] == "retired"


def test_a_retired_repository_is_brought_back_for_a_pull_request_the_hub_read_before(scene: Scene) -> None:
    """Review 1 of #4914 (to-do 01a2cf8d-56a1-7982-9732-7ffc7c0f0670): the job brought a retired repository back only
    for a pull request GitHub was never asked for. One the hub read before and a request now keeps as the platform's
    was left in a repository nobody reads. The request makes its read due, and the due read brings the repository
    back; a read the reader put off itself does not."""
    world = scene.world
    read_before_and_not_the_platforms(scene, 23)
    world.clock.advance(created.AGAIN_SECONDS + 1)  # its last ask is no read the reader still has in hand
    assert kept_by_a_request(world, 23)
    assert (world.states()[FREE], world.pull(23, "platform, due_at")) == ("retired", (True, world.clock()))
    take(world)
    assert world.states()[FREE] == "covered"
    scene.run(5)
    assert ("pull", 23) in of(scene, FREE)
    assert world.pull(23, "state, platform") == ("open", True)
    # the reader's own next try of a read, a fixed time after its ask, brings nothing back
    world.writer.execute("UPDATE hub.covered_repo SET state = 'retired' WHERE full_name = %s", (FREE,))
    world.writer.execute(
        "UPDATE hub.covered_pull SET asked_at = %s, due_at = %s WHERE number = 23",
        (world.clock(), world.clock() + timedelta(seconds=store.CLAIM_SECONDS)),
    )
    world.clock.advance(store.CLAIM_SECONDS)
    take(world)
    assert world.states()[FREE] == "retired"
    # and one that is due longer than the window brings nothing back either
    world.writer.execute("UPDATE hub.covered_pull SET asked_at = NULL WHERE number = 23")
    world.clock.advance(created.KEPT_WINDOW.total_seconds())
    take(world)
    assert world.states()[FREE] == "retired"


def test_a_repository_brought_back_without_a_wake_is_logged_as_a_lost_event(
    scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    """The same to-do (rule E-105 point 6): the request's wake begins the pass that brings the repository back. A timed
    pass that does so with no wake since the pass before found what the event path lost, and the pass after it says so
    by the repository's ID when no wake came by then either; a pass a wake announced says nothing."""
    world = scene.world

    def lost() -> list[str]:
        take(world)
        said = [record.getMessage() for record in caplog.records if created.LOST_METRIC in record.getMessage()]
        caplog.clear()
        return said

    closed(scene, 21)
    caplog.clear()
    assert kept_by_a_request(world, 23)
    assert lost() == []  # the timed pass brings it back: its wake may be on its way
    assert world.states()[FREE] == "covered"
    [said] = lost()  # no wake came: the event path lost it
    assert f"repos={world.repo(FREE).id}:" in said
    assert FREE not in said
    assert lost() == []
    world.writer.execute("UPDATE hub.covered_repo SET state = 'retired' WHERE full_name = %s", (FREE,))
    created.wake()  # as `wake_kept` after the request's commit
    assert (lost(), lost()) == ([], [])
    assert world.states()[FREE] == "covered"


def test_a_wake_on_its_way_while_a_timed_pass_brings_the_repository_back_is_no_lost_event(
    scene: Scene, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #5013 (to-do 01a2d0af-836a-7d0b-83d3-567503daea0f): the request commits its registration and wakes
    the job afterwards (`wake_kept`). A timed pass between the two saw the committed row, brought its repository back
    and logged a lost event at once, although the wake came a moment later. The judgement waits for the next pass, and
    a wake by then means that nothing was lost. Red before: the line of the timed pass."""
    world = scene.world
    closed(scene, 21)
    caplog.clear()
    assert kept_by_a_request(world, 23)  # committed; the request's thread has not woken the job yet
    take(world)  # the timed pass in between
    assert world.states()[FREE] == "covered"
    created.wake_kept()  # the request's wake, after the revival
    take(world)
    take(world)
    assert created.LOST_METRIC not in caplog.text


def test_a_pull_request_asked_for_lately_brings_nothing_back_until_the_minute_job_covers_its_repository(
    scene: Scene,
) -> None:
    """Review 1 of #5013 (to-do 01a2d01a-4bdd-7f4c-aadc-15855052feca): a row GitHub was asked for within
    `AGAIN_SECONDS` before the request made it due looks like a read the reader put off itself, so the job
    `pulls.covered_created` brings its repository back no more (`REVIVED`). The job `pulls.covered_repos` covers it
    again with its next pass, as every retired repository an installation reaches with an open pull request the
    platform created (`repos._state`)."""
    world = scene.world
    read_before_and_not_the_platforms(scene, 23)
    world.writer.execute("UPDATE hub.covered_pull SET asked_at = %s WHERE number = 23", (world.clock(),))
    world.clock.advance(created.AGAIN_SECONDS - 1)  # the request comes within the time of the reader's own next try
    assert kept_by_a_request(world, 23)
    assert (world.states()[FREE], world.pull(23, "platform, due_at")) == ("retired", (True, world.clock()))
    for _pass in range(2):
        take(world)
        assert world.states()[FREE] == "retired"
    world.clock.advance(60)
    world.reach(NAME, QUIET, FREE)  # the installation's list, asked for after the repository was retired
    world.pass_()
    assert world.states()[FREE] == "covered"


# --- why the row is not GitHub's present answer, after the first turn of its repository


def test_a_failed_read_of_one_pull_request_is_its_reason(scene: Scene) -> None:
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    scene.run(5)
    broken_reads(scene, 21)
    scene.run(300)
    assert scene.failure(FREE) == ("covered", None, None)
    assert reason(world, 21) is None  # a read that may still run
    world.clock.advance(created.READING_SECONDS + 1)
    assert reason(world, 21) == "read_failed"
    assert world.pull(21, "state, merge_ready") == ("open", False)
    scene.reader.app = scene.app(scene.github.transport())
    scene.run(300)
    assert world.pull(21, STATE) == READY
    assert reason(world, 21) is None


@pytest.mark.parametrize(("name", "number"), [(FREE, 21), (NAME, 11)], ids=["without a webhook", "with a webhook"])
def test_a_hold_of_the_budget_after_the_first_turn_is_its_reason(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, name: str, number: int
) -> None:
    world, held = scene.world, [False]
    monkeypatch.setattr(reader.Budget, "admits", lambda self, repo, now: not (held[0] and repo == name))
    made(world, name, number, "b")
    take(world)
    scene.run(5)
    assert reason(world, number) is None
    held[0] = True
    store.mark(world.writer, world.repo(name), [number], world.clock())
    scene.run(store.READ_SECONDS)
    assert (of(scene, name), reason(world, number)) == ([], None)  # due, and not late yet
    world.clock.advance(store.READ_SECONDS + 1)
    assert reason(world, number) == "read_throttled"
    assert dict(world.countable())[NAME]  # a hold takes no count away
    held[0] = False
    scene.run()
    assert of(scene, name) == [("pull", number)]
    assert reason(world, number) is None


# --- the end


def test_a_link_that_goes_on_keeps_the_pull_request(scene: Scene) -> None:
    """Two links of one pull request: the end of one neither leaves it out nor ends it."""
    world = scene.world
    for name, number, first, second in ((FREE, 21, "b", "c"), (NONE, 31, "d", "e")):
        made(world, name, number, first)
        world.linked(name, number, world.task(number), second)
        outcome(world, first, "closed")
    assert take(world) == 2
    assert kept(world) == [21, 31]
    assert world.pull(31, "state") == ("open",)
    outcome(world, "e", "merged")
    take(world)
    assert world.pull(31, "state") == ("merged",)
    assert world.pull(21, "state") == ("open",)


@pytest.mark.parametrize("merged", [True, False])
def test_its_merge_and_its_close_are_stored(scene: Scene, merged: bool) -> None:
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    scene.run(5)
    pull = scene.github.repos[FREE].pulls[21]
    pull.state, pull.merged = ("MERGED", True) if merged else ("CLOSED", False)
    pull.closed_at = pull.updated = "2026-11-21T12:04:00Z"
    pull.merged_at = pull.closed_at if merged else None
    scene.run(300)
    assert world.pull(21, "state, merge_ready, due_at") == ("merged" if merged else "closed", False, None)
    assert world.pull(21, "merged_at IS NOT NULL, closed_at IS NOT NULL") == (merged, True)
    # nothing is left to read there, and nothing takes it in again, also after a restart
    created.STATE.walks = created._State().walks
    assert take(world) == 0
    assert world.states()[FREE] == "retired"
    world.pass_(60)
    scene.run(1800)  # a closed one is looked at again, a merged one never opens again
    assert (world.states()[FREE], of(scene, FREE)) == ("retired", [] if merged else [("pull", 21)])
    # a further one the platform creates there begins it anew
    made(world, FREE, 22, "c")
    assert take(world) == 1
    scene.run(5)
    assert of(scene, FREE) == [("pull", 22)]


# --- opened again without an event


def closed(scene: Scene, *numbers: int) -> None:
    """The platform created these pull requests of `FREE`, and the reader found each closed: the repository is
    retired."""
    for number, tag in zip(numbers, "bcd", strict=False):
        made(scene.world, FREE, number, tag)
    take(scene.world)
    scene.run(5)
    for number in numbers:
        pull = scene.github.repos[FREE].pulls[number]
        pull.state, pull.closed_at, pull.updated = "CLOSED", "2026-11-21T12:04:00Z", "2026-11-21T12:04:00Z"
    scene.run(300)
    take(scene.world)
    assert scene.world.states()[FREE] == "retired"


def test_one_that_is_opened_again_is_found_after_its_repository_was_retired(scene: Scene) -> None:
    world = scene.world
    closed(scene, 21)
    pull = scene.github.repos[FREE].pulls[21]
    pull.state, pull.closed_at, pull.updated = "OPEN", None, "2026-11-21T12:20:00Z"
    scene.run(created.REOPENED_SECONDS - 1)
    assert (of(scene, FREE), kept(world)) == ([], [21])
    scene.run(1)
    assert of(scene, FREE) == [("pull", 21)]
    assert (world.states()[FREE], world.pull(21, "state, closed_at")) == ("covered", ("open", None))
    assert [name for name, _repo, _only in created.repositories(world.writer, UUID(ORG))] == [FREE]
    # from here on it is read in the lanes as every other one
    take(world)
    world.pass_(60)
    scene.run()
    assert of(scene, FREE) == [("pull", 21)]
    assert (world.states()[FREE], world.pull(21, STATE), reason(world, 21)) == ("covered", READY, None)


def test_closed_ones_are_asked_for_one_a_pass_and_only_for_a_week(scene: Scene) -> None:
    world = scene.world
    closed(scene, 21, 22)
    asked = []
    for seconds in (created.REOPENED_SECONDS, 5, 5):
        scene.run(seconds)
        asked.append(len(of(scene, FREE)))
    assert asked == [1, 1, 0]
    assert world.states()[FREE] == "retired"
    # a failed read moves only the time it was asked, and is asked again only at the next turn
    rows = "SELECT to_jsonb(p) - 'asked_at', p.asked_at FROM hub.covered_pull p WHERE p.platform ORDER BY p.id"
    before = world.writer.execute(rows).fetchall()
    broken_reads(scene, 21, 22)
    scene.run(created.REOPENED_SECONDS)
    scene.run(5)
    after = world.writer.execute(rows).fetchall()
    assert [row[0] for row in after] == [row[0] for row in before]
    assert all(new[1] > old[1] for new, old in zip(after, before, strict=True))
    assert scene.failure(FREE) == ("retired", None, None)
    scene.reader.app = scene.app(scene.github.transport())
    scene.run(5)
    assert of(scene, FREE) == []
    ended = world.clock() + timedelta(seconds=created.REOPENED_SECONDS) - created.REOPENED_WINDOW
    world.writer.execute("UPDATE hub.covered_pull SET closed_at = %s WHERE platform", (ended,))
    scene.run(created.REOPENED_SECONDS)
    assert of(scene, FREE) == []


@pytest.mark.parametrize("held", ["points", "webhook", "core"])
def test_closed_ones_wait_for_points_and_for_no_event(scene: Scene, held: str) -> None:
    """Not below the floor of the budget, not where the owner's webhook tells of a reopening, not in a core one."""
    closed(scene, 21)
    if held == "points":
        scene.github.remaining = reader.FLOOR - 1
    elif held == "webhook":
        scene.world.hook("third-org")
    else:
        scene.world.core(FREE)
    scene.run(created.REOPENED_SECONDS)
    assert of(scene, FREE) == []


def test_one_that_is_open_again_before_github_is_asked_keeps_the_read_that_is_due(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #4657 (to-do 01a2ce21-6761-712b-894c-6383170a1dd7): the pass chose a closed pull request, and another
    writer stored it as open, due at once, before the pass read its turn. That read was the claim of an open row,
    which puts the next read off by `store.CLAIM_SECONDS`. The turn of an ended row is read without a write now, and an
    open row is left alone. Red before: the read that was due waited 300 seconds, and GitHub was asked here as well."""
    world = scene.world
    closed(scene, 21)
    turn_of = store.claim_ended
    seen: list[Any] = []

    def opened_first(connection: Any, repo: store.Repo, number: int, now: Any) -> Any:
        again = "UPDATE hub.covered_pull SET state = 'open', closed_at = NULL, due_at = %s WHERE number = %s"
        world.writer.execute(again, (now, number))  # committed by another connection before the turn is read
        seen.append(turn_of(connection, repo, number, now))
        return seen[-1]

    monkeypatch.setattr(store, "claim_ended", opened_first)
    scene.run(created.REOPENED_SECONDS)
    assert seen == [None]
    assert of(scene, FREE) == []
    assert world.pull(21, "state, due_at") == ("open", world.clock())
    # one that is still ended has its turn read, and nothing of the row changes with it
    kept = "SELECT to_jsonb(p) FROM hub.covered_pull p WHERE p.number = 21"
    world.writer.execute("UPDATE hub.covered_pull SET state = 'closed', due_at = NULL WHERE number = 21")
    (row,) = world.one(kept)
    ident, github_id = world.one("SELECT id, github_id FROM hub.covered_repo WHERE full_name = %s", FREE)
    with world.writer.transaction():
        claim = turn_of(world.writer, store.Repo(ident, UUID(ORG), FREE, None), 21, world.clock())
    assert claim == store.Claim(world.clock(), row["generation"], github_id)
    assert world.one(kept) == (row,)


# --- the ones from before


def test_the_pull_requests_from_before_are_taken_in_batch_by_batch(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(created, "BATCH", 2)
    monkeypatch.setattr(created, "BATCHES", 1)
    world = scene.world
    world.core(HOME)
    roles = ("created", "adopted", "pushed", *["created"] * 4)
    for number, (tag, role) in enumerate(zip("bcdefgh", roles, strict=True), start=41):
        made(world, HOME if number == 44 else FREE, number, tag, role=role)
        world.clock.advance(1)
    # number 45 ended by its link and 46 by the hub's own read, and a member named 47, which proves no creation
    said, named, now = "UPDATE hub.pr_link SET outcome = 'closed'", "UPDATE hub.pr_link_pull", world.clock()
    world.writer.execute(said + ", outcome_at = %s, outcome_seen_at = %s WHERE tag LIKE 'f%%'", (now, now))
    world.writer.execute(named + " SET state = 'merged', github_at = %s, read_at = %s WHERE number = 46", (now, now))
    world.writer.execute(named + " SET source = 'member', named_by = %s WHERE number = 47", (uuid4(),))
    passes = [take(world) for _pass in range(5)]
    assert (passes[0], sum(passes)) == (2, 2)
    assert kept(world) == [41, 42]
    created.STATE.walks = created._State().walks  # another process walks over all of them again
    assert sum(take(world) for _pass in range(5)) == 0


def test_a_registration_that_commits_late_is_found(scene: Scene) -> None:
    world = scene.world
    assert take(world) == 0
    made(world, FREE, 21, "b")  # begun now, committed after a later pass
    world.clock.advance(created.OVERLAP.total_seconds() - 1)
    assert take(world) == 1


def test_a_renamed_repository_keeps_its_pull_request_once(scene: Scene) -> None:
    world, new = scene.world, "third-org/renamed"
    world.facts = {FREE: fact(github_id=91)}
    made(world, FREE, 21, "b")
    take(world)
    world.pass_(60)
    world.clock.advance(60)
    world.facts = {new: fact(github_id=91)}
    world.reach(NAME, QUIET, new)
    world.pass_()
    where = "SELECT c.full_name FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.number = 21"
    assert world.one(where) == (new,)
    assert (world.states()[FREE], world.states()[new]) == ("retired", "covered")
    created.STATE.walks = created._State().walks  # its registration still says the old name
    assert take(world) == 0
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE number = 21") == (1,)
    assert world.one("SELECT only_created FROM hub.covered_repo WHERE full_name = %s", new) == (True,)
    # one registered under both names is one pull request, also in the same batch
    row = made(world, FREE, 22, "c")
    world.linked(new, 22, world.task(2022), "d")
    world.writer.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT %s, wg_id, epoch, %s, task_id, session_id, 'adopted', sealed, at, created_at FROM hub.pr_involvement"
        " WHERE id = %s",
        (uuid4(), "d" * 42 + "A", row),
    )
    assert take(world) == 1
    assert kept(world) == [21, 22]
    assert world.one(where.replace("21", "22")) == (new,)


def test_the_new_row_of_a_renamed_repository_without_a_webhook_is_never_one_the_hub_reads_in_full(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5565 (to-do 01a2d43f-cc85-7ccf-a7eb-a375a62ee840): the pass adds the row of a new name in a
    transaction of its own (`repos.add`) and let `only_created` follow the webhooks only in the next one
    (`repos.settle`, `created.FLAG`). Between the two, a minute where the second one failed, the row of a renamed
    repository no owner webhook covers was `covered` with every pull request to read. The row is added with its
    `only_created` (`repos._WRITTEN`). Here the second transaction fails, and the committed row is looked at. Red
    before: `only_created` false."""
    world, new = scene.world, "third-org/renamed"
    world.facts = {FREE: fact(github_id=91)}
    made(world, FREE, 21, "b")
    take(world)
    world.pass_(60)
    world.clock.advance(60)
    world.facts = {new: fact(github_id=91)}
    world.reach(NAME, QUIET, new)
    settle = repos.settle

    def failing(*_given: Any) -> int:
        raise RuntimeError("the transaction after the one that added the row fails")

    monkeypatch.setattr(repos, "settle", failing)
    with pytest.raises(RuntimeError):
        world.pass_()
    row = "SELECT state, only_created FROM hub.covered_repo WHERE full_name = %s"
    assert world.one(row, new) == ("covered", True)  # what a reader finds between the two transactions
    monkeypatch.setattr(repos, "settle", settle)
    world.pass_()
    assert world.one(row, new) == ("covered", True)
    where = "SELECT c.full_name FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.number = 21"
    assert world.one(where) == (new,)
    # and the row of a new repository an owner webhook covers is one the hub reads in full from the start
    world.reach(NAME, QUIET, new, NEW)
    monkeypatch.setattr(repos, "settle", failing)
    with pytest.raises(RuntimeError):
        world.pass_(60)
    assert world.one(row, NEW) == ("covered", False)


def test_the_new_row_of_a_renamed_repository_is_not_retired_before_its_pull_requests_moved(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #5565 (to-do 01a2d46e-98cb-7dc3-bc5e-91a1c84b876f): the pass adds the row of the new name of a
    renamed repository in a transaction of its own (`repos.add`), `covered` and with `only_created`, and moves the
    pull requests to it in the next one (`repos.settle`, `created.settle_moved`). Between the two the row has no pull
    request yet, and a pass of the job `pulls.covered_created` retired it as a repository whose last pull request the
    platform created ended (`created.RETIRED`), for a minute where the second transaction failed. `RETIRED` leaves a
    row alone while another row of the same repository, by GitHub's ID, holds such an open pull request. Here the
    second transaction fails, and a pass of that job runs between it and the next pass. Red before: `retired`."""
    world, new = scene.world, "third-org/renamed"
    world.facts = {FREE: fact(github_id=91)}
    made(world, FREE, 21, "b")
    take(world)
    world.pass_(60)
    world.clock.advance(60)
    world.facts = {new: fact(github_id=91)}
    world.reach(NAME, QUIET, new)
    settle = repos.settle

    def failing(*_given: Any) -> int:
        raise RuntimeError("the transaction after the one that added the row fails")

    monkeypatch.setattr(repos, "settle", failing)
    with pytest.raises(RuntimeError):
        world.pass_()
    row = "SELECT state, only_created FROM hub.covered_repo WHERE full_name = %s"
    where = "SELECT c.full_name FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id WHERE p.number = 21"
    assert (world.one(row, new), world.one(where)) == (("covered", True), (FREE,))  # added, and nothing moved yet
    assert take(world) == 0  # a pass of the other job between the two transactions
    assert world.one(row, new) == ("covered", True)
    assert world.pull(21, "state, platform") == ("open", True)
    monkeypatch.setattr(repos, "settle", settle)
    world.pass_()
    assert world.one(where) == (new,)
    assert (world.states()[FREE], world.states()[new]) == ("retired", "covered")
    # once its last pull request the platform created has ended, the repository is retired as every other one
    take(world)
    assert world.states()[new] == "covered"
    ended = "UPDATE hub.covered_pull SET state = 'closed', closed_at = %s WHERE number = 21"
    world.writer.execute(ended, (world.clock(),))
    take(world)
    assert world.states()[new] == "retired"


def test_a_delivery_before_the_rename_is_settled_keeps_its_row(scene: Scene) -> None:
    """The webhook stored the pull request under the new name already: that row is the platform's from then on."""
    world, new = scene.world, "third-org/renamed"
    world.hook("third-org")
    world.facts = {FREE: fact(github_id=91)}
    made(world, FREE, 21, "b")
    take(world)
    world.pass_(60)
    repo, now = uuid4(), world.clock()
    world.writer.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, state, due_at, first_seen_at)"
        " VALUES (%s, %s, %s, 'covered', %s, %s)",
        (repo, ORG, new, now, now),
    )
    world.writer.execute(
        "INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, changed_at) SELECT %s, org_id, %s, number, 'Delivered', author, draft, state, base,"
        " head, %s, created_at, %s, %s FROM hub.covered_pull WHERE number = 21",
        (uuid4(), repo, HEAD, now, now),
    )
    world.clock.advance(60)
    world.facts = {new: fact(github_id=91)}
    world.reach(NAME, QUIET, new)
    world.pass_()
    rows = "SELECT c.full_name, p.title, p.head_sha FROM hub.covered_pull p JOIN hub.covered_repo c ON c.id = p.repo_id"
    ours = [(new, "Delivered", HEAD)]
    assert world.writer.execute(rows + " WHERE p.platform").fetchall() == ours
    assert (world.states()[FREE], world.states()[new]) == ("retired", "covered")
    # the webhook ends: the pull request stays
    world.retire_hook("third-org")
    world.pass_(60)
    assert world.states()[new] == "covered"
    assert world.one("SELECT only_created FROM hub.covered_repo WHERE full_name = %s", new) == (True,)
    assert [name for name, _repo, _only in created.repositories(world.writer, UUID(ORG))] == [new]
    created.STATE.walks = created._State().walks
    assert take(world) == 0
    assert world.writer.execute(rows + " WHERE p.platform").fetchall() == ours


# --- the bounds of a pass


def test_a_pass_reads_no_more_of_them_than_of_the_others(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (reader.DUE_MAX, reader.NEW_MAX) == (30, 30)
    monkeypatch.setattr(reader, "DUE_MAX", 2)
    world = scene.world
    scene.github.repos[FREE].pulls[23] = ready(23)
    for number, tag in ((21, "b"), (22, "c"), (23, "d")):
        made(world, FREE, number, tag)
    assert take(world) == 3
    scene.run(5)
    assert len(of(scene, FREE)) == 2
    scene.run(5)
    assert len(of(scene, FREE)) == 1
    scene.run(5)
    assert scene.asked() == []
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE platform AND merge_ready") == (3,)


def test_the_budget_holds_them_and_they_hold_no_other_installation(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, held = scene.world, [True]
    monkeypatch.setattr(reader.Budget, "admits", lambda self, repo, now: not (held[0] and repo == FREE))
    made(world, FREE, 21, "b")
    take(world)
    scene.run(300)
    assert of(scene, FREE) == []
    assert ("reconcile", None) in of(scene, NAME)
    assert reason(world, 21) == "read_throttled"
    assert world.pull(21, "state, merge_ready") == ("open", False)
    held[0] = False
    scene.run(5)
    assert of(scene, FREE) == [("pull", 21)]
    assert reason(world, 21) is None


def test_an_answer_that_became_too_old_is_not_ready(scene: Scene) -> None:
    """While the reader waits for the budget or does not run, the stored state says nothing of the present one."""
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    scene.run(5)
    world.clock.advance(created.STALE_SECONDS)
    take(world)
    assert world.pull(21, "merge_ready") == (True,)
    world.clock.advance(1)
    take(world)
    assert world.pull(21, "state, mergeable, mergeable_current, merge_ready") == ("open", "clean", False, False)


def test_a_repository_that_becomes_a_core_one_leaves_these_rows(scene: Scene) -> None:
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    world.core(FREE)
    world.pass_(60)
    assert world.states()[FREE] == "retired"
    assert created.repositories(world.writer, UUID(ORG)) == []
    created.STATE.walks = created._State().walks
    assert take(world) == 0


# --- the event path


def test_the_registration_begins_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[Any] = []
    monkeypatch.setattr(created, "wake_job", woken.append)
    created.wake()
    assert woken == [created.JOB]


def test_an_outcome_a_job_books_begins_a_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both jobs that store the outcome of a link; the device's report has its test beside the states of the links."""
    woken: list[Any] = []
    booked: list[bool] = [False]
    monkeypatch.setattr(created, "wake_job", woken.append)
    monkeypatch.setattr(context_jobs, "transaction", lambda _pool: nullcontext())
    monkeypatch.setattr(watch, "reader_ended", lambda _connection, now: [])
    monkeypatch.setattr(completion, "watched_outcomes", lambda _connection: ["link"])
    monkeypatch.setattr(completion, "settle_watched", lambda *_given: "booked" if booked[0] else None)
    monkeypatch.setattr(hub_booking, "book", lambda *_given, over: booked[0])
    context = SimpleNamespace(pool=None, clock=lambda: FIXED_NOW)
    connection: Any = SimpleNamespace(transaction=nullcontext)
    decisions: list[Any] = [SimpleNamespace(book=("key", "outcome"), over=None)]
    for wakes in (0, 1):
        booked[0] = bool(wakes)
        context_jobs.pr_watch_outcomes(context)
        assert woken == [created.JOB] * wakes
        woken.clear()
        hub_outcomes._book(connection, decisions, FIXED_NOW, hub_outcomes.Pass())
        assert woken == [created.JOB] * wakes
        woken.clear()


def test_a_new_one_begins_a_pass_of_the_reader(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[Any] = []
    monkeypatch.setattr(created, "wake_job", woken.append)
    made(scene.world, FREE, 21, "b")
    assert (take(scene.world), woken) == (1, [created.READ_JOB])
    assert (take(scene.world), woken) == (0, [created.READ_JOB])


def test_a_timed_pass_logs_what_no_wake_announced(scene: Scene, caplog: pytest.LogCaptureFixture) -> None:
    world = scene.world

    def lost() -> list[str]:
        """One pass, and the pull requests it logged as lost: those the pass before found without a wake."""
        take(world)
        said = [record.getMessage() for record in caplog.records if created.LOST_METRIC in record.getMessage()]
        caplog.clear()
        return said

    def named(number: int) -> str:
        return f"pulls={world.pull(number, 'id')[0]}:"

    made(world, NONE, 31, "b")
    assert lost() == []  # from before the start of this process
    made(world, NONE, 32, "c")
    created.wake()
    assert lost() == []
    made(world, NONE, 33, "d")
    assert lost() == []  # the timed pass takes it in, and its wake may be on its way
    [said] = lost()  # none came by the next pass
    assert named(33) in said
    outcome(world, "b", "merged")
    created.wake()
    assert lost() == []
    outcome(world, "c", "closed")
    assert lost() == []
    [said] = lost()
    assert named(32) in said
    assert lost() == []
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE state = 'open' AND platform") == (1,)
    # the wake of a registration that follows its commit: the timed pass in between lost nothing
    made(world, NONE, 34, "e")
    assert lost() == []
    created.wake()
    assert (lost(), lost()) == ([], [])
    assert world.pull(34, "platform") == (True,)


@pytest.mark.parametrize("woken", [False, True])
def test_what_a_pass_committed_before_it_failed_is_judged_by_the_next_one(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, woken: bool
) -> None:
    """Review 2 of #5261 (to-do 01a2d377-82ea-7916-96c6-8f891cd4920d): a pass is several transactions. A timed pass
    took a pull request in and ended another one, both committed, and the transaction after them failed, so the pass
    ended before it kept what it had found. The pass that tried again found neither: the walk stood behind the first,
    and the second was open no more. What a pass committed is kept whatever ends the pass, and the next one logs it
    once, unless a wake came by then. Red before: no line."""
    world, asked = scene.world, created.revived_by

    def lost() -> list[str]:
        take(world)
        said = [record.getMessage() for record in caplog.records if created.LOST_METRIC in record.getMessage()]
        caplog.clear()
        return said

    def failing(*_given: Any) -> Any:
        raise RuntimeError("the transaction after the ends failed")

    made(world, NONE, 31, "b")
    assert lost() == []  # from before the start of this process
    made(world, NONE, 33, "d")
    outcome(world, "b", "merged")
    monkeypatch.setattr(created, "revived_by", failing)
    with pytest.raises(RuntimeError):
        take(world)  # a timed pass: it takes 33 in and ends 31, and fails after both commits
    monkeypatch.setattr(created, "revived_by", asked)
    assert (world.pull(31, "state"), world.pull(33, "platform")) == (("merged",), (True,))
    if woken:
        created.wake()  # the wake of those commits was on its way
        assert (lost(), lost()) == ([], [])
        return
    [said] = lost()  # the pass that tries again finds neither any more and says what the failed one committed
    assert str(world.pull(31, "id")[0]) in said
    assert str(world.pull(33, "id")[0]) in said
    assert (lost(), lost()) == ([], [])


def test_a_failed_pass_a_wake_announced_leaves_the_pass_that_tries_again_announced(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The other side of the same change: a pass a wake began fails before it took the registration in. The timed pass
    that tries again takes it in, and that is no loss of the event path: the failed pass is not taken as begun, so the
    wake still announces the next one."""
    world, step = scene.world, created._step
    made(world, NONE, 31, "b")
    take(world)  # from before the start of this process
    made(world, NONE, 33, "d")
    created.wake()

    def failing(*_given: Any) -> Any:
        raise RuntimeError("the first transaction failed")

    monkeypatch.setattr(created, "_step", failing)
    with pytest.raises(RuntimeError):
        take(world)
    monkeypatch.setattr(created, "_step", step)
    assert [take(world), take(world), take(world)] == [1, 0, 0]
    assert created.LOST_METRIC not in caplog.text


class Between:
    """A connection that lets `then` run once, right after the statement `after` was answered: what another connection
    commits between two statements of one transaction."""

    def __init__(self, connection: Any, after: str, then: Any) -> None:
        self.connection, self.after, self.then, self.ran = connection, after, then, False

    def execute(self, query: Any, params: Any = None) -> Any:
        found = self.connection.execute(query, params)
        if query is not self.after:
            return found
        rows = found.fetchall()
        self.then()
        self.ran = True
        return SimpleNamespace(fetchall=lambda: rows)


@pytest.mark.parametrize("by_request", [False, True])
@pytest.mark.parametrize(("later", "written"), [(0, False), (1, False), (2, True)])
def test_a_name_given_away_between_the_look_and_the_write_keeps_no_registration_of_the_repository_before(
    scene: Scene, by_request: bool, later: int, written: bool
) -> None:
    """Review 2 of #4914 (to-do 01a2d03b-ae3f-77e4-a9ee-6d5a8e39b9c2): whether a registration is taken in is read
    without a lock (`created.KNOWN`). Between that read and the write of the row, the job `pulls.covered_repos` learned
    on a connection of its own that another repository has the name, and ended the pull requests held under it. The
    write then made the pull request of that number one the platform created, in the repository that has the name
    now, from a registration judged as one of the repository before. The write is bound to the repository the read
    answered of (`created.KEEP_PULL`), for the job's walk and for a request alike, and the request holds no row of a
    repository for it.

    `later`: the seconds from the start to the registration; the name is given away one second after the start. A
    registration from before that, and one of the very instant, which no comparison of the times tells from either
    repository, write nothing. Red before: `platform` on the row. One that is newer than the time the name was taken is
    of the repository that has the name and is written, as before."""
    world = scene.world
    number = 12 if by_request else 11  # the request adds a row; the walk finds the row a read wrote
    start = world.clock()
    registered = start + timedelta(seconds=later)
    with world.pool.connection() as own, own.transaction():
        between = Between(own, created.KNOWN, lambda: taken(scene))
        if by_request:
            own.execute("SET LOCAL lock_timeout = '2s'")
            done = created.keep(between, UUID(ORG), (NAME, number), HEAD, now=registered, home=ORG)
        else:
            found = [(UUID(ORG), NAME, number, registered, registered)]
            done = bool(created._take(between, found, registered, ORG))
    assert between.ran
    kept_now = "SELECT github_id, name_taken_at FROM hub.covered_repo WHERE full_name = %s"
    assert world.one(kept_now, NAME) == (75, start + timedelta(seconds=1))
    assert done is written
    assert world.one("SELECT count(*) FROM hub.covered_pull WHERE number = %s AND platform", number) == (int(written),)


def test_a_wake_while_a_pass_runs_counts_for_it_and_for_the_next(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    world, step = scene.world, created._step
    take(world)

    def overtaken(*given: Any) -> Any:
        created.wake()
        return step(*given)

    made(world, FREE, 21, "b")
    monkeypatch.setattr(created, "_step", overtaken)
    assert take(world) == 1
    monkeypatch.setattr(created, "_step", step)
    made(world, FREE, 22, "c")
    assert take(world) == 1
    assert created.LOST_METRIC not in caplog.text


def test_a_repository_the_hub_can_no_longer_read_begins_a_pass(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """An end a device reported before counts from then on."""
    world = scene.world
    made(world, FREE, 21, "b")
    take(world)
    scene.run(5)
    woken: list[Any] = []
    monkeypatch.setattr(created, "wake_job", woken.append)
    scene.github.errors[FREE] = "FORBIDDEN"
    scene.run(300)
    assert woken == [created.JOB]
    world.reach(NAME, QUIET)
    world.pass_(60)
    assert world.states()[FREE] == "not_installed"
    assert woken == [created.JOB] * 2
