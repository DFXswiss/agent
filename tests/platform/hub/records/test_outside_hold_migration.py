"""MIG-01 for migration 20270101014500_pull_record_pull_by_person: the hold of a build that
20261231183000_pull_record_pull_hold cleared comes back with its reason and time, although the pull request is not ready
and gets no new build, whether that migration runs in the same deployment or ran in an earlier one (Review 2 of #4788);
a row that was never held stays without a hold. And for migration 20270101062000_pull_record_pull_judged_again: who can
merge a hold from before `by_person` is judged again (Review 2 of #4956)."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from agent_hub.records import outside_follow
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
CLEARS = "20261231183000_pull_record_pull_hold.sql"
RESTORES = "20270101014500_pull_record_pull_by_person.sql"
JUDGES_AGAIN = "20270101062000_pull_record_pull_judged_again.sql"
BUILT = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
ORG, WG, TASK = uuid7(), uuid7(), uuid7()
HEAD = "d" * 40
TASK_ROW = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
    " VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s)"
)
ROW = (
    "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
    " updated_at, state, facts, read_at, merge_head, merge_base, merge_facts, merge_failure, merge_built_at)"
    " VALUES (%(id)s, %(org)s, %(wg)s, 'example-org/other', %(number)s, %(head)s, %(task)s, %(at)s, %(at)s, %(at)s,"
    " 'open', jsonb_build_object('draft', false, 'base_ref', 'develop', 'head_sha', %(head)s::text, 'checks',"
    " 'pending'), %(at)s, %(built)s, %(base)s, %(facts)s::jsonb, %(failure)s, %(built_at)s)"
)


def _until(hub_db: HubDatabase, tmp_path: Path, last: str, *, including: bool) -> None:
    """The schema of the hub before the migration `last`, or with it (`including`)."""
    folder = tmp_path / f"until-{including}"
    folder.mkdir()
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < last or (including and path.name == last)]
    for path in files:
        shutil.copy(path, folder / path.name)
    _message, code = run_migrate(hub_db.migrate_env(), directory=folder)
    assert code == 0


def _audited(connection: Any, pull: UUID, number: int, reason: str, at: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=at,
            actor_kind="hub",
            action="pr.merge_held",
            result="ok",
            org_id=ORG,
            wg_id=WG,
            task_id=TASK,
            target_kind="pull_record_pull",
            target_id=str(pull),
            detail={"number": number, "reason": reason, "merged_by": "person"},
        ),
    )


def _seeded(hub_db: HubDatabase) -> tuple[UUID, UUID]:
    """A pull request held for its rules documents, whose checks run again, with an older hold and a later refused Ready
    in its audit, and one without any build."""
    held, never = uuid7(), uuid7()
    row = {"org": ORG, "wg": WG, "task": TASK, "head": HEAD, "at": BUILT}
    build = {"built": HEAD, "base": "develop", "facts": "{}", "failure": "held:rules_release", "built_at": BUILT}
    none = dict.fromkeys(build)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(TASK_ROW, (TASK, ORG, WG, uuid7(), BUILT, BUILT, BUILT))
        writer.execute(ROW, {**row, **build, "id": held, "number": 3})
        writer.execute(ROW, {**row, **none, "id": never, "number": 4})
        for reason, at in (
            ("pr_text", BUILT - timedelta(hours=1)),
            ("rules_release", BUILT),
            ("ready_refused:github_403", BUILT + timedelta(hours=1)),
        ):
            with writer.transaction():
                _audited(writer, held, 3, reason, at)
    return held, never


@pytest.mark.parametrize("apart", [False, True], ids=["one deployment", "two deployments"])
def test_the_hold_an_earlier_migration_cleared_comes_back(hub_db: HubDatabase, tmp_path: Path, apart: bool) -> None:
    _until(hub_db, tmp_path, CLEARS, including=False)
    held, never = _seeded(hub_db)
    shows = "SELECT hold, hold_at, hold_by, merge_failure, by_person, updated_at > merge_built_at"
    if apart:
        _until(hub_db, tmp_path, CLEARS, including=True)
        with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
            cleared = writer.execute("SELECT hold FROM hub.pull_record_pull WHERE id = %s", (held,)).fetchall()
        assert cleared == [(None,)]  # what Review 2 of #4788 found
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = {
            pull: writer.execute(f"{shows} FROM hub.pull_record_pull WHERE id = %s", (pull,)).fetchall()
            for pull in (held, never)
        }
    # judged again once it is ready: it counts as changed after its build
    assert rows[held] == [("held:rules_release", BUILT, "person", "held:rules_release", False, True)]
    assert rows[never] == [(None, None, None, None, False, None)]


def test_the_restoring_migration_comes_after_the_clearing_one() -> None:
    names = [path.name for path in sorted(MIGRATIONS.glob("*.sql"))]
    assert names.index(CLEARS) < names.index(RESTORES) < names.index(JUDGES_AGAIN)


def test_the_combined_verdicts_of_earlier_holds_are_taken_back(hub_db: HubDatabase, tmp_path: Path) -> None:
    """Review 2 of #4956: a `person` written before `by_person` also said that a link was `off` or no admin's task
    created the pull request, so it stayed after both were gone. Each `person` is taken back for the hub to judge
    (`outside_merge.judge_again`); the page shows a person until then. A pull request closed at the upgrade shows its
    hold again once it is reopened with the same head, and waits for its judgement like the others."""
    _until(hub_db, tmp_path, RESTORES, including=False)
    row = {"org": ORG, "wg": WG, "task": TASK, "head": HEAD, "at": BUILT}
    build = {"built": HEAD, "base": "develop", "facts": "{}", "built_at": BUILT}
    built, hub, refused, closed = (uuid7() for _ in range(4))
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        writer.execute(TASK_ROW, (TASK, ORG, WG, uuid7(), BUILT, BUILT, BUILT))
        for number, pull in enumerate((built, hub, refused, closed), start=3):
            failure = None if pull == refused else "held:pr_text"
            writer.execute(ROW, {**row, **build, "failure": failure, "id": pull, "number": number})
        say = "UPDATE hub.pull_record_pull SET merge_by = %s WHERE id = %s"
        for pull, who in ((built, "person"), (hub, "hub"), (closed, "person")):
            writer.execute(say, (who, pull))
        writer.execute(
            "UPDATE hub.pull_record_pull SET refused_by = 'person', ready_head = head_sha, ready_at = %s,"
            " ready_operation = gen_random_uuid(), ready_outcome = 'refused:github_403',"
            " facts = facts || '{\"draft\": true}' WHERE id = %s",
            (BUILT, refused),
        )
        writer.execute("UPDATE hub.pull_record_pull SET state = 'closed' WHERE id = %s", (closed,))
    assert run_migrate(hub_db.migrate_env())[1] == 0
    shows = "SELECT hold, hold_by, merge_by, refused_by FROM hub.pull_record_pull WHERE id = %s"
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = [writer.execute(shows, (pull,)).fetchone() for pull in (built, hub, refused, closed)]
        writer.execute("UPDATE hub.pull_record_pull SET state = 'open' WHERE id = %s", (closed,))
        unjudged = f"SELECT p.id FROM hub.pull_record_pull p WHERE {outside_follow.UNJUDGED}"
        waiting = {UUID(str(pull)) for (pull,) in writer.execute(unjudged, {"org": ORG}).fetchall()}
    assert waiting == {UUID(str(pull)) for pull in (built, refused, closed)}
    assert rows == [
        ("held:pr_text", "person", None, None),
        ("held:pr_text", "hub", "hub", None),
        ("held:ready_refused", "person", None, None),
        (None, None, None, None),
    ]
