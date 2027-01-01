"""Test kit of the KOR-69 suites (Claude subscriptions): the hub's `/v1/device/subscriptions` installed on the rig's
hub (answers and requests validated against the contract), subscription records sealed in the owner's `cred` scope."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from agent_runner.crypto import credential as credential_format
from agent_runner.crypto.encoding import parse_json
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.log import vectors as v
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS

from .kit import WALL, CredHub, address_refusal, ck, make_record, ms, other_record

Json = dict[str, Any]
KIND = "claude_subscription"
PROGRAM_KIND = "openai_subscription"
EVERY_KIND = pytest.mark.parametrize("kind", sorted(SUBSCRIPTION_KINDS))
"""One case per kind of the registry."""


def subscription_body(token: str | None = "double-subscription-token-1", **extra: Any) -> Json:
    body: Json = {"email": "team@example.com", "kind": "setup_token", **extra}
    if token is not None:
        body["token"] = token
    return body


@dataclass
class Served:
    owner_id: str
    primary: bool
    record: Json


@dataclass
class SubscriptionHub:
    """The device endpoints of subscriptions (03-api.md section 6.1), installed on a rig hub."""

    hub: CredHub
    served: dict[str, Served] = field(default_factory=dict)
    refusals: dict[str, tuple[int, Json]] = field(default_factory=dict)
    list_refusals: dict[str, tuple[int, Json]] = field(default_factory=dict)
    raw_lists: dict[str, Json] = field(default_factory=dict)
    put_refusals: list[tuple[int, Json]] = field(default_factory=list)
    puts: list[Json] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    keyless: set[str] = field(default_factory=set)
    """Owners whose key this device lost: reads are `404` and writes `403`, as for a record the hub does not hold
    (`agent_hub.credentials.eligibility.holds`, `writes_for`)."""
    programs: bool = True
    """The hub's feature `multi_agent`: off, the second program's records are unknown and their list is empty."""
    state_api: int | None = None
    """`subscriptions.api` of the device state while `programs` is on (off: 6); None leaves the state as it is."""
    primary_renewal: bool = True
    """The hub takes the renewal of a first-program primary login (`subscriptions.primary_renewal`)."""
    state_refusals: list[tuple[int, Json]] = field(default_factory=list)
    signatures: bool = True
    """The list names the signature of every record; off for an older hub."""

    def hidden(self, owner: str, kind: str) -> bool:
        return owner in self.keyless or (kind == PROGRAM_KIND and not self.programs)

    def state(self, answered: tuple[int, Json]) -> tuple[int, Json]:
        if self.state_refusals:
            return self.state_refusals.pop(0)
        if self.state_api is None:
            return answered
        section: Json = {"api": self.state_api if self.programs else 6, "shared": [], "duplicates": []}
        if self.primary_renewal:
            section["primary_renewal"] = True
        return answered[0], {**answered[1], "subscriptions": section}

    def install(self) -> SubscriptionHub:
        original = self.hub.route

        def route(method: str, target: str, body: Any) -> tuple[int, dict[str, Any]]:
            split = urlsplit(target)
            parts = split.path.strip("/").split("/")
            if parts[:3] == ["v1", "device", "subscriptions"] and len(parts) == 4:
                return self.answer(parts[3]) if method == "GET" else self.put(parts[3], body)
            if method == "GET" and parts == ["v1", "device", "subscriptions"]:
                return self.listing(parse_qs(split.query))
            if parts[:3] == ["v1", "device", "credentials"] and len(parts) == 5 and self.hidden(parts[3], parts[4]):
                return (404, {"error": "not_found"}) if method == "GET" else (403, {"error": "forbidden"})
            answer: tuple[int, dict[str, Any]] = original(method, target, body)
            if method == "GET" and parts == ["v1", "device", "state"]:
                return self.state(answer)
            self.primary_written(method, parts)
            return answer

        self.hub.route = route  # type: ignore[method-assign]
        return self

    def primary_written(self, method: str, parts: list[str]) -> None:
        """A write on the endpoint of a primary record is a write of the same served record."""
        if method != "PUT" or parts[:3] != ["v1", "device", "credentials"] or not SUBSCRIPTION_KINDS & {*parts[4:]}:
            return
        record = self.hub.records.get((parts[3], parts[4]))
        if record is not None:
            self.served[str(record["header"]["id"])] = Served(parts[3], True, record)

    def answer(self, record_id: str) -> tuple[int, Json]:
        self.asked.append(record_id)
        if record_id in self.refusals:
            return self.refusals[record_id]
        found = self.served.get(record_id)
        if found is None or self.hidden(found.owner_id, found.record["header"]["kind"]):
            return 404, {"error": "not_found"}
        answer = {"owner_id": found.owner_id, "primary": found.primary, "record": found.record}
        self.hub.check("api/device-subscription-get.response.json", answer)
        return 200, answer

    def listing(self, query: dict[str, list[str]]) -> tuple[int, Json]:
        kind = query.get("kind", [KIND])[0]
        self.hub.check("api/device-subscriptions-list.request.json", {k: v[0] for k, v in query.items()})
        owner = query["owner_id"][0]
        if owner in self.list_refusals:
            return self.list_refusals[owner]
        if owner in self.raw_lists:
            return 200, self.raw_lists[owner]
        if owner in self.keyless:
            return 404, {"error": "not_found"}
        items = [
            {
                "id": record_id,
                "owner_id": found.owner_id,
                "primary": found.primary,
                "version": found.record["header"]["version"],
                "epoch": found.record["header"]["epoch"],
                "created_at": ms(WALL),
                "updated_at": ms(WALL),
                **({"sig": found.record["sig"]} if self.signatures else {}),
            }
            for record_id, found in sorted(self.served.items())
            if found.owner_id == owner and found.record["header"]["kind"] == kind and not self.hidden(owner, kind)
        ]
        answer = {"subscriptions": items}
        self.hub.check("api/device-subscriptions-list.response.json", answer)
        return 200, answer

    def put(self, record_id: str, body: Any) -> tuple[int, Json]:
        self.hub.check("api/device-subscription-put.request.json", body)
        self.puts.append(body)
        if self.put_refusals:
            return self.put_refusals.pop(0)
        record = body["record"]
        header = credential_format.verify_credential(record, self.hub.device_public)
        owner = body["owner_id"]
        kind = str(header["kind"])
        refused: tuple[int, Json] | None
        if self.hidden(owner, kind):
            refused = 403, {"error": "forbidden"}
        elif kind == PROGRAM_KIND:
            refused = self.refused_program(record_id, owner, body.get("request_id"))
        else:
            refused = self.refused_request(record_id, owner, body.get("request_id"))
        refused = refused or address_refusal(body, kind, owner, self.hub.world.orgs)
        if refused is not None:
            return refused
        if (header["id"], header["owner"]) != (record_id, owner) or kind not in SUBSCRIPTION_KINDS:
            return 400, {"error": "header_invalid"}
        if header["epoch"] != self.hub.ck_epoch:
            return 400, {"error": "epoch_stale"}
        current = self.served.get(record_id)
        version = 0 if current is None else int(current.record["header"]["version"])
        if body["expected_version"] != version or other_record(body, None if current is None else current.record):
            return 409, {"error": "version_conflict", "detail": {"expected": version}}
        self.served[record_id] = Served(owner, False, record)
        return 200, {"version": version + 1}

    def stored(self, record_id: str, owner: str) -> bool:
        """The hub holds the record for `owner`: a write without a request needs that, whatever device sends it
        (`agent_hub.subscriptions.routes._device_write_allowed`)."""
        found = self.served.get(record_id)
        return found is not None and found.owner_id == owner

    def refused_request(self, record_id: str, owner: str, request_id: str | None) -> tuple[int, Json] | None:
        """The hub's rule for a further record of the first program: without a request it is a stored one, a request it
        names is an open one of its owner."""
        if request_id is None:
            return None if self.stored(record_id, owner) else (403, {"error": "forbidden"})
        request = self.hub.stored_requests.get(request_id)
        if request is None or request.closed or request.envelope["header"]["user"] != owner:
            return 403, {"error": "forbidden"}
        return None

    def refused_program(self, record_id: str, owner: str, request_id: str | None) -> tuple[int, Json] | None:
        """The hub's rule for a further record of the second program (ADR-1882): never the primary one; with a request
        an open one, without one only a stored record and the device that renews the organization's records."""
        found = self.served.get(record_id)
        if found is not None and found.primary:
            return 403, {"error": "forbidden"}
        if request_id is None:
            renews = owner in self.hub.renewers and self.stored(record_id, owner)
            return None if renews else (403, {"error": "forbidden"})
        request = self.hub.stored_requests.get(request_id)
        return (403, {"error": "forbidden"}) if request is None or request.closed else None

    def add(
        self,
        body: Json,
        *,
        owner: str,
        kind: str = KIND,
        author: str = "alice",
        primary: bool = False,
        version: int = 1,
        epoch: int = 1,
        record_id: str | None = None,
        ts: float = WALL,
    ) -> str:
        found = record_id or uuid7()
        record = make_record(
            body, owner=owner, kind=kind, version=version, epoch=epoch, author=author, record_id=found, ts=ts
        )
        self.served[found] = Served(owner, primary, record)
        if primary:  # the same record on the endpoint of the primary one
            self.hub.records[(owner, kind)] = record
        return found

    def opened(self, record_id: str, epoch: int | None = None, *, author: str | None = None) -> Json:
        """The body of a served record, opened with the owner's key: one the device wrote, or with `author` one that
        this user wrote (`add`). A record somebody else signed is refused."""
        found = self.served[record_id]
        header = found.record["header"]
        key = ck(found.owner_id, epoch or int(header["epoch"]))
        signed_by = self.hub.device_public if author is None else v.identity(author).sig_public()
        return cast(Json, parse_json(credential_format.open_credential(key, found.record, signed_by)))


def without_program_records(monkeypatch: pytest.MonkeyPatch) -> None:
    """For a scene without a store: this device caches no record by ID, and the hub knows none."""
    from agent_runner.credentials import cache, program_records, subscriptions  # noqa: PLC0415

    @asynccontextmanager
    async def no_store(_pool: Any) -> AsyncIterator[Any]:
        yield None

    async def nothing(*_args: Any) -> None:
        return None

    async def no(*_args: Any) -> bool:
        return False

    monkeypatch.setattr(program_records, "session", no_store)
    monkeypatch.setattr(program_records, "_known_elsewhere", no)
    monkeypatch.setattr(cache, "superseded", no)
    monkeypatch.setattr(subscriptions, "cached", nothing)
    monkeypatch.setattr(subscriptions, "fetch", nothing)
