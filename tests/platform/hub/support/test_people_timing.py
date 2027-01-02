"""U-HUB-support (timing, ADR-096 section 5, ADR-1191 section 6): a change of the support roster reaches every
organization with a release within one second, on a real PostgreSQL.

Volume: `ORGS` organizations, each with an admin of its own and a workgroup released to support in its log, whose key is
wrapped to two support persons. One of them leaves, so every organization owes a rotation and is told.

Measured is the whole pass of the job `support.tell_people`, from its start until another hub process heard the last
notification (the append wakes it at once), and as the row `WORK support.tell_people` its slowest transaction,
which holds the rows of its organizations."""

from __future__ import annotations

import time
import uuid
from typing import Any

import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import limits
from agent_hub.support import jobs, people
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured
from tests.platform.hub.measuring.support import heard
from tests.platform.hub.orgs.support import OrgDraft, World
from tests.platform.hub.quiet import quiet
from tests.platform.hub.support.conftest import Roots

ORGS = 1000
WHOLE_SECONDS = 1.0
"""A change is shown within one second (CONTRIBUTING.md, hard rule)."""
SEEDED = (
    "hub.org",
    "hub.org_member",
    "hub.membership_entry",
    "hub.key_wrap",
    "hub.support_release",
    "hub.notification",
    "hub.audit",
)


def released(world: World, readers: list[Any]) -> OrgDraft:
    """A new organization whose admin released its default workgroup to support."""
    draft = world.public_org()
    admin, wg = draft.founder, draft.default_wg
    draft.add("support_grant", admin, wg=wg, access="read")
    info = draft.event(admin, "support.info", scope="wg", scope_id=wg, wg=wg)
    draft.append(admin, draft.wraps(admin, "wg", wg, 1, readers), [info])
    return draft


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_every_organization_is_told_within_a_second(
    world: World, roots: Roots, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the job, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    leaving, staying = world.user(), world.user()
    for person in (leaving, staying):
        roots.support(person)
    orgs = [released(world, [leaving, staying]) for _ in range(ORGS)]
    roots.leave(leaving)
    quiet(migrated_db, *SEEDED)
    steps: list[float] = []

    class Timed:
        """A transaction of the job, measured to the end of its commit."""

        def __init__(self, pool: Any) -> None:
            self.inner = transaction(pool)

        def __enter__(self) -> Any:
            self.started = time.perf_counter()
            return self.inner.__enter__()

        def __exit__(self, *error: Any) -> Any:
            ended = self.inner.__exit__(*error)
            steps.append(time.perf_counter() - self.started)
            return ended

    monkeypatch.setattr(jobs, "transaction", Timed)
    with heard(migrated_db.writer_url) as listener:
        started = time.perf_counter()
        assert jobs.tell_people(world.hub.app.state.hub) == ORGS
        told = {item.audience.id for item in listener.items() if item.frame == "notification"}
        whole = time.perf_counter() - started
    print(f"\nE-87 {ORGS} organizations told in {whole * 1000:.1f} ms, {len(steps)} transactions")
    measured("support.tell_people", max(steps), f"the slowest transaction, {people.STEP_ORGS} organizations")
    assert told == {uuid.UUID(draft.founder.id) for draft in orgs}
    pending = world.rows("SELECT id::text, rotation_pending FROM hub.org")
    assert dict(pending) == {draft.id: [{"scope": "wg", "scope_id": draft.default_wg}] for draft in orgs}
    assert world.rows("SELECT count(*) FROM hub.audit WHERE action = 'support.people'") == [(ORGS,)]
    assert whole < WHOLE_SECONDS
