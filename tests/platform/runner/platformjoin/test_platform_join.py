"""U-RUN-platformjoin (ADR-471, rule E-50): the reconcile step signs the device's own `device_assign_org` for every
organization of `platform_join` in the desired state and sends it to the hub; it signs only on a certified platform
device, only for its own certification, only where its verified copy allows its own join, and skips a refusal."""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_runner.crypto.log.entries import log_text, signature_valid
from agent_runner.platformjoin import reconcile
from agent_runner.reconcile.engine import Run
from agent_runner.registry import reconcile_steps
from agent_runner.sync.http import HubRefusal

DEVICE = "01900000-0000-7000-8000-0000000000d1"
ORG_A = "01900000-0000-7000-8000-0000000000a1"
ORG_B = "01900000-0000-7000-8000-0000000000b1"
ORG_C = "01900000-0000-7000-8000-0000000000c1"
HASH = "BgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgYGBgY"
Json = dict[str, Any]


@dataclass
class Book:
    """The parts of `OrgBook` the step reads."""

    org_device: bool = False
    certified: bool = True
    seq: int | None = 7
    logs: dict[str, Any] = field(default_factory=dict)
    device_id: str = DEVICE

    def certification(self) -> Any:
        return None if self.seq is None else SimpleNamespace(seq=self.seq)


def copy(*, self_joined: bool = True, removed: bool = False, assigned: bool = False) -> Any:
    """A verified copy of an org in which the device is a principal (the parts `verify.platform_join` reads)."""
    principal = SimpleNamespace(id=DEVICE, self_joined=self_joined, active=not removed)
    state = SimpleNamespace(principals={DEVICE: principal}, org_assignments={DEVICE: 2} if assigned else {})
    return SimpleNamespace(state=state)


@dataclass
class Client:
    """`run.sync.client`: records the requests and refuses the organizations of `refuse`."""

    refuse: dict[str, str] = field(default_factory=dict)
    sent: list[tuple[str, str, Json]] = field(default_factory=list)

    async def request(self, method: str, target: str, body: Json) -> Json:
        self.sent.append((method, target, body))
        code = self.refuse.get(body["org_id"])
        if code is not None:
            raise HubRefusal(409, code)
        return {"head": {"seq": body["entry"]["body"]["seq"], "hash": HASH}}


def item(org: str, seq: int = 7, head: int = 3) -> Json:
    return {"org_id": org, "platform_seq": seq, "log_head": {"seq": head, "hash": HASH}}


def make_run(desired: Json | None, book: Book, client: Client, key: Ed25519PrivateKey) -> tuple[Run, io.StringIO]:
    log = io.StringIO()
    context = SimpleNamespace(log=log, identity=SimpleNamespace(keys=SimpleNamespace(signing_key=lambda: key)))
    run = Run(context=context, sync=SimpleNamespace(client=client), book=book, desired=desired)  # type: ignore[arg-type]
    return run, log


def test_the_step_is_registered_after_the_catch_up() -> None:
    steps = {step.name: step.order for step in reconcile_steps("agent_runner")}
    assert steps["platformjoin"] == 85 > steps["catchup"]


def test_the_device_signs_its_own_join_for_every_offered_org() -> None:
    key = Ed25519PrivateKey.generate()
    client = Client(refuse={ORG_B: "peer_outdated"})
    run, log = make_run({"platform_join": [item(ORG_A), item(ORG_B, head=9)]}, Book(), client, key)
    asyncio.run(reconcile.step(run))
    assert [(method, target, body["org_id"]) for method, target, body in client.sent] == [
        ("POST", "/v1/device/platform-join", ORG_A),
        ("POST", "/v1/device/platform-join", ORG_B),
    ]
    entry = client.sent[0][2]["entry"]
    body = entry["body"]
    assert {name: body[name] for name in ("org", "seq", "prev", "type", "by", "v", "device", "platform_seq")} == {
        "org": ORG_A,
        "seq": 4,
        "prev": HASH,
        "type": "device_assign_org",
        "by": DEVICE,
        "v": 1,
        "device": DEVICE,
        "platform_seq": 7,
    }
    assert signature_valid(key.public_key().public_bytes_raw(), entry["sig"], log_text(body))
    assert client.sent[1][2]["entry"]["body"]["seq"] == 10
    lines = log.getvalue().splitlines()
    assert f"runner.platform_join joined org={ORG_A}" in lines
    assert f"runner.platform_join refused org={ORG_B} code=peer_outdated" in lines
    assert lines[-1] == "runner.platform_join done joined=1 refused=1"


def test_nothing_is_signed_outside_its_own_certification() -> None:
    key = Ed25519PrivateKey.generate()
    malformed = [
        {**item(ORG_A), "log_head": {"seq": True, "hash": HASH}},
        {**item(ORG_A), "log_head": {"seq": "3", "hash": HASH}},
        {**item(ORG_A), "log_head": {"seq": 3, "hash": None}},
    ]
    offered = {"platform_join": [item(ORG_A, seq=8), item(ORG_B), "junk", {"org_id": 5}, *malformed, item(ORG_C)]}
    client = Client()
    run, _log = make_run(offered, Book(logs={ORG_B: copy(assigned=True)}), client, key)
    asyncio.run(reconcile.step(run))
    # another certification, an org it is assigned to already and malformed items are skipped
    assert [body["org_id"] for _m, _t, body in client.sent] == [ORG_C]


def test_it_joins_again_only_where_its_verified_copy_allows_it() -> None:
    """ADR-471: taken out by an admin (also for lost platform access) it joins again; never after an admin's `remove`
    or an admin's own assignment."""
    key = Ed25519PrivateKey.generate()
    orgs = [f"01900000-0000-7000-8000-0000000000e{n}" for n in range(4)]
    logs = {
        orgs[0]: copy(),
        orgs[1]: copy(removed=True),
        orgs[2]: copy(self_joined=False),
        orgs[3]: copy(assigned=True),
    }
    client = Client()
    run, _log = make_run({"platform_join": [item(org) for org in orgs]}, Book(logs=logs), client, key)
    asyncio.run(reconcile.step(run))
    assert [body["org_id"] for _m, _t, body in client.sent] == [orgs[0]]
    for book in (Book(org_device=True), Book(certified=False), Book(seq=None)):
        client = Client()
        run, log = make_run({"platform_join": [item(ORG_A)]}, book, client, key)
        asyncio.run(reconcile.step(run))
        assert (client.sent, log.getvalue()) == ([], "")


def test_without_a_desired_state_or_items_nothing_happens() -> None:
    key = Ed25519PrivateKey.generate()
    for desired in (None, {}, {"platform_join": "x"}):
        client = Client()
        run, log = make_run(desired, Book(), client, key)
        asyncio.run(reconcile.step(run))
        assert (client.sent, log.getvalue()) == ([], "")
    capped = {"platform_join": [item(f"01900000-0000-7000-8000-{n:012x}") for n in range(60)]}
    client = Client()
    run, _log = make_run(capped, Book(), client, key)
    asyncio.run(reconcile.step(run))
    assert len(client.sent) == reconcile.MAX_JOINS
