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
- Session VMs (second part): a link only for the device `hub.vm` places the VM on, an ID that fits the kind, the bound
  of links per kind, `states` of the kind asked for, and the end of the VM.
- The models refuse what the contract refuses (the fixtures of `contracts/fixtures/api/*guest*`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import BaseModel, ValidationError

from agent_hub import features
from agent_hub.auth import gate
from agent_hub.crypto.ids import uuid7
from agent_hub.device.state import OMIT, StateRequest
from agent_hub.guestlink import device_state, store
from agent_hub.guestlink.models import EndRequest, EnrollRequest, HealthRequest, LinkRequest
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.guestlink.support import ENROLL, HEALTH, LINKS, SESSION_VM, VM, Bench, Guest, b64u
from tests.platform.hub.orgs.support import World
from tests.platform.hub.scheduler.test_runner_version_timing import V7

INVALID = {"contract": False}
END = LINKS + "/end"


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
    bench.hub.clock.advance(gate.TIME_WINDOW_SECONDS + 1)  # the signature gate's window, the only one (Review 2, C3)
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
    # the hub names how long a device may take `live` as a VM's answer after its own (Review 2, C2: E-76)
    assert found["own_ask_max_s"] == store.OWN_ASK_MAX_S == 600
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


# --- the end of a link (Review 2, fix 1) ---------------------------------------------------------------------------


def test_a_deleted_vm_ends_its_links_and_a_copied_key_reports_no_more(bench: Bench) -> None:
    guest = bench.enrolled()
    assert bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub)).status_code == 200
    [(seen,)] = bench.rows("SELECT seen_at FROM hub.guest_link WHERE id = %s::uuid", guest.link)
    assert bench.client.post(END, json={"vm_id": VM}).json() == {"ended": 1}
    bench.hub.clock.advance(5)
    copied = Guest(code=guest.code, key=guest.key, link=guest.link, seq=guest.seq)  # the key, copied out of the VM
    refused = bench.guest_client.post(HEALTH, json=copied.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    ended = bench.rows("SELECT seen_at, seq, end_reason FROM hub.guest_link WHERE id = %s::uuid", guest.link)
    assert ended == [(seen, 1, "deleted")]
    assert bench.states() == {}  # an ended link is no VM's answer
    assert bench.client.post(END, json={"vm_id": VM}).json() == {"ended": 0}  # a repeat ends nothing more
    assert bench.other_client.post(END, json={"vm_id": VM}).json() == {"ended": 0}  # another device's VM of the name


def test_a_newer_enrolled_link_of_the_vm_supersedes_the_older(bench: Bench) -> None:
    older = bench.enrolled()
    bench.hub.clock.advance(1)
    newer = bench.enrolled()  # the same VM of the device signed in again
    refused = bench.guest_client.post(HEALTH, json=older.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert bench.guest_client.post(HEALTH, json=newer.health_body(bench.hub)).status_code == 200
    assert bench.rows("SELECT end_reason FROM hub.guest_link WHERE id = %s::uuid", older.link) == [("superseded",)]
    found = bench.client.get(LINKS).json()["links"]
    assert [(item["link"], item["state"]) for item in found] == [(newer.link, "live")]


def test_the_links_of_a_retired_device_end_with_it(bench: Bench) -> None:
    """ADR-5845: no VM of a retired device reports or signs in any more; another device's VMs do."""
    guest, unused = bench.enrolled(), bench.linked("wvm-00000007")
    elsewhere = bench.enrolled("wvm-00000008", client=bench.other_client)
    assert bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub)).status_code == 200
    with bench.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
            " WHERE id = %s",
            (bench.hub.clock(), bench.world.user().id, bench.device.id),
        )
    refused = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert bench.rows("SELECT seq FROM hub.guest_link WHERE id = %s::uuid", guest.link) == [(1,)]
    late = bench.guest_client.post(ENROLL, json=unused.enroll_body())
    assert (late.status_code, late.json()["error"]) == (404, "not_found")
    assert bench.guest_client.post(HEALTH, json=elsewhere.health_body(bench.hub)).status_code == 200


def test_a_link_older_than_its_age_bound_reports_no_more(bench: Bench) -> None:
    guest = bench.enrolled()
    bench.hub.clock.advance(store.LINK_AGE_MAX.total_seconds() - 1)
    assert bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub)).status_code == 200
    bench.hub.clock.advance(2)
    refused = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert bench.states() == {}


def test_a_report_of_an_impossible_date_is_a_client_error(bench: Bench) -> None:
    """Fix 4 of Review 2: a time of the contract's form that is no date (February 31), correctly signed."""
    guest = bench.enrolled()
    refused = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub, sent_at="2026-02-31T12:00:00.000Z"))
    assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid")
    assert bench.rows("SELECT seq FROM hub.guest_link WHERE id = %s::uuid", guest.link) == [(0,)]


# --- the issuance bound under concurrency (Review 2, fix 2) -------------------------------------------------------


def test_two_issuances_at_the_bound_make_one_link(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """The count and the insert hold together under the device's issuance lock: while another transaction makes the
    device's last link within the bound, a second request is answered `429` at once (never waits), and after that
    transaction the bound is full."""
    monkeypatch.setattr(store, "LINKS_MAX", 3)
    bench.linked("wvm-00000021")
    bench.linked("wvm-00000022")
    with bench.hub.pool.connection() as connection, connection.transaction():
        store.issue(
            connection,
            uuid.UUID(bench.device.id),
            LinkRequest(vm_kind="work", vm_id="wvm-00000023"),
            clock=bench.hub.clock,
            hub="https://agent.example.org",
        )
        busy = bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": "wvm-00000024"})
        assert (busy.status_code, busy.json()["error"], busy.headers["Retry-After"]) == (429, "rate_limited", "1")
    full = bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": "wvm-00000025"})
    assert (full.status_code, full.json()["error"]) == (429, "rate_limited")
    assert bench.rows("SELECT count(*) FROM hub.guest_link WHERE device_id = %s::uuid", bench.device.id) == [(3,)]


def test_two_codes_of_one_vm_signed_in_at_once_leave_one_identity_and_nobody_waits(bench: Bench) -> None:
    """Fix 4 of Review 2, second pass: two sign-ins of one VM with different codes (and the VM's end) change the VM's
    rows under the VM's link lock, never waited for. While the first holds it, the second sign-in and the end are
    answered `429` with `Retry-After: 1` at once; asked again after the first, the second code finds its link
    superseded (`404`), and exactly one identity of the VM reports."""
    first, second = bench.linked(), bench.linked()
    with bench.hub.pool.connection() as connection, connection.transaction():
        answer = store.enroll(connection, EnrollRequest.model_validate(first.enroll_body()), clock=bench.hub.clock)
        first.link = answer["link"]
        busy = bench.guest_client.post(ENROLL, json=second.enroll_body())
        assert (busy.status_code, busy.json()["error"], busy.headers["Retry-After"]) == (429, "rate_limited", "1")
        gone = bench.client.post(END, json={"vm_id": VM})
        assert (gone.status_code, gone.json()["error"], gone.headers["Retry-After"]) == (429, "rate_limited", "1")
    again = bench.guest_client.post(ENROLL, json=second.enroll_body())
    assert (again.status_code, again.json()["error"]) == (404, "not_found")
    assert bench.guest_client.post(HEALTH, json=first.health_body(bench.hub)).status_code == 200
    live = bench.rows("SELECT count(*) FROM hub.guest_link WHERE vm_id = %s AND enrolled_at IS NOT NULL", VM)
    assert live == [(1,)]
    assert bench.client.get(LINKS).json()["links"][0]["link"] == first.link


# --- only live links are ended, and a report holds the VM's lock (Review 2 of #2235 at 94bde651) -------------------


def test_codes_that_lapsed_unused_are_never_read_or_written_by_a_sign_in_or_an_end(bench: Bench) -> None:
    """Defect 1: a VM whose codes lapsed unused over many issuance windows (here 300 of them, never ended, as a lapse
    writes nothing) - the sign-in of a new code and the VM's end write only its live links: the enrolled one and the
    codes that may still sign in. The lapsed rows stay as they are and fire no history row."""
    bench.enrolled()
    now = bench.hub.clock()
    with bench.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, created_at,"
            f" seen_at) SELECT {V7}, %s::uuid, 'work', %s, sha256(int8send(1000 + n::bigint)),"
            " %s + n * interval '1 minute' + interval '10 minutes', %s + n * interval '1 minute',"
            " %s + n * interval '1 minute' FROM generate_series(1, 300) n",
            (bench.device.id, VM, now - timedelta(days=1), now - timedelta(days=1), now - timedelta(days=1)),
        )
    pending = bench.linked()  # a code that may still sign in
    bench.hub.clock.advance(1)
    newer = bench.enrolled()
    lapsed = "SELECT count(*) FROM hub.guest_link WHERE vm_id = %s AND enrolled_at IS NULL AND ended_at IS NULL"
    assert bench.rows(lapsed, VM) == [(300,)]
    superseded = bench.rows("SELECT count(*) FROM hub.guest_link WHERE end_reason = 'superseded'")
    assert superseded == [(2,)]  # the older enrolled link and the code that may still sign in
    again = bench.guest_client.post(ENROLL, json=pending.enroll_body())
    assert (again.status_code, again.json()["error"]) == (404, "not_found")
    assert bench.client.post(END, json={"vm_id": VM}).json() == {"ended": 1}  # the newer link alone
    assert bench.rows(lapsed, VM) == [(300,)]
    refused = bench.guest_client.post(HEALTH, json=newer.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    # two enrollments, two supersessions and one end: none of the 300 lapsed rows
    assert bench.rows("SELECT count(*) FROM hub.row_history WHERE table_name = 'guest_link'") == [(5,)]


def test_a_code_lapses_before_its_device_may_make_more_links() -> None:
    """Defect 1, the bound of `store._LIVE_OF_VM`: a code signs in only within `ENROLL_TTL`, and a device makes at most
    `LINKS_MAX` links within `RECENT`; with `ENROLL_TTL` not longer than `RECENT`, one VM never has more than
    `LINKS_MAX` codes that may still sign in, whatever lapsed before."""
    assert store.ENROLL_TTL <= store.RECENT


@pytest.mark.parametrize("held_by", ["end", "sign-in"])
def test_a_report_while_another_request_holds_the_vms_lock_never_waits_and_then_is_revoked(
    bench: Bench, held_by: str
) -> None:
    """Defect 2: the report writes under the VM's link lock, which the end and a sign-in of the VM hold while they
    change its rows. While one holds it, the report is answered `429` with `Retry-After: 1` at once (it never waits for
    the row); after it, the report of the ended or superseded link is `key_revoked`, and nothing was taken."""
    guest = bench.enrolled()
    newer = bench.linked()
    with bench.hub.pool.connection() as connection, connection.transaction():
        if held_by == "end":
            store.end(connection, uuid.UUID(bench.device.id), VM, clock=bench.hub.clock)
        else:
            store.enroll(connection, EnrollRequest.model_validate(newer.enroll_body()), clock=bench.hub.clock)
        busy = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
        assert (busy.status_code, busy.json()["error"], busy.headers["Retry-After"]) == (429, "rate_limited", "1")
    refused = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert bench.rows("SELECT seq FROM hub.guest_link WHERE id = %s::uuid", guest.link) == [(0,)]


@pytest.mark.parametrize("ended_by", ["end", "supersession"])
def test_a_link_that_ends_between_the_read_and_the_lock_is_revoked_not_replayed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    """Defect 2: the VM's end or the sign-in of a newer link commits after the report read its link and before it took
    the VM's lock. The report writes nothing and reads its link again under the lock: `key_revoked`, never
    `nonce_replayed`."""
    guest = bench.enrolled()
    newer = bench.linked()
    plain = store._lock_vm
    raced: list[str] = []

    def racing(connection: Any, device: uuid.UUID, vm_id: str) -> None:
        if not raced:  # once: the end or sign-in below takes the lock through this too
            raced.append(vm_id)
            with bench.hub.pool.connection() as other, other.transaction():
                if ended_by == "end":
                    store.end(other, device, vm_id, clock=bench.hub.clock)
                else:
                    store.enroll(other, EnrollRequest.model_validate(newer.enroll_body()), clock=bench.hub.clock)
        plain(connection, device, vm_id)

    monkeypatch.setattr(store, "_lock_vm", racing)
    refused = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert raced == [VM]
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert bench.rows("SELECT seq FROM hub.guest_link WHERE id = %s::uuid", guest.link) == [(0,)]


@pytest.mark.parametrize("ended_by", ["end", "supersession"])
def test_a_sign_in_that_takes_the_lock_after_its_code_ended_is_refused(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    """Defect 1 of Review 2 of #2336 at 5bf70206: a sign-in arrives one second before its code ends; before it takes
    the VM's lock the code ends, and the VM's end (or the sign-in of a newer code of the VM) takes the lock first,
    skips the ended code and commits. The delayed sign-in reads the hub's time under the lock: `404`, never a link
    after the VM's end, never one that supersedes the newer link."""
    late = bench.linked()
    bench.hub.clock.advance(store.ENROLL_TTL.total_seconds() / 2)
    newer = bench.linked()
    bench.hub.clock.advance(store.ENROLL_TTL.total_seconds() / 2 - 1)  # `late` signs in one second before its end
    plain = store._lock_vm
    answers: list[dict[str, Any]] = []

    def racing(connection: Any, device: uuid.UUID, vm_id: str) -> None:
        if not answers:  # once: the end or the newer sign-in below takes the lock through this too
            answers.append({})
            bench.hub.clock.advance(2)  # `late`'s code ends while its sign-in has not taken the lock yet
            with bench.hub.pool.connection() as other, other.transaction():
                if ended_by == "end":
                    answers[0] = store.end(other, device, vm_id, clock=bench.hub.clock)
                else:
                    body = EnrollRequest.model_validate(newer.enroll_body())
                    answers[0] = store.enroll(other, body, clock=bench.hub.clock)
        plain(connection, device, vm_id)

    monkeypatch.setattr(store, "_lock_vm", racing)
    refused = bench.guest_client.post(ENROLL, json=late.enroll_body())
    assert (refused.status_code, refused.json()["error"]) == (404, "not_found")
    enrolled = "SELECT id::text FROM hub.guest_link WHERE enrolled_at IS NOT NULL AND ended_at IS NULL"
    if ended_by == "end":
        assert answers == [{"ended": 1}]  # the newer code alone: `late`'s had ended
        assert bench.rows(enrolled) == []  # no link after the VM's end
    else:
        assert bench.rows(enrolled) == [(answers[0]["link"],)]  # the newer link stays the VM's identity
    assert bench.rows("SELECT count(*) FROM hub.guest_link WHERE end_reason = 'superseded'") == [(0,)]


# --- one link per VM before the limit (Review 2, fix 3) -----------------------------------------------------------


def test_more_than_the_limit_of_recent_rows_never_hide_a_vms_enrolled_link(bench: Bench) -> None:
    """The statement chooses one link per VM before its limit: 140 newer unused codes of the same VM do not crowd out
    its enrolled link, nor the other VMs."""
    guest = bench.enrolled()
    bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    bench.hub.clock.advance(1)
    now = bench.hub.clock()
    with bench.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.guest_link (id, device_id, vm_kind, vm_id, enroll_hash, enroll_expires_at, created_at,"
            f" seen_at) SELECT {V7}, %s::uuid, 'work', CASE WHEN n <= 140 THEN %s"
            " ELSE 'wvm-e' || lpad(to_hex(n), 7, '0') END, sha256(int8send(n::bigint)), %s, %s + n * interval '1 ms',"
            " %s + n * interval '1 ms' FROM generate_series(1, 150) n",
            (bench.device.id, VM, now + timedelta(minutes=10), now, now),
        )
    found = {item["vm_id"]: (item["link"], item["state"]) for item in bench.client.get(LINKS).json()["links"]}
    assert found[VM] == (guest.link, "live")
    assert len(found) == 11  # the VM and the ten others, each once


# --- who may call, and the switch -------------------------------------------------------------------------------------


def test_an_organizations_own_device_is_forbidden(world: World, fleet: Fleet, bench: Bench) -> None:
    scene = org_device_scene(world)
    client = fleet.client(scene.device)
    assert client.post(LINKS, json={"vm_kind": "work", "vm_id": VM}).status_code == 403
    assert client.get(LINKS).status_code == 403
    assert client.post(END, json={"vm_id": VM}).status_code == 403
    assert bench.rows("SELECT count(*) FROM hub.guest_link") == [(0,)]


def test_the_device_state_section_runs_no_statement(bench: Bench) -> None:
    """Fix 6 of Review 2: the section takes the device's kind the signature gate read with its key and the switch from
    the configuration, so it runs no statement on any branch."""

    class NoStatement:
        def execute(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("the section ran a statement")

    platform = StateRequest(
        connection=cast(Any, NoStatement()),
        device_id=uuid.UUID(bench.device.id),
        view=cast(Any, None),
        now=bench.hub.clock(),
        config=bench.hub.config,
        device_kind="platform",
    )
    assert device_state.provide(platform) == {"guest_links": True}
    assert device_state.provide(replace(platform, device_kind="org")) == {"guest_links": OMIT}
    assert device_state.provide(replace(platform, device_kind=None)) == {"guest_links": OMIT}
    off = replace(platform, config=replace(bench.hub.config, features=features.Switches("prd")))
    assert device_state.provide(off) == {"guest_links": OMIT}


@switched_off
def test_no_route_exists_while_the_switch_is_off(bench: Bench) -> None:
    guest = Guest(code=b64u(bytes(32)), link=uuid7())
    assert bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": VM}, extensions=INVALID).status_code == 404
    assert bench.client.get(LINKS, extensions=INVALID).status_code == 404
    assert bench.client.post(END, json={"vm_id": VM}, extensions=INVALID).status_code == 404
    assert bench.guest_client.post(ENROLL, json=guest.enroll_body(), extensions=INVALID).status_code == 404
    assert bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub), extensions=INVALID).status_code == 404
    assert bench.rows("SELECT count(*) FROM hub.guest_link") == [(0,)]
    assert "guest_links" not in bench.client.get("/v1/device/state").json()


# --- session VMs (ML-06, second part) --------------------------------------------------------------------------------


def test_a_session_vm_is_linked_only_for_the_device_the_hub_places_it_on(bench: Bench) -> None:
    unknown = bench.client.post(LINKS, json={"vm_kind": "session", "vm_id": SESSION_VM})
    assert (unknown.status_code, unknown.json()["error"]) == (404, "not_found")
    # the hub decides when the device asks again, for this VM alone (E-76, Review 2 of #2885)
    assert unknown.headers["Retry-After"] == str(store.UNPLACED_AFTER_S) == "30"
    bench.place(SESSION_VM, device=bench.other)
    elsewhere = bench.client.post(LINKS, json={"vm_kind": "session", "vm_id": SESSION_VM})
    assert (elsewhere.status_code, elsewhere.json()["error"]) == (404, "not_found")
    bench.place("vm-0000dead", state="deleted")
    gone = bench.client.post(LINKS, json={"vm_kind": "session", "vm_id": "vm-0000dead"})
    assert (gone.status_code, gone.json()["error"]) == (404, "not_found")
    assert bench.rows("SELECT count(*) FROM hub.guest_link") == [(0,)]
    bench.linked(SESSION_VM, client=bench.other_client)  # the device the hub places it on
    assert bench.rows("SELECT vm_kind, vm_id, device_id::text FROM hub.guest_link") == [
        ("session", SESSION_VM, bench.other.id)
    ]


def test_the_vm_id_must_fit_the_kind(bench: Bench) -> None:
    bench.place(SESSION_VM)
    for body in ({"vm_kind": "session", "vm_id": VM}, {"vm_kind": "work", "vm_id": SESSION_VM}):
        refused = bench.client.post(LINKS, json=body, extensions=INVALID)
        assert (refused.status_code, refused.json()["error"]) == (400, "request_invalid"), body
    refused = bench.client.get(LINKS, params={"kind": "browser"}, extensions=INVALID)
    assert refused.status_code == 400
    assert bench.rows("SELECT count(*) FROM hub.guest_link") == [(0,)]


def test_a_session_link_reports_and_is_read_only_by_its_kind(bench: Bench) -> None:
    """A session VM's guest signs in and reports as a work VM's does; `states` names it only to a device that asks for
    session VMs, so a runner of the first part never reads an entry outside its contract."""
    bench.place(SESSION_VM)
    work, session = bench.enrolled(VM), bench.enrolled(SESSION_VM)
    for guest in (work, session):
        answer = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
        assert answer.status_code == 200, answer.text
    assert bench.states() == {VM: "live"}
    assert bench.states(kind="work") == {VM: "live"}
    assert bench.states(kind="session") == {SESSION_VM: "live"}
    assert bench.states(bench.other_client, kind="session") == {}


def test_the_bound_of_links_holds_per_kind(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "LINKS_MAX", 2)
    bench.place(SESSION_VM)
    bench.place("vm-00000001")
    bench.linked("wvm-00000001")
    bench.linked("wvm-00000002")
    refused = bench.client.post(LINKS, json={"vm_kind": "work", "vm_id": "wvm-00000003"})
    assert (refused.status_code, refused.json()["error"]) == (429, "rate_limited")
    bench.linked(SESSION_VM)  # the work VMs' links count nothing against the session VMs'
    bench.linked("vm-00000001")
    refused = bench.client.post(LINKS, json={"vm_kind": "session", "vm_id": SESSION_VM})
    assert (refused.status_code, refused.json()["error"]) == (429, "rate_limited")


def test_the_end_of_a_session_vm_ends_its_link(bench: Bench) -> None:
    bench.place(SESSION_VM)
    guest = bench.enrolled(SESSION_VM)
    assert bench.client.post(END, json={"vm_id": SESSION_VM}).json() == {"ended": 1}
    refused = bench.guest_client.post(HEALTH, json=guest.health_body(bench.hub))
    assert (refused.status_code, refused.json()["error"]) == (401, "key_revoked")
    assert bench.states(kind="session") == {}


# --- the models and the contract -------------------------------------------------------------------------------------


MODELS: dict[str, type[BaseModel]] = {
    "api/device-guest-link.request": LinkRequest,
    "api/device-guest-link-end.request": EndRequest,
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
