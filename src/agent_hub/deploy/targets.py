"""Deploy targets at the hub (ADR-849 section 4, 03-api.md section 4.21).

A deploy target belongs to a workgroup. The hub keeps in plaintext only what it needs to route and to authenticate the
device (`hub.deploy_target`): the device's Ed25519 signing key as one `ssh-ed25519` line, the device's and the reader's
X25519 keys (32 bytes each) and the people to ask (`ask`, members who read the workgroup). Label, repository,
environment, branch, gate target and the reader's private key are a record sealed under the workgroup key
(`agent_hub.deploy.record`) that the hub stores as it was sent and never opens. It holds no credential and gives no
access to any target.

- `create`: a member with write access (`wg:write`) stores a new target; the record's author is the caller (the
  caller's identity, or the caller's own-identity agent, `credentials.routes.user_author`) and its epoch the
  workgroup key's current one (`epoch_stale`). The same request again is an idempotent repeat; another target with the
  same ID is `409 id_conflict`.
- `set_ask`: a member with write access replaces the people to ask; the row gets `version + 1` (`expected_version`,
  `409 version_conflict`), and the trigger keeps the old value (E-66).
- `retire`: a member with write access sets `retired_at`; nothing else changes and nothing is deleted (E-66). A retired
  target accepts no entry; its entries stay readable for members.
- A target that the person's agent with full access stores is bound to that agent (`made_by_agent`, `made_by_gen`) and
  reads as retired from the revocation of the agent on (`ENDED_AT`, `Target.retired`; ADR-5312). `take_over` (the
  field `take_over` of the request that sets the people to ask): a member with write access makes such a target theirs,
  so it no longer ends with the agent; an agent that takes it over binds it to itself.
- `listing` and `one`: members who read the workgroup (`wg:read`), retired targets included; `total` counts them up to
  `TOTAL_MAX` + 1, which says more than `TOTAL_MAX`.

Another module reads a target with `load` (any state) or `active` (`404 not_found` for an unknown or retired one):
`Target.wg_id`, `Target.org_id` and `Target.device_sig_raw` (the 32 raw bytes of the device's Ed25519 key, the key of
`agent_hub.deploy.mailbox.verify_device_request` and `verify_device_body`).

Audit `deploy.target {target, wg, action: created|people_changed|retired|taken_over, by}` (ADR-849 section 8), never a label, a
repository or a text.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import production
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.credentials.records import Author
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.deploy import record as record_format
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
MAX_ASK = 20
"""The most people to ask of one target (`ask`)."""
PAGE_MAX = 50
PAGE_DEFAULT = 20
TOTAL_MAX = 200
"""The most targets `total` counts exactly; one more says that there are more. Until a vacuum the count looks up the row
of every entry of the index it counts, each on a page of its own at worst, so this number bounds its time whatever the
volume (ADR-1191: 10,001 rows read from disk took 120.9 ms)."""
LIVE = production.alive("made_by_agent", "made_by_gen")
"""The agent that registered the target, if one did, is active with the generation the target names."""
ENDED_AT = (
    f"CASE WHEN taken_over_at IS NULL AND NOT {LIVE} THEN coalesce((SELECT gone.revoked_at FROM hub.agent gone"
    " WHERE gone.id = made_by_agent), created_at) END"
)
"""Since when a target an agent registered counts no longer: the revocation of that agent, unless a member took the
target over before (ADR-5312 section 3). Null for every other target."""
COLUMNS = (
    "id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch, header_text, ct, sig, created_by,"
    " created_at, updated_by, updated_at, retired_by, retired_at, ask_total, made_by_agent, taken_over_by,"
    f" taken_over_at, {ENDED_AT}"
)


def live(alias: str) -> str:
    """The SQL condition that the target of the table alias `alias` is neither retired nor ended with its agent, for a
    statement that reads `hub.deploy_target` itself; `alias` is a name of this code, never a value."""
    bound = production.alive(f"{alias}.made_by_agent", f"{alias}.made_by_gen")
    return f"({alias}.retired_at IS NULL AND ({alias}.taken_over_at IS NOT NULL OR {bound}))"


@dataclass(frozen=True)
class Target:
    """One row of `hub.deploy_target`."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    device_sig: str
    device_kem: bytes
    reader_kem: bytes
    ask: tuple[UUID, ...]
    version: int
    epoch: int
    header_text: str
    ct: bytes
    sig: bytes
    created_by: UUID
    created_at: datetime
    updated_by: UUID
    updated_at: datetime
    retired_by: UUID | None
    retired_at: datetime | None
    ask_total: int
    """How many people `ask` holds, counted by the database when it is written (migration
    `20261228124942_deploy_target_ask_total`)."""
    made_by_agent: UUID | None = None
    """The agent with full access that registered the target (ADR-5312), None for a person's."""
    taken_over_by: UUID | None = None
    taken_over_at: datetime | None = None
    """The member who took the target of an agent over, and when: it is bound to no agent from then on."""
    ended_at: datetime | None = None
    """Since when the target counts no longer because its agent was revoked (`ENDED_AT`)."""

    @property
    def device_sig_raw(self) -> bytes:
        """The 32 raw bytes of the device's Ed25519 signing key."""
        return sshsig.parse_ed25519_key_line(self.device_sig)

    @property
    def retired(self) -> bool:
        """Retired by a member, or ended with the agent that registered it."""
        return self.retired_at is not None or self.ended_at is not None

    @property
    def agent(self) -> UUID | None:
        """The agent the target is bound to and ends with, None for a person's target and for one taken over."""
        return None if self.taken_over_at is not None else self.made_by_agent


@dataclass(frozen=True)
class NewTarget:
    """The checked plaintext of `POST /v1/workgroups/{wg}/deploy-targets` (the record is checked by `create`)."""

    record: Mapping[str, Any]
    device_sig: str
    device_kem: str
    reader_kem: str
    ask: Sequence[UUID]


def _target(row: Sequence[Any]) -> Target:
    return Target(
        id=row[0],
        org_id=row[1],
        wg_id=row[2],
        device_sig=str(row[3]),
        device_kem=bytes(row[4]),
        reader_kem=bytes(row[5]),
        ask=tuple(row[6]),
        version=int(row[7]),
        epoch=int(row[8]),
        header_text=str(row[9]),
        ct=bytes(row[10]),
        sig=bytes(row[11]),
        created_by=row[12],
        created_at=row[13],
        updated_by=row[14],
        updated_at=row[15],
        retired_by=row[16],
        retired_at=row[17],
        ask_total=int(row[18]),
        made_by_agent=row[19],
        taken_over_by=row[20],
        taken_over_at=row[21],
        ended_at=row[22],
    )


def load(connection: Connection, target_id: UUID, *, lock: bool = False) -> Target | None:
    """The target in any state, None for an unknown one; `lock` takes its row lock (the appends of its mailbox)."""
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute(f"SELECT {COLUMNS} FROM hub.deploy_target WHERE id = %s{suffix}", (target_id,)).fetchone()
    return None if row is None else _target(row)


def active(connection: Connection, target_id: UUID, *, lock: bool = False) -> Target:
    """A target that is not retired; `404 not_found` for an unknown or retired one (the device and every writer)."""
    found = load(connection, target_id, lock=lock)
    if found is None or found.retired:
        raise HubError("not_found")
    return found


def readable(connection: Connection, user: UUID, target_id: UUID) -> Target:
    """A target in any state whose workgroup the caller reads; `404 not_found` otherwise."""
    found = load(connection, target_id)
    if found is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.WG_READ, wg_id=found.wg_id)
    return found


def view(target: Target, *, people: int | None = None) -> dict[str, Any]:
    """The answer form of one target (`contracts/api/objects.json`-style `deploy_target` of the deploy contracts); with
    `people` only the first so many to ask, and the kept number of all of them (contracts/changes/LISTS-REST.md).
    `retired_at` also names the end of a target with the agent that registered it, and `agent` the agent a target is
    bound to (ADR-5312)."""
    ended = target.retired_at or target.ended_at
    return {
        "id": str(target.id),
        "wg": str(target.wg_id),
        "device_sig": target.device_sig,
        "device_kem": b64u_encode(target.device_kem),
        "reader_kem": b64u_encode(target.reader_kem),
        "ask": [str(user) for user in target.ask[:people]],
        **({} if people is None else {"ask_total": target.ask_total}),
        "version": target.version,
        "record": {
            "header": _header_of(target.header_text),
            "ct": b64u_encode(target.ct),
            "sig": b64u_encode(target.sig),
        },
        "created_by": str(target.created_by),
        "created_at": format_time(target.created_at),
        "updated_by": str(target.updated_by),
        "updated_at": format_time(target.updated_at),
        "retired_at": None if ended is None else format_time(ended),
        "agent": None if target.agent is None else str(target.agent),
    }


def _header_of(text: str) -> dict[str, Any]:
    header: dict[str, Any] = json.loads(text)
    return header


def _audit(
    connection: Connection, target: UUID, *, org: UUID, wg: UUID, action: str, author: Author, now: datetime
) -> None:
    kind, actor = author.actor
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=kind,
            actor_id=actor,
            action="deploy.target",
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="deploy_target",
            target_id=str(target),
            detail={"target": str(target), "wg": str(wg), "action": action, "by": str(actor)},
            agent_id=author.id if author.kind == "agent" else None,
        ),
    )


def check_ask(connection: Connection, wg: UUID, ask: Sequence[UUID]) -> tuple[UUID, ...]:
    """The people to ask: distinct members who read the workgroup through their own access, at most `MAX_ASK`
    (`400 request_invalid` with the pointer `/ask` otherwise)."""
    people = tuple(ask)
    if len(people) > MAX_ASK or len(set(people)) != len(people):
        raise HubError("request_invalid", detail={"pointers": ["/ask"]})
    if not people:
        return people
    rows = connection.execute(
        "SELECT a.user_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        " WHERE a.wg_id = %s AND a.user_id = ANY(%s::uuid[]) AND a.revoked_seq IS NULL",
        (wg, list(people)),
    ).fetchall()
    if {row[0] for row in rows} != set(people):
        raise HubError("request_invalid", detail={"pointers": ["/ask"]})
    return people


def _keys(new: NewTarget) -> tuple[str, bytes, bytes]:
    """The device's key line (without a comment) and the two X25519 keys (`request_invalid` with the pointer)."""
    try:
        line = sshsig.ed25519_key_line(sshsig.parse_ed25519_key_line(new.device_sig))
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": ["/device_sig"]}) from None
    found: list[bytes] = []
    for name, value in (("device_kem", new.device_kem), ("reader_kem", new.reader_kem)):
        try:
            found.append(b64u_decode(value, 32))
        except CryptoError:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None
    return line, found[0], found[1]


def _current_epoch(connection: Connection, wg: UUID) -> int | None:
    row = connection.execute(
        "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s", (wg,)
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def create(
    connection: Connection,
    *,
    wg: UUID,
    new: NewTarget,
    author: Author,
    user: UUID,
    now: datetime,
    made_by: Callable[[UUID], production.Bound | None] | None = None,
) -> UUID:
    """Store a new target (module docstring); its ID. `made_by(target)` is asked once the target's own lock is held
    and answers the agent with full access that registers it, which the target is then bound to (ADR-5312)."""
    try:
        header = record_format.verify_target(new.record, author.sig_public)
    except CryptoError as error:
        raise HubError(error.code) from None
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    if header["wg"] != str(wg) or header["author"] != str(author.id):
        raise HubError("header_invalid")
    line, device_kem, reader_kem = _keys(new)
    people = check_ask(connection, wg, new.ask)
    target = UUID(str(header["id"]))
    content = (canonical(header).decode("ascii"), b64u_decode(new.record["ct"]), b64u_decode(new.record["sig"]))
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"deploy-target:{target}",))
    stored = load(connection, target)
    if stored is not None:
        same = (stored.wg_id, stored.header_text, stored.ct, stored.sig, stored.device_sig) == (wg, *content, line)
        if same and (stored.device_kem, stored.reader_kem, stored.created_by) == (device_kem, reader_kem, user):
            unchanged()
            return target
        raise HubError("id_conflict")
    if header["epoch"] != _current_epoch(connection, wg):
        raise HubError("epoch_stale")
    bound = None if made_by is None else made_by(target)
    connection.execute(
        "INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch,"
        " header_text, ct, sig, created_by, created_at, updated_by, updated_at, made_by_agent, made_by_gen)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s::uuid[], 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            target,
            org,
            wg,
            line,
            device_kem,
            reader_kem,
            list(people),
            header["epoch"],
            *content,
            user,
            now,
            user,
            now,
            None if bound is None else bound.agent_id,
            None if bound is None else bound.gen,
        ),
    )
    _audit(connection, target, org=org, wg=wg, action="created", author=author, now=now)
    return target


def take_over(
    connection: Connection,
    *,
    target_id: UUID,
    expected_version: int,
    author: Author,
    user: UUID,
    now: datetime,
    made_by: Callable[[UUID], production.Bound | None] | None = None,
) -> int:
    """Take a target an agent registered over (ADR-5312 section 5; `PUT .../ask` with `take_over`), so that it no
    longer ends with that agent: a member who writes the workgroup makes it theirs (`taken_over_by`, `taken_over_at`);
    an agent with full access (`made_by(target)`, asked once the target's row is locked) binds it to itself instead,
    and it then ends with that agent. The target's version: a new one, or the stored one for a target that is bound to
    no agent or to the taking agent already (no change). Another `expected_version` is `409 version_conflict`, a
    retired or ended target `404 not_found`."""
    found = _writable(connection, user, target_id)
    if expected_version != found.version:
        raise HubError("version_conflict", detail={"expected": found.version})
    bound = None if made_by is None else made_by(target_id)
    if found.agent is None or (bound is not None and bound.agent_id == found.agent):
        if bound is None:
            unchanged()
        return found.version
    # the version moves, so the history trigger keeps the row as it was (E-66)
    if bound is None:
        connection.execute(
            "UPDATE hub.deploy_target SET taken_over_by = %s, taken_over_at = %s, version = version + 1,"
            " updated_by = %s, updated_at = %s WHERE id = %s",
            (user, now, user, now, target_id),
        )
    else:
        connection.execute(
            "UPDATE hub.deploy_target SET made_by_agent = %s, made_by_gen = %s, version = version + 1,"
            " updated_by = %s, updated_at = %s WHERE id = %s",
            (bound.agent_id, bound.gen, user, now, target_id),
        )
    _audit(connection, target_id, org=found.org_id, wg=found.wg_id, action="taken_over", author=author, now=now)
    return found.version + 1


def _writable(connection: Connection, user: UUID, target_id: UUID) -> Target:
    """A target that is not retired, locked, whose workgroup the caller writes (`404`/`403` otherwise)."""
    found = load(connection, target_id, lock=True)
    if found is None:
        raise HubError("not_found")
    rights.require(connection, user, rights.WG_WRITE, wg_id=found.wg_id, write=True)
    if found.retired:
        raise HubError("not_found")
    return found


def set_ask(
    connection: Connection,
    *,
    target_id: UUID,
    ask: Sequence[UUID],
    expected_version: int,
    author: Author,
    user: UUID,
    now: datetime,
) -> int:
    """Replace the people to ask (module docstring); the target's version."""
    found = _writable(connection, user, target_id)
    people = check_ask(connection, found.wg_id, ask)
    if people == found.ask and expected_version + 1 == found.version:
        unchanged()
        return found.version
    if expected_version != found.version:
        raise HubError("version_conflict", detail={"expected": found.version})
    version = found.version + 1
    connection.execute(
        "UPDATE hub.deploy_target SET ask = %s::uuid[], version = %s, updated_by = %s, updated_at = %s WHERE id = %s",
        (list(people), version, user, now, target_id),
    )
    _audit(connection, target_id, org=found.org_id, wg=found.wg_id, action="people_changed", author=author, now=now)
    return version


def retire(connection: Connection, *, target_id: UUID, author: Author, user: UUID, now: datetime) -> None:
    """Retire a target (module docstring): `retired_at` and `retired_by`, nothing else."""
    found = _writable(connection, user, target_id)
    connection.execute(
        "UPDATE hub.deploy_target SET retired_at = %s, retired_by = %s WHERE id = %s", (now, user, target_id)
    )
    _audit(connection, target_id, org=found.org_id, wg=found.wg_id, action="retired", author=author, now=now)


def listing(
    connection: Connection, *, user: UUID, wg: UUID, before: UUID | None, limit: int
) -> tuple[list[Target], bool]:
    """One page of the workgroup's targets, newest first (retired ones included), and whether more exist."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    rows = connection.execute(
        f"SELECT {COLUMNS} FROM hub.deploy_target WHERE wg_id = %s AND (%s::uuid IS NULL OR id < %s::uuid)"
        " ORDER BY id DESC LIMIT %s",
        (wg, before, before, limit + 1),
    ).fetchall()
    found = [_target(row) for row in rows[:limit]]
    return found, len(rows) > limit


def total(connection: Connection, wg: UUID) -> int:
    """How many targets the workgroup has, retired ones included (`TOTAL_MAX`): the first entries of the index of its
    list, by its order - without the order the planner may read the table from its start until it met that many of the
    workgroup's rows. Only after `listing`, which asks the right to read."""
    counted = "SELECT count(*) FROM (SELECT 1 FROM hub.deploy_target WHERE wg_id = %s ORDER BY id LIMIT %s) counted"
    [found] = cast(tuple[int], connection.execute(counted, (wg, TOTAL_MAX + 1)).fetchone())
    return found
