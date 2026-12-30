"""The operator's build rules at the hub (ADR-538 section 4c point 1, step P4, question Q3; 03-api.md section 4.16a;
the format: `agent_hub.central.buildrule`, 04-crypto.md section 4.15i).

A build rule names no secret, and the hub schedules the builds (rule E-88), so the hub stores the rules in clear; the
platform root signs every version, so the hub cannot name what is built or where it is pushed:

- **Store** (`store`, `POST /v1/platform/build-rules`, root): the item must carry the root's signature
  (`params_invalid` otherwise). A version below the newest stored version of the same rule is `stale`; the same item
  again changes nothing (`kept`); another item for a stored version is `conflict`. A rule the content check refuses
  (`buildrule.rule_refusal`) or that conflicts with another rule in force (`buildrule.conflict`, one image and tag
  once, one image from one repository only, one branch of a repository once), or whose fixed task the hub does not
  know (`task_unknown`), is `refused` with its `reason`. A label belongs to one ID for good: a version, also a
  removal, whose label another ID's version ever carried is `refused` (`label_taken`), and a version that renames its
  ID's rule is `refused` (`label_changed`), so a rule that comes back after its removal continues its ID with a higher
  version and the order of a label's versions is the order of the root's signatures. Rows are appended and never
  changed or deleted (E-66); the newest version of a rule counts, and a version with `removed` (its `rule` null) ends
  it. One store at a time takes the hub's lock of the build rules (`LOCK`), so
  two operators' writes cannot both pass the check across the rules.
- **Listing** (`listing`, `GET /v1/platform/build-rules`, root): the newest version of every rule, removed ones
  included, as the signed items, so the operator CLI renews a rule under its ID and checks across the rules before it
  signs, and anyone can check the root's signature.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import vm_size
from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import buildrule
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import kept
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
STORED, KEPT, STALE, CONFLICT, REFUSED = "stored", "kept", "stale", "conflict", "refused"
LABEL_TAKEN, LABEL_CHANGED, TASK_UNKNOWN = "label_taken", "label_changed", "task_unknown"
LABELS = "SELECT DISTINCT label FROM hub.build_rule WHERE id = %s"
"""The labels the versions of a rule's ID carry (one: a rule keeps its label, `LABEL_CHANGED` otherwise)."""
HELD = "SELECT 1 FROM hub.build_rule WHERE label = %s AND id <> %s LIMIT 1"
"""Another ID's version ever carried the label (`LABEL_TAKEN`)."""
TASK = "SELECT 1 FROM hub.task WHERE id = %s"
"""The rule's fixed task exists (`TASK_UNKNOWN` otherwise)."""
LOCK = 538_0004
"""The transaction lock of the build rules (`store`)."""

NEWEST = (
    "SELECT DISTINCT ON (id) id, version, label, removed, rule, created_at, sig FROM hub.build_rule"
    " ORDER BY id, version DESC"
)
NEWEST_READ = kept.Read(NEWEST, ())
"""The read of `listing`, which the device state counts with its other lists (`agent_hub.central.device_state`)."""
ROW = "SELECT label, removed, rule, sig FROM hub.build_rule WHERE id = %s AND version = %s"
INSERT = (
    "INSERT INTO hub.build_rule (id, version, label, removed, rule, created_at, sig, stored_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)"
)


def _time(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def signed_item(row: tuple[Any, ...]) -> dict[str, Any]:
    """The signed item of a stored version, from the row `(id, version, label, removed, rule, created_at, sig)`."""
    return {
        "id": str(row[0]),
        "version": int(row[1]),
        "label": row[2],
        "removed": bool(row[3]),
        "rule": row[4],
        "created_at": _time(cast(datetime, row[5])),
        "sig": b64u_encode(bytes(row[6])),
    }


def _newest(connection: Connection) -> list[dict[str, Any]]:
    return [signed_item(row) for row in kept.rows(connection, NEWEST_READ)]


def _audit(connection: Connection, now: datetime, result: str, version: int) -> None:
    detail: dict[str, str | int | bool | None] = {"result": result, "version": version}
    row = AuditRow(at=now, actor_kind="operator", action="build_rule.put", result="ok", detail=detail)
    append_audit(connection, row)


def _refusal(connection: Connection, checked: Mapping[str, Any], newest: list[dict[str, Any]]) -> str | None:
    """Why a version cannot be stored (module docstring), None when it may."""
    if any(row[0] != checked["label"] for row in connection.execute(LABELS, (checked["id"],)).fetchall()):
        return LABEL_CHANGED
    if connection.execute(HELD, (checked["label"], checked["id"])).fetchone() is not None:
        return LABEL_TAKEN
    if checked["removed"]:
        return None
    rule = checked["rule"]
    reason = buildrule.rule_refusal(rule, vm_size.ALL_SIZES)
    others = [item for item in newest if item["id"] != checked["id"] and not item["removed"]]
    if reason is None and connection.execute(TASK, (rule["task"],)).fetchone() is None:
        reason = TASK_UNKNOWN
    return reason or buildrule.conflict(rule, [item["rule"] for item in others])


def store(connection: Connection, root_key: bytes, item: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """Store one version of a rule (module docstring): `{id, version, result}` and, for `refused`, `reason`."""
    try:
        checked = buildrule.verify(root_key, item)
    except CryptoError:
        raise HubError("params_invalid") from None
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
    answer: dict[str, Any] = {"id": checked["id"], "version": checked["version"]}
    newest = _newest(connection)
    current = next((found for found in newest if found["id"] == checked["id"]), None)
    found = connection.execute(ROW, (checked["id"], checked["version"])).fetchone()
    if found is not None:
        stored = (found[0], found[1], found[2], bytes(found[3]))
        same = stored == (checked["label"], checked["removed"], checked["rule"], b64u_decode(checked["sig"]))
        answer["result"] = KEPT if same else CONFLICT
    elif current is not None and checked["version"] < current["version"]:
        answer["result"] = STALE
    elif (reason := _refusal(connection, checked, newest)) is not None:
        answer.update({"result": REFUSED, "reason": reason})
    else:
        created = datetime.fromisoformat(checked["created_at"].replace("Z", "+00:00"))
        rule = None if checked["removed"] else Jsonb(checked["rule"])
        sig = b64u_decode(checked["sig"])
        row = (checked["id"], checked["version"], checked["label"], checked["removed"], rule, created, sig, now)
        connection.execute(INSERT, row)
        answer["result"] = STORED
    if answer["result"] == STORED:
        _audit(connection, now, STORED, checked["version"])
    else:
        recorder.unchanged()
    return answer


def listing(connection: Connection) -> dict[str, Any]:
    """The newest version of every rule as its signed item (module docstring), by label."""
    return {"rules": sorted(_newest(connection), key=lambda item: (item["label"], item["id"]))}
