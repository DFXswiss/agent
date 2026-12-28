"""A platform device joins every organization with platform access by itself (ADR-471, rule E-50).

`joinable(connection, device, root_key)` lists, for an active platform device with a valid certification in the
verified platform log, at most `PAGE` organizations

- with platform access (`hub.org.platform_access`: private, an explicit `org_platform_access`, else the switch
  `open_platform_access`; ADR-026, ADR-079),
- in whose log the device was never a principal (no `hub.org_member` row), or that it joined by itself and is no
  longer assigned to (`sql.self_joined`, an active member without an active `org_device` row: an admin took it out,
  also because the org had lost platform access; an admin's `remove` keeps it out for good, and an assignment by an
  admin stays as it is) under the certification it joined with (a recertified device's old keys never count again),
  and
- whose active devices have all announced `log.platform_join` and `log.org_assign` (an older runner would stop at the
  entry; `agent_hub.orgs.append` refuses such a batch with `409 peer_outdated` anyway),

oldest first, each with the head the entry must extend and the `platform_seq` of the device's certification. Nothing
for an organization device, a device that has not announced the feature itself, or while the platform log is empty.

`join(connection, device, org, entry, now, root_key)` appends exactly one entry: `device_assign_org` with
`by == device == body.device` and the device's current `platform_seq`, signed by the device (`request_invalid` with the
pointer otherwise; then the format check of every log entry, `header_invalid`, `non_ascii`; then `forbidden` alike for
an unknown organization, one without platform access and one the device may not join, so the route tells a device
nothing about organizations it may not join). The append is the normal one (`append_batch` with the device as
appender, no wraps, no events): L1-L8 with `platform_join` at the hub (platform access, valid certification), the
projections, the audit row `log.device_assign_org` and `peer_outdated`. A repeat of an entry already stored (same
hash) answers the stored head (`replayed`), so a runner that lost the answer does not see `seq_conflict`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.device import row as device_row
from agent_hub.device.features import LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN, announced
from agent_hub.errors import HubError
from agent_hub.log.entries import Head, check_log_entry, entry_hash
from agent_hub.orgs import logs
from agent_hub.orgs.append import Appender, AppendResult, append_batch, hub_error
from agent_hub.platformjoin.sql import self_joined

Connection = psycopg.Connection[Any]
PAGE = 50
"""Organizations per answer of `joinable`; the next device state names the next ones."""
MAY_JOIN = (
    "(NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = o.id AND m.principal_id = %(device)s)"
    " OR (EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = o.id AND m.principal_id = %(device)s"
    " AND m.removed_seq IS NULL)"
    " AND NOT EXISTS (SELECT 1 FROM hub.org_device x WHERE x.org_id = o.id AND x.device_id = %(device)s"
    " AND x.unassigned_seq IS NULL)"
    f" AND {self_joined('o.id', '%(device)s')}"
    " AND NOT EXISTS (SELECT 1 FROM hub.membership_entry r WHERE r.org_id = o.id AND r.subject_id = %(device)s"
    " AND r.by_id = %(device)s AND r.type = 'device_assign_org'"
    " AND (r.entry_text::jsonb #>> '{body,platform_seq}')::bigint <> %(seq)s)))"
)
"""The org `o` is one the device may join by itself (module docstring): never a principal, or joined by itself and
no longer assigned, under the certification `seq` it joined with (`agent_hub.log.verify.platform_join`, `_join`: a
recertification never makes the old keys valid again)."""


@dataclass(frozen=True)
class Joined:
    """The head after the join; `append` is None for a repeat of an entry already stored."""

    head: Head
    append: AppendResult | None


def certified_seq(connection: Connection, device: UUID, root_key: bytes) -> int | None:
    """The `platform_seq` of the device's valid certification (verified platform log), else None (an organization
    device, a pending or decertified one); the device's row from the one the device state keeps
    (`agent_hub.device.row`), else by its own read."""
    row = device_row.of(connection, device)
    if row is None or row.kind != "platform" or row.state != "active" or row.certified_seq is None:
        return None
    return certified_seqs(connection, [(device, row.certified_seq)], root_key).get(device)


def certified_seqs(connection: Connection, rows: Iterable[tuple[UUID, int | None]], root_key: bytes) -> dict[UUID, int]:
    """`certified_seq` of many devices with one read of the verified platform log (ADR-1191: no two reads per device):
    `rows` are the device IDs with the `certified_seq` of their `hub.device` row, read by the caller's own statement
    with the conditions of `certified_seq` (an active platform device; None otherwise); a device without a valid
    certification is left out. No read while no row names a `certified_seq`."""
    found = [(device, int(seq)) for device, seq in rows if seq is not None]
    if not found:
        return {}
    platform = logs.platform_state(connection, root_key)
    if platform is None:
        return {}
    valid: dict[UUID, int] = {}
    for device, seq in found:
        certification = platform.certification(seq) if platform.valid(seq) else None
        if certification is not None and certification.device == str(device):
            valid[device] = seq
    return valid


def joinable_read(connection: Connection, device: UUID, root_key: bytes) -> tuple[int, Read] | None:
    """The `platform_seq` of the device's certification and the read of `joinable`; None for a device that may join
    nothing by itself."""
    seq = certified_seq(connection, device, root_key)
    if seq is None or not announced(connection, device, LOG_PLATFORM_JOIN):
        return None
    return seq, Read(
        "SELECT o.id, o.log_head_seq, o.log_head_hash FROM hub.org o"
        f" WHERE o.platform_access AND {MAY_JOIN}"
        " AND NOT EXISTS (SELECT 1 FROM hub.org_member m JOIN hub.device d ON d.id = m.principal_id"
        "   WHERE m.org_id = o.id AND m.kind = 'device' AND m.removed_seq IS NULL"
        "   AND NOT COALESCE(%(join)s = ANY(d.features) AND %(assign)s = ANY(d.features), false))"
        " ORDER BY o.created_at, o.id LIMIT %(page)s",
        {"device": device, "seq": seq, "join": LOG_PLATFORM_JOIN, "assign": LOG_ORG_ASSIGN, "page": PAGE},
    )


def joinable(connection: Connection, device: UUID, root_key: bytes) -> list[dict[str, Any]]:
    """The organizations the device may still join (module docstring), oldest first."""
    found = joinable_read(connection, device, root_key)
    if found is None:
        return []
    seq, read = found
    return [
        {"org_id": str(row[0]), "platform_seq": seq, "log_head": {"seq": int(row[1]), "hash": str(row[2])}}
        for row in kept.rows(connection, read)
    ]


def _invalid(*names: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/entry/body/{name}" for name in names]})


def _check_entry(device: UUID, org: UUID, entry: dict[str, Any], seq: int) -> int:
    """The entry is the device's own join of `org` with its current certification; returns its `seq`."""
    body = entry.get("body")
    if not isinstance(body, dict):
        raise HubError("request_invalid", detail={"pointers": ["/entry/body"]})
    expected = {"type": "device_assign_org", "by": str(device), "device": str(device), "org": str(org)}
    wrong = sorted(name for name, value in expected.items() if body.get(name) != value)
    if body.get("platform_seq") != seq:
        wrong.append("platform_seq")
    if wrong:
        raise _invalid(*wrong)
    found = body.get("seq")
    if isinstance(found, bool) or not isinstance(found, int):
        raise _invalid("seq")
    return found


def _stored(connection: Connection, org: UUID, entry: dict[str, Any]) -> Head | None:
    row = connection.execute(
        "SELECT seq FROM hub.membership_entry WHERE org_id = %s AND entry_hash = %s", (org, entry_hash(entry))
    ).fetchone()
    return None if row is None else Head(int(row[0]), entry_hash(entry))


def join(
    connection: Connection, device: UUID, org: UUID, entry: dict[str, Any], *, now: datetime, root_key: bytes
) -> Joined:
    """`POST /v1/device/platform-join` in the caller's transaction (module docstring)."""
    seq = certified_seq(connection, device, root_key)
    if seq is None:
        raise HubError("forbidden")
    expected_seq = _check_entry(device, org, entry, seq)
    try:
        check_log_entry(entry)
    except CryptoError as error:
        raise hub_error(error) from None
    replay = _stored(connection, org, entry)
    if replay is not None:
        unchanged()  # a repeat answers the stored head; the join itself was audited (`log.device_assign_org`)
        return Joined(replay, None)
    found = connection.execute(
        f"SELECT o.platform_access AND {MAY_JOIN} FROM hub.org o WHERE o.id = %(org)s",
        {"device": device, "org": org, "seq": seq},
    ).fetchone()
    if found is None or not found[0]:
        # one answer for an unknown org, one without platform access and one the device may not join
        raise HubError("forbidden")
    result = append_batch(
        connection,
        org_id=org,
        appender=Appender(str(device), "device"),
        expected_seq=expected_seq,
        entries=[entry],
        wraps=[],
        events=[],
        now=now,
        root_key=root_key,
    )
    return Joined(result.head, result)
