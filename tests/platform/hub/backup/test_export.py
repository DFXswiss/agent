"""The export file `agent-hub-export-v1` (02-data-model.md section 3, 04-crypto.md section 7): form, selection per org,
signature, no plaintext."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from agent_core.signing import b64url_decode
from agent_hub.backup import export, tables
from agent_hub.backup.export import HEADER_ORDER, OrgUnknown, line, signed_text, write_export
from agent_hub.backup.tables import (
    EXCLUDED,
    RULES,
    Column,
    Table,
    ValueInvalid,
    ValueUnwritable,
    array_type,
    decode,
    encode,
    export_tables,
    format_timestamp,
    schema_tables,
)
from agent_hub.http.nonces import insert_nonce
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.backup.support import (
    CANARIES,
    INVITE_CEREMONY,
    LOGIN_CEREMONY,
    NONCE_KEYS,
    OTHER_NOTIFICATION,
    Estate,
    b64,
    lines,
    rows_of,
)
from tests.platform.hub.conftest import HubHarness
from tests.platform.hub.orgs.support import new_id


def test_every_table_of_the_schema_has_a_rule_or_a_reason(owner: psycopg.Connection[Any]) -> None:
    found = schema_tables(owner)
    assert set(found) == {rule.table for rule in RULES} | set(EXCLUDED)
    assert len(RULES) == len({rule.table for rule in RULES})
    assert [table.name for table in export_tables(owner)] == [rule.table for rule in RULES]
    assert all(table.key for table in found.values()), "every table has a primary key (merge by key)"


def test_every_column_type_of_the_schema_has_a_form(owner: psycopg.Connection[Any]) -> None:
    kinds = {column.data_type for table in schema_tables(owner).values() for column in table.columns}
    assert kinds <= set(tables._ENCODERS) == set(tables._DECODERS)


def test_a_table_unknown_to_the_rules_stops_the_export(owner: psycopg.Connection[Any]) -> None:
    owner.execute("CREATE TABLE hub.extra (id integer PRIMARY KEY)")
    with pytest.raises(ValueUnwritable):
        export_tables(owner)


VALUES = [
    ("uuid", uuid.UUID("01a20491-a8c7-7645-8beb-c2984e623d82"), "01a20491-a8c7-7645-8beb-c2984e623d82"),
    ("text", "plain", "plain"),
    ("integer", 7, 7),
    ("smallint", 1, 1),
    ("bigint", 2**62, 2**62),
    ("boolean", True, True),
    ("timestamp with time zone", datetime(2026, 11, 21, 12, 0, 0, 123456, tzinfo=UTC), "2026-11-21T12:00:00.123456Z"),
    ("date", date(2026, 11, 21), "2026-11-21"),
    # the local target time of a milestone, time(0) (ADR-1049); fractions only where a value has them
    ("time without time zone", time(17, 30), "17:30:00"),
    ("time without time zone", time(0, 0, 5, 250), "00:00:05.000250"),
    ("bytea", b"\x00\xff", "AP8"),
    ("jsonb", {"a": [1, "b"]}, {"a": [1, "b"]}),
    ("real", 0.25, 0.25),
    ("double precision", 12345.6789, 12345.6789),
    # the exact sums of metric_rollup_2h: the digits as stored, never an exponent
    ("numeric", Decimal("-12.50"), "-12.50"),
    ("numeric", Decimal("1E-7"), "0.0000001"),
    ("numeric", Decimal("12E+3"), "12000"),
    ("text[]", ["usb", "nfc"], ["usb", "nfc"]),
    ("text[]", [], []),
    # the sessions of a vault item's VM use, the orgs a fill could not reach yet: the strings of their IDs
    (
        "uuid[]",
        [uuid.UUID("01a20491-a8c7-7645-8beb-c2984e623d82"), uuid.UUID("01a20491-a8c7-7645-8beb-c2984e623d83")],
        ["01a20491-a8c7-7645-8beb-c2984e623d82", "01a20491-a8c7-7645-8beb-c2984e623d83"],
    ),
    ("uuid[]", [], []),
    # GitHub's IDs of the labels of a pull request of the mirror (ADR-2032 S3a)
    ("int8[]", [31, 2**62], [31, 2**62]),
    ("int8[]", [], []),
    # the exits, durations and time limits of a local CI record's jobs; the pull request numbers of a mirrored run
    ("int4[]", [0, -1, 2**31 - 1, -(2**31)], [0, -1, 2**31 - 1, -(2**31)]),
    ("int4[]", [], []),
    # the moments the devices of a central image build refused it (20261223114500_vm_images)
    (
        "timestamptz[]",
        [datetime(2026, 12, 23, 11, 45, 0, 123456, tzinfo=UTC), datetime(2026, 12, 23, 11, 46, tzinfo=UTC)],
        ["2026-12-23T11:45:00.123456Z", "2026-12-23T11:46:00.000000Z"],
    ),
    ("timestamptz[]", [], []),
    # the sample times of a packed row of steps, null where a step has none (20261226203500_subscription_course)
    (
        "timestamptz[]",
        [datetime(2026, 12, 26, 20, 35, tzinfo=UTC), None],
        ["2026-12-26T20:35:00.000000Z", None],
    ),
    # whether those samples read their token file (the same)
    ("bool[]", [True, None, False], [True, None, False]),
    ("bool[]", [], []),
    # the figures of a subscription's newest sample, null where it gives none (20261224221700_subscription_newest)
    ("float8[]", [42.5, None, 100.0], [42.5, None, 100.0]),
    ("float8[]", [], []),
]


@pytest.mark.parametrize(("kind", "stored", "written"), VALUES)
def test_values_are_written_by_column_type_and_read_back(kind: str, stored: object, written: object) -> None:
    column = Column("c", kind)
    assert encode(column, stored) == written
    assert encode(column, None) is None
    assert decode(column, None) is None
    back = decode(column, written)
    assert getattr(back, "obj", back) == stored


@pytest.mark.parametrize(
    ("kind", "stored"),
    [
        ("uuid", "not-a-uuid-object"),
        ("text", 1),
        ("integer", True),
        ("boolean", 1),
        ("timestamp with time zone", "2026"),
        ("date", datetime(2026, 1, 1, tzinfo=UTC)),
        ("time without time zone", "17:30"),
        ("time without time zone", time(17, 30, tzinfo=UTC)),
        ("bytea", "text"),
        ("real", float("nan")),
        ("double precision", float("inf")),
        ("numeric", Decimal("NaN")),
        ("numeric", Decimal("Infinity")),
        ("numeric", 1.5),
        ("text[]", [1]),
        ("uuid[]", ["01a20491-a8c7-7645-8beb-c2984e623d82"]),
        ("uuid[]", "not-a-list"),
        ("int8[]", [True]),
        ("int8[]", "not-a-list"),
        ("ARRAY", ["usb"]),
        ("int4[]", [True]),
        ("int4[]", "not-a-list"),
        ("timestamptz[]", ["2026-12-23T11:45:00.000000Z"]),
        ("timestamptz[]", "not-a-list"),
        ("float8[]", [float("nan")]),
        ("float8[]", [True]),
        ("float8[]", "not-a-list"),
        ("int2[]", [1]),
        ("money", 1),
    ],
)
def test_a_value_outside_its_form_is_unwritable(kind: str, stored: object) -> None:
    with pytest.raises(ValueUnwritable, match="c has no form"):
        encode(Column("c", kind), stored)


@pytest.mark.parametrize(
    ("kind", "written"),
    [
        ("uuid", "01A20491-A8C7-7645-8BEB-C2984E623D82"),
        ("uuid", 1),
        ("text", 1),
        ("integer", True),
        ("integer", "1"),
        ("bigint", 2**63),
        ("boolean", 0),
        ("timestamp with time zone", "2026-11-21T12:00:00.123Z"),
        ("timestamp with time zone", "2026-13-21T12:00:00.123456Z"),
        ("date", "2026-02-30"),
        ("date", "21.11.2026"),
        ("time without time zone", "17:30"),
        ("time without time zone", "25:00:00"),
        ("time without time zone", "T17:30:00"),
        ("time without time zone", "17:30:00.5"),
        ("time without time zone", 1730),
        ("bytea", "a+b/"),
        ("real", True),
        ("real", "0.5"),
        ("double precision", False),
        ("numeric", 1),
        ("numeric", "1e-7"),
        ("numeric", "NaN"),
        ("numeric", "1."),
        ("text[]", "usb"),
        ("text[]", [1]),
        ("uuid[]", "01a20491-a8c7-7645-8beb-c2984e623d82"),
        ("uuid[]", ["01A20491-A8C7-7645-8BEB-C2984E623D82"]),
        ("uuid[]", [1]),
        ("int8[]", "31"),
        ("int8[]", ["31"]),
        ("int8[]", [2**63]),
        ("int4[]", "31"),
        ("int4[]", [True]),
        ("int4[]", [2**31]),
        ("int4[]", [-(2**31) - 1]),
        ("timestamptz[]", "2026-12-23T11:45:00.000000Z"),
        ("timestamptz[]", ["2026-12-23T11:45:00.123Z"]),
        ("timestamptz[]", [1]),
        ("float8[]", 42.5),
        ("float8[]", ["42.5"]),
        ("float8[]", [True]),
    ],
)
def test_a_written_value_outside_its_form_is_invalid(kind: str, written: object) -> None:
    with pytest.raises(ValueInvalid, match="c breaks its form"):
        decode(Column("c", kind), written)


def test_an_array_column_is_named_by_its_element_type() -> None:
    assert array_type("ARRAY", "_text") == "text[]"
    assert array_type("ARRAY", "_uuid") == "uuid[]"
    assert array_type("uuid", "uuid") == "uuid"


def test_real_accepts_integers() -> None:
    assert decode(Column("c", "real"), 2) == 2.0


def test_table_names_and_keys() -> None:
    table = Table("t", (Column("a", "text"), Column("b", "integer")), ("b",))
    assert table.names == ("a", "b")
    assert table.key_of({"a": "x", "b": 3}) == (3,)


def test_the_file_is_in_the_writers_form_with_header_rows_and_a_signed_trailer(estate: Estate) -> None:
    data = estate.export()
    raw = data.split(b"\n")
    assert raw[-1] == b""
    items = lines(data)
    for text, item in zip(raw[:-1], items, strict=True):
        assert line(item) == text + b"\n"
    header, trailer = items[0], items[-1]
    assert tuple(header) == HEADER_ORDER
    assert header["format"] == "agent-hub-export-v1"
    assert header["org_id"] == estate.org
    assert header["exported_at"] == "2026-11-21T12:00:00.123000Z"
    assert header["hub_key_id"] == "hub-test"
    schema = estate.rows("SELECT checksum FROM hub.schema_version ORDER BY version")
    assert header["schema"] == [row[0] for row in schema]
    org = estate.rows("SELECT log_head_seq, log_head_hash FROM hub.org WHERE id = %s", estate.org)[0]
    assert header["log_head"] == {"seq": org[0], "hash": org[1]}
    platform = estate.rows("SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1")[0]
    assert header["platform_head"] == {"seq": platform[0], "hash": platform[1]}
    audit = rows_of(data, "audit")[-1]
    assert header["audit_head"] == {"seq": audit["seq"], "hash": audit["hash"]}
    body = data[: len(data) - len(raw[-2]) - 1]
    assert trailer["rows"] == len(items) - 2
    assert trailer["sha256"] == hashlib.sha256(body).hexdigest()
    signer = estate.hub.config.signer()
    signature = b64url_decode(trailer["signature"])
    assert signature is not None
    text = signed_text("hub-test", estate.org, trailer["rows"], trailer["sha256"])
    Ed25519PublicKey.from_public_bytes(signer.public_key).verify(signature, text)
    order = [rule.table for rule in RULES]
    positions = [order.index(item["table"]) for item in items[1:-1]]
    assert positions == sorted(positions)


def test_rows_follow_their_primary_key_and_their_columns(estate: Estate) -> None:
    data = estate.export()
    events = rows_of(data, "event")
    keys = [(row["scope_id"], row["scope_seq"]) for row in events]
    assert keys == sorted(keys)
    columns = [
        row[0]
        for row in estate.rows(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_schema = 'hub' AND table_name = 'event'"
            " ORDER BY ordinal_position"
        )
    ]
    assert all(list(row) == columns for row in events)


@pytest.mark.parametrize(
    ("fetch_rows", "fetch_bytes", "size_rows"),
    [(1, export.FETCH_BYTES, 1), (export.FETCH_ROWS, 1, 2), (3, 2048, 5), (10**6, 10**12, 10**6)],
)
def test_the_file_does_not_depend_on_the_blocks(
    estate: Estate, monkeypatch: pytest.MonkeyPatch, fetch_rows: int, fetch_bytes: int, size_rows: int
) -> None:
    expected = estate.export()
    monkeypatch.setattr(export, "FETCH_ROWS", fetch_rows)
    monkeypatch.setattr(export, "FETCH_BYTES", fetch_bytes)
    monkeypatch.setattr(export, "SIZE_ROWS", size_rows)
    assert estate.export() == expected


def test_the_export_holds_one_org_and_the_hub_wide_chains(estate: Estate) -> None:
    data = estate.export()
    other = estate.other_org
    assert {row["org_id"] for row in rows_of(data, "event")} == {estate.org}
    assert [row["id"] for row in rows_of(data, "org")] == [estate.org]
    assert {row["org_id"] for row in rows_of(data, "membership_entry")} == {estate.org}
    assert all(row["org_id"] != other for table in ("task", "session", "wg") for row in rows_of(data, table))
    stranger = estate.scene.stranger.id
    assert stranger not in {row["id"] for row in rows_of(data, "principal")}
    count = estate.rows("SELECT count(*) FROM hub.platform_entry")[0][0]
    assert len(rows_of(data, "platform_entry")) == count
    assert estate.platform_device in {row["id"] for row in rows_of(data, "device")}
    assert {row["org_id"] for row in rows_of(data, "audit")} >= {estate.org, other}
    other_file = estate.export(other)
    principals = {row["id"] for row in rows_of(other_file, "principal")}
    assert estate.scene.reader.id not in principals
    assert estate.scene.writer.id not in principals  # a platform role does not make a user hub-wide
    assert estate.scene.writer.id in {row["user_id"] for row in rows_of(other_file, "platform_role")}
    assert rows_of(other_file, "platform_entry") == rows_of(data, "platform_entry")


def test_the_export_holds_no_plaintext(estate: Estate) -> None:
    data = estate.export()
    assert estate.rows("SELECT count(*) FROM hub.event WHERE kind = 'prompt'")[0][0] == 1
    for canary in CANARIES:
        raw = canary.encode()
        for form in (raw, raw.hex().encode(), base64.b64encode(raw), base64.urlsafe_b64encode(raw).rstrip(b"=")):
            assert form not in data
    # rule E-66: the ceremonies leave the hub, but never a challenge or a hub value: zeros, a hub value only where one
    # was set (the recovery readers tell the two kinds apart by it), expired at the export at the latest, `used_at` as
    # it was
    ceremonies = {row["id"]: row for row in rows_of(data, "ceremony")}
    stored = {
        str(row[0]): row[1:]
        for row in estate.rows("SELECT id, hub_value IS NULL, used_at, expires_at, created_at FROM hub.ceremony")
    }
    assert INVITE_CEREMONY in ceremonies
    now = estate.hub.clock()
    for ceremony_id, row in ceremonies.items():
        no_value, used_at, expires_at, created_at = stored[ceremony_id]
        assert row["challenge"] == b64(bytes(32))
        assert row["hub_value"] == (None if no_value else b64(bytes(32)))
        assert row["used_at"] == (None if used_at is None else format_timestamp(used_at))
        # the export time at the latest, and after the creation (the column's rule)
        expected = max(min(expires_at, now), created_at + timedelta(microseconds=1))
        assert row["expires_at"] == format_timestamp(expected)
    for challenge, hub_value in estate.rows("SELECT challenge, hub_value FROM hub.ceremony"):
        for secret in (bytes(challenge), bytes(hub_value or b"")):
            if secret:
                assert b64(secret).encode() not in data
                assert secret.hex().encode() not in data
    # rule E-66: a device's last contact leaves the hub, ended at the export at the latest (a restored hub counts the
    # device as offline until it connects again)
    presence = rows_of(data, "device_presence")
    assert presence
    assert all(row["disconnected_at"] is not None for row in presence)


def test_the_history_of_another_orgs_notification_stays_with_that_org(estate: Estate) -> None:
    """D1: the writer of this org got a notification of the other org; its kept row is the other org's."""

    def kept(data: bytes) -> list[str]:
        return [
            row["row_key"]["id"]
            for row in rows_of(data, "row_history")
            if row["table_name"] == "notification" and row["row_key"]["id"] == OTHER_NOTIFICATION
        ]

    assert kept(estate.export()) == []
    assert kept(estate.export(estate.other_org)) == [OTHER_NOTIFICATION]


def test_a_ceremony_before_its_user_goes_with_its_invitation(estate: Estate) -> None:
    """R2, M2: a ceremony of an invitation of the org goes to the org; a login ceremony without a user, pairing or
    invitation belongs to no org and goes into no export."""
    own = {row["id"] for row in rows_of(estate.export(), "ceremony")}
    other = {row["id"] for row in rows_of(estate.export(estate.other_org), "ceremony")}
    assert INVITE_CEREMONY in own
    assert INVITE_CEREMONY not in other
    assert LOGIN_CEREMONY not in own | other


def _other_session(estate: Estate) -> str:
    """A task and main session of the other org (rows of its export)."""
    other, now = estate.other_org, estate.hub.clock()
    task, session = new_id(), new_id()
    with estate.hub.pool.connection() as connection, connection.transaction():
        found = connection.execute(
            "SELECT w.id, m.principal_id FROM hub.wg w JOIN hub.org_member m ON m.org_id = w.org_id"
            " WHERE w.org_id = %s AND m.kind = 'user' LIMIT 1",
            (other,),
        ).fetchone()
        assert found is not None
        wg, owner = found
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
            (task, other, wg, owner, now, now, now),
        )
        connection.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)"
            " VALUES (%s, %s, %s, %s, %s, 0, 'working', %s)",
            (session, task, other, wg, owner, now),
        )
    return session


def test_pairings_and_their_ceremonies_go_to_their_owner_only(estate: Estate) -> None:
    """M2: an expired orchestrator pairing of the other org is in that org's export only; a confirmed pairing (with the
    network address it was opened from) in the new user's org only; the login ceremony of that pairing only there;
    an anonymous pairing in no export - its rows are kept in the hub database only. C1: the login ceremony of a live
    orchestrator pairing goes with its session's org only."""
    hub, scene = estate.hub, estate.scene
    other_session = _other_session(estate)
    orchestrator, confirmed, anonymous, running = (stored_agent(hub, state="open") for _ in range(4))
    ceremony, session_ceremony = new_id(), new_id()
    with hub.pool.connection() as connection, connection.transaction():
        for pairing in (orchestrator, running):
            connection.execute(
                "UPDATE hub.agent SET session_id = %s, device_id = %s, device_sig = %s WHERE id = %s",
                (other_session, new_id(), bytes(64), pairing.agent_id),
            )
        connection.execute(
            "INSERT INTO hub.ceremony (id, kind, challenge, pairing_id, created_at, expires_at)"
            " VALUES (%s, 'login', %s, %s, %s, %s)",
            (session_ceremony, bytes([5] * 32), running.agent_id, hub.clock(), hub.clock() + timedelta(seconds=300)),
        )
    for pairing in (orchestrator, anonymous):
        assert insert_nonce(hub.pool, pairing.key_id, "pairing", hub.clock())
    with hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.agent SET source = 'browser', source_net = '203.0.113.7' WHERE id = ANY(%s)",
            ([confirmed.agent_id, anonymous.agent_id],),
        )
        connection.execute(
            "UPDATE hub.agent SET state = 'confirmed', user_id = %s, bundle_ct = %s, label_ct = %s, claim_hash = %s,"
            " confirmed_at = %s, source = NULL, source_net = NULL WHERE id = %s",
            (scene.admin.id, bytes(48), bytes(48), bytes(32), hub.clock(), confirmed.agent_id),
        )
        connection.execute(
            "INSERT INTO hub.ceremony (id, kind, challenge, pairing_id, created_at, expires_at)"
            " VALUES (%s, 'login', %s, %s, %s, %s)",
            (ceremony, bytes([4] * 32), confirmed.agent_id, hub.clock(), hub.clock() + timedelta(seconds=300)),
        )
        # the expired pairings go (agents/orchestrator.py, agents/store.py)
        connection.execute("DELETE FROM hub.agent WHERE id = ANY(%s)", ([orchestrator.agent_id, anonymous.agent_id],))

    def kept(data: bytes) -> set[str]:
        return {row["row_key"]["id"] for row in rows_of(data, "row_history") if row["table_name"] == "agent"}

    own, other = estate.export(), estate.export(estate.other_org)
    assert str(orchestrator.agent_id) in kept(other) - kept(own)
    assert str(confirmed.agent_id) in kept(own) - kept(other)
    assert str(anonymous.agent_id) not in kept(own) | kept(other)
    assert "203.0.113.7" not in other.decode()
    assert ceremony in {row["id"] for row in rows_of(own, "ceremony")}
    assert ceremony not in {row["id"] for row in rows_of(other, "ceremony")}
    assert session_ceremony in {row["id"] for row in rows_of(other, "ceremony")}
    assert session_ceremony not in {row["id"] for row in rows_of(own, "ceremony")}
    # the nonces of the pairings' keys: the orchestrator pairing's with its session's org, the anonymous one's nowhere
    nonces = {
        name: {row["key_id"] for row in rows_of(data, "request_nonce")}
        for name, data in (("own", own), ("other", other))
    }
    assert orchestrator.key_id in nonces["other"] - nonces["own"]
    assert anonymous.key_id not in nonces["own"] | nonces["other"]
    # the anonymous pairing is kept, with the network address, in the hub's own database
    kinds = estate.rows(
        "SELECT sel_kind FROM hub.row_history WHERE table_name = 'agent' AND row_key ->> 'id' = %s",
        str(anonymous.agent_id),
    )
    assert set(kinds) == {("none",)}  # its update (the network address) and its delete


def test_a_request_nonce_goes_with_the_owner_of_its_key(estate: Estate) -> None:
    """R1: the nonces of the org's device, users and agents go to the org's export, those of another org's to that
    org's, the platform root's to every export - live and moved alike."""

    def keys(data: bytes) -> set[str]:
        return {row["key_id"] for table in ("request_nonce", "request_nonce_removed") for row in rows_of(data, table)}

    own, other = keys(estate.export()), keys(estate.export(estate.other_org))
    assert set(NONCE_KEYS["own"]) <= own
    assert own.isdisjoint(NONCE_KEYS["foreign"])
    assert set(NONCE_KEYS["foreign"][:2]) <= other  # the stranger's session and agent
    assert "platform-root" in other
    assert {row["owner_kind"] for row in rows_of(estate.export(), "request_nonce_removed")} == {"hub"}


def test_a_work_start_goes_with_the_org_of_its_session(estate: Estate) -> None:
    """WORK-START (migration 20261217193407_work_start_queue): the work VM starts of the org's sessions are the org's
    rows, numbered and with their lease, grant and close as stored; another org's export holds none of them. Before the
    table had its rule every export of a hub with that migration was refused `failed value_unwritable`."""
    own = sorted(rows_of(estate.export(), "work_start"), key=lambda row: str(row["ticket"]))
    assert [(row["session_id"], row["ticket"], row["kind"], row["cpus"], row["memory_mib"]) for row in own] == [
        (estate.session, "0123456789abcdef", "work", 2, 4096),
        (estate.session, "fedcba9876543210", "run", 2, 4096),  # a placed test run's ticket (ADR-1776)
    ]
    assert all(isinstance(row["seq"], int) for row in own)
    assert all(row["closed_at"] is not None and row["target"] is None for row in own)
    assert rows_of(estate.export(estate.other_org), "work_start") == []


def test_the_attempts_of_a_placed_run_go_with_the_org_of_its_session(estate: Estate) -> None:
    """ADR-1776 (migration 20261219103000_run_placement): the attempts of the org's placed test runs are the org's rows
    with their devices, size, states and times; another org's export holds none of them."""
    own = rows_of(estate.export(), "run_placement")
    assert [(row["session_id"], row["state"], row["outcome"], row["cpus"]) for row in own] == [
        (estate.session, "ended", "passed", 2)
    ]
    assert rows_of(estate.export(estate.other_org), "run_placement") == []


def test_an_unknown_org_is_refused(hub: HubHarness) -> None:
    out = io.BytesIO()
    with hub.pool.connection() as connection:
        connection.autocommit = True
        with pytest.raises(OrgUnknown):
            write_export(connection, uuid.uuid4(), hub.config.signer(), out, hub.clock())


def test_an_unwritable_stored_value_stops_the_export(estate: Estate, owner: psycopg.Connection[Any]) -> None:
    owner.execute("ALTER TABLE hub.task ADD COLUMN extra money")
    owner.execute("UPDATE hub.task SET extra = 1")
    out = io.BytesIO()
    with estate.hub.pool.connection() as connection:
        connection.autocommit = True
        with pytest.raises(ValueUnwritable, match="extra"):
            write_export(connection, uuid.UUID(estate.org), estate.hub.config.signer(), out, estate.hub.clock())


def test_a_line_is_compact_ascii() -> None:
    assert line({"a": "Grüße", "b": [1, None]}) == b'{"a":"Gr\\u00fc\\u00dfe","b":[1,null]}\n'
    assert json.loads(line({"x": 0.1})) == {"x": 0.1}
