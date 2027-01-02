"""ADR-1191 for `GET /v1/device/pull`: the lowest wrapped epoch of every scope in one statement, no unused head.

A pull read per scope the lowest epoch of a wrap stored for the device (`hub.key_wrap`) and, with the page, the scope's
head, which the pull never answers (`heads=true` has a statement of its own). `agent_hub.device.pull.Wrapped` reads the
wraps of every scope of the device in one statement, and the page is read without its head (`read_events`,
`with_head`). The pull as it was is the same code with a reader of the wraps per scope and the head read (`per_scope`):
both must give the same answers and drained scopes over several scopes, cursors, kinds, limits, `heads`, the epochs a
newcomer skips and a wrap of an older epoch that lowers them.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import product
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.device import pull
from agent_hub.device.access import DeviceView, device_view
from agent_hub.events import read
from agent_hub.events.read import heads as read_heads
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.device.test_pull_epochs import Epochs
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.sessions.test_routing_indexes import _vacuum

EXTRA_WGS = 3


class Counted:
    """A connection that counts the statements run through it."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **kwargs)


class PerScope:
    """The wraps as the pull read them before: one statement per scope."""

    def __init__(self, connection: Any, view: DeviceView) -> None:
        self.connection, self.view = connection, view

    def lowest(self, scope: str, scope_id: UUID | str) -> int | None:
        row = self.connection.execute(
            "SELECT min(epoch) FROM hub.key_wrap WHERE scope = %s AND scope_id = %s AND recipient_id = %s",
            (scope, scope_id, self.view.device_id),
        ).fetchone()
        return None if row is None or row[0] is None else int(row[0])


@contextmanager
def per_scope(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The pull as it was: the wraps per scope and the page with its head."""
    original = read.read_events

    def with_head(*args: Any, **kwargs: Any) -> read.EventPage:
        kwargs.pop("with_head", None)
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pull, "Wrapped", PerScope)
        patch.setattr(pull, "read_events", with_head)
        yield


class Estate:
    """The scene's org and workgroup, both rotated once, and `EXTRA_WGS` further workgroups of the device with a few
    events each; `device` reads them all (wrapped from epoch 1), `newcomer` joined after the rotations (epoch 2) and
    got a wrap of epoch 1 of the scene's workgroup, which lowers its skip there."""

    def __init__(self, world: World, fleet: Fleet) -> None:
        self.world = world
        self.found = found = Epochs(world, fleet)
        scene = found.scene
        draft, admin = scene.draft, scene.admin
        self.extra: list[str] = []
        for index in range(EXTRA_WGS):
            wg = new_id()
            draft.add("wg_create", admin, wg=wg, epoch=1)
            draft.add("grant", admin, subject=scene.writer.id, wg=wg, access="write")
            draft.add("device_assign", admin, device=scene.device.id, wg=wg)
            response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, scene.writer, scene.device]))
            assert response.status_code == 200, response.text
            self.extra.append(wg)
            for _ in range(index + 1):
                event = scene.wg_event(scene.writer, "settings.workgroup", scope_id=wg, wg=wg)
                assert scene.post(scene.writer, event).status_code == 200
        found.wg_event(kind="prompt")
        found.wg_event()
        found.rotate("wg", "org")
        self.newcomer = found.join()
        found.wg_event()
        found.wg_event(kind="prompt")
        found.wg_event(epoch=1)  # a late event of the older epoch: only who holds epoch 1 gets it
        found.org_event()
        skills = scene.org_event(scene.admin, "settings.skills", ref=scene.org, epoch=2)
        assert scene.post(scene.admin, skills).status_code == 200
        wrap = scene.draft.wrap(scene.device, "wg", scene.wg, 1, self.newcomer)
        assert fleet.client(scene.device).post("/v1/device/wraps", json={"wraps": [wrap]}).status_code == 200
        self.device = scene.device

    def view(self, connection: Any, device: Actor) -> DeviceView:
        return device_view(connection, device.id, self.world.hub.config.platform_root_key)

    def cursor_sets(self, device: Actor) -> list[list[pull.Cursor]]:
        """No cursor; every scope from 0; every scope at its head; every scope in reverse order at half its head."""
        with self.world.hub.pool.connection() as connection:
            view = self.view(connection, device)
            scopes = sorted(UUID(found) for item in view.orgs for _scope, found in item.scopes())
            at = read_heads(connection, scopes)
        return [
            [],
            [pull.Cursor(scope_id, 0) for scope_id in scopes],
            [pull.Cursor(scope_id, at[scope_id]) for scope_id in scopes],
            [pull.Cursor(scope_id, at[scope_id] // 2) for scope_id in reversed(scopes)],
        ]

    def compare(self, monkeypatch: pytest.MonkeyPatch, device: Actor, **params: Any) -> tuple[pull.PullPage, int, int]:
        """The pull and the pull as it was in one snapshot: equal answers (as JSON, keys in their order) and drained
        scopes; the statements of each."""
        with self.world.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            view = self.view(connection, device)
            now, before = Counted(connection), Counted(connection)
            found = pull.pull_page(now, view, **params)  # type: ignore[arg-type]
            with per_scope(monkeypatch):
                expected = pull.pull_page(before, view, **params)  # type: ignore[arg-type]
        assert json.dumps(found.answer) == json.dumps(expected.answer), params
        assert found.drained == expected.drained, params
        return found, now.statements, before.statements


@pytest.fixture
def estate(world: World, fleet: Fleet) -> Estate:
    return Estate(world, fleet)


def test_the_wraps_of_every_scope_equal_those_per_scope(estate: Estate) -> None:
    """`Wrapped.lowest` names for every scope of both devices what the statement per scope named, None included."""
    with estate.world.hub.pool.connection() as connection:
        for device in (estate.device, estate.newcomer):
            view = estate.view(connection, device)
            counted = Counted(connection)
            wrapped, before = pull.Wrapped(counted, view), PerScope(connection, view)  # type: ignore[arg-type]
            pairs = [(scope, found) for item in view.orgs for scope, found in item.scopes()]
            assert [wrapped.lowest(*pair) for pair in pairs] == [before.lowest(*pair) for pair in pairs]
            assert counted.statements == 1
        newcomer = estate.view(connection, estate.newcomer)
        assert pull.Wrapped(connection, newcomer).lowest("wg", estate.found.scene.wg) == 1  # the older epoch's wrap


def test_the_answers_equal_the_pull_as_it_was(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every combination of cursors, kinds, limit and `heads` for both devices, and the byte bound of one event: the
    same answers and drained scopes; the variety covers full pages, `more: true` and empty answers."""
    seen: set[str] = set()
    kinds: tuple[list[str] | None, ...] = (None, ["prompt"], ["settings.workgroup", "org.profile", "settings.skills"])
    for device in (estate.device, estate.newcomer):
        for cursors, named, limit, heads in product(estate.cursor_sets(device), kinds, (1, 3, 200), (False, True)):
            found, _now, _before = estate.compare(
                monkeypatch, device, cursors=cursors, kinds=named, limit=limit, heads=heads
            )
            seen.add("more" if found.answer["more"] else "complete")
            seen.add("events" if found.answer["events"] else "empty")
    monkeypatch.setattr(pull, "PAGE_BYTES", 1)
    for device in (estate.device, estate.newcomer):
        for cursors in estate.cursor_sets(device):
            estate.compare(monkeypatch, device, cursors=cursors)
    assert seen == {"more", "complete", "events", "empty"}


def test_a_pull_reads_the_wraps_once_and_no_head(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every scope of the device from 0: one statement of the wraps and the page per scope, against the wraps, the page
    and the head per scope before - two statements less per scope, one more for all of them. Only the difference is
    held: what both share (the statements a pull runs for all its scopes at once) is no part of this change."""
    for device in (estate.device, estate.newcomer):
        everything = estate.cursor_sets(device)[1]
        _found, now, before = estate.compare(monkeypatch, device, cursors=everything)
        print(f"pull_page every scope from 0, scopes={len(everything)}: statements before={before} now={now}")
        assert before - now == 2 * len(everything) - 1


HUB_LINE = re.compile(
    r"hub\.request method=GET route=/v1/device/pull kind=plain status=200 ms=[0-9.]+ max_ms=[0-9.]+ budget=\w+"
    r" statements=(\d+) "
)
"""The hub's line of one pull (`agent_hub.http.timing.RequestClock`)."""


def test_the_route_runs_two_statements_less_per_scope(
    estate: Estate, fleet: Fleet, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's own count of one whole pull in the runner's form with every scope from 0 (authentication, the view,
    the page, the drained scopes), as it is and as it was."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    params = {"cursor": [f"{cursor.scope_id}:0" for cursor in estate.cursor_sets(estate.device)[1]]}
    client = fleet.client(estate.device)

    def counted() -> int:
        assert client.get("/v1/device/pull", params=params).status_code == 200  # the read log's window
        caplog.clear()
        assert client.get("/v1/device/pull", params=params).status_code == 200
        found = [int(m.group(1)) for r in caplog.records if (m := HUB_LINE.search(r.getMessage())) is not None]
        assert len(found) == 1, found
        return found[0]

    now = counted()
    with per_scope(monkeypatch):
        before = counted()
    scopes = len(params["cursor"])
    print(f"GET /v1/device/pull every scope from 0, scopes={scopes}: statements before={before} now={now}")
    assert before - now == 2 * scopes - 1


SCOPES, EPOCHS, CREDS, RECIPIENTS = 4, 5, 400, 21
WRAPS = f"""
INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)
SELECT w.scope, w.scope_id, w.epoch, w.recipient_id, decode(repeat('ab', 120), 'hex'), md5('admin')::uuid,
  decode(repeat('cd', 64), 'hex'), timestamptz '2026-12-01' + make_interval(secs => w.epoch)
FROM (
  SELECT CASE WHEN s = 0 THEN 'org' ELSE 'wg' END AS scope, md5('scope-' || s)::uuid AS scope_id, e AS epoch,
    md5('recipient-' || r)::uuid AS recipient_id
  FROM generate_series(1, {RECIPIENTS}) r, generate_series(0, {SCOPES - 1}) s, generate_series(1, {EPOCHS}) e
  UNION ALL
  SELECT 'cred', md5('cred-' || c)::uuid, e, md5('recipient-1')::uuid
  FROM generate_series(1, {CREDS}) c, generate_series(1, {EPOCHS}) e
) w
ORDER BY md5(w.scope_id::text || w.recipient_id::text || w.epoch)
"""
"""The device is recipient 1: the wraps of its view's scopes, which the others hold as well, and 100 times as many of
credential scopes, in a hashed order, so that they lie spread over the table (87 pages)."""
PAGES = 40
"""The most pages the read may touch: by the index it is 12, every wrap of the device from the table would be 87."""
BUFFERS = re.compile(r"Buffers: shared(?: hit=(\d+))?(?: read=(\d+))?")


def test_the_read_of_the_wraps_touches_only_the_index_entries_of_the_views_scopes(migrated_db: HubDatabase) -> None:
    """`pull.WRAPPED` reads the entries of the view's scopes in the index `key_wrap_recipient_scope`, with the scope in
    the index condition and without the table, and never the device's wraps of credential scopes, which the view does
    not ask for; its plan needs no JIT. Every scope of the view is answered, in a custom and in a generic plan."""
    with migrated_db.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(WRAPS)
    with migrated_db.admin() as admin:
        # until every page is all-visible: while an older snapshot is open in the database, one vacuum marks none, and
        # the planner then rightly reads this small table as a whole
        _vacuum(admin, "hub.key_wrap")
        [(device,)] = admin.execute("SELECT md5('recipient-1')::uuid::text").fetchall()
        scopes = admin.execute(
            "SELECT CASE WHEN s = 0 THEN 'org' ELSE 'wg' END, md5('scope-' || s)::uuid::text"
            " FROM generate_series(0, %s) s ORDER BY s",
            (SCOPES - 1,),
        ).fetchall()
    ids = [scope_id for _scope, scope_id in scopes]
    view = cast(DeviceView, SimpleNamespace(device_id=device, orgs=(SimpleNamespace(scopes=lambda: scopes),)))
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
        connection.execute("SET jit = on")  # production's setting
        for mode in ("force_custom_plan", "force_generic_plan"):
            connection.execute(f"SET plan_cache_mode = {mode}")
            assert [pull.Wrapped(connection, view).lowest(*scope) for scope in scopes] == [1] * SCOPES
            rows = connection.execute(pull.WRAPPED, (device, ids), prepare=True).fetchall()
            assert {(str(row[0]), str(row[1])): int(row[2]) for row in rows} == dict.fromkeys(scopes, 1)
        connection.execute("RESET plan_cache_mode")
        explained = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {pull.WRAPPED}", (device, ids)).fetchall()
    plan = "\n".join(str(row[0]) for row in explained)
    assert "JIT:" not in plan, plan
    assert "Index Only Scan using key_wrap_recipient_scope on key_wrap" in plan, plan
    condition = plan.split("Index Only Scan", 1)[1].split("\n", 2)[1]
    # by the device and the scopes: by the scopes alone it would read the wraps of every device
    assert f"Index Cond: ((recipient_id = '{device}'::uuid) AND (scope_id = ANY" in condition, plan
    touched = BUFFERS.search(plan)
    assert touched is not None, plan
    assert sum(int(found or 0) for found in touched.groups()) <= PAGES, plan
