"""The sealed mailbox of a deploy target at the hub and its device API (ADR-849 sections 3.4 to 3.6).

The hub stores and hands out sealed entries; it opens none and grants no deploy power: the device decides.

**Entries** (`hub.deploy_entry`, append-only): `append` checks an entry as `agent_hub.deploy.mailbox.check_entry` does
(the exact key sets, the formats, the endpoint's kind and the path's target, exactly the boxes of the kind, each at
least 48 bytes, and for a proposal a `not_after` after the hub's time and at most 24 hours and 5 minutes ahead), under
the row lock of the target gives it the next `seq` of the target (1, 2, 3 … without gaps) and stores its canonical
JSON. An entry whose `id` the target already holds with the same canonical bytes answers its `seq` again (`200`, an
idempotent repeat); with other bytes `409 event_conflict`. `page` answers the entries with `seq > after` in ascending
order or those with `seq < before` in descending order, at most `limit`.

A signature entry that the person's agent with full access stores names that agent (`by_agent`, `by_gen`) and carries
the signature of the agent's own approval key (ADR-5312 section 6). It counts and is handed out only while the agent is
active: after the agent's revocation `page` leaves it out, for the device as for every reader. The own key of an agent
signs one request of a target once: the target holds one signature entry of it per request, and a further one is
`409 conflict` with `key_signed`, whoever counts the first one. The same entry sent again stays the idempotent repeat.

**Device authentication** (`authenticate`, section 3.6), in this order: the three headers (`401 signature_missing`)
and the forms of the headers and of the request line (`400 header_invalid`, as `mailbox.device_request_text` refuses
them); the target exists and is not retired (`404 not_found`); `|time - hub time| <= 300 s` (`401 time_skew`); the
signature verifies with the target's device key in `dfx-deploy-hub` over the text rebuilt from the request as it was
received (`401 signature_invalid`); the nonce was not used for the target within 600 s (`401 nonce_replayed`), kept in
`hub.request_nonce` under the key `deploy-target.<target>` for the replay window (`agent_hub.http.nonces`). A refusal
of a known target is audited as `deploy.auth_refused {target, reason}` at most once per target and minute
(`hub.deploy_target.refused_at`).

**Rate limits** per target (section 3.5), counted only for requests that passed their authentication, so nobody else
can use up the device's allowance: entry reads 60 per minute (the hub process's limiter, class `deploy_entries`),
proposals 30 per hour, status 120 per hour and signatures 30 per hour per person (the stored entries of the last hour);
`429 rate_limited` with `Retry-After` in seconds.

Audit `deploy.entry {target, seq, kind, request, fingerprint?, by}` (`by` the person of a signature, `device` for the
device's entries; `request` of a status is its `meta.deployed`), never a text, a signature or a label.

A stored proposal or status derives the target's attention records in the same transaction
(`agent_hub.deploy.attention`, ADR-849 section 7); `Appended.notified` holds the `deploy.attention` rows it wrote,
which the route publishes after the commit.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import production
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import canonical, format_time, parse_json
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.deploy import attention, mailbox, sshsig, targets
from agent_hub.deploy.targets import Target
from agent_hub.errors import HubError
from agent_hub.http.context import HubContext
from agent_hub.http.nonces import insert_nonce

Connection = psycopg.Connection[Any]
KINDS = ("proposal", "signature", "status")
DEVICE_KINDS = ("proposal", "status")
PAGE_MAX = 50
PAGE_DEFAULT = 20
MAX_SKEW_SECONDS = 300
NONCE_KEY_PREFIX = "deploy-target."
READS_PER_MINUTE = 60
"""Entry reads of one target per minute (the class `deploy_entries` of `agent_hub.http.limits.PER_MINUTE`)."""
PER_HOUR = {"proposal": 30, "status": 120, "signature": 30}
"""Stored entries per target and hour (a signature: per person)."""
HOUR = timedelta(hours=1)
REFUSAL_INTERVAL = timedelta(minutes=1)
HEADER_TIME = "x-deploy-time"
HEADER_NONCE = "x-deploy-nonce"
HEADER_SIGNATURE = "x-deploy-signature"
DEVICE_HEADERS = (HEADER_TIME, HEADER_NONCE, HEADER_SIGNATURE)
DEVICE = "device"
KEY_SIGNED = {"reason": "key_signed"}
"""The detail of the refusal of a further signature entry of an agent's own key for a request it signed already."""


@dataclass(frozen=True)
class DeviceRequest:
    """What a device request carries for its authentication (`authenticate`)."""

    method: str
    request_target: str
    """The request target exactly as received: path and query string, no scheme or host."""
    headers: Mapping[str, str]
    body: bytes


def naive_utc(moment: datetime) -> datetime:
    """A time as the naive UTC datetime the reference functions of `agent_hub.deploy.mailbox` compare."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def _refused(connection: Connection, target: Target, reason: str, now: datetime) -> None:
    """`deploy.auth_refused {target, reason}`, at most once per target and minute."""
    marked = connection.execute(
        "UPDATE hub.deploy_target SET refused_at = %s WHERE id = %s AND (refused_at IS NULL OR refused_at <= %s)"
        " RETURNING id",
        (now, target.id, now - REFUSAL_INTERVAL),
    ).fetchone()
    if marked is None:
        return
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="anonymous",
            action="deploy.auth_refused",
            result="denied",
            org_id=target.org_id,
            wg_id=target.wg_id,
            target_kind="deploy_target",
            target_id=str(target.id),
            detail={"target": str(target.id), "reason": reason},
        ),
    )


def _audit_refusal(context: HubContext, target: Target, reason: str, now: datetime) -> None:
    with transaction(context.pool) as connection:
        _refused(connection, target, reason, now)


def _forms(request: DeviceRequest, target_text: str) -> tuple[str, str, str]:
    """Step 1: the headers are present and they and the request line have their forms; `(time, nonce, signature)`."""
    values = [request.headers.get(name) for name in (HEADER_TIME, HEADER_NONCE, HEADER_SIGNATURE)]
    if any(value is None for value in values):
        raise HubError("signature_missing")
    time, nonce, signature = (str(value) for value in values)
    try:
        mailbox.device_request_text(
            method=request.method,
            path=request.request_target,
            target=target_text,
            time=time,
            nonce=nonce,
            body=request.body,
        )
        sshsig.blob_of_header(signature)
    except CryptoError:
        raise HubError("header_invalid") from None
    return time, nonce, signature


def authenticate(context: HubContext, target_text: str, request: DeviceRequest) -> Target:
    """The device authentication of section 3.6 (module docstring); the authenticated target."""
    time, nonce, signature = _forms(request, target_text)
    target_id = UUID(target_text)
    with transaction(context.pool) as connection:
        target = targets.active(connection, target_id)
    now = context.clock()
    sent = mailbox.parse_second_time(time)
    reason: str | None = None
    if abs((naive_utc(now) - sent).total_seconds()) > MAX_SKEW_SECONDS:
        reason = "time_skew"
    else:
        try:
            mailbox.verify_device_request(
                method=request.method,
                path=request.request_target,
                target=target_text,
                time=time,
                nonce=nonce,
                body=request.body,
                signature=signature,
                device_sig_raw=target.device_sig_raw,
            )
        except CryptoError:
            reason = "signature_invalid"
        if reason is None and not insert_nonce(context.pool, NONCE_KEY_PREFIX + target_text, nonce, now):
            reason = "nonce_replayed"
    if reason is not None:
        _audit_refusal(context, target, reason, now)
        raise HubError(reason)
    return target


def read_limit(context: HubContext, target: Target) -> None:
    """The entry reads of one target per minute (module docstring)."""
    retry_after = context.limiter.hit("deploy_entries", str(target.id))
    if retry_after is not None:
        raise HubError("rate_limited", headers={"Retry-After": str(retry_after)})


def _write_limit(connection: Connection, target: Target, kind: str, by_user: UUID | None, now: datetime) -> None:
    """The stored entries of the kind (a signature: of the person) in the last hour (module docstring)."""
    since = now - HOUR
    rows = connection.execute(
        "SELECT received_at FROM hub.deploy_entry WHERE target_id = %s AND kind = %s AND received_at > %s"
        " AND (%s::uuid IS NULL OR by_user = %s::uuid) ORDER BY received_at LIMIT %s",
        (target.id, kind, since, by_user, by_user, PER_HOUR[kind]),
    ).fetchall()
    if len(rows) >= PER_HOUR[kind]:
        oldest: datetime = rows[0][0]
        retry_after = max(1, math.ceil((oldest + HOUR - now).total_seconds()))
        raise HubError("rate_limited", headers={"Retry-After": str(retry_after)})


def _once(connection: Connection, target: Target, bound: production.Bound, meta: Mapping[str, Any]) -> None:
    """The own key of an agent signs one request of a target once (module docstring): `409 conflict` with `key_signed`
    for a further entry of it. One probe of the index `deploy_entry_signature`."""
    held = connection.execute(
        "SELECT 1 FROM hub.deploy_entry WHERE target_id = %s AND request = %s AND fingerprint = %s"
        " AND kind = 'signature' AND by_agent = %s LIMIT 1",
        (target.id, meta.get("request"), meta.get("fingerprint"), bound.agent_id),
    ).fetchone()
    if held is not None:
        raise HubError("conflict", detail=dict(KEY_SIGNED))


def parse_entry(body: bytes) -> object:
    """The request body as JSON (`400 header_invalid` for anything else)."""
    try:
        return parse_json(body)
    except CryptoError as error:
        raise HubError(error.code) from None


def _checked(entry: object, *, kind: str, target: Target, now: datetime) -> tuple[dict[str, Any], str]:
    """The checks of section 3.4 (`mailbox.check_entry`); the header and the entry's canonical JSON."""
    try:
        header, _boxes = mailbox.check_entry(entry, kind=kind, target=str(target.id), now=naive_utc(now))
        text = canonical(entry).decode("ascii")
    except CryptoError as error:
        raise HubError(error.code) from None
    if len(text) > mailbox.MAX_BODY_BYTES:
        raise HubError("size_exceeded", status=413)
    return header, text


def _audit_entry(
    connection: Connection,
    target: Target,
    *,
    seq: int,
    kind: str,
    meta: Mapping[str, Any],
    by: UUID | None,
    now: datetime,
) -> None:
    detail: dict[str, Any] = {
        "target": str(target.id),
        "seq": seq,
        "kind": kind,
        "request": str(meta["deployed"] if kind == "status" else meta["request"]),
        "by": DEVICE if by is None else str(by),
    }
    if kind == "signature":
        detail["fingerprint"] = str(meta["fingerprint"])
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="anonymous" if by is None else "user",
            actor_id=by,
            action="deploy.entry",
            result="ok",
            org_id=target.org_id,
            wg_id=target.wg_id,
            target_kind="deploy_target",
            target_id=str(target.id),
            detail=detail,
        ),
    )


@dataclass(frozen=True)
class Appended:
    """The outcome of `append`: the entry's `seq` and whether it was stored now (`201`) or before (`200`)."""

    seq: int
    created: bool
    notified: tuple[Any, ...] = ()
    """The `deploy.attention` rows the append wrote (`agent_hub.deploy.attention`), published after its commit."""


def append(
    context: HubContext,
    *,
    target_id: UUID,
    kind: str,
    entry: object,
    by_user: UUID | None,
    user_check: Callable[[Connection, Target], None] | None = None,
    signer: Callable[[Connection, Target, datetime], tuple[production.Bound | None, list[Any]]] | None = None,
) -> Appended:
    """Store one entry of `kind` for the target (module docstring). `by_user` is the person of a signature (None for
    the device); `user_check(connection, target)` checks the person's right before anything is stored.
    `signer(connection, target, now)` answers the agent with full access that stores a signature, under the target's
    lock, and the notification of its person (`agents.production.taken`, ADR-5312): the entry is bound to that agent
    and names the fingerprint of the agent's own approval key (`403 forbidden`, `key_not_own`), once per request
    (`409 conflict`, `key_signed`)."""
    now = context.clock()
    with transaction(context.pool) as connection:
        target = targets.active(connection, target_id, lock=True)
        if user_check is not None:
            user_check(connection, target)
        header, text = _checked(entry, kind=kind, target=target, now=now)
        stored = connection.execute(
            "SELECT seq, entry FROM hub.deploy_entry WHERE target_id = %s AND id = %s", (target.id, header["id"])
        ).fetchone()
        if stored is not None:
            if stored[1] != text:
                raise HubError("event_conflict")
            unchanged()
            return Appended(int(stored[0]), False)
        _write_limit(connection, target, kind, by_user, now)
        meta: dict[str, Any] = header["meta"]
        bound: production.Bound | None = None
        told: list[Any] = []
        if signer is not None:
            bound, told = signer(connection, target, now)
        if bound is not None:
            production.require_own(connection, bound, meta.get("fingerprint"))
            _once(connection, target, bound, meta)
        row = connection.execute(
            "INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, fingerprint, not_after,"
            " deployed, by_user, entry, received_at, by_agent, by_gen)"
            " SELECT %s, COALESCE(max(seq), 0) + 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s"
            " FROM hub.deploy_entry WHERE target_id = %s RETURNING seq",
            (
                target.id,
                header["id"],
                target.org_id,
                target.wg_id,
                kind,
                meta.get("request"),
                meta.get("fingerprint"),
                None if kind != "proposal" else mailbox.parse_second_time(meta["not_after"]).replace(tzinfo=UTC),
                meta.get("deployed"),
                by_user,
                text,
                now,
                None if bound is None else bound.agent_id,
                None if bound is None else bound.gen,
                target.id,
            ),
        ).fetchone()
        seq = int(row[0]) if row is not None else 0
        _audit_entry(connection, target, seq=seq, kind=kind, meta=meta, by=by_user, now=now)
        # a proposal opens a request (and supersedes the older one), a status may name it deployed (ADR-849 section 7)
        notified = attention.derive(connection, target, now) if kind in DEVICE_KINDS else []
    return Appended(seq, True, (*notified, *told))


LIVE = production.alive("by_agent", "by_gen")
"""An entry an agent with full access stored is handed out only while that agent is active (ADR-5312 section 3)."""
PAGE_AFTER = (
    f"SELECT seq, entry, received_at FROM hub.deploy_entry WHERE target_id = %s AND seq > %s AND {LIVE}"
    " ORDER BY seq LIMIT %s"
)
PAGE_BEFORE = (
    f"SELECT seq, entry, received_at FROM hub.deploy_entry WHERE target_id = %s AND seq < %s AND {LIVE}"
    " ORDER BY seq DESC LIMIT %s"
)
"""One page of a target's entries on the primary key `(target_id, seq)`, read forward or backward. The signature entry
of an agent revoked since is left out, so the numbers of a page may have a gap there; the rows it passes over are the
few signatures of revoked agents (`PER_HOUR`)."""


def page(context: HubContext, target: Target, *, start: int, limit: int, newest: bool = False) -> bytes:
    """The answer of `GET .../entries` as JSON bytes: `{"entries": [...], "more": <bool>, "next": <seq>}`, each entry
    `{"entry": <entry>, "received": "<hub time>", "seq": <seq>}` with the stored canonical JSON as it is: the entries
    after `start` in ascending order, or with `newest` those before it, the newest first."""
    with transaction(context.pool) as connection:
        rows = connection.execute(PAGE_BEFORE if newest else PAGE_AFTER, (target.id, start, limit + 1)).fetchall()
    shown = rows[:limit]
    items = [
        '{"entry":'
        + str(row[1])
        + ',"received":'
        + json.dumps(format_time(row[2]))
        + ',"seq":'
        + str(int(row[0]))
        + "}"
        for row in shown
    ]
    following = int(shown[-1][0]) if shown else start
    more = "true" if len(rows) > limit else "false"
    return ('{"entries":[' + ",".join(items) + '],"more":' + more + ',"next":' + str(following) + "}").encode("ascii")
