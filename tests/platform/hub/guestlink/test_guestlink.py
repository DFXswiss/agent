"""U-HUB-guestlink (ML-06, first part; ADR-2020 D-2020-7 and D-2020-9; contracts/changes/ML-06.md): the guest of a
work VM speaks to the hub itself, behind the switch `guest_hub_link`.

- `POST /v1/device/guest-links`: a platform device gets a new link of its work VM with a single-use code; the hub keeps
  only the code's hash, and a device makes at most `LINKS_MAX` links within `RECENT`.
- `POST /v1/guest/enroll`: the guest signs in once, before the code ends, with its own key and a proof of it; a used,
  ended or unknown code is `404`, a wrong proof `401 signature_invalid`; the enrollment is kept in the history, never
  the code's hash.
- `POST /v1/guest/health`: a report is taken once (`seq`), only with the guest's own signature and a time near the
  hub's; nothing else of the VM is stored.
- `GET /v1/device/guest-links`: the hub decides the state of each of the device's recent links - `live`, `pending`,
  `silent` - one per work VM, never another device's.
- An organization's own device gets `403`; with the switch off no route exists (`404`).
- The models refuse what the contract refuses (the fixtures of `contracts/fixtures/api/*guest*`).
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from agent_hub.crypto.ids import uuid7
from agent_hub.guestlink import store
from agent_hub.guestlink.models import EnrollRequest, HealthRequest, LinkRequest
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.guestlink.support import ENROLL, HEALTH, LINKS, VM, Bench, Guest, b64u
from tests.platform.hub.orgs.support import World

INVALID = {"contract": False}


def _b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# --- the link --------------------------------------------------------------------------------------------------------


def test_a_link_holds_the_hash_of_its_single_use_code_only(bench: Bench) -> None:
    answer = bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": VM}).json()
    assert answer["hub"] == bench.hub.config.public.origin
    code = _b64u_decode(answer["code"])
    assert len(code) == store.CODE_BYTES
    [(device, vm, kind, digest, expires, created, key, enrolled)] = bench.rows(
        "SELECT device_id, vm_id, vm_kind, enroll_hash, enroll_expires_at, created_at, public_key, enrolled_at"
        " FROM hub.guest_link WHERE id = %s::uuid",
        answer["link"],
    )
    assert (str(device), vm, kind) == (bench.device.id, VM, "work")
    assert bytes(digest) == hashlib.sha256(code).digest()
    assert expires - created == store.ENROLL_TTL
    assert (key, enrolled) == (None, None)
    assert answer["code"] not in json.dumps(bench.rows("SELECT row_to_json(g)::text FROM hub.guest_link g"))


def test_a_device_makes_a_bounded_number_of_links(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "LINKS_MAX", 3)
    for index in range(3):
        bench.linked(f"wvm-0000000{index}")
    refused = bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": "wvm-00000009"})
    assert refused.status_code == 429
    assert refused.json()["error"] == "rate_limited"
    bench.linked("wvm-00000009", client=bench.other_client)  # another device is not counted
    bench.hub.clock.advance(store.RECENT.total_seconds() + 1)
    bench.linked("wvm-00000009")


# --- the enrollment --------------------------------------------------------------------------------------------------


def test_a_code_signs_in_once_and_the_enrollment_is_kept_without_the_hash(bench: Bench) -> None:
    guest = bench.linked()
    first = bench.guest_client.post(ENROLL, json=guest.enroll_body())
    assert first.status_code == 200
    assert first.json()["report_s"] == store.REPORT_S
    link = first.json()["link"]
    [(key,)] = bench.rows("SELECT public_key FROM hub.guest_link WHERE id = %s::uuid", link)
    assert b64u(bytes(key)) == guest.public_key
    again = Guest(code=guest.code)  # another key with the same code
    second = bench.guest_client.post(ENROLL, json=again.enroll_body())
    assert (second.status_code, second.json()["error"]) == (404, "not_found")
    [(kept,)] = bench.rows("SELECT public_key FROM hub.guest_link WHERE id = %s::uuid", link)
    assert bytes(kept) == bytes(key)
    [(op, old, sel_kind, sel_id)] = bench.rows(
        "SELECT op, old_values, sel_kind, sel_id::text FROM hub.row_history WHERE table_name = 'guest_link'"
    )
    assert (op, sel_kind, sel_id) == ("update", "device", bench.device.id)
    assert set(old) == {"enrolled_at"}  # the enrollment, never the code's hash


def test_an_ended_or_unknown_code_and_a_wrong_proof_sign_in_nobody(bench: Bench) -> None:
    ended = bench.linked("wvm-00000001")
    unknown = Guest(code=b64u(bytes(32)))
    wrong = bench.linked("wvm-00000002")
    body = wrong.enroll_body()
    body["proof"] = Guest(code=wrong.code).enroll_body()["proof"]  # signed by another key
    bench.hub.clock.advance(store.ENROLL_TTL.total_seconds() + 1)
    assert bench.guest_client.post(ENROLL, json=ended.enroll_body()).json()["error"] == "not_found"
    assert bench.guest_client.post(ENROLL, json=unknown.enroll_body()).json()["error"] == "not_found"
    refused = bench.guest_client.post(ENROLL, json=body)
    assert (refused.status_code, refused.json()["error"]) == (401, "signature_invalid")
    assert bench.rows("SELECT count(*) FROM hub.guest_link WHERE enrolled_at IS NOT NULL") == [(0,)]


# --- the reports -----------------------------------------------------------------------------------------------------


def test_a_report_is_taken_once_with_the_guests_signature(bench: Bench) -> None:
    guest = bench.enrolled()
    taken = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub, jobs=2))
    assert (taken.status_code, taken.json()) == (200, {"report_s": store.REPORT_S})
    assert bench.rows(
        "SELECT seq, uptime_s, jobs_running, helper_ok, heard_at IS NOT NULL FROM hub.guest_link WHERE id = %s::uuid",
        guest.link,
    ) == [(1, 120, 2, True, True)]
    replayed = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub, seq=1))
    assert (replayed.status_code, replayed.json()["error"]) == (401, "nonce_replayed")
    forged = Guest(code=guest.code, link=guest.link, seq=guest.seq)  # another key
    refused = bench.guest_client.post(HEALTH, json=forged.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "signature_invalid")
    body = guest.health_body(bench.hub)
    body["jobs_running"] = 3  # changed after it was signed
    assert bench.guest_client.post(HEALTH, json=body).json()["error"] == "signature_invalid"
    assert bench.rows("SELECT seq, jobs_running FROM hub.guest_link WHERE id = %s::uuid", guest.link) == [(1, 2)]


def test_a_report_of_another_time_or_an_unknown_link_is_refused(bench: Bench) -> None:
    guest = bench.enrolled()
    late = guest.health_body(bench.hub)
    bench.hub.clock.advance(store.TIME_WINDOW.total_seconds() + 1)
    assert bench.guest_client.post(HEALTH, json=late).json()["error"] == "time_skew"
    stranger = Guest(code=guest.code, link=uuid7())
    refused = bench.guest_client.post(HEALTH, json=stranger.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_unknown")
    pending = bench.linked("wvm-00000003")
    [(link,)] = bench.rows("SELECT id FROM hub.guest_link WHERE vm_id = 'wvm-00000003'")
    pending.link = str(link)
    assert bench.guest_client.post(HEALTH, json=pending.health_body(bench.hub)).json()["error"] == "key_unknown"


# --- the state -------------------------------------------------------------------------------------------------------


def test_the_hub_decides_the_state_of_each_link(bench: Bench) -> None:
    guest = bench.enrolled()
    bench.linked("wvm-00000004")  # never signs in
    assert bench.states() == {VM: "pending", "wvm-00000004": "pending"}
    bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert bench.states()[VM] == "live"
    bench.hub.clock.advance(store.LIVE.total_seconds() + 1)
    assert bench.states() == {VM: "silent", "wvm-00000004": "silent"}
    bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub, helper_ok=False))
    assert bench.states()[VM] == "silent"  # heard, but its job helper did not answer
    bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert bench.states()[VM] == "live"
    bench.hub.clock.advance(store.RECENT.total_seconds() + 1)
    assert bench.states() == {}  # neither made nor heard recently: no VM's answer any more


def test_a_device_reads_only_its_own_links_and_the_enrolled_one_of_each_vm(bench: Bench) -> None:
    """Decision 4 of Review 1: a newer code of the same VM that is never used (a restarted device asked again, and a
    VM that holds a link signs in no more) never hides the VM's enrolled, heard link."""
    old = bench.enrolled()
    bench.guest_client.post(HEALTH, json=old.health_body(bench.hub))
    bench.hub.clock.advance(1)
    bench.linked()  # a newer, unenrolled link of the same VM
    bench.linked("wvm-00000006")  # a VM whose guest has not signed in yet
    bench.enrolled("wvm-00000005", client=bench.other_client)
    found = bench.client.get(LINKS).json()
    assert {item["vm_id"]: (item["link"], item["state"], item["enrolled"]) for item in found["links"]} == {
        VM: (old.link, "live", True),
        "wvm-00000006": (found["links"][0]["link"], "pending", False),
    }
    assert found["report_s"] == store.REPORT_S
    assert bench.states(bench.other_client) == {"wvm-00000005": "pending"}
    bench.hub.clock.advance(store.ENROLL_TTL.total_seconds() + 1)  # the unused code lapses: the live link stays
    bench.guest_client.post(HEALTH, json=old.health_body(bench.hub))
    assert bench.states()[VM] == "live"


def test_the_bound_counts_the_links_made_not_the_links_that_report(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 5 of Review 1: links made more than `RECENT` ago count no more against the bound, also while their guests
    report."""
    monkeypatch.setattr(store, "LINKS_MAX", 3)
    guests = [bench.enrolled(f"wvm-0000001{index}") for index in range(3)]
    bench.hub.clock.advance(store.RECENT.total_seconds() + 1)
    for guest in guests:  # they keep reporting, so they are recent, but they were made long ago
        assert bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub)).status_code == 200
    bench.linked("wvm-00000019")
    bench.linked("wvm-0000001a")
    bench.linked("wvm-0000001b")
    refused = bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": "wvm-0000001c"})
    assert (refused.status_code, refused.json()["error"]) == (429, "rate_limited")


def test_the_device_state_names_the_links_to_a_platform_device(world: World, fleet: Fleet, bench: Bench) -> None:
    """Decision 2 of Review 1: `guest_links` true to a platform device while the switch is on, absent to an
    organization's own device, so its runner calls neither route."""
    assert bench.client.get("/v1/device/state").json()["guest_links"] is True
    scene = org_device_scene(world)
    assert "guest_links" not in fleet.client(scene.device).get("/v1/device/state").json()


# --- who may call, and the switch -------------------------------------------------------------------------------------


def test_an_organizations_own_device_is_forbidden(world: World, fleet: Fleet, bench: Bench) -> None:
    scene = org_device_scene(world)
    client = fleet.client(scene.device)
    assert client.post(LINKS, json={"vm_kind": "work", "vm_id": VM}).status_code == 403
    assert client.get(LINKS).status_code == 403
    assert bench.rows("SELECT count(*) FROM hub.guest_link") == [(0,)]


@switched_off
def test_no_route_exists_while_the_switch_is_off(bench: Bench) -> None:
    guest = Guest(code=b64u(bytes(32)), link=uuid7())
    assert bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": VM}, extensions=INVALID).status_code == 404
    assert bench.client.get(LINKS, extensions=INVALID).status_code == 404
    assert bench.guest_client.post(ENROLL, json=guest.enroll_body(), extensions=INVALID).status_code == 404
    assert bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub), extensions=INVALID).status_code == 404
    assert bench.rows("SELECT count(*) FROM hub.guest_link") == [(0,)]
    assert "guest_links" not in bench.client.get("/v1/device/state").json()


# --- the models and the contract -------------------------------------------------------------------------------------


MODELS: dict[str, type[BaseModel]] = {
    "api/device-guest-link.request": LinkRequest,
    "api/guest-enroll.request": EnrollRequest,
    "api/guest-health.request": HealthRequest,
}


def _fixtures(kind: str) -> list[tuple[str, Path]]:
    return [(name, path) for name in MODELS for path in sorted((CONTRACTS / "fixtures" / name / kind).glob("*.json"))]


@pytest.mark.parametrize(("name", "path"), _fixtures("valid"), ids=lambda v: v if isinstance(v, str) else v.stem)
def test_the_models_take_every_valid_body(name: str, path: Path) -> None:
    MODELS[name].model_validate(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize(("name", "path"), _fixtures("invalid"), ids=lambda v: v if isinstance(v, str) else v.stem)
def test_the_models_refuse_every_invalid_body(name: str, path: Path) -> None:
    with pytest.raises(ValidationError):
        MODELS[name].model_validate(json.loads(path.read_text(encoding="utf-8")))
