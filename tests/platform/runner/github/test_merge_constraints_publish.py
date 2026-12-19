"""U-RUN-contexts (ADR-1316 D-7, ADR-1660 amendment of 2026-12-19): the device publishes the merge constraints of each
of its workgroups to the hub (`agent_runner.contexts.constraints`), against the runner store of the rig (its workgroup
holds a verified settings event) and a hub that answers like `PUT /v1/device/workgroups/{wg}/merge-constraints` (every
body checked against the contract).

Red on the old state: no device told the hub any constraint, so the hub's own merges had none to apply."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.contexts import constraints
from agent_runner.contexts.cache import Cache
from agent_runner.contexts.env import ContextEnv
from agent_runner.operations import settings as workgroup_settings
from agent_runner.sync.http import HubRefusal, HubTransportError

from ..reconcile.rig import pid
from ..sessions.kit import ORG, WG
from ..sync.fakehub import SCHEMAS
from .run10_kit import R10, run10
from .test_merge_base import world

OTHER = pid("a/wg/other")
"""A workgroup of the device without any settings event."""


@dataclass
class Hub:
    """`PUT /v1/device/workgroups/{wg}/merge-constraints`: the bodies sent by workgroup; `queued` answers or errors in
    order, else the kept constraints."""

    sent: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    queued: list[Any] = field(default_factory=list)

    async def request(self, method: str, target: str, body: Any = None) -> dict[str, object]:
        assert method == "PUT"
        assert SCHEMAS.errors("api/device-workgroup-merge-constraints-put.request.json", body) == []
        wg = target.removeprefix("/v1/device/workgroups/").removesuffix("/merge-constraints")
        assert target == constraints.TARGET.format(wg=wg)
        self.sent.append((wg, body))
        if self.queued:
            found = self.queued.pop(0)
            if isinstance(found, BaseException):
                raise found
        return {
            **body,
            "published_kind": "device",
            "published_by": pid("a/device"),
            "published_at": "2027-01-15T08:00:00.000Z",
            "current": True,
        }


def environment(r: R10, hub: Hub, tmp: Path) -> ContextEnv:
    return ContextEnv(
        sessions=r.ok.kit.session_env,
        hub=hub,
        signing_key=Ed25519PrivateKey.generate(),
        cache=Cache(tmp / "contexts"),
        scratch=tmp,
    )


def workgroups() -> list[tuple[str, str]]:
    return [(ORG, WG), (ORG, OTHER), (ORG, WG)]


async def stored(r: R10) -> tuple[str, int]:
    async with r.ok.env.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT event_id::text, scope_seq FROM runner.workgroup_settings WHERE wg_id = %s", (WG,)
        )
        row = await cur.fetchone()
    assert row is not None
    return str(row[0]), int(row[1])


def test_every_workgroup_is_published_once_and_the_defaults_without_settings(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=world())
    hub = Hub()

    async def body(r: R10) -> None:
        env = environment(r, hub, tmp_path)
        published = constraints.Published()
        event, seq = await stored(r)
        assert await constraints.round(env, published, workgroups) == 2
        async with r.ok.kit.session_env.transaction() as conn:
            settings = await workgroup_settings.load(conn, r.ok.kit.session_env.storage_key, WG)
        assert dict(hub.sent) == {
            WG: constraints.body_of(settings, seq, event),
            OTHER: constraints.body_of(workgroup_settings.DEFAULTS, 0, None),
        }
        assert hub.sent[1][1]["merge_criteria"] == {
            "passed_verdicts": 0,
            "verdict_profile": "review",
            "checks_green": False,
            "github_approvals": 0,
        }
        assert await constraints.round(env, published, workgroups) == 0  # answered: not sent again
        assert len(hub.sent) == 2
        async with r.ok.env.pool.connection() as conn:  # a newer stored event is published in the next round
            await conn.execute("UPDATE runner.workgroup_settings SET scope_seq = scope_seq + 5 WHERE wg_id = %s", (WG,))
        assert await constraints.round(env, published, workgroups) == 1
        assert (hub.sent[-1][0], hub.sent[-1][1]["scope_seq"]) == (WG, seq + 5)

    run10(store_dsn, github, tmp_path, body)


def test_the_workgroups_come_from_the_device_book(monkeypatch: Any) -> None:
    from agent_runner.orgs import book  # noqa: PLC0415

    seen: list[Any] = []

    class Book:
        def assignments(self) -> list[tuple[str, str]]:
            return [(ORG, WG)]

    def book_for(context: Any) -> Book:
        seen.append(context)
        return Book()

    monkeypatch.setattr(book, "book_for", book_for)
    context = object()
    env: Any = type("Env", (), {"sessions": type("Sessions", (), {"context": context})()})()
    assert constraints.book_assignments(env)() == [(ORG, WG)]
    assert seen == [context]


def test_refusals_and_failures(store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: Any) -> None:
    github = start_github(world=world())
    hub = Hub()
    lines: list[str] = []

    async def body(r: R10) -> None:
        env = environment(r, hub, tmp_path)
        monkeypatch.setattr(env, "line", lines.append)
        published = constraints.Published()
        hub.queued = [
            HubRefusal(409, "conflict", {"reason": constraints.STALE}),
            HubRefusal(409, "conflict", {"reason": constraints.MISMATCH}),
        ]
        first, second = sorted([WG, OTHER])  # a round goes through the workgroups in their order
        assert await constraints.round(env, published, workgroups) == 0
        assert lines == [
            f"merge_constraints_refused wg={first} code=conflict reason=settings_stale",
            f"merge_constraints_refused wg={second} code=conflict reason=constraints_mismatch",
        ]
        # the stale one is sent again, the mismatch not
        assert await constraints.round(env, published, workgroups) == 1
        assert [wg for wg, _body in hub.sent] == [first, second, first]
        published.done.clear()
        hub.queued = [HubTransportError("hub_unreachable")]
        assert await constraints.round(env, published, workgroups) == 0  # the round ends at the failure
        assert len(hub.sent) == 4
        assert lines[-1] == "merge_constraints_failed reason=hub_unreachable"

        async def unreadable(conn: Any, key: bytes, wg: str) -> Any:
            return workgroup_settings.UNREADABLE

        monkeypatch.setattr(workgroup_settings, "load", unreadable)
        assert await constraints.round(env, published, workgroups) == 1  # only the workgroup without settings
        assert hub.sent[-1][0] == OTHER
        assert lines[-1] == f"merge_constraints_unreadable wg={WG}"

    run10(store_dsn, github, tmp_path, body)
