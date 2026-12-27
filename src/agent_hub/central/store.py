"""Central executors at the hub (rule E-62, ADR-538 sections 1 and 4, step P1; 03-api.md section 4.16a).

A **central executor** is a platform device the platform log certifies like every other and that a root-signed
**central certificate** names (`agent_hub.crypto.central`, 04-crypto.md section 4.15a). The hub stores the certificate
and never a key; it routes credential work only to devices named in a **valid** certificate:

- the certificate verifies under the configured root key, and
- its device is an active platform device with a valid certification in the verified platform log
  (`agent_hub.platformjoin.store.certified_seq`) made at or before the certificate's `seq` - so a decertified device
  loses the role at once, and a recertified device needs a new certificate.

Root (`POST /v1/platform/central`, `put_certificate`): a certificate whose signature verifies, whose device is such a
platform device certified at or before its `seq` and whose `seq` is not beyond the stored platform-log head
(`params_invalid` otherwise). Every certificate is kept, one row per device and `seq`, and only the newest of a device
(its highest `seq`) counts: the same bytes again change nothing, a certificate with a higher `seq` is stored next to
the older ones and takes their place (a recertified device), anything else for a stored device - also a second insert
of the same device and `seq` that a concurrent request made first - is `params_invalid`. Nothing is ever changed or
deleted (E-66; the writer may only insert); a device that is no longer valid keeps its rows and is simply passed over.

**Functions.** A valid central executor takes a function once its runner announces the feature of it
(`agent_hub.device.features`, header `Agent-Features`):

- `requests` (`central.requests`): `GET /v1/me/devices?purpose=` prefers it for the purposes that need a credential
  (`agent_hub.requests.purposes`);
- `operations` (`central.operations`): the credential operations of sessions on platform devices are routed to it
  (`candidates`, which the route of a pre-check names and the registration of a hand-over takes, `route_operation`);
- `pull_outcomes` (`central.pull_outcomes`): named in the flag only; `POST /v1/device/pr-outcomes` accepts the reports
  of every valid central executor for sessions on platform devices anyway (`agent_hub.tasks.completion`);
- `measurement` (`central.measurement`, step P2): the election of the device that measures and renews an owner's
  subscriptions runs among such executors only (`measuring`, `agent_hub.usage.polling`), and the runner devices of
  the platform hand their pending renewals to them (`agent_hub.central.renewals`);
- `relay` (`central.relay`, ADR-538 section 3a): the central model relay - the hub lists the sessions whose grants it
  issues and serves, and stores the grants (`agent_hub.central.relay`);
- `secrets` (`central.secrets`, ADR-538 sections 2 and 5): the operator's secrets sealed to the central executors
  (`agent_hub.central.secrets`) - the platform key, the management key of the DFX key issuer and the operator's pool;
  a runner device of the platform stops issuing DFX keys and measuring the platform key's spend while it is named;
- `revocation` (`central.revocation`, step P4, ADR-538 section 7 item 5): the runner devices of the platform hand the
  GitHub tokens they minted (their hashes) to such executors, which revoke them at GitHub on a disconnect
  (`agent_hub.central.minted`).

The flag of the desired state (`agent_hub.central.device_state`) names the functions that run centrally now. Devices of
an organization are the recorded exception of ADR-538 section 6 until open decision D-538-1: for them no function is
central and nothing is routed. Without a valid central executor that announced a feature nothing changes for anybody.

**The executors of an operation** (`candidates`, the rule of P1): for a type that needs a credential (`github.*`,
`mail.find`, `dfx.debug`, ADR-538 section 4; `web.request`, ADR-904 stage S1b; `mail.draft`, `mail.send`,
`mail.label`, ADR-904 stage S2a; `telegram.find`, `telegram.send`, ADR-904 stage S2b) of a session on a platform device
whose runner announced `central.handover` (it hands such operations over instead of executing them), the online valid
central executors that announced `central.operations` and serve the session's workgroup (an active member of the
organization assigned to the workgroup - it reads the parameters with the workgroup key, which it holds as every
platform device that joined the organization, ADR-471) and whose runner meets the minimum runner version (KONZEPT
E-89, `agent_hub.device.runner_version`), by ID. The route of a pre-check names the first of them
(`agent_hub.central.transfers.route`, `POST /v1/device/central-checks/route`).

**Routing of an operation** (`route_operation`, called by the registration for an accepted operation, ADR-538 section
4b point 1, `limits.api` 6): only a registration that names a hand-over (`handover: true` with `boot_key` and
`boot_sig`, `Handover`) goes to a central executor, and only from a device whose runner announced `central.handover`,
to the executor the operation's newest route names for that device while that executor still serves the session under
the same certification (`agent_hub.central.transfers.named`) - the executor that answered the pre-check, so the
registration and the route never disagree. Otherwise such a registration is `rejected` with `LOST` (`HandoverLost`):
nothing ran, and a new attempt starts with a new route. A registration without a hand-over stays with the session's
device, also from a runner that announced `central.handover`; an older runner never sends one. For `web.request`,
`telegram.find` and `telegram.send` of a session on a platform device the hub refuses the session's device the vault
item (`vault.store.session`, rule E-62), so such an operation that device executes itself fails with the reason and
nothing is read or sent; the same holds for the mailbox of a writing mail operation (`mailboxes.store.use`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import kept
from agent_hub.device import row as device_row
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.platform import log as platform_log
from agent_hub.platformjoin.sql import self_joined
from agent_hub.platformjoin.store import certified_seq, certified_seqs

Connection = psycopg.Connection[Any]
REQUESTS, OPERATIONS, PULL_OUTCOMES, MEASUREMENT = "requests", "operations", "pull_outcomes", "measurement"
RELAY, SECRETS, REVOCATION = "relay", "secrets", "revocation"
PLATFORM_KEYS = ("platform_management_key", "platform_model_key")
"""The kinds of central secret (`agent_hub.central.secretformat`) an executor must hold before the hub names `secrets`:
the management key of the DFX key issuer and the platform key whose spend is measured."""
FEATURES = {
    REQUESTS: "central.requests",
    OPERATIONS: "central.operations",
    PULL_OUTCOMES: "central.pull_outcomes",
    MEASUREMENT: "central.measurement",
    RELAY: "central.relay",
    SECRETS: "central.secrets",
    REVOCATION: "central.revocation",
}
"""The functions a central executor takes and the feature its runner announces for each (module docstring)."""
HANDOVER = "central.handover"
"""Announced by a runner that hands the credential operations of its sessions to the central executor the
registration names (`executor_id`) instead of executing them (ADR-538 step P4)."""
LOST = "params_lost"
"""The code of a registration whose hand-over the hub cannot route (`route_operation`): the executor that kept the
parameters of the pre-check no longer serves the session, so nothing ran and a new attempt starts with a new route
(ADR-538 section 4b point 2)."""
CREDENTIAL_TYPES = frozenset(
    {"mail.find", "mail.draft", "mail.send", "mail.label", "dfx.debug", "web.request", "telegram.find", "telegram.send"}
)
GITHUB_PREFIX = "github."


def needs_credential(operation_type: str) -> bool:
    """The operation's execution needs a credential (ADR-538 section 4): `github.*`, `mail.find`, `dfx.debug`,
    `web.request`, which opens an agent vault item (ADR-904 stage S1b), `mail.draft`, `mail.send` and `mail.label`,
    which sign in to a mailbox (ADR-904 stage S2a), and `telegram.find` and `telegram.send`, which open the owner's
    Telegram account from the vault (ADR-904 stage S2b)."""
    return operation_type.startswith(GITHUB_PREFIX) or operation_type in CREDENTIAL_TYPES


def _stored(connection: Connection) -> list[tuple[UUID, int, bytes]]:
    """The newest stored certificate of every device (its highest `seq`), by device."""
    rows = connection.execute(
        "SELECT DISTINCT ON (device_id) device_id, seq, sig FROM hub.central_certificate ORDER BY device_id, seq DESC"
    ).fetchall()
    return [(cast(UUID, row[0]), int(row[1]), bytes(row[2])) for row in rows]


def _certificate(device: UUID, seq: int, sig: bytes) -> dict[str, object]:
    return {"cert": {"device": str(device), "seq": seq, "v": crypto.VERSION}, "sig": b64u_encode(sig)}


def _valid(connection: Connection, device: UUID, seq: int, root_key: bytes) -> bool:
    """The device is an active platform device whose valid certification lies at or before `seq`."""
    since = certified_seq(connection, device, root_key)
    return since is not None and since <= seq


EXECUTORS = (
    "SELECT c.device_id, c.seq, d.certified_seq FROM (SELECT DISTINCT ON (device_id) device_id, seq"
    " FROM hub.central_certificate ORDER BY device_id, seq DESC) c"
    " LEFT JOIN hub.device d ON d.id = c.device_id AND d.kind = 'platform' AND d.state = 'active' ORDER BY c.device_id"
)
"""The newest stored certificate of every device with the `certified_seq` of the device's row as `certified_seq` reads
it (`executors`): one statement for all of them, not two per device (ADR-1191)."""


def executors(connection: Connection, root_key: bytes) -> list[UUID]:
    """The devices named in a valid central certificate, by ID (module docstring): every stored certificate and its
    device's certification in one statement (`EXECUTORS`), the verified platform log read once for all of them
    (`certified_seqs`)."""
    rows = [(cast(UUID, row[0]), int(row[1]), row[2]) for row in connection.execute(EXECUTORS).fetchall()]
    since = certified_seqs(connection, [(device, certified) for device, _seq, certified in rows], root_key)
    return [device for device, seq, _certified in rows if device in since and since[device] <= seq]


EXECUTOR_FACTS = (
    "WITH held AS (SELECT s.device_id, array_agg(DISTINCT s.kind) AS kinds FROM hub.central_secret s"
    " JOIN (SELECT id, max(version) AS version FROM hub.central_secret GROUP BY id) n"
    " ON n.id = s.id AND n.version = s.version GROUP BY s.device_id)"
    " SELECT c.device_id, c.seq, c.sig, d.certified_seq, d.features,"
    f" {runner_version.meets_sql('d')}, p.last_heartbeat_at, held.kinds"
    " FROM (SELECT DISTINCT ON (device_id) device_id, seq, sig FROM hub.central_certificate"
    " ORDER BY device_id, seq DESC) c"
    " LEFT JOIN hub.device d ON d.id = c.device_id AND d.kind = 'platform' AND d.state = 'active'"
    " LEFT JOIN hub.device_presence p ON p.device_id = d.id AND p.disconnected_at IS NULL"
    " LEFT JOIN held ON held.device_id = d.id ORDER BY c.device_id"
)
"""What the hub asks of the central executors, in one statement (`executor_facts`): `EXECUTORS` with the certificate's
signature, what the device's runner announced and whether it meets the minimum version (`taking`), the last heartbeat
of a live connection (`agent_hub.stream.presence.online_devices`) and the kinds of central secret whose newest version
is sealed to it."""


@dataclass(frozen=True)
class Executor:
    """A valid central executor with what decides which functions it takes now."""

    device: UUID
    seq: int
    sig: bytes
    features: frozenset[str]
    current: bool
    """Its runner meets the minimum runner version (`current`)."""
    heartbeat: datetime | None
    """The last heartbeat of its live connection, None without one."""
    kinds: frozenset[str]
    """The kinds of central secret it holds in their newest version."""

    def takes(self, function: str) -> bool:
        """It announced the feature of `function` and meets the minimum runner version (`serving`)."""
        return self.current and FEATURES[function] in self.features

    def online(self, now: datetime, online_seconds: int) -> bool:
        """The rule of `online` for this executor."""
        return self.current and self.heartbeat is not None and self.heartbeat > now - timedelta(seconds=online_seconds)


FACTS_READ = kept.Read(EXECUTOR_FACTS, ())
"""The read of `executor_facts`."""


def executor_facts(connection: Connection, root_key: bytes) -> dict[UUID, Executor]:
    """The valid central executors by ID (the devices of `executors`), read once per snapshot of the device state
    (`agent_hub.db.kept`): its sections asked for them about twenty times, and twice more per certificate (ADR-1191,
    V1)."""

    def read() -> dict[UUID, Executor]:
        rows = kept.rows(connection, FACTS_READ)
        since = certified_seqs(connection, [(row[0], row[3]) for row in rows], root_key)
        return {
            row[0]: Executor(
                device=row[0],
                seq=int(row[1]),
                sig=bytes(row[2]),
                features=frozenset(row[4] or ()),
                current=bool(row[5]),
                heartbeat=row[6],
                kinds=frozenset(row[7] or ()),
            )
            for row in rows
            if row[0] in since and since[row[0]] <= int(row[1])
        }

    return kept.once(connection, (EXECUTOR_FACTS, root_key), read)


def is_executor(connection: Connection, device: UUID, root_key: bytes) -> bool:
    """The device's newest central certificate is valid."""
    row = connection.execute(
        "SELECT seq FROM hub.central_certificate WHERE device_id = %s ORDER BY seq DESC LIMIT 1", (device,)
    ).fetchone()
    return row is not None and _valid(connection, device, int(row[0]), root_key)


def _announced(connection: Connection, devices: Iterable[UUID], feature: str) -> list[UUID]:
    wanted = sorted(set(devices))
    if not wanted:
        return []
    rows = connection.execute(
        "SELECT id FROM hub.device WHERE id = ANY(%s::uuid[]) AND %s = ANY(features) ORDER BY id", (wanted, feature)
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def current(connection: Connection, devices: Iterable[UUID]) -> list[UUID]:
    """Those of `devices` whose runner meets the minimum runner version (KONZEPT E-89,
    `agent_hub.device.runner_version`), by ID: a central executor below it serves no function, as a device below it
    gets no other work."""
    wanted = sorted(set(devices))
    if not wanted:
        return []
    rows = connection.execute(
        f"SELECT d.id FROM hub.device d WHERE d.id = ANY(%s::uuid[]) AND {runner_version.meets_sql('d')} ORDER BY d.id",
        ([str(device) for device in wanted],),
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def taking(connection: Connection, devices: Iterable[UUID], feature: str) -> list[UUID]:
    """Those of `devices` that announced `feature` and whose runner meets the minimum runner version, by ID:
    `_announced` and `current` in one statement."""
    wanted = sorted(set(devices))
    if not wanted:
        return []
    rows = connection.execute(
        "SELECT d.id FROM hub.device d WHERE d.id = ANY(%s::uuid[]) AND %s = ANY(d.features)"
        f" AND {runner_version.meets_sql('d')} ORDER BY d.id",
        (wanted, feature),
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def serving(connection: Connection, root_key: bytes, function: str) -> list[UUID]:
    """The valid central executors that take `function` (their runner announced its feature and meets the minimum
    runner version, `current`), by ID (`taking`)."""
    return taking(connection, executors(connection, root_key), FEATURES[function])


def online(connection: Connection, devices: Iterable[UUID], *, now: datetime, online_seconds: int) -> list[UUID]:
    """The devices among `devices` that are online at `now`, by ID: a live connection (`hub.device_presence`,
    `disconnected_at` NULL) with a heartbeat within `online_seconds` (`AGENT_HUB_DEVICE_ONLINE_SECONDS`), the presence
    rule of `agent_hub.stream.presence.online_devices`. The one online check of the central executors: the routing of
    an operation (`route_operation`), the relay (`agent_hub.central.relay.serves`) and the function `secrets`
    (`functions`) - a crashed or disconnected executor keeps its certificate and its announced features, but takes
    nothing (ADR-538 section 1: any executor answers, none strands work). An executor whose runner is below the minimum
    runner version counts as not online (KONZEPT E-89, `current`): every function that asks this check follows it."""
    from agent_hub.stream import presence  # noqa: PLC0415 - the stream area imports the device areas

    wanted = current(connection, devices)
    found = presence.online_devices(connection, wanted, now, online_seconds)
    return [device for device in wanted if device in found]


def measuring(connection: Connection, root_key: bytes | None) -> list[UUID]:
    """The valid central executors that take the measurement and renewal of subscriptions (ADR-538 step P2), by ID;
    none while the hub's root key is not bound yet (`agent_hub.usage.binding`)."""
    return [] if root_key is None else serving(connection, root_key, MEASUREMENT)


def is_platform_device(connection: Connection, device: UUID) -> bool:
    """The device is a platform device (not a device of an organization, ADR-538 section 6); from the row the device
    state keeps (`agent_hub.device.row`), else by its own read."""
    row = device_row.of(connection, device)
    return row is not None and row.kind == "platform"


def functions(
    connection: Connection, device: UUID, root_key: bytes, *, now: datetime, online_seconds: int
) -> list[str]:
    """The functions that run centrally for `device` (sorted): none for a device of an organization (D-538-1).
    `secrets` only while a valid central executor that announced `central.secrets` is online and holds the newest
    version of both the platform key and the management key (`PLATFORM_KEYS` in `hub.central_secret`; metadata only:
    kind, version and recipient, the hub opens nothing): before the operator imported
    them, the runner devices keep issuing DFX keys and measuring the spend with their own files (ADR-538 section 7
    item 4). `relay` only while a valid central executor that announced `central.relay` is online (`online`): when the
    only one crashed, the runners provision their sessions directly again (`agent_runner.model.relay`) instead of
    waiting for a grant nobody issues, and return to the relay once an executor is online again (ADR-538 section 3a)."""
    if not is_platform_device(connection, device):
        return []
    valid = executor_facts(connection, root_key).values()
    live = [item for item in valid if item.online(now, online_seconds)]
    found = {
        name
        for name, feature in FEATURES.items()
        if name not in (SECRETS, RELAY) and any(feature in item.features for item in valid)
    }
    if any(item.takes(RELAY) for item in live):
        found.add(RELAY)
    if any(item.takes(SECRETS) and item.kinds.issuperset(PLATFORM_KEYS) for item in live):
        found.add(SECRETS)
    return sorted(found)


# -- the certificate ------------------------------------------------------------------------------------------------


def put_certificate(
    connection: Connection, *, root: bytes, certificate: dict[str, Any], now: datetime
) -> dict[str, bool]:
    """`POST /v1/platform/central` (module docstring)."""
    try:
        body = crypto.verify_certificate(root, certificate)
    except CryptoError as error:
        raise HubError(error.code) from None
    device, seq = UUID(cast(str, body["device"])), cast(int, body["seq"])
    sig = b64u_decode(certificate["sig"], 64)
    head = platform_log.stored_head(connection)
    if head is None or seq > head.seq or not _valid(connection, device, seq, root):
        raise HubError("params_invalid")
    found = connection.execute(
        "SELECT seq, sig FROM hub.central_certificate WHERE device_id = %s ORDER BY seq DESC LIMIT 1", (device,)
    ).fetchone()
    if found is not None and (int(found[0]), bytes(found[1])) == (seq, sig):
        recorder.unchanged()
        return {"stored": False}
    if found is not None and int(found[0]) >= seq:
        raise HubError("params_invalid")
    inserted = connection.execute(
        "INSERT INTO hub.central_certificate (device_id, seq, sig, created_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (device_id, seq) DO NOTHING RETURNING seq",
        (device, seq, sig, now),
    ).fetchone()
    if inserted is None:
        # a concurrent request stored this device and `seq` first: the same bytes are a repeat, others are refused
        again = connection.execute(
            "SELECT sig FROM hub.central_certificate WHERE device_id = %s AND seq = %s", (device, seq)
        ).fetchone()
        if again is not None and bytes(again[0]) == sig:
            recorder.unchanged()
            return {"stored": False}
        raise HubError("params_invalid")
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="operator",
            action="platform_central.put",
            result="ok",
            device_id=device,
            detail={"seq": seq, "replaced": found is not None},
        ),
    )
    return {"stored": True}


def root_view(connection: Connection, root_key: bytes) -> dict[str, Any]:
    """`GET /v1/platform/central`: the newest stored certificate of every device (by device) and the devices whose
    newest certificate is valid."""
    stored = _stored(connection)
    return {
        "certificates": [_certificate(device, seq, sig) for device, seq, sig in stored],
        "valid": [str(device) for device in executors(connection, root_key)],
    }


def valid_certificates(connection: Connection, root_key: bytes) -> list[dict[str, object]]:
    """The newest central certificate of every device whose certificate is valid (by device), for every verifier to
    check them itself."""
    return [_certificate(item.device, item.seq, item.sig) for item in executor_facts(connection, root_key).values()]


# -- routing of operations ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Handover:
    """The hand-over a registration names (`handover: true`, ADR-538 section 4b point 1): its operation and session,
    whose newest route of the pre-check names the executor."""

    operation: UUID
    session: UUID


class HandoverLost(Exception):
    """The registration's hand-over cannot be routed: it is `rejected` with `LOST` (module docstring)."""


def route_operation(
    connection: Connection,
    *,
    device: UUID,
    wg_id: UUID,
    operation_type: str,
    handover: Handover | None,
    root_key: bytes,
    now: datetime,
    online_seconds: int,
) -> UUID | None:
    """The central executor an accepted operation of a session on `device` goes to, None when the session's device
    executes it: only a registration with a hand-over, from a device that announced `central.handover`, to the
    executor its newest route names for `device` while that executor still serves the session; `HandoverLost` for a
    hand-over the hub cannot route (module docstring, "Routing of an operation")."""
    if handover is None:
        return None
    if not _announced(connection, [device], HANDOVER):
        raise HandoverLost
    from agent_hub.central import transfers  # noqa: PLC0415 - the operation protocol imports this module

    found = transfers.named(
        connection,
        device,
        operation=handover.operation,
        session=handover.session,
        operation_type=operation_type,
        wg_id=wg_id,
        presence=transfers.Presence(root_key=root_key, now=now, online_seconds=online_seconds),
    )
    if found is None:
        raise HandoverLost
    return found


def candidates(
    connection: Connection, *, device: UUID, wg_id: UUID, root_key: bytes, now: datetime, online_seconds: int
) -> list[UUID]:
    """The central executors that may take an operation of a session of `wg_id` on `device`, by ID (module docstring,
    "Routing of an operation"): online valid central executors that announced `central.operations`, other than
    `device`, that serve the workgroup and meet the minimum runner version. The route of a pre-check takes the first
    (`agent_hub.central.transfers.route`) and keeps a route it named while its executor is still among them; the
    routing of a registration takes the executor of that route while it is (`route_operation`)."""
    serving_now = [found for found in serving(connection, root_key, OPERATIONS) if found != device]
    present = online(connection, serving_now, now=now, online_seconds=online_seconds)
    if not present:
        return []
    rows = connection.execute(candidates_sql(), (wg_id, [str(found) for found in present])).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def candidates_sql() -> str:
    """The statement of `candidates`: the executors among the present ones that serve the workgroup (by ID), with the
    minimum runner version of now (`runner_version.meets_sql`)."""
    return (
        "SELECT d.id FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.device_id AND m.removed_seq IS NULL"
        " JOIN hub.device d ON d.id = a.device_id AND d.state = 'active'"
        " WHERE a.wg_id = %s AND a.unassigned_seq IS NULL AND d.id = ANY(%s::uuid[])"
        # KONZEPT E-89: an executor whose runner is below the minimum runner version is handed no operation
        f" AND {runner_version.meets_sql('d')}"
        " AND NOT (NOT (SELECT g.platform_access FROM hub.org g WHERE g.id = w.org_id)"
        f" AND {self_joined('w.org_id', 'd.id')})"
        " ORDER BY d.id"
    )
