"""The model access of a placed test run (ADR-2970): what its operation asked for, the key of its VM and the grant its
target takes. The executors' side - their list, the grants they store and the usage they report - is
`agent_hub.central.runs`.

- **The ask** (`refusal`, `bind`): the hub cannot read a `test.run`'s sealed parameters, so the models and the token
  limit travel in clear with its run ticket. The first ticket that names them is judged against the access of the
  session as it stands and binds them to the operation (`hub.run_relay_ask`), whether its request is judged at once or
  left to the hub's worker (`agent_hub.capacity.starts.first_access`); every later poll must name the same
  (`agent_hub.capacity.starts.same`). A run with an ask goes to platform devices only
  (`agent_hub.runplace.store.eligible_targets`), as the relay serves no device of an organization (D-538-1).
- **The key** (`keyed`): the target of the live attempt names the public key its VM made, with a report `alive`. One key
  per attempt for good (`hub.run_relay_key`); the online executors that serve the relay are told to read their list.
- **The grant**: the answer to that report carries it once it is stored - ciphertext only the VM opens -, `waiting`
  while an executor may still issue it, and `unserved` while none that serves the relay is online. It never travels in
  a device state: only the target of the attempt gets it, and the device state stays as fast as it is (ADR-1191).

Every function issues a fixed, small number of statements over primary keys.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.central import relay as central_relay
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.runplace.store import Attempt

Connection = Any

KEYED_STATES = ("accepted", "running")
"""The states of an attempt whose target holds the VM that made the key."""
FAMILIES = frozenset(central_relay.FAMILY_OF_GATEWAY.values())
"""The provider families whose relay path speaks the wire a run gets (`ANTHROPIC_BASE_URL`)."""
ACCESS = (
    "SELECT d.kind, a.kind, s.bound_family, s.model_access, COALESCE(sc.provider_family, c.provider_family)"
    " FROM hub.session s LEFT JOIN hub.device d ON d.id = s.device_id"
    " LEFT JOIN hub.session_access a ON a.session_id = s.id"
    " LEFT JOIN hub.task_combination c ON c.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id WHERE s.id = %s"
)
BOUND = "SELECT 1 FROM hub.run_relay_ask WHERE operation_id = %s"
BIND = (
    "INSERT INTO hub.run_relay_ask (operation_id, session_id, models, max_tokens, created_at)"
    " VALUES (%s, %s, %s, %s, %s)"
)
KEYED = (
    "SELECT a.operation_id IS NOT NULL, k.run_key, g.grant_id, g.sealed FROM hub.run_placement p"
    " LEFT JOIN hub.run_relay_ask a ON a.operation_id = p.operation_id"
    " LEFT JOIN hub.run_relay_key k ON k.placement_id = p.id"
    " LEFT JOIN hub.run_relay_grant g ON g.placement_id = p.id WHERE p.id = %s"
)
KEY_INSERT = "INSERT INTO hub.run_relay_key (placement_id, session_id, run_key, reported_at) VALUES (%s, %s, %s, %s)"
EXECUTOR = "SELECT executor_id FROM hub.run_relay_grant WHERE placement_id = %s"


def refusal(
    connection: Connection, session: UUID, models: Sequence[str], allowed: Mapping[str, Collection[str]]
) -> str | None:
    """Why the session's run gets no model access, as a sentence for the person who reads the run's result; None when
    it does. `allowed`: the models of the catalog by the kind of the access (`ModelCatalog.allowed`). One statement."""
    row = connection.execute(ACCESS, (session,)).fetchone()
    assert row is not None  # the caller read the session's row, and no session is ever deleted
    device_kind, kind, bound, model_access, pinned = row
    if device_kind != "platform":
        return (
            "The test run asks for model access, but its session runs on a device of an organization: the central"
            " model relay serves sessions on platform devices only."
        )
    if kind is None:
        return "The test run asks for model access, but its session has no model access of its own now."
    if central_relay.family_of(bound, model_access or kind, pinned) not in FAMILIES:
        return (
            "The test run asks for model access, but the model provider of its session is not one the central model"
            " relay serves a test run with."
        )
    for model in models:
        if model not in allowed.get(kind, ()):
            return f"The test run asks for the model {model}, which the model access of its session does not cover."
    return None


def bound(connection: Connection, operation: UUID) -> bool:
    """Whether an earlier ticket bound a model access to the operation. One statement over the primary key."""
    return connection.execute(BOUND, (operation,)).fetchone() is not None


def bind(
    connection: Connection, operation: UUID, session: UUID, models: Sequence[str], max_tokens: int, *, now: datetime
) -> None:
    """Bind the models and the limit to the operation (module docstring); the caller holds the operation's
    opening lock (`agent_hub.capacity.starts.opened`) and read under it that the operation has none (`bound`)."""
    connection.execute(BIND, (operation, session, list(models), max_tokens, now))


def keyed(
    connection: Connection, attempt: Attempt, run_key: str, root_key: bytes, online: central_relay.Online
) -> tuple[dict[str, str], list[UUID]]:
    """The field `relay` of the answer to the target's report with its VM's key (module docstring), and the executors
    to tell of a new key. The caller holds the attempt's row (`agent_hub.runplace.store.report`) and checked that the
    asking device is its target. A run that asked for no model access is `400 request_invalid`, another key than the
    attempt's `409 id_conflict`."""
    try:
        raw = b64u_decode(run_key, 32)
    except CryptoError:
        raise HubError("request_invalid") from None
    row = connection.execute(KEYED, (attempt.id,)).fetchone()
    assert row is not None  # the caller holds the attempt's row
    asked, known, grant_id, sealed = row
    if not asked:
        raise HubError("request_invalid")
    if known is not None and bytes(known) != raw:
        raise HubError("id_conflict")
    if grant_id is not None:
        return {"state": "granted", "grant_id": str(grant_id), "sealed": b64u_encode(bytes(sealed))}, []
    if known is None:
        connection.execute(KEY_INSERT, (attempt.id, attempt.session_id, raw, online.now))
    executors = central_relay.executors_to_tell(connection, root_key, online)
    return {"state": "waiting" if executors else "unserved"}, executors if known is None else []


def executor_of(connection: Connection, attempt_id: UUID) -> list[UUID]:
    """The executor that issued the attempt's grant, none without one: it is told when the attempt ended, so it ends
    the grant at once instead of at its next pass."""
    return [row[0] for row in connection.execute(EXECUTOR, (attempt_id,)).fetchall()]
