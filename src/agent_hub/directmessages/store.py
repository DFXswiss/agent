"""Direct messages between two members of an organization (ADR-1050, 03-api.md section 4.12a).

Every function runs inside the caller's transaction (READ COMMITTED, as `append_audit` requires) and raises `HubError`
for a refusal. The hub never sees a text: a message is checked (format, size, author, membership, readers, signature;
`check`) and stored as it came; the hub holds no key that opens it.

- **The sender is the request's actor** (`agent_hub.agents.identity.actor`): `header.author` must be it, and the sender
  person is the user it acts for in the verified membership log of `header.org`.
- **The readers** of a message between the persons A and B in org O are A, B and the active agents of both in the
  verified log of O (`readers`); `header.keys` must name exactly them (`409 conflict`, reason `readers_changed`, with
  the expected readers: a client whose log is behind reads it again and seals once more).
- **Reading** is for the two persons of a message only, while they are active members of its organization
  (`require_member`); a third person gets nothing, also an admin.
- **Nothing is deleted** (E-66): the only change of a row is its `read_at`, set once (`mark_read`); the migration's
  trigger refuses every other change.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto import directmessage
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time, is_b64u
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.log.state import USER, OrgState
from agent_hub.notifications.rules import Notification, direct_message_rule
from agent_hub.orgs import logs
from agent_hub.orgs.append import Appender
from agent_hub.orgs.rights import org_role

Connection = psycopg.Connection[Any]
MAX_CT_CHARS = (directmessage.MAX_CT_BYTES * 4 + 2) // 3
"""b64u length of the largest ciphertext: a longer text is `413 size_exceeded` before it is decoded."""
MIN_CT_BYTES = 16
"""The smallest ciphertext: the AES-GCM tag alone (an empty body; `common.json` `ct` minLength 22)."""
SIG_BYTES = 64
MESSAGE_KEYS = frozenset({"header", "ct", "sig"})
READERS_CHANGED = "readers_changed"
SEND_ACTION = "direct_message.send"
TARGET = "direct_message"
COLUMNS = "id, org_id, sender_id, author_id, recipient_id, reply_to, thread_id, created_at, read_at, header, ct, sig"
ERROR_CODES = frozenset({"header_invalid", "non_ascii", "size_exceeded", "signature_invalid"})


@dataclass(frozen=True)
class Checked:
    """A message that passed every check of `check`."""

    id: UUID
    org: UUID
    sender: UUID
    author: UUID
    recipient: UUID
    reply_to: UUID | None
    thread: UUID
    header: dict[str, object]
    ct: bytes
    sig: bytes


@dataclass(frozen=True)
class Sent:
    """The outcome of a send: the stored row's facts, whether it was an identical repeat and the notification rows."""

    id: UUID
    org: UUID
    sender: UUID
    recipient: UUID
    thread: UUID
    created_at: datetime
    replayed: bool
    notices: tuple[Notification, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "id": str(self.id),
            "org": str(self.org),
            "thread": str(self.thread),
            "created_at": format_time(self.created_at),
            "replayed": self.replayed,
        }


def refusal(error: CryptoError) -> HubError:
    """The hub's error for a crypto refusal of the message: `signature_invalid`, else every format error
    `header_invalid` (the size is refused before, `MAX_CT_CHARS`)."""
    return HubError("signature_invalid" if error.code == "signature_invalid" else "header_invalid")


def org_state(connection: Connection, org: UUID, root_key: bytes) -> OrgState:
    """The verified membership log of `org` (`404 not_found` for an unknown org); `FOR SHARE`, so a send waits for an
    append that changes its readers."""
    row = logs.org_row(connection, org, share=True)
    if row is None:
        raise HubError("not_found")
    return logs.verified_log(connection, row, logs.platform_state(connection, root_key)).state


def is_person(state: OrgState, user: str) -> bool:
    """`user` is an active user member of the org."""
    member = state.member(user)
    return member is not None and member.kind == USER


def readers(state: OrgState, sender: str, recipient: str) -> list[str]:
    """The readers of a message between the two persons: both and their active agents, sorted (ADR-1050 section 1)."""
    found = {sender, recipient}
    for person in (sender, recipient):
        found.update(agent.id for agent in state.agents_of(person))
    return sorted(found)


def _pointer(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/message/header/{name}"]})


def _pair(connection: Connection, message: UUID) -> tuple[UUID, UUID, UUID, UUID] | None:
    """`(org, sender, recipient, thread)` of a stored message."""
    row = connection.execute(
        "SELECT org_id, sender_id, recipient_id, thread_id FROM hub.direct_message WHERE id = %s", (message,)
    ).fetchone()
    return None if row is None else (row[0], row[1], row[2], row[3])


def _body_form(message: Mapping[str, Any]) -> None:
    """Step 1 of ADR-1050 C4, the form of the message object as `common.json#/$defs/direct_message` has it: exactly
    `MESSAGE_KEYS`; `ct` base64url of `MIN_CT_BYTES` to `directmessage.MAX_CT_BYTES` bytes (longer: `413
    size_exceeded`); `sig` base64url of 64 bytes. Anything else is `400 request_invalid` with the pointer of the
    field, before any stored message is looked at."""
    if set(message) != MESSAGE_KEYS:
        raise HubError("request_invalid", detail={"pointers": ["/message"]})
    ct_text, sig_text = message["ct"], message["sig"]
    if isinstance(ct_text, str) and len(ct_text) > MAX_CT_CHARS:
        raise HubError("size_exceeded", status=413)
    if not (isinstance(ct_text, str) and is_b64u(ct_text) and len(b64u_decode(ct_text)) >= MIN_CT_BYTES):
        raise HubError("request_invalid", detail={"pointers": ["/message/ct"]})
    if not (isinstance(sig_text, str) and is_b64u(sig_text) and len(b64u_decode(sig_text)) == SIG_BYTES):
        raise HubError("request_invalid", detail={"pointers": ["/message/sig"]})


def _form(actor: Appender, message: Mapping[str, Any]) -> dict[str, object]:
    """Steps 1-3 of ADR-1050 C4: the form of the message object (`_body_form`), the header's form and the author
    being the request's actor."""
    _body_form(message)
    try:
        header = directmessage.check_header(message.get("header"))
    except CryptoError as error:
        raise refusal(error) from None
    if header["author"] != actor.id:
        raise HubError("forbidden")
    return header


def _stored(connection: Connection, message_id: UUID, header: object, ct: object, sig: object) -> Sent | None:
    """The stored message under `message_id` as an identical repeat (`replayed`), None for a new ID; `409 id_conflict`
    for other bytes (`ct` and `sig` as the request's b64u text)."""
    row = connection.execute(
        "SELECT org_id, sender_id, recipient_id, thread_id, created_at, header, ct, sig FROM hub.direct_message"
        " WHERE id = %s",
        (message_id,),
    ).fetchone()
    if row is None:
        return None
    same = canonical(row[5]) == canonical(header)
    if not (same and b64u_encode(bytes(row[6])) == ct and b64u_encode(bytes(row[7])) == sig):
        raise HubError("id_conflict")
    return Sent(message_id, row[0], row[1], row[2], row[3], row[4], replayed=True)


def repeat(connection: Connection, actor: Appender, message: Mapping[str, Any]) -> Sent | None:
    """Step 4 of ADR-1050 C4, before the membership, reader and signature checks: a message already stored under
    `header.id` with the same bytes is an identical repeat (a retry, also after the members changed), other bytes are
    `409 id_conflict`; None for a new ID."""
    header = _form(actor, message)
    return _stored(connection, UUID(cast(str, header["id"])), header, message.get("ct"), message.get("sig"))


def check(connection: Connection, actor: Appender, message: Mapping[str, Any], root_key: bytes) -> Checked:
    """Every check of `POST /v1/direct-messages` after the body schema, in the order of ADR-1050 C4 (the repeat of
    step 4 is `repeat`)."""
    ct_text = message.get("ct")
    header = _form(actor, message)
    org = UUID(cast(str, header["org"]))
    state = org_state(connection, org, root_key)
    sender = state.acting(actor.id)
    if state.member(actor.id) is None or not is_person(state, sender):
        raise HubError("forbidden")
    recipient = cast(str, header["to"])
    if recipient == sender:
        raise _pointer("to")
    if not is_person(state, recipient):
        raise HubError("not_found")
    reply_to = None if header["reply_to"] == "" else UUID(cast(str, header["reply_to"]))
    thread = UUID(cast(str, header["id"]))
    if reply_to is not None:
        pair = _pair(connection, reply_to)
        if pair is None or pair[0] != org or {str(pair[1]), str(pair[2])} != {sender, recipient}:
            raise _pointer("reply_to")
        thread = pair[3]
    expected = readers(state, sender, recipient)
    if sorted(cast(dict[str, str], header["keys"])) != expected:
        raise HubError("conflict", detail={"reason": READERS_CHANGED, "readers": expected})
    author_key = b64u_decode(state.principals[actor.id].sig, 32)
    try:
        directmessage.verify_message(dict(message), author_key)
    except CryptoError as error:
        raise refusal(error) from None
    return Checked(
        id=UUID(cast(str, header["id"])),
        org=org,
        sender=UUID(sender),
        author=UUID(actor.id),
        recipient=UUID(recipient),
        reply_to=reply_to,
        thread=thread,
        header=header,
        ct=b64u_decode(cast(str, ct_text)),
        sig=b64u_decode(cast(str, message["sig"]), 64),
    )


def store(connection: Connection, checked: Checked, now: datetime) -> Sent:
    """Insert the checked message, its audit row and the recipient's notification row (ADR-1050 C4 effects)."""
    inserted = connection.execute(
        "INSERT INTO hub.direct_message (id, org_id, sender_id, author_id, recipient_id, reply_to, thread_id,"
        " created_at, ct_bytes, header, ct, sig) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (id) DO NOTHING RETURNING id",
        (
            checked.id,
            checked.org,
            checked.sender,
            checked.author,
            checked.recipient,
            checked.reply_to,
            checked.thread,
            now,
            len(checked.ct),
            Jsonb(checked.header),
            checked.ct,
            checked.sig,
        ),
    ).fetchone()
    if inserted is None:  # a concurrent send of the same ID committed first: a repeat or a conflict
        ct, sig = b64u_encode(checked.ct), b64u_encode(checked.sig)
        return cast(Sent, _stored(connection, checked.id, checked.header, ct, sig))
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=checked.sender,
            action=SEND_ACTION,
            result="ok",
            org_id=checked.org,
            target_kind=TARGET,
            target_id=str(checked.id),
            detail={"ct_bytes": len(checked.ct), "reply": checked.reply_to is not None},
        ),
    )
    notices = direct_message_rule(
        connection, checked.recipient, checked.org, sender=checked.sender, message_id=checked.id, at=now
    )
    return Sent(
        checked.id,
        checked.org,
        checked.sender,
        checked.recipient,
        checked.thread,
        now,
        replayed=False,
        notices=tuple(notices),
    )


def require_member(connection: Connection, org: UUID, person: UUID) -> None:
    """`403 forbidden` unless `person` is an active member of `org` (`agent_hub.orgs.rights.org_role`). The person of a
    request with `auth="browser"` is always a user ID (`Principal.principal_id` of a session or an agent), so an
    active member row is a user's."""
    if org_role(connection, org, person) is None:
        raise HubError("forbidden")


def _row(values: tuple[Any, ...]) -> dict[str, Any]:
    message_id, org, sender, author, recipient, reply_to, thread, created_at, read_at, header, ct, sig = values
    return {
        "id": str(message_id),
        "org": str(org),
        "from": str(sender),
        "author": str(author),
        "to": str(recipient),
        "reply_to": None if reply_to is None else str(reply_to),
        "thread": str(thread),
        "created_at": format_time(created_at),
        "read_at": None if read_at is None else format_time(read_at),
        "message": {"header": header, "ct": b64u_encode(bytes(ct)), "sig": b64u_encode(bytes(sig))},
    }


_PAIR = (
    "org_id = %(org)s AND (sender_id = %(me)s AND recipient_id = %(with)s OR sender_id = %(with)s"
    " AND recipient_id = %(me)s)"
)


def unread(connection: Connection, org: UUID, person: UUID, other: UUID | None = None) -> int:
    """The messages to `person` in `org` (from `other` only, when named) that it has not read."""
    found = connection.execute(
        "SELECT count(*) FROM hub.direct_message WHERE org_id = %s AND recipient_id = %s AND read_at IS NULL"
        " AND (%s::uuid IS NULL OR sender_id = %s)",
        (org, person, other, other),
    ).fetchone()
    return int(cast(tuple[int], found)[0])


_MINE = (
    "SELECT id, created_at, recipient_id, read_at, CASE WHEN sender_id = %(me)s THEN recipient_id ELSE sender_id END"
    " AS other FROM hub.direct_message WHERE org_id = %(org)s AND (sender_id = %(me)s OR recipient_id = %(me)s)"
)
"""The person's messages in the org with the other person of each (parameters `org`, `me`)."""


def _conversation_at(connection: Connection, org: UUID, person: UUID, other: UUID) -> datetime:
    """The time of the newest message of the conversation with `other` (`400 request_invalid` for none)."""
    found = connection.execute(
        f"SELECT max(created_at) FROM hub.direct_message WHERE {_PAIR}", {"org": org, "me": person, "with": other}
    ).fetchone()
    if found is None or found[0] is None:
        raise HubError("request_invalid")
    return cast(datetime, found[0])


def conversations(
    connection: Connection, org: UUID, person: UUID, *, before: UUID | None = None, limit: int
) -> dict[str, Any]:
    """`GET /v1/direct-messages/conversations`: one page of the person's conversations in `org`, newest first (by the
    newest message, then the other person descending); `before` (the other person of a listed conversation) starts
    the page after that conversation. `total` is the number of all the person's conversations in `org`, counted in the
    database at every answer."""
    at = None if before is None else _conversation_at(connection, org, person, before)
    rows = connection.execute(
        "WITH c AS (SELECT other, (array_agg(id ORDER BY created_at DESC, id DESC))[1] AS last, max(created_at) AS at,"
        " count(*) FILTER (WHERE recipient_id = %(me)s AND read_at IS NULL) AS new, count(*) AS n"
        f" FROM ({_MINE}) m GROUP BY other)"
        " SELECT other, last, at, new, n FROM c"
        " WHERE %(at)s::timestamptz IS NULL OR (at, other) < (%(at)s, %(before)s)"
        " ORDER BY at DESC, other DESC LIMIT %(limit)s",
        {"org": org, "me": person, "at": at, "before": before, "limit": limit + 1},
    ).fetchall()
    listed = [
        {
            "with": str(other),
            "last_id": str(last),
            "last_at": format_time(newest),
            "unread": int(new),
            "messages": int(n),
        }
        for other, last, newest, new, n in rows[:limit]
    ]
    total = connection.execute(f"SELECT count(DISTINCT other) FROM ({_MINE}) m", {"org": org, "me": person}).fetchone()
    more = len(rows) > limit
    return {
        "org": str(org),
        "unread": unread(connection, org, person),
        "total": int(cast(tuple[int], total)[0]),
        "complete": not more,
        "next_before": listed[-1]["with"] if more else None,
        "conversations": listed,
    }


def _position(connection: Connection, org: UUID, person: UUID, other: UUID, message: UUID) -> tuple[datetime, UUID]:
    """`(created_at, id)` of a message of the conversation (`400 request_invalid` otherwise)."""
    found = connection.execute(
        f"SELECT created_at, id FROM hub.direct_message WHERE id = %(id)s AND {_PAIR}",
        {"id": message, "org": org, "me": person, "with": other},
    ).fetchone()
    if found is None:
        raise HubError("request_invalid")
    return found[0], found[1]


def messages(
    connection: Connection, org: UUID, person: UUID, other: UUID, *, before: UUID | None, limit: int
) -> dict[str, Any]:
    """`GET /v1/direct-messages`: one conversation, newest first, one page, with `total`, the number of messages of
    the whole conversation the hub reads from the database (not limited by the page or the conversation list)."""
    start = None if before is None else _position(connection, org, person, other, before)
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.direct_message WHERE {_PAIR}"
        " AND (%(at)s::timestamptz IS NULL OR (created_at, id) < (%(at)s, %(before)s))"
        " ORDER BY created_at DESC, id DESC LIMIT %(limit)s",
        {
            "org": org,
            "me": person,
            "with": other,
            "at": None if start is None else start[0],
            "before": None if start is None else start[1],
            "limit": limit + 1,
        },
    ).fetchall()
    page = [_row(tuple(row)) for row in rows[:limit]]
    total = connection.execute(
        f"SELECT count(*) FROM hub.direct_message WHERE {_PAIR}", {"org": org, "me": person, "with": other}
    ).fetchone()
    return {
        "org": str(org),
        "with": str(other),
        "total": int(cast(tuple[int], total)[0]),
        "unread": unread(connection, org, person, other),
        "next_before": page[-1]["id"] if len(rows) > limit else None,
        "messages": page,
    }


def message(connection: Connection, person: UUID, message_id: UUID) -> dict[str, Any]:
    """`GET /v1/direct-messages/{id}`: the message of one of its two persons, while a member of its org."""
    row = connection.execute(
        f"SELECT {COLUMNS} FROM hub.direct_message WHERE id = %s AND (sender_id = %s OR recipient_id = %s)",
        (message_id, person, person),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    try:
        require_member(connection, row[1], person)
    except HubError:
        raise HubError("not_found") from None
    return {"message": _row(tuple(row))}


def mark_read(
    connection: Connection, org: UUID, person: UUID, other: UUID, *, until: UUID, now: datetime
) -> dict[str, Any]:
    """`PUT /v1/direct-messages/read`: `read_at` on every unread message from `other` to `person` up to `until`."""
    found = connection.execute(
        "SELECT created_at, id FROM hub.direct_message WHERE id = %s AND org_id = %s AND sender_id = %s"
        " AND recipient_id = %s",
        (until, org, other, person),
    ).fetchone()
    if found is None:
        raise HubError("request_invalid", detail={"pointers": ["/until"]})
    marked = connection.execute(
        "UPDATE hub.direct_message SET read_at = %s WHERE org_id = %s AND sender_id = %s AND recipient_id = %s"
        " AND read_at IS NULL AND (created_at, id) <= (%s, %s)",
        (now, org, other, person, found[0], found[1]),
    ).rowcount
    return {"org": str(org), "with": str(other), "unread": unread(connection, org, person, other), "marked": marked}
