"""Refusals of `agent-hub restore` (DR-01): only an empty migrated database, only intact files of this hub, only
verified logs, events and audit chains, only projections that equal their sources; nothing is committed on a refusal.
"""

from __future__ import annotations

import functools
import json
import re
import secrets
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.backup import restore as restore_module
from agent_hub.backup.export import line
from agent_hub.backup.restore import (
    SESSION_STATEMENTS,
    RestoreFailed,
    Source,
    _last,
    owner_string,
    restore,
    verify_platform,
)
from agent_hub.backup.tables import OWN_ORG_ROWS, RULES, Column, Table
from agent_hub.community import store as community
from agent_hub.config import load_config
from agent_hub.credentials import records
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.db.migrate import OWNER_VARIABLE, WRITER_VARIABLE, load_migrations, run_migrate
from agent_hub.http import nonces
from agent_hub.log.entries import entry_hash
from agent_hub.push import store as push_store
from agent_hub.push.webpush import Subscription
from agent_hub.storage.history import ARCHIVES_RESTORED_BY
from tests.platform.hub import subscription_addresses
from tests.platform.hub.backup.support import (
    Estate,
    Json,
    find_row,
    fresh_database,
    lines,
    resign,
    rows_of,
    table_rows,
)
from tests.platform.hub.conftest import HubDatabase, admin_params, hub_environ

Change = Callable[[list[Json]], None]


def run(target: HubDatabase, files: Sequence[Source], *, role: str | None = None, **environ: str) -> str:
    """Restore and return `restored <n>` or `failed <step>` (as the CLI prints it)."""
    config = load_config(hub_environ(target, **environ))
    login = role or target.owner_role
    with target.connect(login, autocommit=True) as connection:
        for statement in SESSION_STATEMENTS:
            connection.execute(statement)
        try:
            return f"restored {restore(connection, login, files, config)}"
        except RestoreFailed as failure:
            return f"failed {failure.step}"


def empty(target: HubDatabase) -> bool:
    return all(table_rows(target, name) == [] for name in ("principal", "event", "audit", "org"))


@pytest.fixture
def exported(estate: Estate) -> list[bytes]:
    return [estate.export(), estate.export(estate.other_org)]


def test_a_single_org_restores_alone(estate: Estate, target: HubDatabase) -> None:
    assert run(target, [estate.export(estate.other_org)]).startswith("restored ")


def _reversed_members(table: str) -> Change:
    """Every row of `table` with its members in the reverse order, as an export of a database whose columns of that
    table stand in another order (two late `ADD COLUMN` applied in another order, ADR-504 section 4)."""

    def change(body: list[Json]) -> None:
        for item in body[1:]:
            if item["table"] == table:
                item["row"] = dict(reversed(list(item["row"].items())))

    return change


def test_rows_restore_by_column_names_not_by_column_order(estate: Estate, target: HubDatabase) -> None:
    """ADR-504 section 4: column positions may differ between databases with the same migrations; restore copies a row
    by the names of its members, so a file whose members stand in another order restores to the same rows."""
    data = estate.export(estate.other_org)
    assert rows_of(data, "principal")
    assert run(target, [resign(data, estate.hub, _reversed_members("principal"))]).startswith("restored ")
    with fresh_database() as plain:
        line, code = run_migrate(plain.migrate_env())
        assert code == 0, line
        assert run(plain, [data]).startswith("restored ")
        assert table_rows(target, "principal") == table_rows(plain, "principal")


def test_restore_into_a_database_that_is_not_empty_is_refused(exported: list[bytes], target: HubDatabase) -> None:
    assert run(target, exported).startswith("restored")
    assert run(target, exported) == "failed not_empty"


def test_restore_into_an_unmigrated_or_differently_migrated_database_is_refused(
    exported: list[bytes], target: HubDatabase
) -> None:
    with target.admin() as admin:
        admin.execute("DELETE FROM hub.schema_version WHERE version = 6")
    assert run(target, exported) == "failed schema"
    assert empty(target)


DROP_STEM = "20261214104832_drop_unneeded_archives"


@functools.cache
def _checksum_of(stem: str) -> str:
    """The checksum of the migration `stem`, read once per process: loading reads every migration file, and the changes
    below ask for it once per entry of a schema that names them all."""
    return next(migration.checksum for migration in load_migrations() if migration.stem == stem)


def _schema(change: Callable[[list[str]], list[str]]) -> Change:
    """The file with its header's applied migrations changed by `change`."""

    def apply(body: list[Json]) -> None:
        body[0]["schema"] = change(list(body[0]["schema"]))

    return apply


def _written_while_dropped(schema: list[str]) -> list[str]:
    """The applied migrations of a hub while the drop of #1133 stood: the drop, no `ARCHIVES_RESTORED_BY`."""
    return [checksum for checksum in schema if checksum != _checksum_of(ARCHIVES_RESTORED_BY)]


def test_a_file_written_while_the_drop_stood_restores(estate: Estate, target: HubDatabase) -> None:
    """ADR-111 addendum 2026-12-14: a file written after the drop of #1133 and before the release that creates the
    archives again lacks `ARCHIVES_RESTORED_BY`; it restores as it is (it has no archive rows)."""
    data = estate.export(estate.other_org)
    assert _checksum_of(DROP_STEM) in _file_header(data)["schema"]
    assert _checksum_of(ARCHIVES_RESTORED_BY) in _file_header(data)["schema"]
    dropped = resign(data, estate.hub, _schema(_written_while_dropped))
    assert run(target, [dropped]) == f"restored {len(lines(data)) - 2}"


@pytest.mark.parametrize(
    "change",
    [
        # another migration missing besides the restore of the archives
        lambda schema: [c for c in _written_while_dropped(schema) if c != schema[5]],
        # an unknown text of the drop
        lambda schema: ["f" * 64 if c == _checksum_of(DROP_STEM) else c for c in schema],
        # the drop missing, not only the restore
        lambda schema: [c for c in schema if c not in {_checksum_of(DROP_STEM), _checksum_of(ARCHIVES_RESTORED_BY)}],
    ],
)
def test_any_other_schema_of_a_file_is_still_refused(
    estate: Estate, target: HubDatabase, change: Callable[[list[str]], list[str]]
) -> None:
    data = estate.export(estate.other_org)
    assert run(target, [resign(data, estate.hub, _schema(change))]) == "failed schema"
    assert empty(target)


def test_the_restore_runs_as_the_owner_only(exported: list[bytes], target: HubDatabase) -> None:
    assert run(target, exported, role=target.writer_role) == "failed owner"


def test_a_concurrent_lock_makes_the_restore_wait_and_give_up(exported: list[bytes], target: HubDatabase) -> None:
    config = load_config(hub_environ(target))
    with target.connect(target.writer_role) as holder:
        holder.execute("LOCK TABLE hub.task IN ROW EXCLUSIVE MODE")
        with target.connect(target.owner_role, autocommit=True) as connection:
            for statement in SESSION_STATEMENTS:
                connection.execute(statement)
            with pytest.raises(RestoreFailed, match="lock"):
                restore(connection, target.owner_role, exported, config, lock_timeout_ms=200)


@pytest.mark.parametrize(
    ("damage", "step"),
    [
        (lambda data: data[:-1], "file:end"),
        (lambda _data: b"", "file:end"),
        (lambda data: data.split(b"\n", 1)[0] + b"\n", "file:end"),
        (lambda data: b"[]\n" + data.split(b"\n", 1)[1], "file:line"),
        (lambda data: b'{"a":1,"a":2}\n' + data.split(b"\n", 1)[1], "file:line"),
        (lambda data: b'{"a": 1}\n' + data.split(b"\n", 1)[1], "file:line"),
        (lambda data: b"\xff\n" + data.split(b"\n", 1)[1], "file:line"),
        (lambda data: b'{"a":NaN}\n' + data.split(b"\n", 1)[1], "file:line"),
        (lambda data: data.replace(b'"state":"working"', b'"state":"idle"', 1), "file:digest"),
        (lambda data: data.rsplit(b"\n", 2)[0] + b'\n{"trailer":"x"}\n', "file:trailer"),
    ],
)
def test_a_damaged_file_is_refused(
    estate: Estate, target: HubDatabase, damage: Callable[[bytes], bytes], step: str
) -> None:
    assert run(target, [damage(estate.export())]) == f"failed {step}"
    assert empty(target)


def _first(table: str, predicate: Callable[[Json], bool] | None = None) -> Callable[[list[Json]], Json]:
    return lambda body: find_row(body, table, predicate)


def _set(table: str, column: str, value: object, predicate: Callable[[Json], bool] | None = None) -> Change:
    def change(body: list[Json]) -> None:
        find_row(body, table, predicate)[column] = value

    return change


def _unset(table: str, column: str) -> Change:
    def change(body: list[Json]) -> None:
        del find_row(body, table)[column]

    return change


def _header(name: str, value: object) -> Change:
    def change(body: list[Json]) -> None:
        body[0][name] = value

    return change


def _drop(table: str, predicate: Callable[[Json], bool] | None = None) -> Change:
    def change(body: list[Json]) -> None:
        for index, item in enumerate(body[1:], start=1):
            if item["table"] == table and (predicate is None or predicate(item["row"])):
                del body[index]
                return

    return change


def _swap_lines(first: str, second: str) -> Change:
    def change(body: list[Json]) -> None:
        a = next(index for index, item in enumerate(body) if index and item["table"] == first)
        b = next(index for index, item in enumerate(body) if index and item["table"] == second)
        body[a], body[b] = body[b], body[a]

    return change


def _replace(index: int, value: Json) -> Change:
    def change(body: list[Json]) -> None:
        body[index] = value

    return change


def _event_text(mutate: Callable[[Json], None]) -> Change:
    def change(body: list[Json]) -> None:
        row = find_row(body, "event", lambda row: row["kind"] == "prompt")
        header = json.loads(row["header_text"])
        mutate(header)
        row["header_text"] = json.dumps(header, separators=(",", ":"))

    return change


def _entry_body(table: str, mutate: Callable[[Json], None], last: bool = False) -> Change:
    def change(body: list[Json]) -> None:
        rows = [item["row"] for item in body[1:] if item["table"] == table]
        row = rows[-1] if last else rows[0]
        entry = json.loads(row["entry_text"])
        mutate(entry)
        row["entry_text"] = json.dumps(entry, separators=(",", ":"))

    return change


def _both(*changes: Change) -> Change:
    def change(body: list[Json]) -> None:
        for item in changes:
            item(body)

    return change


def _platform_root_resigned(body: list[Json]) -> None:
    """The first platform entry with another time and its own hash: the chain to the next entry breaks."""
    row = find_row(body, "platform_entry")
    entry = json.loads(row["entry_text"])
    entry["body"]["ts"] = "2026-11-21T12:00:01.000Z"
    row["entry_text"] = json.dumps(entry, separators=(",", ":"))
    row["entry_hash"] = entry_hash(entry)


def _org_head(body: list[Json]) -> None:
    row = find_row(body, "org")
    row["log_head_hash"] = "x"
    body[0]["log_head"] = {"seq": row["log_head_seq"], "hash": "x"}


def _extra_scope_head(body: list[Json]) -> None:
    index = max(i for i, item in enumerate(body) if i and item["table"] == "scope_head")
    body.insert(
        index + 1,
        {"table": "scope_head", "row": {"scope_id": "ffffffff-a8c7-7645-8beb-c2984e623d82", "scope": "wg", "seq": 3}},
    )


def _foreign_log(body: list[Json]) -> None:
    index = max(i for i, item in enumerate(body) if i and item["table"] == "membership_entry")
    row = dict(body[index]["row"], org_id="ffffffff-a8c7-7645-8beb-c2984e623d82")
    body.insert(index + 1, {"table": "membership_entry", "row": row})


def _org_thrice(body: list[Json]) -> None:
    index = next(i for i, item in enumerate(body) if i and item["table"] == "org")
    body[index + 1 : index + 1] = [dict(body[index]), dict(body[index])]


def _not_prompt(row: Json) -> bool:
    return bool(row["kind"] != "prompt")


SIGNED_DAMAGE: list[tuple[str, Change, str]] = [
    ("header members", _header("extra", 1), "file:header"),
    ("format", _header("format", "agent-hub-export-v2"), "file:header"),
    ("org id type", _header("org_id", 1), "file:header"),
    ("schema type", _header("schema", "x"), "file:header"),
    ("schema items", _header("schema", [1]), "file:header"),
    ("log head", _header("log_head", None), "file:header"),
    ("log head members", _header("log_head", {"seq": 1}), "file:header"),
    ("log head seq", _header("log_head", {"seq": True, "hash": "h"}), "file:header"),
    ("platform head", _header("platform_head", 1), "file:header"),
    ("audit head", _header("audit_head", {"seq": 1, "hash": 2}), "file:header"),
    ("row members", _replace(1, {"table": "principal"}), "file:row"),
    ("unknown table", _replace(1, {"table": "no_such_table", "row": {}}), "file:row"),  # a table without a rule
    ("row columns", _set("principal", "extra", 1), "file:row"),
    ("row column missing", _unset("principal", "created_at"), "file:row"),  # by name, but every name (ADR-504 §4)
    ("row type", _replace(1, {"table": "principal", "row": []}), "file:row"),
    ("table order", _swap_lines("principal", "device"), "file:order"),
    ("value form", _set("principal", "created_at", "yesterday"), "file:value"),
    ("org missing", _drop("org"), "file:org"),
    ("org three times", _org_thrice, "file:org"),
    ("other org", _header("org_id", "01a20491-a8c7-7645-8beb-c2984e623d82"), "file:org"),
    ("log head differs", _header("log_head", {"seq": 0, "hash": "x"}), "file:heads"),
    ("platform head differs", _header("platform_head", None), "file:heads"),
    ("audit head differs", _header("audit_head", None), "file:heads"),
    ("platform entry hash", _set("platform_entry", "entry_hash", "x"), "verify:platform_log"),
    ("platform entry seq", _set("platform_entry", "seq", 99), "file:heads"),
    ("platform chain", _platform_root_resigned, "verify:platform_log"),
    ("org head", _org_head, "verify:org_head"),
    ("scope head without events", _extra_scope_head, "verify:scope_head"),
    ("log of an org not in the file", _foreign_log, "verify:membership_log"),
    (
        "platform signature",
        _entry_body("platform_entry", lambda entry: entry["body"].update(ts="2026-11-21T12:00:01.000Z")),
        "verify:platform_log",
    ),
    ("platform entry form", _entry_body("platform_entry", lambda entry: entry.update(body=1)), "verify:platform_log"),
    ("membership entry hash", _set("membership_entry", "entry_hash", "x"), "verify:membership_log"),
    (
        "membership entry form",
        _entry_body("membership_entry", lambda entry: entry.update(body=[])),
        "verify:membership_log",
    ),
    (
        "membership signature",
        _entry_body("membership_entry", lambda entry: entry["body"].update(ts="2026-11-21T12:00:01.000Z")),
        "verify:membership_log",
    ),
    ("founder missing", _drop("user_identity", lambda row: True), "verify:founder"),
    (
        "log without org",
        _set("membership_entry", "org_id", "01a20491-a8c7-7645-8beb-c2984e623d82"),
        "verify:membership_log",
    ),
    (
        "event header not canonical",
        lambda body: find_row(body, "event").update(header_text=" " + find_row(body, "event")["header_text"]),
        "verify:event_header",
    ),
    ("event header not json", _set("event", "header_text", "{"), "verify:event"),
    ("event ct", _set("event", "ct", b64u_encode(b"x" * 40), lambda row: row["kind"] == "prompt"), "verify:event"),
    (
        "event author",
        _event_text(lambda header: header.update(author="01a20491-a8c7-7645-8beb-c2984e623d82")),
        "verify:event",
    ),
    (
        "event column",
        _set("event", "kind", "settings.workgroup", lambda row: row["kind"] == "prompt"),
        "verify:event_columns",
    ),
    ("event size", _set("event", "size", 1, lambda row: row["kind"] == "prompt"), "verify:event_columns"),
    (
        "event author kind",
        _set("event", "author_kind", "device", lambda row: row["kind"] == "prompt"),
        "verify:event_columns",
    ),
    (
        "event ts",
        _set("event", "ts", "2026-11-21T12:00:00.123001Z", lambda row: row["kind"] == "prompt"),
        "verify:event_columns",
    ),
    ("event gap", _drop("event", _not_prompt), "verify:scope_seq"),
    ("scope head", _set("scope_head", "seq", 999), "verify:scope_head"),
    ("scope head missing", _drop("scope_head"), "verify:scope_head"),
    ("audit row", _set("audit", "result", "denied"), "verify:audit_chain"),
    ("checkpoint signature", _set("audit_checkpoint", "signature", b64u_encode(b"\x01" * 64)), "verify:checkpoint"),
    ("checkpoint key", _set("audit_checkpoint", "hub_key_id", "other-key"), "verify:checkpoint"),
    ("checkpoint hash", _set("audit_checkpoint", "hash", "0" * 64), "verify:checkpoint"),
    # the signed anchor of the audit (ADR-063 addendum of 2026-12-15): the estate removed its legacy read rows
    ("anchor signature", _set("audit_anchor", "signature", b64u_encode(b"\x01" * 64)), "verify:audit_anchor"),
    ("anchor key", _set("audit_anchor", "hub_key_id", "other-key"), "verify:audit_anchor"),
    ("anchor seal", _set("audit_anchor", "kept_digest", "0" * 64), "verify:audit_anchor"),
    ("anchor missing", _drop("audit_anchor"), "verify:audit_chain"),
    ("kept row before the anchor", _drop("audit", lambda row: row["seq"] == 1), "verify:audit_chain"),
    ("projection", _set("org_member", "role", "member", lambda row: row["role"] == "admin"), "projections"),
    ("insert", _set("wg", "is_default", None), "insert"),
]


def test_more_than_one_anchor_is_refused() -> None:
    """The hub holds at most one anchor (`audit_anchor_one`); a file with two is refused before the chain is read."""
    with pytest.raises(RestoreFailed, match="verify:audit_anchor"):
        restore_module.verify_audit([], [], "hub-test", bytes(32), [{}, {}])


@pytest.mark.parametrize(
    ("change", "step"), [item[1:] for item in SIGNED_DAMAGE], ids=[item[0] for item in SIGNED_DAMAGE]
)
def test_a_changed_line_is_refused_even_when_signed(
    estate: Estate, target: HubDatabase, change: Change, step: str
) -> None:
    """What only a holder of the hub key could produce: the semantic checks refuse it before anything is written."""
    assert run(target, [resign(estate.export(), estate.hub, change)]) == f"failed {step}"
    assert empty(target)


def test_a_file_of_another_hub_key_is_refused(estate: Estate, target: HubDatabase) -> None:
    data = estate.export()
    assert run(target, [data], AGENT_HUB_SIGNING_KEY="5b" * 32) == "failed signature"
    assert run(target, [data], AGENT_HUB_HUB_KEY_ID="hub-other") == "failed signature"
    items = lines(data)
    items[-1]["signature"] = "AA"
    assert run(target, [b"".join(line(item) for item in items)]) == "failed signature"


def test_an_org_twice_is_refused(estate: Estate, target: HubDatabase) -> None:
    data = estate.export()
    assert run(target, [data, data]) == "failed file:duplicate_org"


def test_two_exports_disagreeing_on_an_append_only_row_are_refused(
    estate: Estate, exported: list[bytes], target: HubDatabase
) -> None:
    changed = resign(exported[1], estate.hub, _set("audit", "target_id", "changed", lambda row: row["seq"] == 1))
    assert run(target, [exported[0], changed]) == "failed conflict"


def test_two_exports_of_one_moment_disagreeing_on_a_row_are_refused(
    estate: Estate, exported: list[bytes], target: HubDatabase
) -> None:
    changed = resign(exported[1], estate.hub, _set("platform_role", "revoked_seq", 9))
    assert run(target, [exported[0], changed]) == "failed conflict"


def test_the_newest_export_wins_for_a_changed_row(estate: Estate, target: HubDatabase) -> None:
    """DR-01 5, what remains: every file holds the rollup cursor; changed between the exports without an audit row, it
    passes both checks (equal heads, no file lacks it) and is restored with the newer value, never the older one."""
    first = estate.export()
    estate.hub.clock.advance(60)
    with estate.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = '2026-11-22T00:00:00Z'")
    other = estate.export(estate.other_org)
    assert _same_heads(first, other)
    assert run(target, [other, first]).startswith("restored")
    with target.admin() as admin:
        cursor = admin.execute("SELECT received_through = '2026-11-22T00:00:00Z' FROM hub.metric_rollup_cursor")
        assert cursor.fetchall() == [(True,)]


def test_a_restore_brings_a_subscription_back_with_its_address_or_its_mark(
    estate: Estate, owner: Any, target: HubDatabase
) -> None:
    """ADR-1892 section 6e: a record keeps its sealed address, and one stored before the rule keeps the mark it has
    instead, which the hub's own role never sets."""
    kept = "SELECT id::text, address, address_epoch, address_legacy FROM hub.credential WHERE kind = %s ORDER BY 1"
    before = owner.execute(kept, ("claude_subscription",)).fetchall()
    assert before != []
    assert all((epoch, marked) == (1, False) for _record, _address, epoch, marked in before)
    subscription_addresses.legacy(owner, before[0][0])
    marked = owner.execute(kept, ("claude_subscription",)).fetchall()
    assert marked[0] == (before[0][0], None, None, True)
    assert run(target, [estate.export(), estate.export(estate.other_org)]).startswith("restored ")
    with target.admin() as admin:
        assert admin.execute(kept, ("claude_subscription",)).fetchall() == marked


TWO_RECORDS = (UUID("01930028-0000-7000-8000-0000000007f1"), UUID("01930028-0000-7000-8000-0000000007f2"))
"""Two `merged` rollout records of one merge, as hub code from before the follow-up of #4452 could write them."""
_MERGED_RECORD = (
    "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
    " idempotency_key, state, merge_sha, created_at, updated_at, ended_at) VALUES (%s, %s, %s, 'dfxswiss/agent', 4464,"
    " 'main', %s, 'hub', 'release', %s, 'merged', %s, %s, %s, %s)"
)
_RECORDS = (
    "SELECT id::text FROM hub.merge_request WHERE org_id = %s AND repo = 'dfxswiss/agent' AND number = 4464"
    " AND head_sha = %s AND state = 'merged' AND origin = 'release' ORDER BY id"
)


def test_two_records_of_one_merge_from_before_the_trigger_restore(estate: Estate, target: HubDatabase) -> None:
    """Migration `20261230215100_merge_request_one_rollout_record`: the trigger refuses a second `merged` rollout
    record of one head, but rows of earlier hub code may hold two (ADR-1660 notes 8, 13 and 15). A restore inserts the
    exported rows themselves under `agent_hub.restoring`, so both rows arrive and the restore does not fail on them.
    Red without the trigger's branch for `agent_hub.restoring`: the restore's insert of the second row is refused."""
    head, now = "e" * 40, estate.hub.clock()
    with estate.hub.pool.connection() as connection, connection.transaction():
        # stored as the earlier hub code wrote them, past the trigger that came later
        connection.execute("SELECT pg_catalog.set_config('agent_hub.restoring', 'on', true)")
        for ident in TWO_RECORDS:
            key = f"rollout-{str(ident)[-4:]}"
            connection.execute(_MERGED_RECORD, (ident, estate.org, estate.scene.wg, head, key, "f" * 40, now, now, now))
    expected = [(str(ident),) for ident in TWO_RECORDS]
    assert estate.rows(_RECORDS, estate.org, head) == expected
    assert run(target, [estate.export(), estate.export(estate.other_org)]).startswith("restored ")
    with target.admin() as admin:
        assert admin.execute(_RECORDS, (estate.org, head)).fetchall() == expected


RECORD = UUID("01930028-0000-7000-8000-0000000007e1")


def _set_moderator(estate: Estate, user: UUID, granted: bool) -> None:
    with estate.hub.pool.connection() as connection, connection.transaction():
        assert community.set_moderator(connection, user, granted, estate.hub.clock())


def _add_record(estate: Estate, owner: UUID) -> None:
    """A `github` credential record of `owner` (dummy ciphertext)."""
    now = estate.hub.clock()
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, %s, %s, false)",
            (RECORD, owner, secrets.token_bytes(40), secrets.token_bytes(64), now, now),
        )


def _delete_record(estate: Estate, owner: UUID) -> None:
    """Delete the record with the hub's own function (it writes its audit row and notices)."""
    with estate.hub.pool.connection() as connection, connection.transaction():
        identity = records.load_identity(connection, RECORD)
        assert identity is not None
        records.delete_identity(
            connection,
            identity,
            actor=records.Author(id=owner, kind="user", sig_public=b""),
            now=estate.hub.clock(),
            root_key=estate.hub.config.platform_root_key,
        )


def _holds(data: bytes, table: str, column: str, value: UUID) -> bool:
    return any(row[column] == str(value) for row in rows_of(data, table))


def test_a_hub_wide_row_deleted_between_two_exports_refuses_the_restore(estate: Estate, target: HubDatabase) -> None:
    """DR-01 5: every file holds the hub-wide rows; a moderator role revoked between two exports is missing only from
    the newer file, so the files show two states of the hub and the restore refuses them in either order."""
    moderator = UUID(str(estate.scene.reader.id))
    _set_moderator(estate, moderator, True)
    first = estate.export()
    estate.hub.clock.advance(60)
    _set_moderator(estate, moderator, False)
    second = estate.export(estate.other_org)
    assert _holds(first, "community_moderator", "user_id", moderator)
    assert not _holds(second, "community_moderator", "user_id", moderator)
    assert run(target, [first, second]) == "failed conflict"
    assert run(target, [second, first]) == "failed conflict"
    assert empty(target)
    assert table_rows(target, "community_moderator") == []
    assert run(target, [second, estate.export()]).startswith("restored ")  # one state: the newer one
    with target.admin() as admin:
        assert not community.is_moderator(admin, moderator)


def test_a_row_of_a_member_of_two_orgs_deleted_between_two_exports_refuses_the_restore(
    estate: Estate, target: HubDatabase
) -> None:
    """The record of a user of both orgs is in both files; deleted between the exports, it is missing only from the
    newer file, whose selection holds the user, so the restore refuses."""
    scene = estate.scene
    owner = UUID(str(scene.stranger.id))
    scene.world.join(scene.draft, scene.stranger)  # the founder of the other org joins this one
    _add_record(estate, owner)
    first = estate.export()
    estate.hub.clock.advance(60)
    _delete_record(estate, owner)
    second = estate.export(estate.other_org)
    assert _holds(first, "credential", "id", RECORD)
    assert not _holds(second, "credential", "id", RECORD)
    assert run(target, [first, second]) == "failed conflict"
    assert run(target, [second, first]) == "failed conflict"
    assert table_rows(target, "credential") == []
    assert run(target, [second, estate.export()]).startswith("restored ")
    with target.admin() as admin:
        assert records.load_identity(admin, RECORD) is None


def test_a_row_of_a_member_of_one_org_deleted_between_two_exports_refuses_the_restore(
    estate: Estate, target: HubDatabase
) -> None:
    """Only the older file holds the record of a user of one org, but its deletion is audited: the newer file names
    another audit head, so the restore refuses instead of restoring the record beside the audit row of its deletion."""
    owner = UUID(str(estate.scene.writer.id))
    _add_record(estate, owner)
    first = estate.export()
    estate.hub.clock.advance(60)
    _delete_record(estate, owner)
    second = estate.export(estate.other_org)
    assert _holds(first, "credential", "id", RECORD)
    assert not _holds(second, "credential", "id", RECORD)
    assert _file_header(first)["audit_head"] != _file_header(second)["audit_head"]
    assert run(target, [first, second]) == "failed conflict"
    assert table_rows(target, "credential") == []


def _file_header(data: bytes) -> Json:
    return lines(data)[0]


NONCE_KEY = "platform-root"
"""The hub's own key: its nonces are in every export (a key of no known form is in none)."""
ENDPOINT = "https://push.example.test/subscription"


def _add_subscription(estate: Estate, user: UUID) -> UUID:
    subscription = Subscription(endpoint=ENDPOINT, service="mozilla", p256dh=b"\x04" + b"\x01" * 64, auth=b"\x02" * 16)
    with estate.hub.pool.connection() as connection, connection.transaction():
        stored, _created = push_store.save(connection, user, subscription, "en", estate.hub.clock())
    return stored


def _remove_subscription(estate: Estate, stored: UUID) -> None:
    """The push service reported the endpoint gone: the hub deletes the row without an audit row."""
    with estate.hub.pool.connection() as connection, connection.transaction():
        push_store.gone(connection, stored, ENDPOINT)


def _same_heads(first: bytes, second: bytes) -> bool:
    names = ("platform_head", "audit_head")
    return [_file_header(first)[name] for name in names] == [_file_header(second)[name] for name in names]


def test_a_hub_wide_row_deleted_without_audit_between_two_exports_refuses_the_restore(
    estate: Estate, target: HubDatabase
) -> None:
    """A request nonce that ended between two exports: equal heads, but the newer file lacks a row it selects (every
    file holds all nonces) that the older one holds, so the restore refuses in either order."""
    assert nonces.insert_nonce(estate.hub.pool, NONCE_KEY, "n-1", estate.hub.clock())
    first = estate.export()
    estate.hub.clock.advance(nonces.NONCE_WINDOW_SECONDS + 60)
    assert nonces.purge_nonces(estate.hub.pool, estate.hub.clock()) >= 1
    second = estate.export(estate.other_org)
    assert _same_heads(first, second)
    assert _holds_nonce(first)
    assert not _holds_nonce(second)
    assert run(target, [first, second]) == "failed conflict"
    assert run(target, [second, first]) == "failed conflict"
    assert table_rows(target, "request_nonce") == []
    assert run(target, [second, estate.export()]).startswith("restored ")


def test_a_platform_devices_drained_workgroups_stay_behind(estate: Estate, target: HubDatabase) -> None:
    """V1: a platform device serves two orgs and its last pulls drained workgroups of both; its presence is in both
    exports, so neither carries a workgroup the pull drained (live or kept), and both files restore together."""
    device = estate.platform_device
    [(other_wg,)] = estate.rows("SELECT id FROM hub.wg WHERE org_id = %s LIMIT 1", estate.other_org)
    both, now = [UUID(estate.scene.wg), other_wg], estate.hub.clock()
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at, inbox_drained)"
            " VALUES (%s, 'hub-one', %s, %s, %s) ON CONFLICT (device_id) DO UPDATE SET hub_instance = 'hub-one',"
            " connected_at = EXCLUDED.connected_at, last_heartbeat_at = EXCLUDED.last_heartbeat_at,"
            " inbox_drained = EXCLUDED.inbox_drained, disconnected_at = NULL",
            (device, now, now, both),
        )
        connection.execute("UPDATE hub.device_presence SET inbox_drained = %s WHERE device_id = %s", (both[1:], device))
        # what its heartbeat names of its sessions names those of both orgs as well
        connection.execute(
            "UPDATE hub.device_presence SET reported_states = jsonb_build_object(%s::text, 'working'),"
            " worked_at = jsonb_build_object(%s::text, 1),"
            # the operations of both orgs, counted together
            ' operations_waiting = \'{"count": 2, "oldest_seconds": 130, "limit_seconds": 120}\' WHERE device_id = %s',
            (str(other_wg), str(other_wg), device),
        )
    kept = estate.rows(
        "SELECT old_values -> 'inbox_drained' FROM hub.row_history WHERE table_name = 'device_presence'"
        " AND row_key ->> 'device_id' = %s ORDER BY changed_at DESC LIMIT 1",
        device,
    )
    assert kept == [([str(wg) for wg in both],)]  # the hub keeps them
    # the trigger of the table keeps no value of the heartbeat's columns today; a kept row that has them, as one of a
    # trigger that keeps whole rows, must not carry them out either
    with estate.hub.pool.connection() as connection:
        database = connection.info.dbname
    with psycopg.connect(**{**admin_params(), "dbname": database}, autocommit=True) as admin:
        seeded = admin.execute(
            "INSERT INTO hub.row_history (table_name, op, row_key, old_values, sel_kind, sel_id)"
            " SELECT table_name, op, row_key, old_values || jsonb_build_object("
            "'reported_states', jsonb_build_object(%s::text, 'working'), 'worked_at', jsonb_build_object(%s::text, 1),"
            " 'operations_waiting', jsonb_build_object('count', 2)),"
            " sel_kind, sel_id FROM hub.row_history WHERE table_name = 'device_presence'"
            " AND row_key ->> 'device_id' = %s ORDER BY changed_at DESC LIMIT 1 RETURNING id",
            (str(other_wg), str(other_wg), device),
        ).fetchall()
    assert len(seeded) == 1
    files = [estate.export(), estate.export(estate.other_org)]
    for data in files:
        presence = [row for row in rows_of(data, "device_presence") if row["device_id"] == device]
        history = [
            row
            for row in rows_of(data, "row_history")
            if row["table_name"] == "device_presence" and row["row_key"]["device_id"] == device
        ]
        assert presence
        assert history
        assert all(row["inbox_drained"] is None for row in presence)
        assert str(seeded[0][0]) in {row["id"] for row in history}
        left_out = {"inbox_drained", "reported_states", "worked_at", "operations_waiting"}
        assert all(not left_out & set(row["old_values"]) for row in history)
        assert all(row[name] is None for row in presence for name in left_out)
        assert not any(str(wg) in json.dumps(presence + history) for wg in both)
    assert run(target, files).startswith("restored ")


def _holds_nonce(data: bytes) -> bool:
    return any(row["key_id"] == NONCE_KEY and row["nonce"].startswith("n-") for row in rows_of(data, "request_nonce"))


def test_a_row_of_a_member_of_two_orgs_deleted_without_audit_refuses_the_restore(
    estate: Estate, target: HubDatabase
) -> None:
    """The push subscription of a user of both orgs is in both files; removed between the exports without an audit
    row, it is missing only from the newer file, whose selection holds the user."""
    scene = estate.scene
    scene.world.join(scene.draft, scene.stranger)
    stored = _add_subscription(estate, UUID(str(scene.stranger.id)))
    first = estate.export()
    estate.hub.clock.advance(60)
    _remove_subscription(estate, stored)
    second = estate.export(estate.other_org)
    assert _same_heads(first, second)
    assert _holds(first, "push_subscription", "id", stored)
    assert not _holds(second, "push_subscription", "id", stored)
    assert run(target, [first, second]) == "failed conflict"
    assert run(target, [second, first]) == "failed conflict"
    assert table_rows(target, "push_subscription") == []


def test_a_response_of_a_member_of_two_orgs_deleted_without_audit_refuses_the_restore(
    estate: Estate, target: HubDatabase
) -> None:
    """`device_response` is selected through a subquery on the requests (`_selected_by`): the response to a request
    of a user of both orgs is in both files; removed between the exports without an audit row, it is missing only from
    the newer file, so the restore refuses in either order, and a restore of one state keeps no such response."""
    scene = estate.scene
    scene.world.join(scene.draft, scene.stranger)
    request = UUID(int=secrets.randbits(128))
    now = estate.hub.clock()
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.device_request (id, user_id, device_id, kind, state, envelope, created_at, expires_at)"
            " VALUES (%s, %s, %s, 'github.connect', 'answered', 'envelope', %s, %s + interval '15 minutes')",
            (request, UUID(str(scene.stranger.id)), UUID(str(scene.device.id)), now, now),
        )
        connection.execute(
            "INSERT INTO hub.device_response (request_id, seq, envelope, created_at) VALUES (%s, 1, 'reply', %s)",
            (request, now),
        )
    first = estate.export()
    estate.hub.clock.advance(60)
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.device_response WHERE request_id = %s", (request,))
    second = estate.export(estate.other_org)
    assert _same_heads(first, second)
    assert _holds(first, "device_response", "request_id", request)
    assert not _holds(second, "device_response", "request_id", request)
    assert _holds(second, "device_request", "id", request)
    assert run(target, [first, second]) == "failed conflict"
    assert run(target, [second, first]) == "failed conflict"
    assert table_rows(target, "device_response") == []
    assert run(target, [second, estate.export()]).startswith("restored ")
    with target.admin() as admin:
        assert admin.execute("SELECT 1 FROM hub.device_response WHERE request_id = %s", (request,)).fetchall() == []


def test_a_step_gap_of_a_member_of_two_orgs_deleted_without_audit_refuses_the_restore(
    estate: Estate, target: HubDatabase
) -> None:
    """`subscription_step_gap` is selected through a subquery on the samples by a key of two columns (`_selected_by`):
    the gap of a sample of a user of both orgs is in both files; removed between the exports without an audit row, it
    is missing only from the newer file, so the restore refuses in either order."""
    scene = estate.scene
    scene.world.join(scene.draft, scene.stranger)
    [(record,)] = estate.rows("SELECT credential_id FROM hub.subscription_step_gap")
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.subscription_sample SET owner_id = %s WHERE credential_id = %s",
            (UUID(str(scene.stranger.id)), record),
        )
    first = estate.export()
    assert _holds(estate.export(estate.other_org), "subscription_step_gap", "credential_id", record)
    estate.hub.clock.advance(60)
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute("DELETE FROM hub.subscription_step_gap WHERE credential_id = %s", (record,))
    second = estate.export(estate.other_org)
    assert _same_heads(first, second)
    assert _holds(first, "subscription_step_gap", "credential_id", record)
    assert _holds(second, "subscription_sample", "credential_id", record)
    assert not _holds(second, "subscription_step_gap", "credential_id", record)
    assert run(target, [first, second]) == "failed conflict"
    assert run(target, [second, first]) == "failed conflict"
    assert table_rows(target, "subscription_step_gap") == []


@pytest.mark.parametrize("order", [1, -1])
def test_the_step_gap_of_a_returned_record_is_expected_only_with_its_sample(
    estate: Estate, target: HubDatabase, order: int
) -> None:
    """A record an org gave back to a user of both orgs is in both files, but its samples keep the org as the owner of
    their time (`orgowned.MIRRORS`): the sample and its gap are in that org's file only, and the files restore
    together, whichever comes first."""
    scene = estate.scene
    scene.world.join(scene.draft, scene.stranger)
    [(record,)] = estate.rows("SELECT credential_id FROM hub.subscription_step_gap")
    with estate.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "UPDATE hub.credential SET owner_id = %s WHERE id = %s", (UUID(str(scene.stranger.id)), record)
        )
        connection.execute(
            "UPDATE hub.subscription_sample SET owner_id = %s WHERE credential_id = %s", (UUID(estate.org), record)
        )
    first, second = estate.export(), estate.export(estate.other_org)
    assert _holds(first, "credential", "id", record)
    assert _holds(second, "credential", "id", record)
    assert _holds(first, "subscription_step_gap", "credential_id", record)
    assert not _holds(second, "subscription_step_gap", "credential_id", record)
    assert run(target, [first, second][::order]).startswith("restored ")
    with target.admin() as admin:
        assert admin.execute("SELECT credential_id FROM hub.subscription_step_gap").fetchall() == [(record,)]


def test_a_row_of_a_member_of_one_org_deleted_without_audit_has_the_state_of_its_file(
    estate: Estate, target: HubDatabase
) -> None:
    """DR-01 5, what remains: the push subscription of a user of one org is in that org's file only and its deletion
    after that export writes no audit row, so neither check sees it; the restore keeps the state of that file."""
    stored = _add_subscription(estate, UUID(str(estate.scene.writer.id)))
    first = estate.export()
    estate.hub.clock.advance(60)
    _remove_subscription(estate, stored)
    second = estate.export(estate.other_org)
    assert _same_heads(first, second)
    assert run(target, [first, second]).startswith("restored ")
    with target.admin() as admin:
        assert admin.execute("SELECT id FROM hub.push_subscription WHERE id = %s", (stored,)).fetchall() == [(stored,)]


def test_a_row_added_without_audit_between_two_exports_is_kept(estate: Estate, target: HubDatabase) -> None:
    """A nonce only the newer file holds was added after the older export: the files do not show two states for it,
    and the restore keeps it."""
    first = estate.export()
    estate.hub.clock.advance(60)
    assert nonces.insert_nonce(estate.hub.pool, NONCE_KEY, "n-2", estate.hub.clock())
    second = estate.export(estate.other_org)
    assert _same_heads(first, second)
    assert not _holds_nonce(first)
    assert _holds_nonce(second)
    assert run(target, [second, first]).startswith("restored ")
    with target.admin() as admin:
        found = admin.execute(
            "SELECT nonce FROM hub.request_nonce WHERE key_id = %s AND nonce LIKE 'n-%%'", (NONCE_KEY,)
        ).fetchall()
        assert found == [("n-2",)]


def test_the_conditions_of_one_org_name_only_the_org_and_its_workgroups() -> None:
    """A condition of `OWN_ORG_ROWS` is not compared across files, so it must select by the org alone: no user,
    device or principal set and no constant alternative."""
    for condition in OWN_ORG_ROWS:
        assert set(re.findall(r"%\((\w+)\)s", condition)) <= {"org", "wgs"}
        assert " OR " not in condition


SUBSET_TEST = re.compile(r"\(SELECT restore_file, (?:id|credential_id, bucket) FROM pg_temp\.restore_subset_[0-9]+\)")


def test_no_compared_condition_runs_a_subquery_per_row_and_file() -> None:
    """Every subquery of a compared rule is read from a table filled once for all files: what remains of the condition
    for a row and a file holds no other subquery, and the fill itself has none (`device_response` reads its requests
    so)."""
    subsets = {}
    for rule in RULES:
        if rule.where in OWN_ORG_ROWS:
            continue
        selected = restore_module._selected_by(rule)
        assert "SELECT" not in SUBSET_TEST.sub("", selected.where), rule.table
        assert "hub." not in selected.where, rule.table
        # a fill reads only subsets filled before it (a nested subquery), never runs one
        for index, (_table, condition) in enumerate(selected.subsets):
            assert "SELECT" not in SUBSET_TEST.sub("", condition), rule.table
            assert all(int(n) < index for n in re.findall(r"restore_subset_([0-9]+)", condition)), rule.table
        subsets[rule.table] = [table for table, _condition in selected.subsets]
    assert subsets["device_response"] == subsets["request_binding"] == ["device_request"]
    # the kept rows of the org's owned devices, tasks and sessions (rule E-66, `HISTORY_ROWS`)
    assert subsets["row_history"] == ["device", "task", "session"]
    # a ceremony before its user by its invitation (R2) or its pairing's user or session (M2, C1)
    assert subsets["ceremony"] == ["invite", "agent", "session", "agent", "invite"]
    # a nonce of an orchestrator pairing by the org of its session (M2)
    assert subsets["request_nonce"] == subsets["request_nonce_removed"] == ["session"]
    # the gap of a subscription's steps by its sample, a key of two columns
    assert subsets["subscription_step_gap"] == ["subscription_sample"]
    assert {name for name, tables in subsets.items() if tables} == {
        "ceremony",
        "device_response",
        "request_binding",
        "request_nonce",
        "request_nonce_removed",
        "row_history",
        "subscription_step_gap",
    }


def test_the_owner_connection_string_belongs_to_the_same_database(target: HubDatabase) -> None:
    good = {OWNER_VARIABLE: target.owner_url, WRITER_VARIABLE: target.writer_url}
    assert owner_string(good).role == target.owner_role
    for broken in (
        {WRITER_VARIABLE: target.writer_url},
        {OWNER_VARIABLE: target.writer_url, WRITER_VARIABLE: target.writer_url},
        {
            OWNER_VARIABLE: target.url(target.owner_role, target.owner_password, database="other"),
            WRITER_VARIABLE: target.writer_url,
        },
    ):
        with pytest.raises(RestoreFailed, match="config"):
            owner_string(broken)


def test_a_hub_without_a_platform_log_has_no_platform_head() -> None:
    assert _last([], "seq", "entry_hash") is None
    assert verify_platform([], b"\x00" * 32) is None
    rows = [{"seq": 2, "entry_hash": "b"}, {"seq": 1, "entry_hash": "a"}]
    assert _last(rows, "seq", "entry_hash") == {"seq": 2, "hash": "b"}


def test_files_are_read_as_paths_line_by_line(
    estate: Estate, target: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOT-36: the restore streams files from their paths; the trailer is found from the end in small steps."""
    monkeypatch.setattr(restore_module, "TAIL_BLOCK", 16)  # the trailer spans many blocks
    paths = [tmp_path / "org.jsonl", tmp_path / "other.jsonl"]
    paths[0].write_bytes(estate.export())
    paths[1].write_bytes(estate.export(estate.other_org))
    assert run(target, paths).startswith("restored ")


def test_a_file_that_cannot_be_read_is_refused(target: HubDatabase, tmp_path: Path) -> None:
    assert run(target, [tmp_path / "missing.jsonl"]) == "failed file:read"
    assert empty(target)


def test_a_table_without_a_primary_key_cannot_be_merged() -> None:
    table = Table("loose", (Column("a", "text"),), ())
    with pytest.raises(RestoreFailed, match="schema"):
        restore_module.merged_sql(table)
