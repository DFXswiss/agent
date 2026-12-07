"""MIG-01 for migration 0083_invite_creator_ended (04-crypto.md section 4.7): it applies on the previous schema with
data. An unused, unrevoked org invitation whose creator was removed from its org or lost the admin role there by a
later entry gets the receipt time of the first such entry as `revoked_at` and loses its package; the invitations of
another admin, of another org, used or already revoked ones and platform invitations are left as they were."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import migrate
from agent_hub.db.migrate import load_migrations, run_migrate
from tests.platform.hub.conftest import HubDatabase, uuid7

MIGRATIONS = Path(migrate.__file__).with_name("migrations")
NAME = "invite_creator_ended"
AT = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
PACKAGE = b"sealed package"
ORG, OTHER_ORG = uuid7(), uuid7()
FOUNDER, ADMIN = uuid7(), uuid7()


def _at(minutes: int) -> datetime:
    return AT + timedelta(minutes=minutes)


def _entry(
    writer: psycopg.Connection[Any],
    org: UUID,
    seq: int,
    kind: str,
    by: UUID,
    *,
    subject: UUID | None = None,
    **fields: str,
) -> None:
    body: dict[str, object] = {"seq": seq, "type": kind, "by": str(by), **fields}
    if subject is not None:
        body["subject"] = str(subject)
    writer.execute(
        "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, subject_id, received_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (org, seq, json.dumps({"body": body, "sig": ""}), f"{org}:{seq}", kind, by, subject, _at(seq)),
    )


def _invite(
    writer: psycopg.Connection[Any],
    invite_id: str,
    org: UUID | None,
    seq: int | None,
    creator: UUID,
    *,
    used: bool = False,
    revoked: datetime | None = None,
) -> None:
    writer.execute(
        "INSERT INTO hub.invite (id, scope, kind, org_id, log_seq, created_by, created_at, expires_at, used_at,"
        " used_by, revoked_at, package_ct) VALUES (%s, %s, 'user', %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (invite_id, "platform" if org is None else "org", org, seq, creator, AT, _at(60 * 72),
         _at(30) if used else None, uuid7() if used else None, revoked,
         None if used or revoked is not None else PACKAGE),
    )  # fmt: skip


def test_the_migration_ends_the_open_invitations_of_a_former_admin(hub_db: HubDatabase, tmp_path: Path) -> None:
    previous = tmp_path / "previous"
    previous.mkdir()
    own = next(path.name for path in MIGRATIONS.glob("*.sql") if NAME in path.name)
    files = [path for path in sorted(MIGRATIONS.glob("*.sql")) if path.name < own]
    for path in files:
        shutil.copy(path, previous / path.name)
    assert run_migrate(hub_db.migrate_env(), directory=previous) == (f"applied {len(files)}", 0)
    early = _at(4)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        _entry(writer, ORG, 0, "genesis", FOUNDER, subject=FOUNDER)
        _entry(writer, ORG, 1, "invite", ADMIN, invite_id="demoted")
        _invite(writer, "demoted", ORG, 1, ADMIN)  # open when its creator was demoted at 5
        _entry(writer, ORG, 2, "invite", FOUNDER, invite_id="founder")
        _invite(writer, "founder", ORG, 2, FOUNDER)  # another admin's invitation stays open
        _entry(writer, ORG, 3, "invite", ADMIN, invite_id="used")
        _invite(writer, "used", ORG, 3, ADMIN, used=True)
        _entry(writer, ORG, 4, "invite_revoke", FOUNDER, invite_id="revoked")
        _invite(writer, "revoked", ORG, 0, ADMIN, revoked=early)  # keeps its own revocation
        _entry(writer, ORG, 5, "role", FOUNDER, subject=ADMIN, role="member")
        _entry(writer, ORG, 6, "role", FOUNDER, subject=ADMIN, role="admin")
        _entry(writer, ORG, 7, "invite", ADMIN, invite_id="removed")
        _invite(writer, "removed", ORG, 7, ADMIN)  # created after the promotion, open when its creator left at 8
        _entry(writer, ORG, 8, "remove", ADMIN, subject=ADMIN)
        _entry(writer, OTHER_ORG, 0, "genesis", ADMIN, subject=ADMIN)
        _entry(writer, OTHER_ORG, 1, "invite", ADMIN, invite_id="elsewhere")
        _invite(writer, "elsewhere", OTHER_ORG, 1, ADMIN)  # its creator is still an admin of that org
        _invite(writer, "platform", None, None, ADMIN)
    assert run_migrate(hub_db.migrate_env()) == (f"applied {len(load_migrations())}", 0)
    with hub_db.connect(hub_db.writer_role, autocommit=True) as writer:
        rows = {
            row[0]: row[1:]
            for row in writer.execute("SELECT id, revoked_at, package_ct, used_at IS NOT NULL FROM hub.invite")
        }
    assert rows == {
        "demoted": (_at(5), None, False),
        "removed": (_at(8), None, False),
        "founder": (None, PACKAGE, False),
        "used": (None, None, True),
        "revoked": (early, None, False),
        "elsewhere": (None, PACKAGE, False),
        "platform": (None, PACKAGE, False),
    }
    assert run_migrate(hub_db.migrate_env()) == (f"unchanged {len(load_migrations())}", 0)
