"""Test support of the milestones suites (ADR-1049): the events scene (an org with `admin`, `writer` (write on `wg`),
`reader` (read on `wg`), `stranger`) and helpers to seal the milestone kinds, call the routes, keep link rows of
pull requests and read rows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import httpx
import psycopg

from agent_hub.crypto.encoding import format_time
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.events.support import Json, Scene
from tests.platform.hub.orgs.support import Actor, World, new_id

SEALED = "A" * 378 + "A"
"""A sealed body of a person's pull-request link in the contract's form (the hub never opens it)."""


def tag(number: int) -> str:
    """A link tag of 43 b64u characters (an HMAC of a pull request; the last character is one the contract allows)."""
    return f"{number:042d}A"


@dataclass(frozen=True)
class Link:
    """A link row of `hub.pr_link`."""

    wg: str
    epoch: int
    tag: str
    task: str

    def body(self) -> Json:
        return {"wg_id": self.wg, "epoch": self.epoch, "tag": self.tag}


@dataclass
class Board:
    """The scene plus the helpers of the milestones suites (module docstring)."""

    scene: Scene

    @classmethod
    def build(cls, world: World) -> Board:
        return cls(Scene.build(world))

    @property
    def hub(self) -> Any:
        return self.scene.world.hub

    @property
    def org(self) -> str:
        return self.scene.org

    @property
    def wg(self) -> str:
        return self.scene.wg

    def now(self) -> datetime:
        found: datetime = self.hub.clock()
        return found

    # --- sealed events ---

    def event(self, author: Actor, kind: str, ref: str, wg: str | None = None) -> Json:
        if wg is None:
            return self.scene.draft.event(author, kind, ref=ref)
        return self.scene.draft.event(author, kind, scope="wg", scope_id=wg, wg=wg, ref=ref)

    # --- routes ---

    def base(self, org: str | None = None) -> str:
        return f"/v1/orgs/{org or self.org}/milestones"

    def create(
        self,
        actor: Actor,
        *,
        milestone: str | None = None,
        wg: str | None = None,
        responsible: Actor | str | None = None,
        day: str = "2026-12-31",
        time: str | None = None,
        zone: str = "UTC",
        event: Json | None = None,
        **options: Any,
    ) -> httpx.Response:
        found = milestone or new_id()
        person = responsible or actor
        target: Json = {"day": day, "zone": zone}
        if time is not None:
            target["time"] = time
        body: Json = {
            "id": found,
            "responsible_id": person if isinstance(person, str) else person.id,
            "target": target,
            "event": event or self.event(actor, "milestone.profile", found, wg),
        }
        if wg is not None:
            body["wg_id"] = wg
        return actor.browser.post(self.base(), json=body, **options)

    def created(self, actor: Actor | None = None, **options: Any) -> str:
        """A milestone created by `actor` (default the admin); its ID."""
        response = self.create(actor or self.scene.admin, **options)
        assert response.status_code == 200, response.text
        return str(response.json()["milestone"]["id"])

    def show(self, actor: Actor, milestone: str, **options: Any) -> httpx.Response:
        return actor.browser.get(f"{self.base()}/{milestone}", **options)

    def shown(self, actor: Actor, milestone: str) -> Json:
        response = self.show(actor, milestone)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def part(self, actor: Actor, milestone: str, part: str, **query: str) -> httpx.Response:
        """One page of the pull requests (`prs`), tasks (`tasks`) or items (`items`) of a milestone."""
        return actor.browser.get(f"{self.base()}/{milestone}/{part}", params=query)

    def listed(self, actor: Actor, **query: str) -> httpx.Response:
        return actor.browser.get(self.base(), params=query)

    def edit(self, actor: Actor, milestone: str, body: Json, **options: Any) -> httpx.Response:
        return actor.browser.put(f"{self.base()}/{milestone}", json=body, **options)

    def cancel(self, actor: Actor, milestone: str) -> httpx.Response:
        return actor.browser.post(f"{self.base()}/{milestone}/cancel", json={})

    def ended_before(self, owner: psycopg.Connection[Any], count: int) -> None:
        """`count` cancelled milestones without a scope, by turns of the organization and of the workgroup, whose last
        change is older than every other one's; written through the owner's connection."""
        owner.execute(
            "INSERT INTO hub.milestone (id, org_id, wg_id, responsible_id, target_day, target_zone, due_at,"
            " cancelled_at, cancelled_by, created_at, created_by, updated_at, updated_by)"
            " SELECT id, %(org)s, CASE WHEN n %% 2 = 0 THEN %(wg)s::uuid END, %(user)s, '2026-12-01',"
            " 'UTC', '2026-12-02', %(at)s, %(user)s, %(at)s, %(user)s, %(at)s - n * interval '1 minute', %(user)s"
            " FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY AS given(id, n)",
            {
                "ids": [new_id() for _ in range(count)],
                "org": self.org,
                "wg": self.wg,
                "user": self.scene.admin.id,
                "at": self.now() - timedelta(days=1),
            },
        )

    def ended_elsewhere(self, owner: psycopg.Connection[Any], wg: str, count: int) -> None:
        """`count` cancelled milestones of the workgroup `wg`, each changed later than those of `ended_before`; written
        through the owner's connection."""
        owner.execute(
            "INSERT INTO hub.milestone (id, org_id, wg_id, responsible_id, target_day, target_zone, due_at,"
            " cancelled_at, cancelled_by, created_at, created_by, updated_at, updated_by)"
            " SELECT id, %(org)s, %(wg)s, %(user)s, '2026-12-01', 'UTC', '2026-12-02', %(at)s, %(user)s, %(at)s,"
            " %(user)s, %(at)s + n * interval '1 second', %(user)s"
            " FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY AS given(id, n)",
            {
                "ids": [new_id() for _ in range(count)],
                "org": self.org,
                "wg": wg,
                "user": self.scene.admin.id,
                "at": self.now() - timedelta(days=1),
            },
        )

    def add_pr(self, actor: Actor, milestone: str, link: Link, **options: Any) -> httpx.Response:
        return actor.browser.post(f"{self.base()}/{milestone}/prs", json=link.body(), **options)

    def end_pr(self, actor: Actor, milestone: str, link: str) -> httpx.Response:
        return actor.browser.post(f"{self.base()}/{milestone}/prs/{link}/end", json={})

    def add_task(self, actor: Actor, milestone: str, task: str) -> httpx.Response:
        return actor.browser.post(f"{self.base()}/{milestone}/tasks", json={"task_id": task})

    def end_task(self, actor: Actor, milestone: str, link: str) -> httpx.Response:
        return actor.browser.post(f"{self.base()}/{milestone}/tasks/{link}/end", json={})

    def add_item(
        self, actor: Actor, milestone: str, item: str | None = None, wg: str | None = None, **options: Any
    ) -> httpx.Response:
        found = item or new_id()
        body = {"id": found, "event": self.event(actor, "milestone.item", found, wg)}
        return actor.browser.post(f"{self.base()}/{milestone}/items", json=body, **options)

    def item(self, actor: Actor, milestone: str, wg: str | None = None) -> str:
        response = self.add_item(actor, milestone, wg=wg)
        assert response.status_code == 200, response.text
        return str(response.json()["item"]["id"])

    def tick(self, actor: Actor, milestone: str, item: str, done: bool = True) -> httpx.Response:
        return actor.browser.put(f"{self.base()}/{milestone}/items/{item}/done", json={"done": done})

    def end_item(self, actor: Actor, milestone: str, item: str) -> httpx.Response:
        return actor.browser.post(f"{self.base()}/{milestone}/items/{item}/end", json={})

    # --- rows the platform keeps for pull requests ---

    def task(self, wg: str | None = None) -> str:
        return self.scene.new_task(wg)

    def link(
        self, task: str | None = None, *, wg: str | None = None, number: int = 1, session: str | None = None
    ) -> Link:
        """A link row of a pull request to a task (`hub.pr_link`): a person's, as `pr link` stores it, or with
        `session` one a session's device registered (only such a link gets an outcome reported)."""
        target = wg or self.wg
        found = Link(target, 1, tag(number), task or self.task(target))
        self.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, sealed, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            found.wg,
            found.epoch,
            found.tag,
            found.task,
            session,
            None if session is not None else self.scene.writer.id,
            SEALED,
            self.now(),
        )
        return found

    def outcome(self, link: Link, outcome: str | None, connection: Any = None) -> None:
        """What the device of the session reported (`agent_hub.tasks.completion._record`): merged, closed, or open; in
        the open transaction of `connection` when one is given."""
        self.execute(
            "UPDATE hub.pr_link SET outcome = %s, outcome_at = %s, outcome_seen_at = %s"
            " WHERE wg_id = %s AND epoch = %s AND tag = %s",
            outcome,
            None if outcome is None else self.now(),
            None if outcome is None else self.now(),
            link.wg,
            link.epoch,
            link.tag,
            connection=connection,
        )

    def watch(self, link: Link, state: str, connection: Any = None) -> None:
        """The merge state the platform keeps for a link (`hub.pr_link_watch`, ADR-608); in the open transaction of
        `connection` when one is given."""
        self.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
            " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = EXCLUDED.state",
            link.wg,
            link.epoch,
            link.tag,
            state,
            self.now(),
            self.now(),
            connection=connection,
        )

    def remove_link(self, link: Link) -> None:
        """A person removed the link row (`pr unlink`)."""
        self.execute(
            "DELETE FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s", link.wg, link.epoch, link.tag
        )

    def second_wg(self, *writers: Actor) -> str:
        """A second workgroup of the organization that only the admin and `writers` (write access) read."""
        draft, admin = self.scene.draft, self.scene.admin
        wg = new_id()
        draft.add("wg_create", admin, wg=wg, epoch=1)
        for writer in writers:
            draft.add("grant", admin, subject=writer.id, wg=wg, access="write")
        response = draft.post(admin, draft.wraps(admin, "wg", wg, 1, [admin, *writers]))
        assert response.status_code == 200, response.text
        return wg

    # --- rows ---

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.scene.world.rows(query, *params)

    def execute(self, query: str, *params: object, connection: Any = None) -> None:
        if connection is not None:
            connection.execute(query, params)
            return
        with self.hub.pool.connection() as own, own.transaction():
            own.execute(query, params)

    def transitions(self, milestone: str) -> list[tuple[Any, ...]]:
        """`(seq, state, reasons, cause, notified is not null)` of every recorded transition."""
        return self.rows(
            "SELECT seq, state, reasons, cause, notified IS NOT NULL FROM hub.milestone_transition"
            " WHERE milestone_id = %s ORDER BY seq",
            milestone,
        )

    def notifications(self, milestone: str) -> list[tuple[Any, ...]]:
        """`(recipient, kind, ref)` of the notifications of a milestone, oldest first."""
        return [
            (str(row[0]), row[1], row[2])
            for row in self.rows(
                "SELECT recipient_id, kind, ref FROM hub.notification WHERE ref LIKE %s ORDER BY created_at, ref",
                f"{milestone}:%",
            )
        ]

    def audit(self, action: str) -> list[tuple[Any, ...]]:
        """`(actor_kind, actor_id, target_id, task_id, detail)` of the audit rows of an action, each checked against
        its detail contract."""
        found = self.rows(
            "SELECT actor_kind, actor_id::text, target_id, task_id::text, detail FROM hub.audit WHERE action = %s"
            " ORDER BY seq",
            action,
        )
        for row in found:
            contracts_registry().validate(f"audit/{action}.json", row[4])
        return found


def at(moment: datetime) -> str:
    return format_time(moment)
