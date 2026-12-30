"""ADR-1191 for `GET /v1/orgs/{org}/catch-up` (`agent_hub.wraps.catchup`) in an organization with a long history of
keys: every single call and every statement of it within the maximum.

The organization: `ADMINS` admins, each with an agent, `MEMBERS` members with explicit access to `ACCESS` workgroups
each, `DEVICES` devices assigned to every workgroup, `SCOPES` scopes (the org scope and `SCOPES - 1` workgroups, about
what a platform device reads, as in `test_pull_wraps_timing.py`) with `EPOCHS` epochs each, and `CRED_EPOCHS` epochs of
the organization's own credential key. Every reader has a wrap of every epoch. Then one member becomes an admin: every
epoch of every workgroup it reads by inheritance (ADR-058) and every epoch of the organization's credential key
(ADR-1892) is missing at once, the largest answer at this volume. `OTHERS` wraps of other organizations stand beside
it. The log is signed and verified like every other; its entries and the wraps are written by the superuser, as the
hub's other volume tests write theirs.

Four calls are measured, `CALLS` times each, at the hub's whole ASGI stack (`Timer`), each statement by the hub's own
figures: an admin that holds every key, the new admin itself, a member (it may wrap only what it reads or held), and the
admin again once nothing is missing, the call every client sends every 10 minutes. The bound holds for every call, the
first after a start of the hub included: the start verifies the log of the organization (`logs.warm_org_logs`), and the
process keeps it (`logs.OrgLogs`). For a log the start left out it holds as well: until the hub verified it, a request
is refused for now (`logs.LaterLogs`). The volume is an assumption above the organizations known today, not a count of
production.

The test marked `timing` holds the bound. The test of every run (ADR-3753) asks the same callers for the same missing
wraps over the shorter history `SHORT` and judges no time.
"""

from __future__ import annotations

import gc
import sys
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import canonical
from agent_hub.http import limits, timing
from agent_hub.log.entries import entry_hash
from agent_hub.log.state import OrgState
from agent_hub.log.verify import verify_log
from agent_hub.log.wraps import CRED, cred_readers
from agent_hub.orgs import logs
from tests.platform.hub.agents.own import add_batch
from tests.platform.hub.agents.support import new_agent
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, OrgDraft, World, new_id
from tests.platform.hub.quiet import quiet

CALLS = 50
WARM = 3
ADMINS, MEMBERS, ACCESS, DEVICES = 5, 25, 3, 13
SCOPES, EPOCHS, CRED_EPOCHS = 20, 50, 20
OTHERS = 200_000
SHORT = {
    "CALLS": 2,
    "WARM": 0,
    "ADMINS": 2,
    "MEMBERS": 4,
    "DEVICES": 2,
    "SCOPES": 10,
    "EPOCHS": 6,
    "CRED_EPOCHS": 4,
    "OTHERS": 2_000,
}
"""The history and the calls of the test of every run."""
Row = tuple[str, str, int, str]
COPY = "COPY hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at) FROM STDIN"
OTHER_WRAPS = """
INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)
SELECT CASE WHEN n %% 20 = 0 THEN 'org' WHEN n %% 20 < 15 THEN 'wg' ELSE 'cred' END, md5('scope-' || n / 1000)::uuid,
  1 + n %% 50, md5('recipient-' || n)::uuid, decode(repeat('ab', 120), 'hex'), md5('admin')::uuid,
  decode(repeat('cd', 64), 'hex'), timestamptz '2026-12-01' + make_interval(secs => n)
FROM generate_series(1, %s) n
"""


def _build(world: World, draft: OrgDraft) -> tuple[Actor, Actor, list[str]]:
    """The entries of the organization (module docstring), its last one the promotion: the new admin, a member that
    stays one, and the workgroups."""
    founder = draft.founder
    wgs = [new_id() for _ in range(SCOPES - 2)]
    for wg in wgs:
        draft.add("wg_create", founder, wg=wg, epoch=1)
    admins = [world.user() for _ in range(ADMINS - 1)]
    members = [world.user() for _ in range(MEMBERS)]
    devices = [world.device() for _ in range(DEVICES)]
    for admin in admins:
        draft.accept(admin, draft.invite(founder, role="admin"))
    for number, member in enumerate(members):
        own = {wgs[(number * ACCESS + offset) % len(wgs)]: "write" for offset in range(ACCESS)}
        draft.accept(member, draft.invite(founder, wgs=own))
    everywhere = dict.fromkeys([draft.default_wg, *wgs], "device")
    for device in devices:
        draft.accept(device, draft.invite(founder, kind="device", wgs=everywhere))
    for admin in (founder, *admins):
        add_batch(draft, admin, new_agent(world.hub), slots=[("org", draft.id, 1)])
    for epoch in range(2, EPOCHS + 1):
        draft.add("rotate", founder, scope="org", scope_id=draft.id, epoch=epoch)
        for wg in (draft.default_wg, *wgs):
            draft.add("rotate", founder, scope="wg", scope_id=wg, epoch=epoch)
    draft.add("role", founder, subject=members[0].id, role="admin")
    return members[0], members[1], wgs


def _wraps(before: OrgState) -> list[Row]:
    """A wrap of every epoch for every reader before the promotion."""
    rows = [
        (scope, scope_id, epoch, reader)
        for scope, scope_id in before.scopes()
        for reader in before.readers(scope, scope_id)
        for epoch in range(1, EPOCHS + 1)
    ]
    holders = sorted(cred_readers([before], before.org))
    return rows + [(CRED, before.org, epoch, holder) for holder in holders for epoch in range(1, CRED_EPOCHS + 1)]


def _store(database: HubDatabase, rows: list[Row], founder: str) -> None:
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        with admin.cursor().copy(COPY) as copy:
            for row in rows:
                copy.write_row((*row, b"\xab" * 120, founder, b"\xcd" * 64, "2026-12-01T00:00:00Z"))


def _store_log(world: World, database: HubDatabase, draft: OrgDraft, members: list[Actor]) -> None:
    now = world.hub.clock()
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        with admin.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, received_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        draft.id,
                        entry["body"]["seq"],
                        canonical(entry).decode("ascii"),
                        entry_hash(entry),
                        entry["body"]["type"],
                        entry["body"]["by"],
                        now,
                    )
                    for entry in draft.pending()
                ],
            )
        head = draft.entries[-1]
        admin.execute(
            "UPDATE hub.org SET log_head_seq = %s, log_head_hash = %s WHERE id = %s",
            (head["body"]["seq"], entry_hash(head), draft.id),
        )
        for member, role in zip(members, ("admin", "member"), strict=True):
            admin.execute(
                "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
                " VALUES (%s, %s, 'user', %s, 1)",
                (draft.id, member.id, role),
            )
        admin.execute(OTHER_WRAPS, (OTHERS,))


def _started(world: World, entries: int) -> None:
    """The kept logs as a new process has them, which verifies the stored ones before it serves (`agent_hub.app`)."""
    logs.ORG_LOGS.clear()
    begun = time.perf_counter()
    logs.warm_org_logs(world.hub.pool, world.hub.config.platform_root_key)
    print(f"\nms of the start for {entries} entries: {(time.perf_counter() - begun) * 1000:.1f}")


def _left_out(world: World, caller: Actor, org: str) -> int:
    """The requests of a hub whose start left the log out, sent until one is answered; the number refused for now."""
    logs.ORG_LOGS.clear()
    logs.LATER.begin(world.hub.pool, world.hub.config.platform_root_key)
    try:
        for refused in range(1000):
            response = caller.browser.get(f"/v1/orgs/{org}/catch-up")
            if response.status_code == 200:
                return refused
            assert (response.status_code, response.headers["retry-after"]) == (503, "1")
        raise AssertionError("the log was never verified")
    finally:
        logs.LATER.stop()


def _within_the_bound(took: dict[str, list[float]], seen: timing.Timings) -> None:
    """Every call and every statement of the route within the bound; prints the figures."""
    for name, durations in took.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    # the route before and after its answer, `(late)`; a text that began with `/` would count as an address of this test
    # in scripts/measure_response_time.py, which then took another one for the route
    statements = [item for item in seen.snapshot().statements if "}/catch-up" in item.owner]
    assert statements, [item.owner for item in seen.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:90])
    over = {name: [round(value * 1000, 1) for value in found if value >= BOUND_SECONDS] for name, found in took.items()}
    slow = [(item.shape.text[:90], item.largest) for item in statements if item.largest >= BOUND_SECONDS]
    assert not any(over.values()), over
    assert slow == []


def _caught_up(
    world: World,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    before: Callable[[Actor, str], None] = lambda _founder, _org: None,
) -> tuple[dict[str, list[float]], timing.Timings]:
    """The missing wraps of each caller, judged; the seconds of its calls and the hub's figures of their statements.
    `before` runs once the history is stored and before the hub's start has verified it."""
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    draft = world.public_org()
    founder = draft.founder
    promoted, member, wgs = _build(world, draft)
    log = verify_log(draft.entries, founder.pub["sig"])
    rows = _wraps(log.states[-2])
    with migrated_db.admin() as admin:
        admin.execute("DELETE FROM hub.key_wrap")
    _store_log(world, migrated_db, draft, [promoted, member])
    _store(migrated_db, rows, founder.id)
    quiet(migrated_db, "hub.key_wrap", "hub.membership_entry", "hub.org", "hub.org_member")
    seen = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", seen)
    timer = Timer(world.hub.app.middleware_stack)
    monkeypatch.setattr(world.hub.app, "middleware_stack", timer)

    def call(caller: Actor) -> list[Row]:
        answered = len(timer.seen)
        response = caller.browser.get(f"/v1/orgs/{draft.id}/catch-up")
        assert response.status_code == 200, response.text
        assert len(timer.seen) == answered + 1
        missing: list[dict[str, Any]] = response.json()["missing"]
        return [(item["scope"], item["scope_id"], item["epoch"], item["recipient_id"]) for item in missing]

    def measured(caller: Actor) -> list[float]:
        for _ in range(WARM):
            call(caller)
        gc.collect()
        start = len(timer.seen)
        for _ in range(CALLS):
            call(caller)
        return timer.seen[start:]

    inherited = [wg for wg in wgs if (promoted.id, wg) not in log.state.access]
    history = {("wg", wg, epoch, promoted.id) for wg in inherited for epoch in range(1, EPOCHS + 1)}
    shared = {(CRED, draft.id, epoch, promoted.id) for epoch in range(1, CRED_EPOCHS + 1)}
    before(founder, draft.id)
    print("\nms of the calls for a log the start left out:", [round(value * 1000, 1) for value in timer.seen])
    _started(world, len(draft.entries))
    assert set(call(founder)) == history | shared
    print(f"ms of the first call: {timer.seen[-1] * 1000:.1f}")
    # the new admin fills its own slots of the workgroups; it holds nothing of the organization's credential key
    assert set(call(promoted)) == history
    own = [wg for wg in inherited if (member.id, wg) in log.state.access]
    assert own
    assert set(call(member)) == {slot for slot in history if slot[1] in own}
    print(f"wraps of the organization {len(rows)}, missing {len(history | shared)}")
    took = {"admin": measured(founder), "new admin": measured(promoted), "member": measured(member)}
    _store(migrated_db, sorted(history | shared), founder.id)
    assert call(founder) == []
    took["nothing missing"] = measured(founder)
    took["every call, the first ones included"] = timer.seen
    assert UUID(draft.id) in logs.ORG_LOGS._items  # the measured calls read the kept log
    return took, seen


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_the_catch_up_tells_each_caller_every_missing_wrap_of_a_history_of_epochs(
    world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, short in SHORT.items():
        monkeypatch.setattr(sys.modules[__name__], name, short)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    _caught_up(world, migrated_db, monkeypatch)


@pytest.mark.timing
def test_the_catch_up_stays_below_the_maximum_with_a_long_history_of_keys(
    world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def left_out(founder: Actor, org: str) -> None:
        assert _left_out(world, founder, org) > 0

    _within_the_bound(*_caught_up(world, migrated_db, monkeypatch, left_out))
