"""The scene of the guest link suite (ML-06, first part): two platform devices with signed clients, an unsigned client
for the guests, and a guest that holds its own Ed25519 key and signs its sign-in and its reports as the program of the
work image does (`images/workvm/files/usr/local/sbin/workvm-guestlink`)."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from agent_hub.crypto.encoding import format_time
from agent_hub.guestlink import store
from tests.platform.hub.conftest import HubHarness, SignedClient
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World

LINKS = "/v1/device/guest-links"
ENROLL = "/v1/guest/enroll"
HEALTH = "/v1/guest/health"
VM = "wvm-0a1b2c3d"
SESSION_VM = "vm-0a1b2c3d"
"""A session VM (ML-06, second part); its link needs a `hub.vm` row on the device (`Bench.place`)."""


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


@dataclass
class Guest:
    """The guest of one work VM: its own key, its code, its link and the number of its last report."""

    code: str
    key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    link: str | None = None
    seq: int = 0
    vm: str | None = None

    @property
    def public_key(self) -> str:
        return b64u(self.key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))

    def enroll_body(self, code: str | None = None) -> dict[str, Any]:
        sent = code or self.code
        proof = self.key.sign(f"{store.ENROLL_CONTEXT}\n{sent}\n{self.public_key}".encode("ascii"))
        return {"schema": "guest-enroll/v1", "code": sent, "public_key": self.public_key, "proof": b64u(proof)}

    def health_body(
        self,
        hub: HubHarness,
        *,
        helper_ok: bool = True,
        jobs: int = 0,
        seq: int | None = None,
        sent_at: str | None = None,
    ) -> dict[str, Any]:
        """A signed report over the text of `store.health_text`, the next number unless `seq` names one, sent now
        unless `sent_at` names another time."""
        assert self.link is not None
        if seq is None:
            self.seq += 1
            seq = self.seq
        sent_at = sent_at or format_time(hub.clock())
        helper = "true" if helper_ok else "false"
        text = "\n".join((store.HEALTH_CONTEXT, self.link, str(seq), sent_at, "120", helper, str(jobs)))
        return {
            "schema": "guest-health/v1",
            "link": self.link,
            "seq": seq,
            "sent_at": sent_at,
            "uptime_s": 120,
            "helper_ok": helper_ok,
            "jobs_running": jobs,
            "sig": b64u(self.key.sign(text.encode("ascii"))),
        }


@dataclass
class Bench:
    """Two platform devices of one hub, their signed clients and an unsigned client for the guests."""

    hub: HubHarness
    world: World
    device: Actor
    other: Actor
    client: SignedClient
    other_client: SignedClient
    guest_client: SignedClient

    @classmethod
    def build(cls, world: World, fleet: Fleet) -> Bench:
        device, other = world.device("platform"), world.device("platform")
        return cls(world.hub, world, device, other, fleet.client(device), fleet.client(other), world.hub.client())

    def linked(self, vm: str = VM, *, client: SignedClient | None = None) -> Guest:
        """A new link of `vm` from the device (or `client`'s device), as a guest that holds its code; the kind follows
        the ID's form (ML-06, second part: `vm-<8 hex>` is a session VM)."""
        kind = "work" if vm.startswith("wvm-") else "session"
        answer = (client or self.client).post(LINKS, json={"vm_kind": kind, "vm_id": vm})
        assert answer.status_code == 200, answer.text
        return Guest(code=answer.json()["code"])

    def enrolled(self, vm: str = VM, *, client: SignedClient | None = None) -> Guest:
        """A guest that signed in with its code."""
        guest = self.linked(vm, client=client)
        answer = self.guest_client.post(ENROLL, json=guest.enroll_body())
        assert answer.status_code == 200, answer.text
        guest.link = answer.json()["link"]
        return guest

    def states(self, client: SignedClient | None = None, *, kind: str | None = None) -> dict[str, str]:
        params = {} if kind is None else {"kind": kind}
        answer = (client or self.client).get(LINKS, params=params)
        assert answer.status_code == 200, answer.text
        return {item["vm_id"]: item["state"] for item in answer.json()["links"]}

    def place(self, vm: str = SESSION_VM, *, device: Actor | None = None, state: str = "running") -> None:
        """A session VM the hub places on the device (or on `device`), as `hub.vm` holds it."""
        now = self.hub.clock()
        with self.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib,"
                " created_at, state_at) VALUES (%s, %s, NULL, %s, 'golden-1', 1, 2048, 15, %s, %s)",
                (vm, (device or self.device).id, state, now, now),
            )

    def rows(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        return self.world.rows(query, *params)
