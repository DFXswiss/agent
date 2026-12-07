"""`POST /v1/invites/lookup` (anon, 03-api.md section 4.1, ADR-005): the platform and the org form, the proof of the
code (`lookup_sig`) an org answer requires, the single refusal `invite_unknown` for unknown, used, revoked and expired
invitations and for a missing or wrong proof (no oracle), the audit row and the rate limit. Org invitation rows are
created by HUB-11; the tests seed them directly."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.crypto import invite as invite_codes
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_hub.errors import HubError
from agent_hub.invites.lookup import lookup
from agent_hub.log import vectors as log_vectors
from agent_hub.log.entries import entry_hash
from agent_hub.log.vectors import main_builder
from tests.platform.hub.conftest import HubHarness, uuid7

# The secrets of every code a test seeded, by `invite_id`.
CODES: dict[str, invite_codes.InviteSecrets] = {}


def new_code() -> invite_codes.InviteSecrets:
    found = invite_codes.invite_secrets(invite_codes.generate_code())
    CODES[found.invite_id] = found
    return found


def new_invite_id() -> str:
    return new_code().invite_id


def proof(invite_id: str) -> dict[str, str]:
    """The lookup body with the proof of the code of `invite_id`."""
    return {"invite_id": invite_id, "lookup_sig": invite_codes.sign_lookup(CODES[invite_id])}


def seed_invite(
    hub: HubHarness, *, scope: str = "platform", kind: str = "user", org: UUID | None = None, **columns: Any
) -> str:
    """An invitation row of a new code; `pk_inv` is stored unless `columns` name it (org invitations of the
    membership log pass `pk_inv=None` and the `log_seq` of their `invite` entry)."""
    code = new_code()
    values = {
        "id": code.invite_id,
        "scope": scope,
        "kind": kind,
        "org_id": org,
        "created_at": hub.clock(),
        "expires_at": hub.clock() + timedelta(hours=72),
        "pk_inv": b64u_decode(code.pk_inv),
        **columns,
    }
    names = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    with hub.pool.connection() as connection:
        connection.execute(f"INSERT INTO hub.invite ({names}) VALUES ({marks})", tuple(values.values()))
    return str(values["id"])


def seed_log_invite(hub: HubHarness, org: UUID, label: str, seq: int, kind: str = "user", **columns: Any) -> str:
    """The open invitation row of the vector log's `invite` entry at `seq` (code of `label`): its key is the
    `pk_inv` of that entry."""
    code = log_vectors.secrets(label)
    CODES[code.invite_id] = code
    package = secrets.token_bytes(60)
    columns = {"package_ct": package, **columns}
    return seed_invite(hub, scope="org", kind=kind, org=org, id=code.invite_id, pk_inv=None, log_seq=seq, **columns)


def seed_org_log(hub: HubHarness, count: int) -> tuple[UUID, list[dict[str, object]]]:
    """An org with the first `count` entries of the vector main log stored as HUB-05 stores them."""
    entries = main_builder().entries[:count]
    org = UUID(str(entries[0]["body"]["org"]))
    head = entries[-1]
    with hub.pool.connection() as connection, connection.transaction():
        body0 = entries[0]["body"]
        connection.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, %s, %s)",
            (org, body0["default_wg"], body0["by"], hub.clock(), count - 1, entry_hash(head)),
        )
        for seq, entry in enumerate(entries):
            body = entry["body"]
            connection.execute(
                "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, received_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (org, seq, canonical(entry).decode("ascii"), entry_hash(entry), body["type"], body["by"], hub.clock()),
            )
    return org, entries


def test_a_platform_invitation_answers_the_platform_form(hub: HubHarness) -> None:
    invite_id = seed_invite(hub)
    expected = {"kind": "user", "scope": "platform", "expires_at": "2026-11-24T12:00:00.123Z", "registered": False}
    response = hub.anon.post("/v1/invites/lookup", json={"invite_id": invite_id})
    assert response.status_code == 200
    assert response.json() == expected
    # a proof of the code is accepted and checked for a platform invitation too
    assert hub.anon.post("/v1/invites/lookup", json=proof(invite_id)).json() == expected
    registered = seed_invite(hub, registered_user=uuid7(), registered_at=hub.clock())
    assert hub.anon.post("/v1/invites/lookup", json={"invite_id": registered}).json()["registered"] is True
    device = seed_invite(hub, kind="device")
    assert hub.anon.post("/v1/invites/lookup", json={"invite_id": device}).json()["kind"] == "device"


@pytest.mark.parametrize(("kind", "label", "seq"), [("user", "bob", 2), ("device", "device", 4)])
def test_an_org_invitation_answers_package_head_and_the_whole_log(
    hub: HubHarness, kind: str, label: str, seq: int
) -> None:
    org, entries = seed_org_log(hub, 5)
    package = secrets.token_bytes(60)
    invite_id = seed_log_invite(hub, org, label, seq, kind=kind, package_ct=package)
    answer = hub.anon.post("/v1/invites/lookup", json=proof(invite_id)).json()
    assert answer == {
        "kind": kind,
        "scope": "org",
        "org_id": str(org),
        "expires_at": "2026-11-24T12:00:00.123Z",
        "registered": False,
        "package_ct": b64u_encode(package),
        "log_head": {"seq": 4, "hash": entry_hash(entries[-1])},
        "log": [json.loads(canonical(entry)) for entry in entries],
    }


def test_an_org_invitation_is_answered_only_with_a_proof_of_its_code(hub: HubHarness) -> None:
    """The whole vector log: the `invite_id` of the open invitation at seq 8 stands in the log itself. Only the proof
    of that invitation's code opens the org answer; no proof, or the proof of another code, answers `invite_unknown`
    and is not audited as an answered lookup."""
    org, entries = seed_org_log(hub, len(main_builder().entries))
    invite_id = seed_log_invite(hub, org, "dave", 8)
    assert cast(dict[str, object], entries[8]["body"])["invite_id"] == invite_id
    other = seed_log_invite(hub, org, "bob", 2)
    refused = [
        {"invite_id": invite_id},
        {"invite_id": invite_id, "lookup_sig": proof(other)["lookup_sig"]},
        {"invite_id": invite_id, "lookup_sig": invite_codes.sign_lookup(log_vectors.secrets("carol"))},
    ]
    for body in refused:
        response = hub.anon.post("/v1/invites/lookup", json=body)
        assert (response.status_code, response.content) == (404, b'{"error":"invite_unknown"}'), body
    with hub.pool.connection() as connection:
        answered = connection.execute("SELECT count(*) FROM hub.audit WHERE action = 'invite.lookup'").fetchone()
    assert answered == (0,)
    answer = hub.anon.post("/v1/invites/lookup", json=proof(invite_id))
    assert answer.status_code == 200
    assert len(answer.json()["log"]) == len(entries)


def test_a_wrong_proof_for_a_platform_invitation_is_refused(hub: HubHarness) -> None:
    invite_id = seed_invite(hub)
    keyless = seed_invite(hub, pk_inv=None)
    for body in (
        {"invite_id": invite_id, "lookup_sig": proof(new_invite_id())["lookup_sig"]},
        # a platform invitation without a known key (created before ADR-043) cannot be proven
        proof(keyless),
    ):
        response = hub.anon.post("/v1/invites/lookup", json=body)
        assert (response.status_code, response.json()) == (404, {"error": "invite_unknown"})


def unknown_cases(hub: HubHarness) -> dict[str, str]:
    org, _entries = seed_org_log(hub, 3)
    package = secrets.token_bytes(40)
    later = hub.clock() + timedelta(minutes=1)
    return {
        "unknown": new_invite_id(),
        "used": seed_invite(hub, used_at=hub.clock(), used_by=uuid7()),
        "revoked": seed_invite(hub, revoked_at=hub.clock()),
        "expired": seed_invite(hub, created_at=hub.clock() - timedelta(days=2), expires_at=hub.clock()),
        "org_used": seed_invite(hub, scope="org", org=org, package_ct=package, used_at=later, used_by=uuid7()),
        "org_package_gone": seed_invite(hub, scope="org", org=org),
        "org_missing": seed_invite(hub, scope="org", org=uuid7(), package_ct=package),
        "org_entry_missing": seed_invite(hub, scope="org", org=org, package_ct=package, pk_inv=None, log_seq=7),
        "org_without_entry": seed_invite(hub, scope="org", org=org, package_ct=package, pk_inv=None),
    }


def test_unknown_used_revoked_and_expired_answer_the_same_refusal(hub: HubHarness) -> None:
    bodies = set()
    for label, invite_id in unknown_cases(hub).items():
        response = hub.anon.post("/v1/invites/lookup", json=proof(invite_id))
        assert response.status_code == 404, label
        bodies.add(response.content)
    assert bodies == {b'{"error":"invite_unknown"}'}


def test_an_org_log_with_a_gap_is_not_answered(hub: HubHarness) -> None:
    org, _entries = seed_org_log(hub, 3)
    invite_id = seed_invite(hub, scope="org", org=org, package_ct=secrets.token_bytes(40))
    with hub.pool.connection() as connection:
        connection.execute("UPDATE hub.org SET log_head_seq = 5 WHERE id = %s", (org,))
        with pytest.raises(HubError) as raised:
            lookup(connection, invite_id, hub.clock(), proof(invite_id)["lookup_sig"])
    assert raised.value.code == "invite_unknown"


def test_answered_lookups_are_audited_without_content(hub: HubHarness) -> None:
    invite_id = seed_invite(hub)
    hub.anon.post("/v1/invites/lookup", json={"invite_id": invite_id})
    hub.anon.post("/v1/invites/lookup", json={"invite_id": new_invite_id()})
    with hub.pool.connection() as connection:
        rows = connection.execute("SELECT action, actor_kind, target_id, detail FROM hub.audit").fetchall()
    assert rows == [
        ("invite.lookup", "anonymous", invite_id, {"invite_id": invite_id, "kind": "user"}),
        # the refused lookup leaves the pipeline's refusal, still without content (ADR-063 section 1)
        (
            "request.refused",
            "anonymous",
            None,
            {"method": "POST", "route": "/v1/invites/lookup", "status": 404, "code": "invite_unknown"},
        ),
    ]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"invite_id": "x"},
        {"invite_id": new_invite_id(), "code": "ABCDE"},
        {"invite_id": 7},
        {"invite_id": new_invite_id(), "lookup_sig": "x"},
        {"invite_id": new_invite_id(), "lookup_sig": 7},
    ],
)
def test_malformed_lookups_are_refused(hub: HubHarness, body: dict[str, Any]) -> None:
    response = hub.anon.post("/v1/invites/lookup", json=body, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")


def test_lookups_are_rate_limited_per_source(hub: HubHarness) -> None:
    invite_id = new_invite_id()
    statuses = [hub.anon.post("/v1/invites/lookup", json={"invite_id": invite_id}).status_code for _ in range(31)]
    assert statuses[:30] == [404] * 30
    assert statuses[30] == 429
    limited = hub.anon.post("/v1/invites/lookup", json={"invite_id": invite_id})
    assert limited.json() == {"error": "rate_limited"}
    assert int(limited.headers["retry-after"]) > 0
    hub.clock.advance(61)
    assert hub.anon.post("/v1/invites/lookup", json={"invite_id": invite_id}).status_code == 404
