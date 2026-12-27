"""U-HUB-models (V33 of the hub call inventory, ADR-1191): what the access decision may take from the reads it sends
early (`agent_hub.models.access.Asked`), and that the plans a `subagent.request` keeps for all values
(`agent_hub.operations.rehearsal.KEEP_PLANS`) find an index for every table that grows with the history."""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.models import access, candidate_rows
from agent_hub.operations import rehearsal
from agent_hub.scheduler import settings
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.candidate_support import key_of, owners, seed
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _candidates, _decide, _further, _session, _settings
from tests.platform.hub.models.test_access_candidate_rows_timing import ROOM
from tests.platform.hub.models.test_pinned import _desk, _obeying

SCANNED = re.compile(r"Seq Scan on (?:hub\.)?(\w+)")
UNKNOWN_TYPE = 705


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _build(keys: Keys) -> None:
    """The organization's prepared list, as the job builds it."""
    with transaction(keys.hub.pool) as connection:
        candidate_rows.read(connection, UUID(keys.org), None, keys.hub.clock(), key_of(keys))


def _move_to_org(keys: Keys, record: str, author: Any, at: datetime) -> None:
    """The rows a transfer of a subscription to its organization writes (`agent_hub.subscriptions.orgowned.put_item`):
    the record sealed for the organization, and the owner of its reading and its use."""
    org = keys.org
    keys.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
        " ON CONFLICT DO NOTHING",
        org,
        T0,
    )
    keys.execute(
        "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
        " VALUES ('cred', %s, 1, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        org,
        keys.device.id,
        b"\x00" * 80,
        author.id,
        b"\x00" * 64,
        T0,
    )
    fields = credential_format.new_header(
        id=record, owner=org, kind="claude_subscription", version=2, epoch=1, author=author.id, ts=format_time(at)
    )
    sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", author.identity.sig)
    keys.execute(
        "UPDATE hub.credential SET owner_id = %s, owner_kind = 'org', version = 2, header_text = %s, ct = %s,"
        " sig = %s, updated_at = %s WHERE id = %s",
        org,
        canonical(sealed["header"]).decode("ascii"),
        b64u_decode(str(sealed["ct"])),
        b64u_decode(str(sealed["sig"])),
        at,
        record,
    )
    for table in ("hub.subscription_quota", "hub.subscription_use"):
        keys.execute(f"UPDATE {table} SET owner_id = %s WHERE credential_id = %s", org, record)


def test_a_session_keeps_a_subscription_that_changed_its_owner(keys: Keys) -> None:
    """The first decision after a transfer finds the prepared row with the owner of before: what it asked early about
    that owner says nothing about the new one."""
    admin = keys.bill.scene.admin
    record = _further(keys, admin.id, 20)
    session = _session(keys)
    _settings(keys, "subscription")
    _build(keys)
    before = _decide(keys, session, T0, True)
    assert before is not None
    assert before.key == record
    _move_to_org(keys, record, admin, keys.hub.clock() + timedelta(seconds=1))
    first = _decide(keys, session, T0 + timedelta(seconds=5), trigger=access.RELEASE, again=True)
    assert first is not None
    assert (first.key, first.wait_until) == (record, None)
    second = _decide(keys, _session(keys), T0 + timedelta(seconds=6))
    assert second is not None
    assert second.key == record


def test_a_report_during_a_new_verdict_never_lets_an_expired_subscription_serve(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The device reports an unreadable quota and the expired token at once, after the decision asked early and before
    it judges a row that does not hold: the new reading goes with the new mark, never with the early answer."""
    admin = keys.bill.scene.admin
    expired, other = _further(keys, admin.id, 100), _further(keys, admin.id, 50)
    session = _session(keys)
    _settings(keys, "subscription")
    _build(keys)
    keys.execute("UPDATE hub.access_candidate SET mac = sha256(mac) WHERE credential_id = %s", expired)
    judged: list[int] = []
    real = candidate_rows._judge

    def reported_first(connection: Any, org: UUID, releases: list[Any], **options: Any) -> Any:
        at = keys.hub.clock() + timedelta(seconds=1)
        judged.append(len(releases))
        keys.execute(
            "UPDATE hub.subscription_quota SET windows = NULL, unreadable = true, fetched_at = %s"
            " WHERE credential_id = %s",
            at,
            expired,
        )
        keys.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, fetched_at, since, device_id)"
            " VALUES (%s, %s, 'token_expired', %s, %s, %s)",
            expired,
            admin.id,
            at,
            at,
            keys.device.id,
        )
        return real(connection, org, releases, **options)

    monkeypatch.setattr(candidate_rows, "_judge", reported_first)
    order = _decide(keys, session, T0, True)
    assert judged == [1]
    assert order is not None
    assert order.key == other
    assert _candidates(keys, session)[expired]["reason"] == access.TOKEN


def _statements(keys: Keys, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, tuple[int, ...]]]:
    """The statements of one `subagent.request` that decides among several subscriptions, from the command that keeps
    the plans on: text and parameter types as PostgreSQL gets them."""
    desk, ops = _desk(keys), keys.bill.meter.ops
    desk.online(keys.device, ROOM)
    desk.set_capacity(keys.device, ROOM)
    task, parent = desk.started()
    desk.walk(parent, "vm_assigning", "prompt_delivering", "working")
    keys.bill.scene.sessions[parent] = (task, desk.wg)
    seen: dict[tuple[str, tuple[int, ...]], None] = {}
    keeping: set[int] = set()
    real = timing.TimedCursor.execute

    def execute(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        found = real(self, query, params, **options)
        if query == rehearsal.KEEP_PLANS:
            keeping.add(id(self.connection))
        elif id(self.connection) in keeping and self._query is not None:
            seen[self._query.query.decode(), tuple(self._query.types or ())] = None
        return found

    monkeypatch.setattr(timing.TimedCursor, "execute", execute)
    response = ops.register({**ops.request(parent, "subagent.request"), "child_model": "claude-fable-5-2"})
    monkeypatch.undo()
    assert response.status_code == 200, response.text
    return [item for item in seen if re.match(r"\s*(SELECT|INSERT|UPDATE|DELETE|WITH)", item[0])]


def test_the_kept_plans_scan_no_table_of_the_history(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    """With sequential scans priced out, one that stays in a plan for all values has no index it can use: a partial
    index is found only when its predicate stands in the statement as literals. `hub.device` alone is read whole."""
    _settings(keys, "subscription")
    seed(keys, owners(keys, 3), 12)
    _obeying(keys)
    _build(keys)
    statements = _statements(keys, monkeypatch)
    assert len(statements) >= 50
    scanned: dict[str, str] = {}
    with psycopg.connect(migrated_db.writer_url, autocommit=True, prepare_threshold=None) as own:
        for setting in ("plan_cache_mode = force_generic_plan", "enable_seqscan = off", "jit = off"):
            own.execute(f"SET {setting}")
        own.execute("SET search_path = pg_catalog, hub, pg_temp")
        for text, types in statements:
            named = [own.execute("SELECT format_type(%s::oid, NULL)", (kind or UNKNOWN_TYPE,)) for kind in types]
            names = [str(row[0]) for found in named if (row := found.fetchone()) is not None]
            head, call = (f"({', '.join(names)})", f"({', '.join(['NULL'] * len(names))})") if names else ("", "")
            prepared = own.pgconn.exec_(f"PREPARE probe{head} AS {text}".encode())
            assert prepared.status == psycopg.pq.ExecStatus.COMMAND_OK, (prepared.error_message, text)
            result = own.pgconn.exec_(f"EXPLAIN EXECUTE probe{call}".encode())
            assert result.status == psycopg.pq.ExecStatus.TUPLES_OK, (result.error_message, text)
            plan = "\n".join((result.get_value(line, 0) or b"").decode() for line in range(result.ntuples))
            scanned |= dict.fromkeys(SCANNED.findall(plan), text[:300])
            own.pgconn.exec_(b"DEALLOCATE probe")
    assert {table: text for table, text in scanned.items() if table != "device"} == {}
