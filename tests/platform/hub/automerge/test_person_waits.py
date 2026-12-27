"""U-HUB-automerge (#3317): the wait of a pull request for a person is a row of the hub (`agent_hub.personwaits`). The
migration fills it once from the labels, so no hold is lost and none is added; a person's auto-merge setting ends it."""

from __future__ import annotations

from pathlib import Path

import pytest

import agent_hub.db
from tests.platform.hub import person_waits
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_decision import facts, setting
from tests.platform.hub.automerge.test_selfmerge import switched
from tests.platform.hub.contexts.support import Checkpoints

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


@pytest.mark.parametrize(("value", "ends"), [("on", True), ("inherit", True), ("off", False)])
def test_only_a_person_who_lets_it_merge_ends_the_wait(checkpoints: Checkpoints, value: str, ends: bool) -> None:
    switched(checkpoints, facts())
    desk = checkpoints.outbox.desk
    person_waits.wait(desk, number=NUMBER)
    assert setting(checkpoints, value)[0] == 200
    [(ended, by)] = desk.rows("SELECT ended_at IS NOT NULL, ended_by IS NOT NULL FROM hub.pull_person_wait")
    assert (ended, by) == (ends, ends)
