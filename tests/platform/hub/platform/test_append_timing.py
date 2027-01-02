"""U-HUB-platform (timing, ADR-1191 section 6): `POST /v1/platform/log` answers every batch its contract allows within
its maximum, on a real PostgreSQL.

Volume: a log that already holds `STORED` invitations, as many as the volume data set has open
(`scripts/hub_test_volume.py`, `VOLUME["platform_invites"]`), appended in its batches of `VOLUME_BATCH`; then one batch
of `MAX_LOG_ENTRIES` entries of each kind, which makes the log longer with every case:

- user and device invitations;
- certifications of as many enrolled devices, in batches of the most one request may hold (`MAX_CERTIFICATIONS`), and
  their ends in one, each device assigned to an organization it joined by itself and to a workgroup of it, so that every
  end owes a rotation;
- platform access given to as many organizations and taken again, so that each of them owes a rotation;
- the switch `open_platform_access` turned on and off in turn;
- certifications of users, and the role `support` for each of them and taken again, while each of the organizations has
  a release to support;
- at the end, on a log of more than ten thousand entries, the longest batch: as many certifications as it may hold, of
  devices whose enrollment the hub did not store, and ends of such devices up to `MAX_LOG_ENTRIES`.

On each device that ends a main session works whose owner's agent is an orchestrator, so each end revokes one.

Each call is measured by the hub itself, from the request to the last byte of its answer: its line `hub.request`
(`agent_hub.http.timing`). Beside it the test prints the statements of each call by their shape, with their number and
their time together, so a slow call names what it spent."""

from __future__ import annotations

import logging
import re
import secrets
from collections import defaultdict
from collections.abc import Iterator, Sequence
from typing import Any

import pytest

from agent_hub.crypto import invite as invite_codes
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.device.features import LOG_ADMIT, LOG_POLICY, LOG_SUPPORT
from agent_hub.http import maximum, timing
from agent_hub.platform.routes import MAX_LOG_ENTRIES
from agent_hub.platform.rules import MAX_CERTIFICATIONS
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, HubHarness, uuid7
from tests.platform.hub.platform.conftest import (
    CAPACITY,
    FORMER_CAPACITY,
    Enrolled,
    Platform,
    new_org,
    new_user,
    orchestrators,
    released,
)
from tests.platform.hub.quiet import quiet

ROUTE = "/v1/platform/log"
STORED = 1000
VOLUME_BATCH = 500
SEEDED = (
    "hub.platform_entry",
    "hub.invite",
    "hub.audit",
    "hub.device",
    "hub.org",
    "hub.org_device",
    "hub.wg_device",
    "hub.support_release",
    "hub.task",
    "hub.session",
    "hub.agent",
)
LINE = re.compile(
    rf"hub\.request method=POST route={ROUTE} .*status=200 ms=([0-9.]+) .*statements=(\d+) db_ms=([0-9.]+)"
)
Body = dict[str, object]


class Measured(logging.Handler):
    """The hub's own lines of the successful appends: `(ms, statements, ms in the database)`."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.found: list[tuple[float, int, float]] = []

    def emit(self, record: logging.LogRecord) -> None:
        line = LINE.match(record.getMessage())
        if line is not None:
            self.found.append((float(line[1]), int(line[2]), float(line[3])))


@pytest.fixture
def lines() -> Iterator[Measured]:
    logger, found = logging.getLogger(timing.LOGGER), Measured()
    level = logger.level
    logger.addHandler(found)
    logger.setLevel(logging.INFO)
    yield found
    logger.removeHandler(found)
    logger.setLevel(level)


class Calls:
    """Posts batches one by one and keeps each one's figures."""

    def __init__(self, plat: Platform, lines: Measured, monkeypatch: pytest.MonkeyPatch) -> None:
        self.plat, self.lines = plat, lines
        self.took: dict[str, float] = {}
        self.noted: list[tuple[str, float]] = []
        done = timing.statement_done

        def note(query: Any, seconds: float, *, command: bool = False, fixed: timing.Shape | None = None) -> None:
            shape = fixed or (timing.command_shape(query) if command else timing.shape_of(query))
            self.noted.append((shape.text, seconds))
            done(query, seconds, command=command, fixed=fixed)

        monkeypatch.setattr(timing, "statement_done", note)

    def send(self, name: str, bodies: Sequence[Body]) -> None:
        """Append `bodies` as one batch, measured under `name`."""
        plat = self.plat
        entries = plat.chain(*bodies)
        self.noted.clear()
        response = plat.hub.root.post("/v1/platform/log", json={"expected_seq": len(plat.entries), "entries": entries})
        assert response.status_code == 200, response.text
        noted = list(self.noted)
        plat.entries.extend(entries)
        ms, statements, database = self.lines.found[-1]
        self.took[name] = ms / 1000
        print(f"\nE-87 {name}: {ms:.1f} ms, {statements} statements, {database:.1f} ms in the database")
        shapes: dict[str, list[float]] = defaultdict(list)
        for text, seconds in noted:
            shapes[text].append(seconds)
        for text, each in sorted(shapes.items(), key=lambda item: -sum(item[1]))[:6]:
            print(f"  {len(each)} x {sum(each) * 1000:.1f} ms, the slowest {max(each) * 1000:.1f}: {text[:90]}")


def invitations(plat: Platform, count: int) -> list[Body]:
    """`count` invitations of users."""
    found = (invite_codes.invite_secrets(invite_codes.generate_code()) for _ in range(count))
    return [
        plat.body("user_invite", invite_id=code.invite_id, pk_inv=code.pk_inv, expires=plat.expires()) for code in found
    ]


def joined(hub: HubHarness, orgs: Sequence[str], devices: Sequence[str]) -> None:
    """Each device joined the organization at its place by itself and is assigned to a workgroup of it, as the
    membership log projects it, and announced that it reads every entry of the platform log."""
    with (
        statement_budget.fixture_setup("joined"),
        hub.pool.connection() as connection,
        connection.transaction(),
    ):
        connection.execute(
            "UPDATE hub.device SET features = features || %s::text[]", ([LOG_ADMIT, LOG_POLICY, LOG_SUPPORT],)
        )
        wgs = [str(uuid7()) for _ in orgs]
        pairs = (list(orgs), list(devices), wgs)
        given = "FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[]) AS k(org, device, wg)"
        connection.execute(
            f"INSERT INTO hub.wg (id, org_id, is_default, created_seq) SELECT wg, org, true, 1 {given}", pairs
        )
        connection.execute(
            f"INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) SELECT wg, device, 2 {given}", pairs
        )
        connection.execute(
            f"INSERT INTO hub.org_device (org_id, device_id, assigned_seq) SELECT org, device, 1 {given}", pairs
        )
        connection.execute(
            "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, subject_id,"
            f" received_at) SELECT org, 1, '{{}}', wg::text, 'device_assign_org', device, device, now() {given}",
            pairs,
        )


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_every_batch_the_contract_allows_is_appended_within_the_maximum(
    plat: Platform, hub: HubHarness, lines: Measured, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    plat.init()
    calls = Calls(plat, lines, monkeypatch)
    for number in range(STORED // VOLUME_BATCH):
        calls.send(f"{VOLUME_BATCH} invitations, batch {number + 1}", invitations(plat, VOLUME_BATCH))
    orgs = [new_org(hub) for _ in range(MAX_LOG_ENTRIES)]
    quiet(migrated_db, *SEEDED)
    calls.send(f"{MAX_LOG_ENTRIES} user invitations", invitations(plat, MAX_LOG_ENTRIES))

    def enrolled(when: str, *, store: bool) -> list[Enrolled]:
        """Invite and enroll `MAX_LOG_ENTRIES` new devices."""
        codes = [invite_codes.invite_secrets(invite_codes.generate_code()) for _ in range(MAX_LOG_ENTRIES)]
        calls.send(
            f"{MAX_LOG_ENTRIES} device invitations, {when}",
            [plat.body("device_invite", invite_id=c.invite_id, pk_inv=c.pk_inv, expires=plat.expires()) for c in codes],
        )
        # a device the hub does not know has announced no feature, so its entry has the form every reader takes
        capacity = CAPACITY if store else FORMER_CAPACITY
        return [plat.enroll(code, store=store, capacity=capacity) for code in codes]

    def certifications(found: Sequence[Enrolled]) -> list[Body]:
        return [plat.body("device_certify", **device.certify_fields()) for device in found]

    def certify(found: Sequence[Enrolled], when: str) -> list[str]:
        """Certify the devices in the largest batches the hub takes; their IDs."""
        quiet(migrated_db, *SEEDED)
        for start in range(0, len(found), MAX_CERTIFICATIONS):
            batch = certifications(found[start : start + MAX_CERTIFICATIONS])
            calls.send(f"{len(batch)} certifications from {start}, {when}", batch)
        return [device.device_id for device in found]

    def ends(devices: Sequence[str]) -> list[Body]:
        return [plat.body("device_decertify", device=device) for device in devices]

    devices = certify(enrolled("first", store=True), "first")
    joined(hub, orgs, devices)
    quiet(migrated_db, *SEEDED)

    def access(granted: bool) -> list[Body]:
        return [plat.body("org_platform_access", org=org, granted=granted) for org in orgs]

    calls.send(f"access for {len(orgs)} organizations", access(True))
    calls.send(f"access taken from {len(orgs)} organizations", access(False))
    switch = [
        plat.body("platform_policy", name="open_platform_access", on=index % 2 == 0) for index in range(MAX_LOG_ENTRIES)
    ]
    calls.send(f"{MAX_LOG_ENTRIES} switches", switch)
    people = [str(new_user(hub)) for _ in range(MAX_LOG_ENTRIES)]
    pub = {name: b64u_encode(secrets.token_bytes(32)) for name in ("kem", "sig")}
    calls.send(f"{len(people)} user certifications", [plat.body("user_certify", user=user, pub=pub) for user in people])
    released(hub, orgs)
    orchestrators(hub, orgs, devices)
    quiet(migrated_db, *SEEDED)
    for kind in ("role_grant", "role_revoke"):
        calls.send(
            f"{len(people)} support changes {kind}, {len(orgs)} organizations with a release",
            [plat.body(kind, subject=user, role="support") for user in people],
        )
    due = "SELECT cardinality(joined_ids), cardinality(left_ids), cardinality(org_ids) FROM hub.support_people_due"
    every = MAX_LOG_ENTRIES
    assert sorted(plat.query(due)) == [(0, every, every), (every, 0, every)]
    calls.send(f"{len(devices)} decertifications, an orchestrator on each device", ends(devices))
    assert plat.query("SELECT state, count(*) FROM hub.agent GROUP BY state") == [("revoked", len(devices))]
    late = enrolled("last", store=False)
    others = certify(late[MAX_CERTIFICATIONS:], "last")
    fresh = [new_org(hub) for _ in others]
    joined(hub, fresh, others)
    orchestrators(hub, fresh, others)
    quiet(migrated_db, *SEEDED)
    # the longest batch on the longest log: the answer the list of the response times takes
    mixed = [*certifications(late[:MAX_CERTIFICATIONS]), *ends(others)]
    calls.send(f"{MAX_CERTIFICATIONS} certifications and {len(others)} decertifications", mixed)
    over = {name: f"{took * 1000:.1f} ms" for name, took in calls.took.items() if took >= maximum.DEFAULT_SECONDS}
    assert not over, over
