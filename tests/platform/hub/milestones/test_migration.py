"""The migration of milestones keeps every notification kind (ADR-1049 section 4; Review 1): it reads the kinds
`notification_kind_check` allows in the database it runs on and adds its three, as 20261211180947_work_watchers does,
so the kinds of a migration it does not know stay allowed. Checked on the fresh database of the suite, built by every
hub migration in order."""

from __future__ import annotations

import re
from pathlib import Path

import agent_hub
from tests.platform.hub.milestones.support import Board

MIGRATIONS = Path(agent_hub.__file__).parent / "db" / "migrations"

WATCHERS = (
    "task.assigned",
    "task.status",
    "task.changed",
    "task.mentioned",
    "task.due",
    "sprint.state",
    "task.agent_offer",
    "automation.notice",
)
MILESTONES = ("milestone.at_risk", "milestone.overdue", "milestone.reached")
OLDER = ("whiteboard.entry", "task.idle", "monitor.alert", "skills.failed", "task.reply")


def test_every_notification_kind_stays_allowed(board: Board) -> None:
    (definition,) = board.rows(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE conrelid = 'hub.notification'::regclass AND conname = 'notification_kind_check'"
    )
    allowed = set(re.findall(r"'([a-z_.]+)'::text", definition[0]))
    assert set(WATCHERS) <= allowed
    assert set(MILESTONES) <= allowed
    assert set(OLDER) <= allowed


def test_the_migration_requires_the_one_whose_kinds_it_keeps() -> None:
    text = (MIGRATIONS / "20261212151830_milestones.sql").read_text(encoding="utf-8")
    assert "-- requires: 20261211180947_work_watchers" in text.splitlines()
    names = sorted(path.stem for path in MIGRATIONS.glob("*.sql"))
    assert names.index("20261211180947_work_watchers") < names.index("20261212151830_milestones")
