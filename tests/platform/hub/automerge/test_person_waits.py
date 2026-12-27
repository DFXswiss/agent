"""U-HUB-automerge (#3317): the wait of a pull request for a person is a row of the hub (`agent_hub.personwaits`). The
migration fills it once from the labels, so no hold is lost and none is added; a person's auto-merge setting ends it."""

from __future__ import annotations

from pathlib import Path

import pytest

import agent_hub.db
from agent_hub.automerge import store
from agent_hub.crypto.ids import uuid7
from tests.platform.hub import person_waits
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts, setting
from tests.platform.hub.automerge.test_selfmerge import switched
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.tasks.support import audit_rows

MIGRATION = Path(agent_hub.db.__file__).parent / "migrations" / "20261227120033_pull_person_wait.sql"


def seed(checkpoints: Checkpoints) -> list[tuple[str, str | None]]:
    """Run the two INSERTs of the migration on the rows of the test."""
    desk = checkpoints.outbox.desk
    statements = [part for part in MIGRATION.read_text("utf-8").split(";") if "INSERT INTO" in part]
    assert len(statements) == 2
    for statement in statements:
        desk.execute(statement[statement.index("INSERT INTO") :])
    return [
        (str(pull), login)
        for pull, login in desk.rows("SELECT pull_id::text, login FROM hub.pull_person_wait WHERE ended_at IS NULL")
    ]


@pytest.mark.parametrize(
    ("labels", "state", "login"),
    [
        (["ci", "waits-for:dev-one"], "open", "dev-one"),
        (["Waits-For: dev-one "], "open", "dev-one"),
        (["waits-for:dev-one"], "closed", "dev-one"),  # it may be opened again
        (["waits-for:dev-one"], "merged", None),
        (["waits-for: ", "bug"], "open", None),
        ([], "open", None),
    ],
)
def test_the_migration_keeps_every_hold_and_adds_none(
    checkpoints: Checkpoints, labels: list[str], state: str, login: str | None
) -> None:
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_pull SET labels = %s, state = %s WHERE number = %s", labels, state, NUMBER)
    [(pull,)] = desk.rows("SELECT id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    assert seed(checkpoints) == ([] if login is None else [(pull, login)])


@pytest.mark.parametrize(
    ("facts_kept", "state", "kept"),
    [
        ('{"waits_for": true}', "open", True),
        ('{"waits_for": true}', "closed", True),  # it may be opened again
        ('{"waits_for": true}', None, True),  # the hub never read its state
        ('{"waits_for": true}', "merged", False),
        ('{"waits_for": false}', "open", False),
        ("{}", "open", False),
        (None, None, False),
    ],
)
def test_the_migration_keeps_the_hold_of_an_outside_pull_request(
    checkpoints: Checkpoints, facts_kept: str | None, state: str | None, kept: bool
) -> None:
    """Outside the core repositories the hub kept only that the label stood there: the wait names no login."""
    switched(checkpoints, facts())
    named(checkpoints, "pull_record_pull")
    desk = checkpoints.outbox.desk
    desk.execute(
        "UPDATE hub.pull_record_pull SET facts = %s::jsonb, state = %s, read_at = CASE WHEN %s THEN now() END",
        facts_kept,
        state,
        state is not None,
    )
    [(pull,)] = desk.rows("SELECT id::text FROM hub.pull_record_pull")
    assert seed(checkpoints) == ([(pull, None)] if kept else [])


@pytest.mark.parametrize(("value", "ends"), [("on", True), ("inherit", True), ("off", False)])
def test_only_a_person_who_lets_it_merge_ends_the_wait(checkpoints: Checkpoints, value: str, ends: bool) -> None:
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    person_waits.wait(desk, number=NUMBER)
    assert setting(checkpoints, value)[0] == 200
    [(ended, by)] = desk.rows("SELECT ended_at IS NOT NULL, ended_by IS NOT NULL FROM hub.pull_person_wait")
    assert (ended, by) == (ends, ends)


def named(checkpoints: Checkpoints, table: str) -> None:
    """The link names its pull request by its naming row alone (`hub.pr_link_pull`): one of a core repository, or one
    outside them that the hub keeps in `hub.pull_record_pull`."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.pr_link_auto_merge SET repo_id = NULL, number = NULL")
    if table == "core_pull":
        [(repo,)] = desk.rows(
            "SELECT r.full_name FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE p.number = %s",
            NUMBER,
        )
    else:
        repo = "example-org/outside"
        desk.execute(
            "INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at,"
            " updated_at) SELECT %s, %s, l.wg_id, %s, %s, %s, l.task_id, now(), now(), now() FROM hub.pr_link l"
            " WHERE l.tag = %s",
            uuid7(),
            desk.org,
            repo,
            NUMBER,
            "a" * 40,
            TAG,
        )
    desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, 'device', now()) ON CONFLICT (wg_id, epoch, tag)"
        " DO UPDATE SET repo = EXCLUDED.repo, number = EXCLUDED.number",
        desk.wg,
        TAG,
        desk.org,
        repo,
        NUMBER,
    )


def test_a_setting_ends_a_wait_in_an_overview_only_repository(checkpoints: Checkpoints) -> None:
    """The migration carried such a wait over and the situation of a task names it, so a person can end it."""
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    named(checkpoints, "core_pull")
    desk.execute("UPDATE hub.core_repo SET coordinated = false")
    person_waits.wait(desk, number=NUMBER)
    assert setting(checkpoints, "off")[0] == 200
    assert desk.rows("SELECT ended_at IS NOT NULL FROM hub.pull_person_wait") == [(False,)]
    assert setting(checkpoints, "on")[0] == 200
    assert desk.rows("SELECT ended_at IS NOT NULL, ended_by IS NOT NULL FROM hub.pull_person_wait") == [(True, True)]


def test_a_setting_ends_the_wait_of_one_pull_request_only(checkpoints: Checkpoints) -> None:
    """The setting row and the naming row of a link name different pull requests: the setting's own one counts."""
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    assert setting(checkpoints, "on")[0] == 200
    [(repo_id, number)] = desk.rows("SELECT repo_id::text, number FROM hub.pr_link_auto_merge")
    assert number == NUMBER
    named(checkpoints, "pull_record_pull")
    desk.execute("UPDATE hub.pr_link_auto_merge SET repo_id = %s, number = %s", repo_id, number)
    person_waits.wait(desk, number=NUMBER)
    person_waits.wait(desk, table="pull_record_pull", number=NUMBER)
    assert setting(checkpoints, "on")[0] == 200
    ended = desk.rows(
        "SELECT w.ended_at IS NOT NULL, EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.id = w.pull_id)"
        " FROM hub.pull_person_wait w ORDER BY 1"
    )
    assert ended == [(False, False), (True, True)]


def test_an_unlisted_row_of_the_repository_is_passed_over(checkpoints: Checkpoints) -> None:
    """A repository that got or changed its alias keeps its old, unlisted row with its pull requests beside the new."""
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    assert setting(checkpoints, "on")[0] == 200
    named(checkpoints, "core_pull")
    old = uuid7()
    desk.execute(
        "INSERT INTO hub.core_repo SELECT (jsonb_populate_record(r, jsonb_build_object('id', %s::text,"
        " 'unlisted_at', now()))).* FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id WHERE p.number = %s",
        str(old),
        NUMBER,
    )
    desk.execute(
        "INSERT INTO hub.core_pull SELECT (jsonb_populate_record(p, jsonb_build_object('id', %s::text,"
        " 'repo_id', %s::text))).* FROM hub.core_pull p WHERE p.number = %s",
        str(uuid7()),
        str(old),
        NUMBER,
    )
    person_waits.wait(desk, number=NUMBER)
    assert setting(checkpoints, "on")[0] == 200
    ended = desk.rows(
        "SELECT w.ended_at IS NOT NULL, p.repo_id = %s FROM hub.pull_person_wait w"
        " JOIN hub.core_pull p ON p.id = w.pull_id ORDER BY 1",
        old,
    )
    assert ended == [(False, True), (True, False)]


@pytest.mark.parametrize("table", ["core_pull", "pull_record_pull"])
def test_an_unchanged_setting_ends_the_wait_of_the_pull_request_the_link_names(
    checkpoints: Checkpoints, table: str
) -> None:
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    assert setting(checkpoints, "on")[0] == 200
    named(checkpoints, table)
    assert setting(checkpoints, "on")[0] == 200
    audited = len(audit_rows(desk, store.AUDIT_SETTING))
    # without a wait the same setting is no write
    assert setting(checkpoints, "on")[0] == 200
    assert len(audit_rows(desk, store.AUDIT_SETTING)) == audited
    person_waits.wait(desk, table=table, number=NUMBER)
    assert setting(checkpoints, "on")[0] == 200
    assert desk.rows("SELECT ended_at IS NOT NULL, ended_by IS NOT NULL FROM hub.pull_person_wait") == [(True, True)]
    rows = audit_rows(desk, store.AUDIT_SETTING)
    assert len(rows) == audited + 1
    assert rows[-1][3]["setting"] == "on"
