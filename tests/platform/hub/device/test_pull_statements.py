"""ADR-1191 for `GET /v1/device/pull`: few statements per request, and the same answers as the reads per scope.

Production measured almost 70 statements per pull, most of them for pulls that found nothing new: the reads ran per
scope of the device (the lowest wrapped epoch, the first held event, the page, the head) whether or not the scope had
an event after its cursor. `agent_hub.device.pull` reads the heads of every requested scope in one statement first and
reads no further for a scope whose cursor reached its head (module docstring, "Nothing new").

`pull_before` is the pull as it was before (the reads per scope, copied from `agent_hub.device.pull` at the base of the
change, on the unchanged readers of `agent_hub.events.read`): every answer and every list of drained scopes of the hub
must equal its own for the same state, over several scopes, cursors in several orders and positions, the kinds filters,
page limits and the byte bound that end a page with `more: true`, `heads`, `task` and `ref`, the epochs a newcomer
skips, a wrap of an older epoch and the skill sources of every epoch. The statements are counted at both, and at the
route by the hub's own line of each request (`agent_hub.http.timing`, `statements=`).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Collection, Sequence
from itertools import product
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.device import pull
from agent_hub.device.access import DeviceView, OrgView, device_view
from agent_hub.events import read
from agent_hub.events.read import EventPage, first_older_seq, first_seq, read_events
from agent_hub.events.read import heads as read_heads
from agent_hub.http import timing
from agent_hub.log.state import ORG
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.device.test_pull_epochs import Epochs
from tests.platform.hub.orgs.support import Actor, World, new_id

EXTRA_WGS = 4
"""Workgroups of the device beyond the scene's: with the org scope and the scene's workgroup it reads six scopes."""
HUB_LINE = re.compile(
    r"hub\.request method=GET route=/v1/device/pull kind=plain status=200 ms=[0-9.]+ budget=\w+ statements=(\d+) "
)
"""The hub's line of one pull (`agent_hub.http.timing.RequestClock`)."""


class Counted:
    """A connection that counts the statements run through it."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **kwargs)


# --- the pull before the change (reads per scope) ---------------------------------------------------------------------


def _held_before(connection: Any, view: DeviceView, scope_id: UUID) -> int:
    scope, org_id = cast(tuple[str, str], view.scope(scope_id))
    org = cast(OrgView, view.org(org_id))
    held = pull.log_held_epoch(org.log, view.device_id, scope, str(scope_id))
    row = connection.execute(
        "SELECT min(epoch) FROM hub.key_wrap WHERE scope = %s AND scope_id = %s AND recipient_id = %s",
        (scope, scope_id, view.device_id),
    ).fetchone()
    wrapped = None if row is None else row[0]
    return held if wrapped is None else min(held, int(wrapped))


def _read_before(
    connection: Any,
    view: DeviceView,
    cursor: pull.Cursor,
    *,
    scope: str,
    limit: int,
    kinds: list[str],
    max_bytes: int,
    task: UUID | None,
    ref: str | None,
) -> EventPage:
    after, min_epoch = cursor.after, _held_before(connection, view, cursor.scope_id)
    any_epoch = sorted(pull.ANY_EPOCH_KINDS.intersection(kinds)) if scope == ORG else []
    if min_epoch > 1:
        starts = [first_seq(connection, cursor.scope_id, after=after, min_epoch=min_epoch)]
        if any_epoch:
            starts.append(
                first_older_seq(connection, cursor.scope_id, after=after, below_epoch=min_epoch, kinds=any_epoch)
            )
        found = [start for start in starts if start is not None]
        if not found:
            return EventPage([], None, 0)
        after = max(after, min(found) - 1)
    return read_events(
        connection,
        cursor.scope_id,
        after=after,
        limit=limit,
        kinds=kinds,
        max_bytes=max_bytes,
        min_epoch=min_epoch,
        any_epoch_kinds=any_epoch,
        task=task,
        ref=ref,
    )


def pull_before(
    connection: Any,
    view: DeviceView,
    cursors: Sequence[pull.Cursor],
    *,
    kinds: Collection[str] | None = None,
    limit: int = pull.PAGE_DEFAULT,
    task: UUID | None = None,
    ref: str | None = None,
    heads: bool = False,
) -> pull.PullPage:
    """`agent_hub.device.pull.pull_page` before the change (module docstring)."""
    pull.check_kinds(kinds)
    events: list[dict[str, Any]] = []
    drained: list[str] = []
    more = False
    size = 0
    scoped = pull.scope_cursors(view, cursors)
    for cursor, scope in scoped:
        selected = pull.allowed_kinds(scope, kinds)
        if not selected:
            drained.append(str(cursor.scope_id))
            continue
        remaining = 0 if more else limit - len(events)
        page = _read_before(
            connection,
            view,
            cursor,
            scope=scope,
            limit=max(remaining, 1),
            kinds=selected,
            max_bytes=max(cast(int, vars(pull)["PAGE_BYTES"]) - size, 0),  # the bound as a test patches it
            task=task,
            ref=ref,
        )
        if remaining == 0:
            if page.events:
                more = True
                break
            drained.append(str(cursor.scope_id))
            continue
        events.extend({"scope_id": str(cursor.scope_id), **item} for item in page.events)
        size += page.size
        if page.next_after is None:
            drained.append(str(cursor.scope_id))
        more = more or page.next_after is not None
    answer: dict[str, Any] = {"events": events, "more": more}
    if heads:
        found = read_heads(connection, [cursor.scope_id for cursor, _scope in scoped])
        answer["heads"] = {str(scope_id): seq for scope_id, seq in found.items()}
    return pull.PullPage(answer, tuple(drained))


# --- the estate -------------------------------------------------------------------------------------------------------


class Estate:
    """The scene's org (rotated once), its workgroup (rotated once, with a wrap of the older epoch for the newcomer) and
    `extra_wgs` further workgroups of the device with one to three events each (the last one empty); `device` reads
    all of them, `newcomer` joined after the rotations and reads the org scope and the scene's workgroup."""

    def __init__(self, world: World, fleet: Fleet, extra_wgs: int = EXTRA_WGS) -> None:
        self.world = world
        self.found = found = Epochs(world, fleet)
        scene = found.scene
        draft, admin = scene.draft, scene.admin
        self.extra: list[str] = []
        for _ in range(extra_wgs):
            wg = new_id()
            draft.add("wg_create", admin, wg=wg, epoch=1)
            draft.add("grant", admin, subject=scene.writer.id, wg=wg, access="write")
            draft.add("device_assign", admin, device=scene.device.id, wg=wg)
            response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, scene.writer, scene.device]))
            assert response.status_code == 200, response.text
            self.extra.append(wg)
        task, session = scene.start_session()
        self.task = task
        assert scene.post(scene.writer, scene.prompt(scene.writer, task)).status_code == 200
        scene.append(scene.device, scene.session_event(scene.device, session, "browser.action"))
        scene.append(scene.device, scene.session_event(scene.device, session, "session.output"))
        found.wg_event()
        skills = scene.org_event(scene.admin, "settings.skills", ref=scene.org, epoch=1)
        assert scene.post(scene.admin, skills).status_code == 200
        for index, wg in enumerate(self.extra[:-1]):
            for number in range(min(index + 1, 3)):
                kind = "prompt" if number % 2 else "settings.workgroup"
                extra: dict[str, Any] = {"task": scene.new_task(wg)} if kind == "prompt" else {}
                event = scene.wg_event(scene.writer, kind, scope_id=wg, wg=wg, **extra)
                assert scene.post(scene.writer, event).status_code == 200
        found.rotate("wg", "org")
        self.newcomer = found.join()
        found.wg_event()
        found.wg_event(kind="prompt")
        found.wg_event(epoch=1)  # a late event of the older epoch: the newcomer skips it
        found.org_event()
        later = scene.org_event(scene.admin, "settings.skills", ref=scene.org, epoch=2)
        assert scene.post(scene.admin, later).status_code == 200
        wrap = scene.draft.wrap(scene.device, "wg", scene.wg, 1, self.newcomer)
        assert fleet.client(scene.device).post("/v1/device/wraps", json={"wraps": [wrap]}).status_code == 200
        self.device = scene.device

    def view(self, connection: Any, device: Actor) -> DeviceView:
        return device_view(connection, device.id, self.world.hub.config.platform_root_key)

    @property
    def member_ref(self) -> str:
        rows = self.world.rows(
            "SELECT ref FROM hub.event WHERE scope_id = %s AND kind = 'member.profile' ORDER BY scope_seq LIMIT 1",
            self.found.scene.org,
        )
        return str(rows[0][0])


def _cursor_sets(view: DeviceView, heads: dict[UUID, int]) -> list[list[pull.Cursor]]:
    """No cursor; every scope from 0; every scope at its head; every scope at its head but one from 0; every scope in
    reverse order at half its head; one cursor beyond its head."""
    scopes = sorted(UUID(scope_id) for item in view.orgs for _scope, scope_id in item.scopes())
    at = {scope_id: heads.get(scope_id, 0) for scope_id in scopes}
    behind = next(scope_id for scope_id in scopes if at[scope_id] > 0)
    return [
        [],
        [pull.Cursor(scope_id, 0) for scope_id in scopes],
        [pull.Cursor(scope_id, at[scope_id]) for scope_id in scopes],
        [pull.Cursor(scope_id, 0 if scope_id == behind else at[scope_id]) for scope_id in scopes],
        [pull.Cursor(scope_id, at[scope_id] // 2) for scope_id in reversed(scopes)],
        [pull.Cursor(scope_id, at[scope_id] + 5 if scope_id == behind else 0) for scope_id in scopes],
    ]


@pytest.fixture
def estate(world: World, fleet: Fleet) -> Estate:
    return Estate(world, fleet)


KINDS: tuple[list[str] | None, ...] = (
    None,
    ["prompt"],
    ["settings.workgroup", "org.profile", "settings.skills"],
    ["browser.action"],
)
LIMITS = (1, 2, 3, 200)


def _same(estate: Estate, device: Actor, **params: Any) -> tuple[pull.PullPage, int, int]:
    """The hub's pull and the pull before for `params`, in one snapshot: equal answers (as JSON, keys in their order)
    and drained scopes; the statements of each."""
    with estate.world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        view = estate.view(connection, device)
        now, before = Counted(connection), Counted(connection)
        found = pull.pull_page(cast(Any, now), view, **params)
        expected = pull_before(before, view, **params)
    assert json.dumps(found.answer) == json.dumps(expected.answer), params
    assert found.drained == expected.drained, params
    return found, now.statements, before.statements


def _heads(estate: Estate, device: Actor) -> tuple[DeviceView, dict[UUID, int]]:
    with estate.world.hub.pool.connection() as connection:
        view = estate.view(connection, device)
        scopes = [UUID(scope_id) for item in view.orgs for _scope, scope_id in item.scopes()]
        return view, read_heads(connection, scopes)


def test_the_answers_equal_the_reads_per_scope(estate: Estate, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every combination of cursors, kinds, limit and `heads` for both devices, then the byte bound of one event, `task`
    and `ref`: the same answer and the same drained scopes as before; the variety covers full pages, `more: true`,
    empty answers and drained and undrained scopes. The clock of both stands still: where a page ends by its time
    (`agent_hub.events.read.PAGE_SECONDS`) depends on the machine, not on the reads compared here."""
    monkeypatch.setattr(read, "clock", lambda: 0.0)
    monkeypatch.setattr(pull, "clock", lambda: 0.0)
    seen: set[str] = set()
    for device in (estate.device, estate.newcomer):
        view, heads = _heads(estate, device)
        for cursors, kinds, limit, with_heads in product(_cursor_sets(view, heads), KINDS, LIMITS, (False, True)):
            found, _now, _before = _same(estate, device, cursors=cursors, kinds=kinds, limit=limit, heads=with_heads)
            seen.add("more" if found.answer["more"] else "complete")
            seen.add("events" if found.answer["events"] else "empty")
            seen.add("partly drained" if 0 < len(found.drained) < len(view.orgs[0].scopes()) else "drained")
        for cursors in _cursor_sets(view, heads):
            _same(estate, device, cursors=cursors, task=UUID(estate.task))
            _same(estate, device, cursors=cursors, ref=estate.member_ref)
    monkeypatch.setattr(pull, "PAGE_BYTES", 1)
    for device in (estate.device, estate.newcomer):
        view, heads = _heads(estate, device)
        for cursors in _cursor_sets(view, heads):
            _same(estate, device, cursors=cursors)
    assert seen == {"more", "complete", "events", "empty", "partly drained", "drained"}


def test_a_pull_with_nothing_new_costs_one_statement_whatever_the_scopes(estate: Estate) -> None:
    """Nothing after any cursor: one statement (the heads), for six scopes as for two; before, statements per scope.
    A pull with news reads only the scopes that have some."""
    for device in (estate.device, estate.newcomer):
        view, heads = _heads(estate, device)
        at_head = _cursor_sets(view, heads)[2]
        _found, now, before = _same(estate, device, cursors=at_head)
        print(f"pull_page nothing new, scopes={len(at_head)}: statements before={before} now={now}")
        assert now == 1
        assert before >= 2 * len(at_head)
        one_behind = _cursor_sets(view, heads)[3]
        _found, now, before = _same(estate, device, cursors=one_behind)
        print(f"pull_page one scope with news, scopes={len(at_head)}: statements before={before} now={now}")
        assert now < before


def test_the_route_counts_the_same_statements_for_six_scopes_as_for_two(
    estate: Estate, fleet: Fleet, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's own count of one whole request (authentication, the view, the page, the drained scopes) of a pull in
    the runner's form that finds nothing new: equal for the device's six scopes and the newcomer's two, and below the
    count of the pull before the change, which grows with the scopes."""
    caplog.set_level(logging.INFO, logger=timing.LOGGER)

    def counted(device: Actor) -> int:
        view, heads = _heads(estate, device)
        params = {"cursor": [f"{cursor.scope_id}:{cursor.after}" for cursor in _cursor_sets(view, heads)[2]]}
        client = fleet.client(device)
        assert client.get("/v1/device/pull", params=params).json() == {"events": [], "more": False}  # the read log
        caplog.clear()
        assert client.get("/v1/device/pull", params=params).json() == {"events": [], "more": False}
        found = [int(m.group(1)) for r in caplog.records if (m := HUB_LINE.search(r.getMessage())) is not None]
        assert len(found) == 1, found
        return found[0]

    now = {"six": counted(estate.device), "two": counted(estate.newcomer)}
    monkeypatch.setattr(pull, "pull_page", pull_before)
    before = {"six": counted(estate.device), "two": counted(estate.newcomer)}
    print(f"GET /v1/device/pull nothing new: statements before={before} now={now}")
    assert now["six"] == now["two"]
    assert before["six"] > before["two"] > now["two"]
