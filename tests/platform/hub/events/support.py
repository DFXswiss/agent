"""Test support of the events suites: one org with every kind of author and helpers to post and read events.

`Scene.build` creates, on the running hub, a public org whose founder `admin` is its admin, a member `writer` with
write access and a member `reader` with read access to the workgroup `wg`, an org device `device` assigned to `wg`,
a second org device `other_device` (assigned to `wg` as well, always with the larger ID) and a `stranger` (a
registered user of another org). `task`/`session` rows (the tasks area's tables) let device-authored session events
pass E7, and a `task` row lets a task-bound event (`TASK_KINDS`: `prompt`, `task.meta`, `task.fields`,
`task.agent_name`) name its task. The orgs and the workgroup are stored by the hub's own services in transactions whose
`COMMIT` does not wait for the disk (`stored_org`, `stored_batch`); the routes that create them have their own tests.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
import psycopg

from agent_hub.events.store import CONTENT_FREE_KINDS, CONTENT_FREE_REF, StoredEvent, append_events
from agent_hub.orgs.genesis import create_org
from agent_hub.orgs.routes import publish_append
from agent_hub.workgroups import session_vm
from tests.platform.hub.orgs.support import SESSION_VM_CPUS, Actor, OrgDraft, World, new_id
from tests.platform.hub.seeding import storing

Json = dict[str, Any]


def stored_org(world: World, founder: Actor | None = None, *, private: bool = False) -> OrgDraft:
    """An org (default: non-private, with a new founder), stored as `POST /v1/orgs` stores it
    (`agent_hub.orgs.routes._create`), but as a test's own data (`storing`): a scene prepares a test and is no request,
    so a stall of the test machine's disk is no slow statement of the route."""
    draft, hub = world.org(founder, private=private), world.hub
    invite = world.platform_invite(draft.founder) if private else None
    body = draft.create_body(invite)
    with storing(hub.pool) as connection:
        created = create_org(
            connection,
            appender=draft.founder.appender,
            genesis=body["genesis"],
            wraps=body["wraps"],
            events=body["events"],
            platform_invite_id=invite,
            now=hub.clock(),
            root_key=hub.config.platform_root_key,
        )
        session_vm.store(connection, [created.default_wg], body["session_vm_cpus"])
    assert created.result is not None
    draft.submitted = len(draft.entries)
    publish_append(created.result, hub.pool)
    return draft


def stored_batch(draft: OrgDraft, by: Actor, wraps: Sequence[Json]) -> None:
    """The pending entries of `draft`, stored as `POST /v1/orgs/{org}/log` stores them
    (`agent_hub.orgs.routes._append`), but as a test's own data, like `stored_org`."""
    pool, entries = draft.world.hub.pool, draft.pending()
    with storing(pool) as connection:
        result = draft.append_on(connection, by, wraps)
        session_vm.store(connection, session_vm.created(entries), SESSION_VM_CPUS)
    draft.submitted = len(draft.entries)
    publish_append(result, pool)


@dataclass
class Scene:
    """The actors and IDs of one org (module docstring)."""

    world: World
    draft: OrgDraft
    admin: Actor
    writer: Actor
    reader: Actor
    device: Actor
    other_device: Actor
    stranger: Actor
    wg: str
    sessions: dict[str, tuple[str, str]] = field(default_factory=dict)

    @classmethod
    def build(cls, world: World) -> Scene:
        draft = stored_org(world)
        admin = draft.founder
        writer, reader = world.user(), world.user()
        # `device` has the smaller ID: of two devices with the same load score the hub places on the smaller ID
        # (ADR-819 section 4), and two UUIDv7 made in the same millisecond have a random order
        device, other_device = sorted((world.device(), world.device()), key=lambda actor: actor.id)
        world.join(draft, writer)
        world.join(draft, reader)
        wg = new_id()
        draft.add("wg_create", admin, wg=wg, epoch=1)
        draft.add("grant", admin, subject=writer.id, wg=wg, access="write")
        draft.add("grant", admin, subject=reader.id, wg=wg, access="read")
        stored_batch(draft, admin, draft.wraps(admin, "wg", wg, 1, [admin, writer, reader]))
        world.join(draft, device, wgs={wg: "device"})
        world.join(draft, other_device, wgs={wg: "device"})
        stranger = stored_org(world).founder
        return cls(world, draft, admin, writer, reader, device, other_device, stranger, wg)

    @property
    def org(self) -> str:
        return self.draft.id

    @property
    def lh(self) -> int:
        return len(self.draft.entries) - 1

    def org_event(self, author: Actor, kind: str = "org.profile", **extra: Any) -> Json:
        return self.draft.event(author, kind, **extra)

    def wg_event(self, author: Actor, kind: str = "settings.workgroup", **extra: Any) -> Json:
        extra.setdefault("wg", self.wg)
        return self.draft.event(author, kind, scope="wg", scope_id=extra.pop("scope_id", self.wg), **extra)

    def prompt(self, author: Actor, task: str, **extra: Any) -> Json:
        return self.wg_event(author, "prompt", task=task, **extra)

    def session_event(self, device: Actor, session: str, kind: str = "session.output", **extra: Any) -> Json:
        """A session event of `device`; a `session.tool` or `session.file` carries the runner's mark of a reduced body
        (check 6a of `agent_hub.events.store`) unless `extra` names another `ref`."""
        task = self.sessions[session][0] if session in self.sessions else new_id()
        if kind in CONTENT_FREE_KINDS:
            extra.setdefault("ref", CONTENT_FREE_REF)
        return self.wg_event(device, kind, task=task, session=session, **extra)

    def new_task(self, wg: str | None = None, connection: psycopg.Connection[Any] | None = None) -> str:
        """A task row of `wg` (default: the scene's workgroup) as the tasks area stores it, without a session; in
        `connection`'s transaction when given."""
        task, now = new_id(), self.world.hub.clock()
        statement = (
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)"
        )
        values = (task, self.org, wg or self.wg, self.writer.id, now, now, now)
        if connection is not None:
            connection.execute(statement, values)
            return task
        with storing(self.world.hub.pool) as own:
            own.execute(statement, values)
        return task

    def start_session(
        self, device: Actor | None = None, *, wg: str | None = None, placed: bool = True
    ) -> tuple[str, str]:
        """A task and a session on `device` (default: the scene's device; none when not `placed`), as the tasks area
        stores them."""
        now = self.world.hub.clock()
        target = wg or self.wg
        with storing(self.world.hub.pool) as connection:
            task = self.new_task(target, connection)
            session = new_id()
            connection.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
                (session, task, self.org, target, self.writer.id, (device or self.device).id if placed else None, now),
            )
        self.sessions[session] = (task, target)
        return task, session

    def post(self, actor: Actor, *events: Json, notify: list[bool] | None = None, **options: Any) -> httpx.Response:
        items: list[Json] = []
        for index, event in enumerate(events):
            item: Json = {"event": event}
            if notify is not None:
                item["notify"] = notify[index]
            items.append(item)
        return actor.browser.post("/v1/events", json={"events": items}, **options)

    def append(
        self, actor: Actor, *events: Json, now: datetime | None = None, origin_seqs: list[int] | None = None
    ) -> list[StoredEvent]:
        """`append_events` in its own committed transaction (devices and direct service calls)."""
        hub = self.world.hub
        with storing(hub.pool) as connection:
            return append_events(
                connection,
                list(events),
                actor.id,
                now=now or hub.clock(),
                root_key=hub.config.platform_root_key,
                origin_seqs=origin_seqs,
            )

    def read(self, actor: Actor, scope_id: str | None = None, **query: str) -> httpx.Response:
        return actor.browser.get(f"/v1/scopes/{scope_id or self.wg}/events", params=query)

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)


def connect(url: str) -> psycopg.Connection[Any]:
    """An autocommit connection (LISTEN)."""
    return psycopg.connect(url, autocommit=True)
