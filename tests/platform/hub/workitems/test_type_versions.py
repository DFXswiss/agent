"""U-HUB-workitems-versions (ADR-906 section 2; the version of `PUT /v1/orgs/{org}/topics/{topic}/types`): the list of
a topic's types names its version (`hub.topic_type_list`), a write names the version it replaces (`expected_version`,
the convention of the workflows and boards), another stored version is `409 version_conflict` with the stored one and
writes nothing; a write without it keeps the behaviour of before; the trigger counts every transaction that changed
the list once, also one of a writer that knows no version; of two writes of one version at once exactly one is
written; the topics of two organizations with the same ref hold two versions; and migration
`20261223132236_topic_type_list_version` counts the lists stored before it once, each organization's on its own row."""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.workitems import store
from tests.platform.hub.conftest import HubDatabase, uuid7
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import audited, own_type, refusal, topic

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "20261223132236_topic_type_list_version"
BUG, STORY, TASK = {"issue_type": "bug"}, {"issue_type": "story"}, {"issue_type": "task"}


def _put(desk: Desk, subject: str, entries: list[dict[str, Any]], version: int | None = None) -> Any:
    body: dict[str, Any] = {"types": entries}
    if version is not None:
        body["expected_version"] = version
    return desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/topics/{subject}/types", json=body)


def _read(desk: Desk, subject: str) -> dict[str, Any]:
    response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.org}/topics/{subject}/types")
    assert response.status_code == 200, response.text
    return dict(response.json()["topic"])


def _codes(found: dict[str, Any]) -> list[tuple[str, bool]]:
    return [(item["issue_type"], item["hidden"]) for item in found["types"]]


def test_a_write_names_the_version_it_replaces(desk: Desk) -> None:
    subject = topic(desk)
    assert _read(desk, subject)["version"] == 0
    # a topic without a list: 0, never another number
    assert refusal(_put(desk, subject, [BUG], 1)) == (409, "version_conflict", {"expected": 0})
    assert (_read(desk, subject)["listed"], audited(desk, "topic.types")) == (False, [])
    assert _put(desk, subject, [BUG, STORY], 0).json()["topic"]["version"] == 1
    assert _put(desk, subject, [STORY, BUG], 1).json()["topic"]["version"] == 2
    # a write over the version it read: refused with the stored one, nothing of it written or audited
    stale = _put(desk, subject, [STORY, {**BUG, "hidden": True}], 1)
    assert refusal(stale) == (409, "version_conflict", {"expected": 2})
    assert (_codes(_read(desk, subject)), _read(desk, subject)["version"]) == ([("story", False), ("bug", False)], 2)
    assert len(audited(desk, "topic.types")) == 2
    # the stored list again with its version changes nothing; the version stays
    assert _put(desk, subject, [STORY, BUG], 2).json()["topic"]["version"] == 2
    assert len(audited(desk, "topic.types")) == 2
    # a write without the version is the write of before (a page or an agent tool of before the version)
    assert _put(desk, subject, [STORY, BUG, TASK]).json()["topic"]["version"] == 3
    # an entry added, one moved and one hidden in one write count once
    kept = own_type(desk)
    entries: list[dict[str, Any]] = [TASK, {"issue_type": "custom", "type_id": kept}, {**STORY, "hidden": True}, BUG]
    assert _put(desk, subject, entries, 3).json()["topic"]["version"] == 4
    assert desk.rows(
        "SELECT version FROM hub.topic_type_list WHERE org_id = %s AND topic_id = %s", desk.org, subject
    ) == [(4,)]
    # another topic counts its own list
    other = topic(desk)
    assert _put(desk, other, [BUG], 0).json()["topic"]["version"] == 1
    assert _read(desk, subject)["version"] == 4


@pytest.mark.parametrize("version", [-1, 2**31, "1", 1.5, True, None])
def test_a_version_out_of_form_is_refused(desk: Desk, version: Any) -> None:
    """Out of the contract's form, also an explicit `null`: the field is left out for a write without the check, and
    `null` is no version (`org-topic-types-put.request.json` takes an integer when the field is there)."""
    response = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.org}/topics/{topic(desk)}/types",
        json={"types": [BUG], "expected_version": version},
        extensions={"contract": False},
    )
    assert refusal(response) == (400, "request_invalid", {"pointers": ["/expected_version"]})


def test_a_writer_that_knows_no_version_moves_it_too(desk: Desk) -> None:
    """The previous hub code during a rollout writes the rows without reading or naming a version: the trigger counts
    its transaction once however many rows it writes, so a caller holding the version from before is refused."""
    subject = topic(desk)
    assert _put(desk, subject, [BUG, STORY], 0).json()["topic"]["version"] == 1
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.topic_type SET position = 1 - position WHERE org_id = %s AND topic_id = %s", (desk.org, subject)
        )
        connection.execute(
            "UPDATE hub.topic_type SET hidden_at = now() WHERE org_id = %s AND topic_id = %s AND issue_type = 'bug'",
            (desk.org, subject),
        )
    assert _read(desk, subject)["version"] == 2
    assert refusal(_put(desk, subject, [BUG, STORY], 1)) == (409, "version_conflict", {"expected": 2})
    assert _codes(_read(desk, subject)) == [("story", False), ("bug", True)]


def _same_topic(other: Desk, ref: str) -> None:
    """The writer of `other` writes a topic with the ref of a topic of another organization: a topic ref is unique only
    within its organization (ADR-906 section 1)."""
    writer = other.scene.writer
    response = other.scene.post(writer, other.scene.org_event(writer, "topic.profile", ref=ref))
    assert response.status_code == 200, response.text


def _versions(desk: Desk, subject: str) -> dict[str, int]:
    found = desk.rows("SELECT org_id::text, version FROM hub.topic_type_list WHERE topic_id = %s", subject)
    return {org: int(version) for org, version in found}


def test_each_organization_counts_its_own_version_of_a_shared_topic_ref(desk: Desk) -> None:
    """Two organizations whose topics have the same ref hold two lists with two versions: a write of one organization's
    list never moves the other's version or entries, and a write in one organization is never accepted with the
    other's version. Each list holds its own organization's entries, the same built-in code in both (the index
    `topic_type_one` is by organization, topic and type, migration `20261223193552_topic_per_org`)."""
    subject = topic(desk)
    other = Desk.build(desk.scene.world)
    _same_topic(other, subject)
    ours, more, theirs = own_type(desk), own_type(desk), own_type(other)

    def put_other(entries: list[dict[str, Any]], version: int) -> Any:
        body = {"types": entries, "expected_version": version}
        return other.scene.admin.browser.put(f"/v1/orgs/{other.org}/topics/{subject}/types", json=body)

    def ids(found: dict[str, Any]) -> tuple[list[tuple[str, str | None, bool]], int]:
        entries = [(item["issue_type"], item["type_id"], item["hidden"]) for item in found["types"]]
        return entries, int(found["version"])

    assert _put(desk, subject, [{"issue_type": "custom", "type_id": ours}], 0).json()["topic"]["version"] == 1
    mine = [{"issue_type": "custom", "type_id": ours}, {"issue_type": "custom", "type_id": more}, BUG]
    assert _put(desk, subject, mine, 1).json()["topic"]["version"] == 2
    ours_listed = [("custom", ours, False), ("custom", more, False), ("bug", None, False)]
    # the other organization's first list through the hub, with the same built-in code under the same ref
    first = put_other([{"issue_type": "custom", "type_id": theirs}, BUG], 0)
    assert first.status_code == 200, first.text
    assert ids(first.json()["topic"]) == ([("custom", theirs, False), ("bug", None, False)], 1)
    assert _versions(desk, subject) == {desk.org: 2, other.org: 1}
    assert ids(_read(desk, subject)) == (ours_listed, 2)
    read = other.scene.reader.browser.get(f"/v1/orgs/{other.org}/topics/{subject}/types")
    assert read.status_code == 200, read.text
    assert ids(read.json()["topic"]) == ([("custom", theirs, False), ("bug", None, False)], 1)
    # a write in the other organization with our version: refused with its own stored version, nothing written
    stale = put_other([{"issue_type": "custom", "type_id": theirs}, {**BUG, "hidden": True}], 2)
    assert refusal(stale) == (409, "version_conflict", {"expected": 1})
    # a write in the other organization with its own version is written there alone
    own = put_other([{**BUG, "hidden": True}, {"issue_type": "custom", "type_id": theirs}], 1)
    assert own.status_code == 200, own.text
    assert ids(own.json()["topic"]) == ([("bug", None, True), ("custom", theirs, False)], 2)
    assert _versions(desk, subject) == {desk.org: 2, other.org: 2}
    assert ids(_read(desk, subject)) == (ours_listed, 2)
    # a writer that knows no version changes the other organization's list: only its version moves
    other.execute("UPDATE hub.topic_type SET position = 3 WHERE topic_id = %s AND org_id = %s", subject, other.org)
    assert _versions(desk, subject) == {desk.org: 2, other.org: 3}
    assert ids(_read(desk, subject)) == (ours_listed, 2)
    # two writes in each organization, no other
    assert len(audited(desk, "topic.types")) == 4


def test_a_list_at_the_highest_version(desk: Desk) -> None:
    """A list at the highest version (2,147,483,647, the CHECK of `hub.topic_type_list` and the contract's bound of
    `expected_version`) is changed no more by this hub: a PUT that would change it is `409 conflict` with the reason
    `version_exhausted` before its first row is written - with or without `expected_version` - and leaves the list, its
    version and the audit as they were; a PUT of the stored list still answers it. A writer that knows no version (the
    previous hub code) is not failed by the trigger there: its write is stored and the version stays at the highest."""
    highest = 2**31 - 1
    subject = topic(desk)
    assert _put(desk, subject, [BUG, STORY], 0).status_code == 200
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.topic_type_list SET version = %s WHERE org_id = %s AND topic_id = %s",
            (highest, desk.org, subject),
        )
    exhausted = (409, "conflict", {"reason": "version_exhausted"})
    assert refusal(_put(desk, subject, [STORY, BUG], highest)) == exhausted
    assert refusal(_put(desk, subject, [BUG, STORY, TASK])) == exhausted
    assert refusal(_put(desk, subject, [BUG, {**STORY, "hidden": True}], highest)) == exhausted
    found = _read(desk, subject)
    assert (_codes(found), found["version"]) == ([("bug", False), ("story", False)], highest)
    assert len(audited(desk, "topic.types")) == 1
    # a stale version is still the conflict it was, naming the stored one
    assert refusal(_put(desk, subject, [STORY, BUG], 1)) == (409, "version_conflict", {"expected": highest})
    # the stored list again changes nothing and answers
    same = _put(desk, subject, [BUG, STORY], highest)
    assert same.status_code == 200, same.text
    assert same.json()["topic"]["version"] == highest
    assert len(audited(desk, "topic.types")) == 1
    # the previous hub code writes the rows without a version: the trigger keeps the highest and fails no writer
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.topic_type SET position = 1 - position WHERE org_id = %s AND topic_id = %s", (desk.org, subject)
        )
    found = _read(desk, subject)
    assert (_codes(found), found["version"]) == ([("story", False), ("bug", False)], highest)


class _Interleaved:
    """A reading connection that lets `write` commit on another connection right after its first statement that reads
    the rows of `hub.topic_type`: a read that takes the list and its version in two statements answers a list with the
    version of a later one."""

    def __init__(self, connection: Any, write: Any) -> None:
        self._connection, self._write, self.done = connection, write, False

    def execute(self, query: Any, *args: Any, **kwargs: Any) -> Any:
        cursor = self._connection.execute(query, *args, **kwargs)
        if not self.done and "FROM hub.topic_type " in str(query):
            self.done = True
            self._write()
        return cursor

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


def test_a_read_answers_the_list_with_its_own_version(desk: Desk) -> None:
    """The list and its version come from one snapshot: a write committed between the read's statements is either
    wholly in the answer or wholly out of it, so a write based on the answer is refused when the list moved since."""
    subject = topic(desk)
    assert _put(desk, subject, [BUG, STORY], 0).status_code == 200

    def hide() -> None:
        with desk.hub.pool.connection() as other, other.transaction():
            other.execute(
                "UPDATE hub.topic_type SET hidden_at = now()"
                " WHERE org_id = %s AND topic_id = %s AND issue_type = 'bug'",
                (desk.org, subject),
            )

    with desk.hub.pool.connection() as connection:
        reading = _Interleaved(connection, hide)
        answer = store.get_topic_types(cast(Any, reading), UUID(desk.scene.reader.id), UUID(desk.org), UUID(subject))
    found = answer["topic"]
    assert reading.done
    assert (_codes(found), found["version"]) == ([("bug", False), ("story", False)], 1)
    # the caller saves over what it read: the hidden entry it never saw is not overwritten
    stale = _put(desk, subject, [{**STORY, "hidden": True}, BUG], found["version"])
    assert refusal(stale) == (409, "version_conflict", {"expected": 2})
    assert _codes(_read(desk, subject)) == [("bug", True), ("story", False)]


def test_two_writes_of_one_version_at_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two writes that read version 1: the first holds the organization's configuration lock and the list's rows until
    the second waits for the lock, then writes version 2; the second then finds version 2 and is refused. Exactly one
    is written; the other leaves no row, no audit row and no half of its list."""
    subject = topic(desk)
    assert _put(desk, subject, [BUG, STORY], 0).status_code == 200
    admin, org = UUID(desk.scene.admin.id), UUID(desk.org)
    entered = threading.Event()
    original = store._list_version

    def waiting() -> bool:
        found = desk.rows(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND wait_event = 'advisory'"
        )
        return bool(found[0][0])

    def version(connection: Any, owner: UUID, held: UUID) -> int:
        found = original(connection, owner, held)
        if threading.current_thread().name == "first" and not entered.is_set():
            entered.set()
            deadline = time.monotonic() + 20
            while not waiting() and time.monotonic() < deadline:
                time.sleep(0.002)
        return found

    monkeypatch.setattr(store, "_list_version", version)
    results: dict[str, Any] = {}

    def put(items: list[store.OfferedType]) -> None:
        name = threading.current_thread().name
        try:
            with transaction(desk.hub.pool) as connection:
                store.put_topic_types(
                    connection, admin, org, UUID(subject), items=items, now=desk.hub.clock(), expected_version=1
                )
            results[name] = "saved"
        except HubError as error:
            results[name] = (error.code, error.detail)

    hide = [store.OfferedType("bug", None, True), store.OfferedType("story")]
    add = [store.OfferedType("bug"), store.OfferedType("story"), store.OfferedType("task")]
    threads = [
        threading.Thread(target=put, args=(hide,), name="first"),
        threading.Thread(target=put, args=(add,), name="second"),
    ]
    threads[0].start()
    assert entered.wait(20)
    threads[1].start()
    for thread in threads:
        thread.join(60)
    assert results == {"first": "saved", "second": ("version_conflict", {"expected": 2})}
    found = _read(desk, subject)
    assert (_codes(found), found["version"]) == ([("bug", True), ("story", False)], 2)
    assert len(audited(desk, "topic.types")) == 2


def test_the_migration_counts_the_lists_stored_before_it(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    org, one, two, none = (uuid7() for _ in range(4))
    insert = (
        "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position, hidden_at)"
        " VALUES (%s, %s, %s, %s, NULL, %s, NULL)"
    )
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        for subject, codes in ((one, ("bug", "story", "task")), (two, ("epic",))):
            for position, code in enumerate(codes):
                writer.execute(insert, (uuid7(), subject, org, code, position))
        before = writer.execute("SELECT * FROM hub.topic_type ORDER BY id").fetchall()

    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)

    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        assert writer.execute("SELECT * FROM hub.topic_type ORDER BY id").fetchall() == before
        counted = writer.execute("SELECT topic_id, org_id, version FROM hub.topic_type_list").fetchall()
        assert sorted(counted) == sorted([(one, org, 1), (two, org, 1)])
        # the statements of the previous release on the new schema: each transaction counts once
        with writer.transaction():
            writer.execute(
                "UPDATE hub.topic_type SET position = position + 10 WHERE org_id = %s AND topic_id = %s", (org, one)
            )
            writer.execute(insert, (uuid7(), one, org, "epic", 20))
        writer.execute(insert, (uuid7(), none, org, "bug", 0))
        found = dict(writer.execute("SELECT topic_id, version FROM hub.topic_type_list").fetchall())
    assert found == {one: 2, two: 1, none: 1}


def test_the_migration_counts_each_organization_s_list_of_a_shared_topic_ref(
    hub_db: HubDatabase, tmp_path: Path
) -> None:
    """Two organizations whose topics have the same ref stored their lists before the migration: each gets its own
    version row, and a later write of one moves only its own. Such lists exist only under the keys by organization and
    topic of `20261223193552_topic_per_org` (which refuses to run over rows two organizations share under one ref), so
    the hub already runs that migration and this one arrives late (ADR-504 section 9), as on a hub of develop."""
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem != NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    first, second, shared = uuid7(), uuid7(), uuid7()
    insert = (
        "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position, hidden_at)"
        " VALUES (%s, %s, %s, %s, NULL, %s, NULL)"
    )
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        # the same codes under the same ref: the index `topic_type_one` is by organization, topic and type
        for org, codes in ((first, ("bug", "story")), (second, ("bug", "epic"))):
            for position, code in enumerate(codes):
                writer.execute(insert, (uuid7(), shared, org, code, position))

    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)

    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        counted = writer.execute("SELECT org_id, topic_id, version FROM hub.topic_type_list").fetchall()
        assert sorted(counted) == sorted([(first, shared, 1), (second, shared, 1)])
        writer.execute("UPDATE hub.topic_type SET position = position + 10 WHERE org_id = %s", (second,))
        found = dict(writer.execute("SELECT org_id, version FROM hub.topic_type_list").fetchall())
    assert found == {first: 1, second: 2}


def test_the_migration_counts_a_list_the_previous_writer_stores_meanwhile(hub_db: HubDatabase, tmp_path: Path) -> None:
    """A hub of the previous release stores a topic's first list while the migration runs: its transaction is still
    open when the migration starts and commits while the migration waits for the table's lock. The migration installs
    the trigger before it counts the stored lists, so the list is counted once - never left without a version row, which
    a later write's trigger would start at 1 again."""
    previous = tmp_path / "previous"
    previous.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.stem < NAME]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    org, first, stored = uuid7(), uuid7(), uuid7()
    insert = (
        "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position, hidden_at)"
        " VALUES (%s, %s, %s, %s, NULL, %s, NULL)"
    )
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(insert, (uuid7(), stored, org, "bug", 0))
    results: list[Any] = []
    migration = threading.Thread(target=lambda: results.append(run_migrate(hub_db.migrate_env())))

    def waiting() -> bool:
        with hub_db.admin() as admin:
            found = admin.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = %s AND wait_event_type = 'Lock'", (hub_db.name,)
            ).fetchone()
        return bool(found and found[0])

    # the previous writer's transaction commits at the end of the block, while the migration waits for it
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer, writer.transaction():
        writer.execute(insert, (uuid7(), first, org, "story", 0))
        migration.start()
        deadline = time.monotonic() + 30
        while not waiting() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert waiting()
    migration.join(120)
    assert results == [(f"applied {len(load_migrations())}", 0)]
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        counted = dict(writer.execute("SELECT topic_id, version FROM hub.topic_type_list").fetchall())
        assert counted == {stored: 1, first: 1}
        # the list's next write counts on from there
        writer.execute("UPDATE hub.topic_type SET hidden_at = now() WHERE org_id = %s AND topic_id = %s", (org, first))
        version = writer.execute(
            "SELECT version FROM hub.topic_type_list WHERE org_id = %s AND topic_id = %s", (org, first)
        ).fetchone()
        assert version == (2,)
