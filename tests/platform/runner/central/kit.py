"""Test kit of the central-executor suites (ADR-538 step P2): a world with a second certified platform device, the
hub's hand-over endpoints on the rig's hub (requests and answers validated against the contracts) and the central
section of the desired state."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from agent_runner.crypto import central as crypto
from agent_runner.crypto.log import vectors as v
from agent_runner.crypto.log.platform import verify_platform_log
from agent_runner.orgs.book import book_for
from agent_runner.sync.http import HubTransportError

from ..credentials.kit import ALICE, DEVICE, CredHub, Env, pid, world_with_users
from ..reconcile.rig import World

Json = dict[str, Any]
OTHER = "sdev"
TARGET = "/v1/device/renewal-handovers"
CONFIRM = f"{TARGET}/confirm"
DESIRED: Json = {"quota_poll_owners": [], "subscriptions": {"api": 1}}

__all__ = ["ALICE", "DEVICE", "OTHER", "Env", "pid"]


def world_with_other() -> World:
    """The world of the credential suites with a second platform device the platform log certifies (`sdev`)."""
    world = world_with_users()
    found = v.secrets(OTHER)
    world.platform.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires=v.EXPIRES)
    world.platform.certify(OTHER)
    return world


def head(env: Env) -> int:
    return len(env.world.platform.entries) - 1


def certificate(env: Env, device: str, *, seq: int | None = None, root: str = "root") -> Json:
    """The central certificate of `device` at the head of the platform log (or `seq`), signed by `root`."""
    return crypto.make_certificate(v.identity(root).sig, device=pid(device), seq=head(env) if seq is None else seq)


def central(env: Env, *executors: str, functions: tuple[str, ...] = ("measurement",), **more: Any) -> Json:
    """The desired state with the section `central`: the named executors' certificates, the flag and the hub's
    platform-log head (the head of the world's log unless `platform_head` says otherwise)."""
    section = {
        "api": 4,
        "functions": list(functions),
        "executor": DEVICE in executors,
        "certificates": [certificate(env, name) for name in executors],
        "operations": [],
        "routed": [],
        "renewals": [],
        "platform_head": head(env),
        **more,
    }
    return {**DESIRED, "central": section}


def reverify(env: Env) -> None:
    """The device verifies the platform log of the world again (after an entry was added)."""
    book_for(env.context).platform = verify_platform_log(env.world.platform.entries, v.sig_pk("root"))


@dataclass
class HandoverHub:
    """`POST /v1/device/renewal-handovers` and its confirmation (03-api.md section 4.16a), installed on a rig hub."""

    hub: CredHub
    answer: Json | tuple[int, Json] = field(
        default_factory=lambda: {"handed": True, "confirmed": False, "outcome": None}
    )
    confirm_answer: tuple[int, Json] = (200, {})
    posts: list[Json] = field(default_factory=list)
    confirms: list[Json] = field(default_factory=list)
    down: bool = False
    answers: list[Json | tuple[int, Json]] = field(default_factory=list)
    """The answers of the next hand-overs, before `answer`."""

    def install(self) -> HandoverHub:
        original = self.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            if method == "POST" and target in (TARGET, CONFIRM) and self.down:
                raise HubTransportError("hub_unreachable")
            if method == "POST" and target == TARGET:
                self.hub.check("api/device-renewal-handovers-post.request.json", body)
                self.posts.append(body)
                answer = self.answers.pop(0) if self.answers else self.answer
                if isinstance(answer, tuple):
                    return answer
                self.hub.check("api/device-renewal-handovers-post.response.json", answer)
                return 200, dict(answer)
            if method == "POST" and target == CONFIRM:
                self.hub.check("api/device-renewal-handovers-confirm.request.json", body)
                self.confirms.append(body)
                return self.confirm_answer
            found: tuple[int, dict[str, Any]] = original(method, target, body)
            return found

        self.hub.route = route  # type: ignore[method-assign]
        return self


MINTED = "/v1/device/minted-handovers"
MINTED_CONFIRM = f"{MINTED}/confirm"


@dataclass
class MintedHub:
    """`POST /v1/device/minted-handovers` and its confirmation (03-api.md section 4.16a, step P4), installed on a rig
    hub; requests and answers are held against their contracts."""

    hub: CredHub
    answer: Json | tuple[int, Json] = field(
        default_factory=lambda: {"handed": True, "confirmed": False, "outcome": None}
    )
    confirm_answer: tuple[int, Json] = (200, {})
    posts: list[Json] = field(default_factory=list)
    confirms: list[Json] = field(default_factory=list)
    down: bool = False

    def install(self) -> MintedHub:
        original = self.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            if method == "POST" and target in (MINTED, MINTED_CONFIRM) and self.down:
                raise HubTransportError("hub_unreachable")
            if method == "POST" and target == MINTED:
                self.hub.check("api/device-minted-handovers-post.request.json", body)
                self.posts.append(body)
                if isinstance(self.answer, tuple):
                    return self.answer
                self.hub.check("api/device-minted-handovers-post.response.json", self.answer)
                return 200, dict(self.answer)
            if method == "POST" and target == MINTED_CONFIRM:
                self.hub.check("api/device-minted-handovers-confirm.request.json", body)
                self.confirms.append(body)
                return self.confirm_answer
            found: tuple[int, dict[str, Any]] = original(method, target, body)
            return found

        self.hub.route = route  # type: ignore[method-assign]
        return self
