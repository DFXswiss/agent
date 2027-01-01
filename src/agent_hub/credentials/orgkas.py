"""The organization's KAS login (ADR-418 and ADR-1892 as amended on 2026-12-23), on while both switches `org_kas`
and `org_subscriptions` are on (`routes.org_kas_on`).

The owner decision of 2026-12-23: the KAS login of the mail provider is a login of the company, not of a person, and
an active admin of an organization has access to everything of the organization without a grant per person. So an
organization owns at most one `kas` record (`owner_kind = org`, its primary record of the kind; migration
`20261224120548_org_kas`), sealed under the organization's credential key, whose readers are the organization's
devices, its active admins and their agents (ADR-1892, KM-35 as amended). Every active admin has the owner's rights on
it and no admin more than another; a member that is no admin, a former admin, an admin of another organization and an
unknown or malformed organization get `404 not_found`, the rule of ADR-1892 (`rights.require` with `rights.ORG_ADMIN`).

- `stored(connection, owner, owner_kind)`: the owner's `kas` record (the organization's, or a user's from before).
- `put(...)`: an active admin stores or replaces the organization's record, sealed under the organization's current
  epoch and signed by the caller (the admin's identity or its own-identity agent, `credentials.routes.user_author`):
  the checks of `records.put_record` (form and signature, header owner, kind and author, `epoch_stale`, version =
  `expected_version` + 1, `409 version_conflict` with `detail.expected`, an idempotent repeat of the stored bytes, an
  update keeps the record ID). An organization without a credential key yet gets one from an admin's rotation first
  (`POST /v1/orgs/{org}/credentials/rotate` with no record), as for its subscriptions.
- `delete(...)`: an active admin removes it, named by the ID and version its client showed (the query of `DELETE
  /v1/orgs/{org}/kas`): another record or version is `409 version_conflict` with `detail.expected`, nothing deleted
  or audited (`404 not_found` without one). The hub never reads the reservation of a takeover inside the sealed body;
  the clients refuse to delete a record a takeover holds while it opens on them, and delete one that does not open by
  its header (the run that held it stops with `takeover_lost`).
- `reveal(...)`: an active admin's client reports that it shows the password (the client opens the record itself; the
  hub never sees the value). The hub writes the audit row `credential.reveal` without the value; the client shows the
  password only after this answered. The ID and version of the opened record must be the stored ones (`409
  version_conflict`, nothing audited). The person's own identity reports it with its request alone. The person's
  agent with full access proves it with its own key (ADR-4749 D5, ADR-4880): the same request answers the statement
  to sign, and the request that carries the signature writes the row with `proof: agent_key` and the agent, and the
  person is told (`agent_act`). An agent without full access is `403 forbidden` `human_only`.
- `move(...)`: the owner of a user's `kas` record from before moves it to an organization it is an active admin of, in
  one statement: the same row, the same ID, its owner, version and sealed content changed together, so the user's
  record disappears exactly when the organization's is stored. The record comes sealed again by the caller's client
  under the organization's current epoch (the same body, opened with the caller's `CK`; no password is typed again),
  with the version of the user's record + 1; `expected_version` is the user's stored version. An organization that
  holds a `kas` record already is `409 conflict` with reason `exists` (nothing changes: the user's record stays, its
  owner may delete it). A repeat of a finished move is answered with the stored version.

Never to an ordinary session (the owner decision of 2026-12-23, as ADR-4749 D6 narrows it): the agent of an ordinary
session - an agent paired to a platform session that is not its person's hosted orchestrator (`limited`) - never gets
or changes the record. The key cannot enforce it, because an admin's agent is a reader of the organization's key; the
hub's routes do (`admit`): every route of `/v1/orgs/{org}/kas` answers such a caller after the 404 rule `403 forbidden`
with reason `human_only`, `GET /v1/orgs/{org}/subscriptions` leaves the `kas` item out of its `program_records`, and
its rotation of the organization's key (`orgowned.rotate_org`) is `403 forbidden` `human_only` while the organization
holds its `kas` record (a rotation must carry every record, so it could not leave the record out).

The person's hosted orchestrator has full access and does here what its person does (ADR-4749 D6): it reads, stores,
removes and moves the record and rotates the organization's key while the record is stored. Each of its writes asks the
one check of ADR-4880 section 2 inside its own transaction, once the rows of the act are locked (`allow`): it passes
only while it is active and has full access, so a revocation either came first or waits for the write. Its writes of
the record are audited with the agent and tell the person (`credential_changed`), like those of the agent a person
connected.

No device reads the organization's record: the device routes serve an organization only its records of
`records.ORG_PRIMARY_KINDS` (`agent_hub.credentials.routes.get_device_credential`), so a write of it notes no change
for a device. The move notes the change of the user's record for the devices that hold the user's `CK`, as a delete
does. Every write appends `credential.put` / `credential.delete` with `owner_kind` (and `org_id` for the
organization's record); a move appends both, the delete of the user's record and the put of the organization's. The
organization's key rotation seals it again with every other record of the organization (`orgowned.rotate_org`), and
`GET /v1/orgs/{org}/subscriptions` lists it among `program_records` for that rotation.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar, cast
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.agents import proof as agent_proof
from agent_hub.agents.fullaccess import require_active_full
from agent_hub.agents.scope import orchestrator_agent, session_paired
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.credentials import notices, records
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.errors import HubError
from agent_hub.notifications.rules import Notification
from agent_hub.orgs import rights
from agent_hub.wraps.rules import cred_epoch

Connection = psycopg.Connection[Any]
Result = TypeVar("Result")
KIND = records.KAS
REVEAL = "kas_reveal"
"""The act an agent with full access proves with its own key before its client shows the password (`reveal`)."""
_STORED = (
    f"SELECT {records.IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s AND owner_kind = %s"
    " AND is_primary"
)
"""The owner's one `kas` record: a probe of the unique index `credential_owner_primary`."""
_HELD = "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND owner_kind = 'org' AND is_primary"
"""Whether the organization holds its `kas` record: the same probe without the record's columns."""
_MOVE = (
    "UPDATE hub.credential SET owner_id = %s, owner_kind = 'org', version = %s, epoch = %s, header_text = %s, ct = %s,"
    " sig = %s, updated_at = %s WHERE id = %s AND owner_kind = 'user'"
)
"""The move of a user's record to the organization: one statement over the primary key."""


def stored(
    connection: Connection, owner: UUID, owner_kind: str = records.ORG, *, lock: bool = False
) -> records.Identity | None:
    """The owner's `kas` record (module docstring), None without one."""
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute(_STORED + suffix, (owner, KIND, owner_kind)).fetchone()
    return None if row is None else records.identity_of(row)


def answer(identity: records.Identity) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/kas`: the sealed record and the time of its last change."""
    return {
        "record": records.record_json(identity.header_text, identity.ct, identity.sig),
        "updated_at": format_time(identity.updated_at),
    }


def listed(connection: Connection, org: UUID) -> list[dict[str, Any]]:
    """The organization's `kas` record as `GET /v1/orgs/{org}/subscriptions` lists it after the second program's
    records: `{kind, record}` with the sealed record, none without one. It is listed whatever the switches
    `org_kas` and `org_subscriptions` say: a client from before ADR-418 as amended seals it again like the program's
    records, by its header, so its rotation stays complete."""
    found = stored(connection, org)
    if found is None:
        return []
    return [{"kind": KIND, "record": records.record_json(found.header_text, found.ct, found.sig)}]


def _refused() -> HubError:
    return HubError("forbidden", detail={"reason": "human_only"})


def limited(caller: Principal | None) -> bool:
    """Whether `caller` is the agent of an ordinary session (module docstring, "Never to an ordinary session"): an
    agent paired to a platform session that is not its person's hosted orchestrator."""
    return caller is not None and session_paired(caller) and not orchestrator_agent(caller)


def admit(connection: Connection, *, org: UUID, user: UUID, caller: Principal | None) -> None:
    """The caller may use the organization's KAS login (module docstring, "Never to an ordinary session"): the 404
    rule of ADR-1892 first (`rights.require` with `rights.ORG_ADMIN`), then the agent of an ordinary session
    (`limited`) is `403 forbidden` with reason `human_only`. The hosted orchestrator is decided by `allow`, once the
    rows of the act are locked."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    if limited(caller):
        raise _refused()


def own_proof(work: Callable[[], Result]) -> Result:
    """`work`, a step of `agent_hub.agents.fullaccess` or `agent_hub.agents.proof`, with the refusal of this module:
    an agent that has no full access gets the `403 forbidden` `human_only` it got before; `401 key_revoked` and the
    refusals of a proof stay as they are."""
    try:
        return work()
    except HubError as error:
        if error.code != "forbidden" or error.detail:
            raise
        raise _refused() from None


def allow(connection: Connection, caller: Principal | None) -> None:
    """The one check of the person's hosted orchestrator inside the act (`agents.fullaccess.require_active_full`,
    ADR-4880 section 2), called once the rows of the act are locked and before anything is written: it passes only
    while it is active and has full access, and its revocation waits for this transaction or came first. Every other
    caller passed `admit` and is not asked again: a person, and the agent a person connected."""
    if caller is None or not orchestrator_agent(caller):
        return
    if limited(caller):  # never both, but an agent of a session is never let through here
        raise _refused()
    own_proof(lambda: require_active_full(connection, caller))


def _locked_admin(connection: Connection, org: UUID, user: UUID) -> None:
    """The organization's lock (`records.lock_owner`), then the admin right again under it: a demotion in the
    organization's log holds the same row (`orgs.append`), so one that committed while this write waited is seen here
    and refused with the `404` of the rule, as `orgowned.rotate_org` does."""
    records.lock_owner(connection, org, records.ORG)
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)


def held(connection: Connection, org: UUID) -> bool:
    """Whether the organization holds its `kas` record (one probe of `credential_owner_primary`)."""
    return connection.execute(_HELD, (org, KIND)).fetchone() is not None


SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
"""The first statement of a read of the KAS login: the admin right and the record come from one snapshot, as
`orgs.routes.log_page` and `costs.routes` read theirs."""


def read(connection: Connection, *, org: UUID, user: UUID, caller: Principal | None = None) -> records.Identity:
    """The organization's record for an active admin, `404 not_found` otherwise and without one; `403 forbidden`
    `human_only` for an admin's agent of an ordinary session (`admit`). Called first in its transaction: it sets the
    transaction to `REPEATABLE READ` (`SNAPSHOT`), so the right and the record are one snapshot - a record stored after
    the caller's demotion committed is never served on a right read before it. No statement of it takes a row lock
    (`stored` without `lock`), so an append to the organization's log after the snapshot began never fails it. A read
    writes nothing, so the person's hosted orchestrator is judged as the request gate judged it, like every read of an
    agent; `allow` is the check of the writes."""
    connection.execute(SNAPSHOT)
    admit(connection, org=org, user=user, caller=caller)
    found = stored(connection, org)
    if found is None:
        raise HubError("not_found")
    return found


def _content(
    record: Mapping[str, Any], header: Mapping[str, object], expected_version: int
) -> tuple[str, bytes, bytes]:
    """The stored form `(header_text, ct, sig)` of a checked record whose version is `expected_version` + 1."""
    if header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/version"]})
    return canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"])


def _checked(connection: Connection, org: UUID, record: Mapping[str, Any], author: records.Author) -> dict[str, object]:
    """Steps 1 to 3 of `records`: the record is the organization's `kas` record, written by `author` under the
    organization's current epoch."""
    return records.verify_record(record, owner=org, kind=KIND, author=author, epoch=cred_epoch(connection, str(org)))


def _audit(
    connection: Connection,
    action: str,
    author: records.Author,
    now: datetime,
    *,
    record_id: UUID,
    version: int,
    owner_kind: str,
    org: UUID | None,
    proven_by: UUID | None = None,
) -> None:
    """One audit row of the record. `proven_by`: the agent with full access that proved the act with its own key
    (`reveal`); the row then says so (`agent_proof.DETAIL`) and names the agent, so it is never read as the person's
    own act."""
    actor_kind, actor_id = author.actor
    proof = {} if proven_by is None else {**agent_proof.DETAIL, "agent": str(proven_by)}
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor_id,
            action=action,
            result="ok",
            org_id=org,
            target_kind="credential",
            target_id=str(record_id),
            detail={"kind": KIND, "version": version, "owner_kind": owner_kind, **proof},
            agent_id=proven_by,
        ),
    )


def put(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    record: Mapping[str, Any],
    expected_version: int,
    now: datetime,
    caller: Principal | None = None,
) -> records.Change:
    """Store a version of the organization's record (module docstring)."""
    admit(connection, org=org, user=user, caller=caller)
    _locked_admin(connection, org, user)
    header = _checked(connection, org, record, author)
    content = _content(record, header, expected_version)
    found = stored(connection, org, lock=True)
    allow(connection, caller)
    if found is not None and (found.header_text, found.ct, found.sig) == content:
        unchanged()  # an idempotent repeat writes nothing
        return records.Change(version=found.version, devices=(), stored=False)
    if found is not None:
        records.check_record_id(header, found.id)
    current = 0 if found is None else found.version
    if expected_version != current:
        raise HubError("version_conflict", detail={"expected": current})
    version = cast(int, header["version"])
    if found is None:
        record_id = UUID(cast(str, header["id"]))
        try:
            with connection.transaction():
                connection.execute(
                    "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                    " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'org', %s, true)",
                    (record_id, org, KIND, version, header["epoch"], *content, now, now),
                )
        except psycopg.errors.UniqueViolation:
            raise HubError("id_conflict") from None
    else:
        record_id = found.id
        connection.execute(
            "UPDATE hub.credential SET version = %s, epoch = %s, header_text = %s, ct = %s, sig = %s, updated_at = %s"
            " WHERE id = %s",
            (version, header["epoch"], *content, now, record_id),
        )
    _audit(connection, "credential.put", author, now, record_id=record_id, version=version, owner_kind="org", org=org)
    return records.Change(version=version, devices=())


def delete(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    actor: records.Author,
    record_id: UUID,
    version: int,
    now: datetime,
    caller: Principal | None = None,
) -> records.Change:
    """Remove the organization's record `record_id` of `version`, the one the admin's client showed (module
    docstring): compared with the stored record under the organization's lock, so another record or version - stored,
    replaced or deleted and stored anew meanwhile - is `409 version_conflict` with the stored version, and nothing is
    deleted or audited."""
    admit(connection, org=org, user=user, caller=caller)
    _locked_admin(connection, org, user)
    found = stored(connection, org, lock=True)
    if found is None:
        raise HubError("not_found")
    if record_id != found.id or version != found.version:
        raise HubError("version_conflict", detail={"expected": found.version})
    allow(connection, caller)
    connection.execute("DELETE FROM hub.credential WHERE id = %s", (found.id,))
    _audit(connection, "credential.delete", actor, now, record_id=found.id, version=version, owner_kind="org", org=org)
    return records.Change(version=version, devices=())


def reveal(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    actor: records.Author,
    record_id: UUID,
    version: int,
    now: datetime,
    own: OwnProof | None = None,
) -> tuple[dict[str, Any], list[Notification]]:
    """Record that an active admin's client shows the password of the stored record `record_id` of `version` (module
    docstring). The route checked the admin right (`routes.reveal_org_kas`); the right is read again under the
    organization's lock (`_locked_admin`), so a demotion that commits meanwhile refuses it. Another record or
    version - the record was replaced, or deleted and stored anew, after the client opened it - is `409
    version_conflict` with the stored version, and nothing is audited.

    Without `own` the caller is the person's own identity, and the row is written. With it the caller is an agent,
    which proves the act with its own key (`agent_hub.agents.proof`, ADR-4880), after the same checks as the person's:

    - without a signature the answer is `{"proof": ...}`, the statement to sign for exactly this record and version of
      this organization (`reveal_ask`), and nothing is recorded as shown;
    - with one the proof is verified and used up, the row `credential.reveal` says `proof: agent_key` with the agent,
      and the notification of the person comes back for the caller to publish after its commit.

    The locks follow ADR-4880 section 2: the organization's, then (in the proof) the audit lock, the agent's row and
    the row of the proof. Only the person's active agent with full access passes (`own_proof`)."""
    _locked_admin(connection, org, user)
    found = stored(connection, org)
    if found is None:
        raise HubError("not_found")
    if record_id != found.id or version != found.version:
        raise HubError("version_conflict", detail={"expected": found.version})
    if own is None:
        _audit(
            connection, "credential.reveal", actor, now, record_id=found.id, version=version, owner_kind="org", org=org
        )
        return {}, []
    ask = reveal_ask(org, found.id, version)
    if own.signed is None:
        return {"proof": own_proof(lambda: agent_proof.issue(connection, own.caller, ask, now))}, []
    ident, signature = own.signed
    agent = own_proof(lambda: agent_proof.prove(connection, own.caller, ident, ask, signature, now))
    told = agent_proof.act_on(connection, agent.agent_id, agent.user_id, ident, ask, now)
    _audit(
        connection,
        "credential.reveal",
        actor,
        now,
        record_id=found.id,
        version=version,
        owner_kind="org",
        org=org,
        proven_by=agent.agent_id,
    )
    return {}, told


@dataclass(frozen=True)
class OwnProof:
    """An agent that asks for the reveal (`reveal`): the principal that signed the request and, once it signed the
    statement, the ID of the proof with its signature."""

    caller: Principal
    signed: tuple[UUID, str] | None = None


def reveal_ask(org: UUID, record_id: UUID, version: int) -> agent_proof.Ask:
    """What an agent proves before its client shows the password: the act `REVEAL` on the record `record_id` in the
    organization `org` (`Ask.in_org`, so the proof holds in that organization alone), over exactly the record and the
    version it opened."""
    content = canonical({"record_id": str(record_id), "version": version})
    return agent_proof.Ask.in_org(REVEAL, org, str(record_id), content)


def move(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    record: Mapping[str, Any],
    expected_version: int,
    now: datetime,
    root_key: bytes,
    caller: Principal | None = None,
) -> records.Change:
    """Move the caller's own `kas` record to the organization in one statement (module docstring)."""
    admit(connection, org=org, user=user, caller=caller)
    # the order of the transfer of subscriptions (`orgowned.put_item`): the former owner first, then the new one
    records.lock_owner(connection, user, records.USER)
    _locked_admin(connection, org, user)
    header = _checked(connection, org, record, author)
    own = stored(connection, user, records.USER, lock=True)
    held = stored(connection, org, lock=True)
    allow(connection, caller)
    if own is None:
        sent = (canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
        if held is not None and str(held.id) == header["id"] and (held.header_text, held.ct, held.sig) == sent:
            unchanged()  # the repeat of a finished move
            return records.Change(version=held.version, devices=())
        raise HubError("not_found")
    if expected_version != own.version:
        raise HubError("version_conflict", detail={"expected": own.version})
    if held is not None:
        raise HubError("conflict", detail={"reason": "exists"})
    if str(own.id) != header["id"]:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
    content = _content(record, header, expected_version)
    version = cast(int, header["version"])
    connection.execute(_MOVE, (org, version, header["epoch"], *content, now, own.id))
    _audit(
        connection, "credential.delete", author, now, record_id=own.id, version=own.version, owner_kind="user", org=None
    )
    _audit(connection, "credential.put", author, now, record_id=own.id, version=version, owner_kind="org", org=org)
    # the devices that hold the user's `CK` re-read its records, as after a delete
    devices = notices.note_change(connection, user, [KIND], now, root_key=root_key, except_device=author.device_id)
    return records.Change(version=version, devices=tuple(devices))
