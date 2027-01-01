"""U-HUB-credentials (timing, rule E-87, ADR-1191 sections 2 and 6), ADR-418 and ADR-1892 as amended on 2026-12-23:
every route of the organization's KAS login (`agent_hub.credentials.orgkas`) and the calls it extends answer within
the maximum for each single call, and every statement of them stays within the maximum.

The volume: the organization holds 200 subscriptions (`test_org_owned_timing._seed`) and its `kas` record;
`RECORDS` records of other owners (`hub.credential`: half other organizations' `kas` records, so the probe of the
unique index `credential_owner_primary` reads among many rows of the kind, half users' records). No production row was
read: the figure is an estimate above production's.

Each route is measured through the hub's application from the request to the last byte of its answer (`slowest`, every
single call of `TRIES`); a write that cannot be repeated with the same body is measured once per call
(`slowest_once`): `TRIES` new versions, `TRIES` moves of an admin's own record from before, each followed by the
removal of the organization's record (named by its ID and version; a removal of an older version, `409
version_conflict`, is repeated), and `ROTATIONS` rotations of the organization's key with the `kas` record and the 200
subscriptions sealed again, uploaded in parts, each request measured on its own. The paths the KAS login adds to
existing routes are measured as well: a user's `PUT /v1/me/credentials/kas` refused with `org_owned`, a device's read
of the organization's `kas` record (`404`), and every refusal of an admin's agent paired to a platform session (`403
human_only` on each route of the KAS login and on the rotation while the organization holds it, the list of its
subscriptions without the `kas` item), and a company write of `PUT /v1/github-identities/{id}` with a new epoch of the
organization's key: `TRIES` versions while the KAS login's author reads the key, and its refusal `409 conflict`
`org_rotate_first` once that author was demoted (the probe of the login's author, `records._kas_author_left`). Every
route is also taken from the hub's own figures (`agent_hub.http.timing`, the measure of ADR-1191 section 2) with the
longest statement of its requests; the bound holds for both figures of every route."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_decode, canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from tests.platform.hub.agents.test_own_identity_areas import admin_agent
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, slowest, status
from tests.platform.hub.github.support import Studio
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.test_org_kas import (
    KAS,
    _body,
    _delete,
    _in_session,
    _org_record,
    _url,
    demote,
)
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch
from tests.platform.hub.subscriptions.test_org_owned_timing import _seed, slowest_once
from tests.platform.hub.subscriptions.test_org_program_subscription_timing import _OTHER_RECORDS, _at_hub
from tests.platform.hub.subscriptions.test_org_rotation_parts import slowest_in_parts

RECORDS = 100_000
"""Records of other owners (`hub.credential`): half other organizations' `kas` records, half users' records."""
SEEDED = ("hub.credential", "hub.subscription_transfer", "hub.subscription_transfer_item")
"""The tables `_seed` and `_volume` fill, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
ROTATIONS = 3
"""Rotations of the organization's key, each a single request measured on its own (a rotation is no repeat)."""


def _own(studio: Studio, owner: Actor) -> dict[str, Any]:
    """An admin's `kas` record from before (version 1 under the admin's `CK`), written as a hub from before did."""
    record = studio.desk.record(owner, KAS, body=_body("-own"))
    now = studio.hub.clock()
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, 'kas', 1, 1, %s, %s, %s, %s, 'user', %s, true)",
        record["header"]["id"],
        owner.id,
        canonical(record["header"]).decode("ascii"),
        b64u_decode(record["ct"]),
        b64u_decode(record["sig"]),
        now,
        now,
    )
    return record


def _volume(studio: Studio, owner: Any, record_id: str) -> None:
    """The records of other owners of the module docstring, copied from the organization's `kas` record by the owner
    connection outside the hub's timing."""
    with owner.transaction():
        owner.execute(_OTHER_RECORDS, {"record": record_id, "count": RECORDS})
    owner.execute("ANALYZE hub.credential")


def _moves(studio: Studio) -> dict[str, float]:
    """`TRIES` moves of the admin's own record to the organization, each followed by the removal of the organization's
    record (both measured once per call); the admin's record of the next move is written outside the measure."""
    admin = studio.scene.admin
    moved, removed = 0.0, 0.0
    for _ in range(TRIES):
        own = _own(studio, admin)
        body = {"record": _org_record(studio, own["header"]["id"], 2, admin), "expected_version": 1}
        moved = max(moved, slowest_once(lambda b=body: status(admin.browser.post(_url(studio, "/move"), json=b), 200)))
        named = (own["header"]["id"], 2)
        removed = max(removed, slowest_once(lambda n=named: status(_delete(admin, studio, n), 200)))
    return {"POST /v1/orgs/{org}/kas/move": moved, "DELETE /v1/orgs/{org}/kas": removed}


def _rotations(
    studio: Studio, recipients: list[Actor], record_id: str, version: int, ids: list[str]
) -> dict[str, float]:
    """The slowest requests of `ROTATIONS` rotations of the organization's key by its admin, each sealing the `kas`
    record (stored at `version`) and the 200 subscriptions (stored at version 1) again under the next epoch; the
    records are sealed outside the measure, and come in parts (`slowest_in_parts`): each part and each end is measured
    on its own."""
    admin = studio.scene.admin
    worst = (0.0, 0.0)
    for step in range(1, 1 + ROTATIONS):
        epoch = 1 + step
        sealed = [_org_record(studio, record_id, version + step, admin, epoch=epoch)]
        sealed += [
            studio.desk.record(
                studio.org_actor,
                first_program.KIND,
                record_id=rid,
                version=1 + step,
                epoch=epoch,
                author=admin,
                key=studio.org_key(epoch),
                body=first_program._body(),
            )
            for rid in ids
        ]
        part, end = slowest_in_parts(studio, epoch, sealed, recipients, slowest_once)
        worst = max(worst[0], part), max(worst[1], end)
    base = "POST /v1/orgs/{org}/credentials/rotations/{id}"
    return {
        f"{base}/{name} (the kas record and 200 subscriptions)": seconds
        for name, seconds in zip(("records", "finish"), worst, strict=True)
    }


def _session_refusals(session: Actor, studio: Studio, record_id: str, version: int) -> dict[str, float]:
    """The refusals of an admin's agent paired to a platform session (`orgkas.admit`, "Never to a session"): `403
    human_only` on every route of the KAS login and on the rotation while the organization holds it, and the list of
    the organization's subscriptions without the `kas` item; none of them changes anything, so each is repeated."""
    record = {"record": _org_record(studio, record_id, version + 1, session), "expected_version": version}
    rotation = {"epoch": studio.org_epoch() + 1, "wraps": [studio.wrap(session, 2, session)], "records": []}
    org, path = studio.org, f"/v1/orgs/{studio.org}"

    def listed() -> None:
        answer = session.browser.get(f"{path}/subscriptions")
        status(answer, 200)
        assert all(item["kind"] != KAS for item in answer.json()["program_records"])

    return {
        "GET /v1/orgs/{org}/kas (session: 403)": slowest(lambda: status(session.browser.get(_url(studio)), 403)),
        "PUT /v1/orgs/{org}/kas (session: 403)": slowest(
            lambda: status(session.browser.put(_url(studio), json=record), 403)
        ),
        "DELETE /v1/orgs/{org}/kas (session: 403)": slowest(
            lambda: status(_delete(session, studio, (record_id, version)), 403)
        ),
        "POST /v1/orgs/{org}/kas/reveal (session: 403)": slowest(
            lambda: status(
                session.browser.post(_url(studio, "/reveal"), json={"record_id": record_id, "version": version}), 403
            )
        ),
        "POST /v1/orgs/{org}/kas/move (session: 403)": slowest(
            lambda: status(session.browser.post(_url(studio, "/move"), json=record), 403)
        ),
        "GET /v1/orgs/{org}/subscriptions (session: without the kas item)": slowest(listed),
        "POST /v1/orgs/{org}/credentials/rotate (session: 403 while the kas record is held)": slowest(
            lambda: status(session.browser.post(f"/v1/orgs/{org}/credentials/rotate", json=rotation), 403)
        ),
    }


def _other_kas_paths(studio: Studio) -> dict[str, float]:
    """The two paths of existing routes the KAS login adds: a user's `PUT /v1/me/credentials/kas` refused with
    `org_owned` while `org_kas` and `org_subscriptions` are on, and a device's read of the organization's `kas` record,
    which no device reads (the kind condition of `get_device_credential`: `404`)."""
    writer, device = studio.scene.writer, studio.desk.client(studio.scene.device)
    record = studio.desk.record(writer, KAS, body=_body("-user"))
    return {
        "PUT /v1/me/credentials/{kind} (kas: 403 org_owned)": slowest(
            lambda: status(studio.desk.put(writer, record, 0), 403)
        ),
        "GET /v1/device/credentials/{owner}/{kind} (the organization's kas: 404)": slowest(
            lambda: status(device.get(f"/v1/device/credentials/{studio.org}/kas"), 404)
        ),
    }


def _unmeasured(monkeypatch: pytest.MonkeyPatch, at_hub: timing.Timings, step: Callable[[], object]) -> None:
    """`step` outside the hub's figures of the test (a change of the verified log is no route of this test)."""
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    step()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)


def _company_writes(studio: Studio, record_id: str) -> float:
    """`TRIES` versions of a company record, each with a new epoch of the organization's key, while the organization's
    KAS login has an author that reads the key: the probe of the login's author passes (`records._kas_author_left`)."""
    worst = 0.0
    for version in range(1, 1 + TRIES):
        record = studio.company(record_id=record_id, version=version)
        worst = max(worst, slowest_once(lambda r=record, v=version: status(studio.put_company(r, v - 1), 200)))
    return worst


def _rotate_first(
    studio: Studio, monkeypatch: pytest.MonkeyPatch, at_hub: timing.Timings, record_id: str
) -> dict[str, float]:
    """A company write refused with `409 conflict` `org_rotate_first`: an admin stores the KAS login and is demoted in
    the verified log (both outside the figures), so the login's author reads the key no more; the refusal changes
    nothing, so it is repeated."""
    author = studio.scene.writer
    _unmeasured(monkeypatch, at_hub, lambda: studio.promote(author))
    kas = {"record": _org_record(studio, uuid7(), 1, author), "expected_version": 0}
    status(author.browser.put(_url(studio), json=kas), 200)
    _unmeasured(monkeypatch, at_hub, lambda: demote(studio, author))
    record = studio.company(record_id=record_id, version=1 + TRIES)
    return {
        "PUT /v1/github-identities/{id} (company: 409 org_rotate_first)": slowest(
            lambda: status(studio.put_company(record, TRIES), 409)
        )
    }


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_of_the_organizations_kas_login_answer_within_the_maximum(
    desk: Any, owner: Any, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    # an admin's agent paired to a platform session: a reader of the organization's key like its admin
    session = _in_session(studio, admin_agent(desk).actor)
    recipients = [scene.device, scene.other_device, admin, session]
    status(_key_epoch(studio, 1, recipients), 200)
    _job, ids = _seed(studio)
    first = _org_record(studio, uuid7(), 1, admin)
    record_id = first["header"]["id"]
    status(admin.browser.put(_url(studio), json={"record": first, "expected_version": 0}), 200)
    _volume(studio, owner, record_id)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call (CONTRIBUTING.md)
    # the hub's own figures of every request and statement from here on (`agent_hub.http.timing`, ADR-1191)
    at_hub = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)
    figures = {
        "GET /v1/orgs/{org}/kas": slowest(lambda: status(admin.browser.get(_url(studio)), 200)),
        "POST /v1/orgs/{org}/kas/reveal": slowest(
            lambda: status(
                admin.browser.post(_url(studio, "/reveal"), json={"record_id": record_id, "version": 1}), 200
            )
        ),
        "GET /v1/orgs/{org}/subscriptions (program_records with the kas record)": slowest(
            lambda: status(admin.browser.get(f"/v1/orgs/{studio.org}/subscriptions"), 200)
        ),
    }
    worst = 0.0
    for version in range(2, 2 + TRIES):
        body = {"record": _org_record(studio, record_id, version, admin), "expected_version": version - 1}
        worst = max(worst, slowest_once(lambda b=body: status(admin.browser.put(_url(studio), json=b), 200)))
    figures["PUT /v1/orgs/{org}/kas"] = worst
    figures.update(_rotations(studio, recipients, record_id, 1 + TRIES, ids))
    company = uuid7()
    figures["PUT /v1/github-identities/{id} (company, new epoch, the kas author a reader)"] = _company_writes(
        studio, company
    )
    figures.update(_other_kas_paths(studio))
    figures.update(_session_refusals(session, studio, record_id, 1 + TRIES + ROTATIONS))
    # a delete of a version the client showed before the stored one: refused, nothing changes, so it is repeated
    figures["DELETE /v1/orgs/{org}/kas (409 version_conflict)"] = slowest(
        lambda: status(_delete(admin, studio, (record_id, 1)), 409)
    )
    status(_delete(admin, studio), 200)
    figures.update(_moves(studio))
    figures.update(_rotate_first(studio, monkeypatch, at_hub, company))
    figures.update(_at_hub(at_hub))
    report(figures)
    assert "at the hub: POST /v1/orgs/{org}/kas/move" in figures, figures
    assert all(seconds < BOUND for seconds in figures.values()), figures
