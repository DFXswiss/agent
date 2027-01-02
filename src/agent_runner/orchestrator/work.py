"""The orchestrator work of the reconcile step (05-runner.md section 17.1; ADR-082 sections 6.2-6.3 and 9.6-9.8).

`GET /v1/device/state` lists `orchestrators: [{session_id, step: "keys" | "handover" | "revoked" | "restore",
pairing_id}]` (`work_items`; malformed items are left out, a missing list is no work). The hub is untrusted
(00-overview.md section 3): each item only names a session; the runner decides from its own rows and its verified logs.
The step `restore` (ADR-320 section 4) is carried out by `moves.restore_ordered` (`reconcile.step`).

`fit` - a session may become the main orchestrator here only when it is a local session that runs (`working` or
`idle`) as a main session (`depth` 0) on a running VM of this **platform** device, in an organization that is acting,
**private** in the verified log, and whose task owner is an active user there and its **only** active user; else the
reason (log line `orchestrator_skipped`). The relay checks the organization part (`org_reason`) on every request.

`keys(env, session_id)` - the hub lists `keys` only while the session has no live pairing there, so every item asks the
guest for fresh keys (also after a registered pairing expired or a handed-over one was not claimed in time; the guest
refuses while its orchestrator is claimed). The guest draws the keys (`orchestrator_keys` with the hub's origin, its
pinned key and the platform root key); the runner checks the guest's answer (well-formed keys, the fingerprint of these
keys, the proof of possession for this pairing), signs `orchestrator_key_text(fp, pairing_id, session)` with the
device key and registers the pairing (`POST /v1/device/orchestrator-pairings`); the hub must name the same pairing.
The row is `registered`. A registration whose outcome nobody can tell (`HubTransportError`: a timeout, a lost or
unsigned answer, as at a restart of the hub) writes the row all the same (`register_unknown`): the hub may hold the
pairing, and without the row its handover was refused `not_ours` and the pairing expired unclaimed - while every
Telegram text to the orchestrator waited for it (production 2026-12-11). Should the hub not hold it, it still names its
request (`keys` again), and the next registration replaces the row; a refusal of the hub (`HubRefusal`: nothing was
stored) writes nothing.

`handover(env, session_id, pairing_id)` - only for this device's own `registered` pairing of the session: the
session view of the hub (`GET /v1/device/sessions/{id}/orchestrator`) must name this session, its task owner and this
pairing with a stored handover `{ct, sig}`, and `sig` must verify over `orchestrator_handover_text(ct, pairing,
session)` under the signing key **from the verified log** of who confirmed the pairing (`_signer`): the task owner, or
the owner's agent with full access that signed the certificate of the session's agent (ADR-5003; the log names it, never
the hub); anything else is `handover_refused` and nothing reaches the guest. While the log here does not hold the entry
of the session's agent yet, an agent's handover is refused, and the hub lists it again. The handover goes into the VM
unopened with the owner's public keys from the log; the row is `handed_over`.

`revoked(env, session_id, pairing_id)` - the hub revoked this device's pairing. While the session goes on (replaced, or
revoked by its user) the row ends (`ended`: no relay, still no checkpoint), the state kept for it is deleted and the
guest ends its orchestrator. A parked one (its session ended: revoked by its user, a person's stop, a closed task, a new
pairing) is forgotten at once with its kept state (`orchestrator_forgotten`), never kept until the end of
`TAKEOVER_SECONDS`; it is found by the pairing, so also when the hub names a new session that never took it over here.
While its session is paused or its VM does not run nothing changes (`not_running`): the guest must be told, else it
keeps the claim and refuses new keys after the resume. The hub lists a revoked pairing again at every step; `due` leaves
out those this device holds no more.

`sweep(env)` - at every step: the rows of sessions that ended (or are unknown) are deleted with a checkpoint still due
for them; the guest of a VM that still runs ends the orchestrator first. A parked row stays `TAKEOVER_SECONDS`: the
`handed_over` row of a main session that ended, whose state is kept here - the next main session of its task takes it
over (`moves.adopt`, ADR-940 section 7, the owner's decision of 2026-12-22).

Each item ends in an outcome code (also the log line); guest and hub failures of one item never stop the others.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from agent_runner.crypto import agent as agent_format
from agent_runner.crypto import fields
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import OrgState, Principal
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.orchestrator import store
from agent_runner.orchestrator.env import OrchestratorEnv
from agent_runner.orgs.book import private_refusal
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vm import records as vm_records
from agent_runner.vm.records import VmRow

STEPS = ("keys", "handover", "revoked", "restore")
RUNNING = frozenset({"working", "idle"})
HUB_KEY_ID = "pinned"
"""The key ID handed to the tool with the hub key: the device pins the key itself, not the hub's name for it."""
REGISTER = "/v1/device/orchestrator-pairings"
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FAILURES = (GuestError, HubRefusal, HubTransportError, RunnerError)
TAKEOVER_SECONDS = 30 * 86400
"""How long the row and the kept state of a main session that ended stay for the next main session of its task
(`moves.adopt`; the hub's `agent_hub.agents.orchestrator.TAKEOVER_BOUND_SECONDS`, ADR-940 section 7)."""


@dataclass(frozen=True)
class Item:
    session_id: str
    step: str
    pairing_id: str | None


def _uuid(value: object) -> bool:
    return isinstance(value, str) and _UUID_RE.fullmatch(value) is not None


def work_items(desired: Mapping[str, Any]) -> list[Item]:
    """The well-formed items of `orchestrators` (a `handover` needs its pairing), in order."""
    found = desired.get("orchestrators")
    items: list[Item] = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, Mapping) or not _uuid(item.get("session_id")) or item.get("step") not in STEPS:
            continue
        pairing = item.get("pairing_id")
        if not (_uuid(pairing) or (pairing is None and item["step"] == "keys")):  # the other steps: a pairing
            continue
        items.append(Item(session_id=item["session_id"], step=item["step"], pairing_id=pairing))
    return items


def _shape(session: LocalSession) -> str | None:
    if session.depth != 0:
        return "not_main"
    if session.state not in RUNNING or session.vm_id is None:
        return "not_running"
    return None


def _org(env: OrchestratorEnv, session: LocalSession) -> str | None:
    if env.book.org_device:
        return "not_platform"
    return private_refusal(env.book, session.org_id, session.owner_id)


def org_reason(env: OrchestratorEnv, session: LocalSession) -> str | None:
    """The organization part of `fit` (platform device, private, the owner its only user) for the relay."""
    return _org(env, session)


async def fit(env: OrchestratorEnv, session: LocalSession | None) -> str | None:
    """None when the session may be the orchestrator here, else the reason (module docstring)."""
    if session is None:
        return "unknown_session"
    reason = _shape(session) or _org(env, session)
    if reason is not None:
        return reason
    assert session.vm_id is not None  # _shape
    vm = await vm_records.get(env.db, session.vm_id)
    return None if vm is not None and vm.state == "running" else "not_running"


async def _session(env: OrchestratorEnv, session_id: str) -> tuple[LocalSession | None, store.Pairing | None]:
    async with env.sessions.transaction() as conn:
        return await records.get(conn, session_id), await store.get(conn, session_id)


async def _vm(env: OrchestratorEnv, session: LocalSession) -> VmRow:
    assert session.vm_id is not None  # fit
    vm = await vm_records.get(env.db, session.vm_id)
    assert vm is not None  # fit
    return vm


def _checked_keys(answer: Mapping[str, Any]) -> tuple[str, dict[str, str], str, str]:
    """`(pairing_id, pub, pop, fp)` of the guest's answer (`CryptoError` when they do not belong together)."""
    pairing_id = fields.uuid(answer.get("pairing_id"))
    pub = agent_format.public_keys(answer.get("pub"))
    kem, sig = b64u_decode(pub["kem"], 32), b64u_decode(pub["sig"], 32)
    fp, pop = answer.get("fp"), answer.get("pop")
    if fp != agent_format.fingerprint(kem, sig) or set(answer) != {"pairing_id", "pub", "pop", "fp"}:
        raise CryptoError("header_invalid")
    agent_format.verify_pop(pairing_id, kem, sig, pop)
    return pairing_id, pub, str(pop), str(fp)


async def keys(env: OrchestratorEnv, session_id: str) -> str:
    session, _row = await _session(env, session_id)
    reason = await fit(env, session) or (None if env.platform_root_key is not None else "root_key_missing")
    if reason is not None:
        return _skipped(env, session_id, reason)
    assert session is not None  # fit
    try:
        outcome = await _register(env, session)
    except FAILURES as error:
        outcome = f"keys_failed error={type(error).__name__}"
    return _done(env, session_id, outcome)


async def _register(env: OrchestratorEnv, session: LocalSession) -> str:
    """Keys from the guest, checked, registered at the hub with the device's signature; the outcome."""
    request = {
        "hub_url": env.hub_url,
        "hub_key": {"id": HUB_KEY_ID, "public_key": env.hub_key},
        "platform_root_key": env.platform_root_key,
    }
    async with await env.sessions.client(await _vm(env, session)) as guest:
        answer = await guest.orchestrator_keys(session.id, request)
    try:
        pairing_id, pub, pop, fp = _checked_keys(answer)
    except CryptoError:
        return "keys_invalid"
    text = agent_format.orchestrator_key_text(fp, pairing_id, session.id)
    body = {
        "session_id": session.id,
        "pairing_id": pairing_id,
        "pub": pub,
        "pop": pop,
        "fp": fp,
        "device_sig": agent_format.sign_text(env.signing_key, text),
    }
    try:
        registered = await env.hub.request("POST", REGISTER, body)
    except HubTransportError as error:
        # the hub may have stored the pairing (module docstring): the row names it, so its handover is this device's
        await _registered(env, session.id, pairing_id)
        return f"register_unknown reason={error.reason}"
    if registered.get("pairing_id") != pairing_id:
        return "register_invalid"
    await _registered(env, session.id, pairing_id)
    return "registered"


async def _registered(env: OrchestratorEnv, session_id: str, pairing_id: str) -> None:
    """The row of the session's pairing registered at the hub, or one whose registration may have reached it."""
    async with env.sessions.transaction() as conn:
        await store.register(conn, session_id, pairing_id, env.now())
    env.marked()


def _handover_of(view: Mapping[str, Any], session: LocalSession, pairing_id: str) -> tuple[str, str] | None:
    """`(ct, sig)` when the hub's view names this session, its owner and this pairing with a handover."""
    pairing = view.get("pairing")
    handover = pairing.get("handover") if isinstance(pairing, Mapping) else None
    if (
        view.get("session_id") != session.id
        or view.get("user_id") != session.owner_id
        or not isinstance(pairing, Mapping)
        or pairing.get("pairing_id") != pairing_id
        or not isinstance(handover, Mapping)
        or not isinstance(handover.get("ct"), str)
        or not isinstance(handover.get("sig"), str)
    ):
        return None
    return str(handover["ct"]), str(handover["sig"])


async def handover(env: OrchestratorEnv, session_id: str, pairing_id: str) -> str:
    session, row = await _session(env, session_id)
    if row is None or row.pairing_id != pairing_id:
        return _refused(env, session_id, "not_ours")
    if row.state == "handed_over":
        return "handed_over"
    reason = await fit(env, session)
    if reason is not None:
        return _skipped(env, session_id, reason)
    assert session is not None  # fit
    try:
        request = await _verified(env, session, pairing_id)
        if isinstance(request, str):
            return _refused(env, session_id, request)
        async with await env.sessions.client(await _vm(env, session)) as guest:
            await guest.orchestrator_handover(session_id, request)
    except FAILURES as error:
        return _done(env, session_id, f"handover_failed error={type(error).__name__}")
    async with env.sessions.transaction() as conn:
        await store.handed_over(conn, session_id, env.now())
    return _done(env, session_id, "handed_over")


def _signer(state: OrgState, owner: Principal, pairing_id: str) -> Principal:
    """Who signs the handover of the pairing: the owner, or - where the verified log says that an agent confirmed the
    session's agent (`via`, ADR-5003) - that agent, while it is an active agent of the owner with full access."""
    joined = state.principals.get(pairing_id)
    if joined is None or not joined.via:
        return owner
    found = state.principals.get(joined.via[-1])
    if found is None or not (joined.active and found.active):
        raise CryptoError("signature_invalid")
    if joined.parent != owner.id or found.parent != owner.id or found.access != agent_format.ACCESS_FULL:
        raise CryptoError("signature_invalid")
    return found


async def _verified(env: OrchestratorEnv, session: LocalSession, pairing_id: str) -> dict[str, Any] | str:
    """The guest's handover request when the hub's handover is signed by who confirmed it (`_signer`), else the
    refusal."""
    assert session.owner_id is not None  # fit
    state = env.book.log(session.org_id).state
    owner = state.member(session.owner_id)
    view = await env.hub.request("GET", f"/v1/device/sessions/{session.id}/orchestrator")
    found = _handover_of(view, session, pairing_id)
    if found is None:
        return "view_invalid"
    ct, sig = found
    try:
        text = agent_format.orchestrator_handover_text(ct, pairing_id, session.id)
        agent_format.verify_text(b64u_decode(_signer(state, owner, pairing_id).sig, 32), sig, text)
    except CryptoError:
        return "signature_invalid"
    return {
        "pairing_id": pairing_id,
        "ct": ct,
        "user_id": session.owner_id,
        "user_pub": {"kem": owner.kem, "sig": owner.sig},
    }


def _done(env: OrchestratorEnv, session_id: str, outcome: str) -> str:
    env.line(f"{outcome} session_id={session_id}")
    return outcome.split(" ", 1)[0]


def _skipped(env: OrchestratorEnv, session_id: str, reason: str) -> str:
    env.line(f"orchestrator_skipped session_id={session_id} reason={reason}")
    return reason


def _refused(env: OrchestratorEnv, session_id: str, reason: str) -> str:
    env.line(f"handover_refused session_id={session_id} reason={reason}")
    return f"refused_{reason}"


async def _end_in_guest(env: OrchestratorEnv, session: LocalSession | None, pairing_id: str) -> str:
    """Ask the guest of the session's running VM to end its orchestrator; the outcome."""
    vm = None if session is None or session.vm_id is None else await vm_records.get(env.db, session.vm_id)
    if session is None or vm is None or vm.state != "running":
        return "ended"
    try:
        async with await env.sessions.client(vm) as guest:
            await guest.orchestrator_end(session.id, pairing_id)
    except FAILURES as error:
        return f"end_failed error={type(error).__name__}"
    return "ended"


async def _waits(env: OrchestratorEnv, session_id: str, pairing_id: str) -> bool:
    """Whether the session of this pairing goes on, but no guest can be told now (paused, or its VM does not run)."""
    session, row = await _session(env, session_id)
    if session is None or row is None or row.pairing_id != pairing_id or session.state in ("stopped", "failed"):
        return False
    if _shape(session) == "not_running":
        return True
    vm = None if session.vm_id is None else await vm_records.get(env.db, session.vm_id)
    return vm is None or vm.state != "running"


async def revoked(env: OrchestratorEnv, session_id: str, pairing_id: str) -> str:
    if await _waits(env, session_id, pairing_id):
        return _skipped(env, session_id, "not_running")
    async with env.sessions.transaction() as conn:
        parked = await store.parked_of(conn, pairing_id)
        if parked is not None:
            session_id = parked.session_id
            await store.forget(conn, session_id)  # the kept state goes with the row
        session = await records.get(conn, session_id)
        changed = parked is not None or await store.ended(conn, session_id, pairing_id)
    if parked is not None:
        env.line(f"orchestrator_forgotten session_id={session_id}")
    if not changed:
        return "not_ours"
    return _done(env, session_id, await _end_in_guest(env, session, pairing_id))


async def due(env: OrchestratorEnv, items: list[Item]) -> list[Item]:
    """`items` without the revoked pairings that have no row here any more (carried out before, or never this device's),
    read once instead of a transaction for each."""
    if all(item.step != "revoked" for item in items):
        return items
    async with env.sessions.transaction() as conn:
        held = await store.held(conn)
    return [item for item in items if item.step != "revoked" or item.pairing_id in held]


async def sweep(env: OrchestratorEnv) -> int:
    """Delete the rows of ended sessions (module docstring); the number deleted."""
    # a parked orchestrator stays for the next main session of its task (`moves.adopt`, ADR-940 section 7)
    parked_after = env.now() - timedelta(seconds=TAKEOVER_SECONDS)
    async with env.sessions.transaction() as conn:
        rows = await store.of_ended_sessions(conn, parked_after)
    for row in rows:
        async with env.sessions.transaction() as conn:
            session = await records.get(conn, row.session_id)
        await _end_in_guest(env, session, row.pairing_id)
        async with env.sessions.transaction() as conn:
            await store.forget(conn, row.session_id)
        env.line(f"orchestrator_forgotten session_id={row.session_id}")
    return len(rows)


async def run_item(env: OrchestratorEnv, item: Item) -> str:
    if item.step == "keys":
        return await keys(env, item.session_id)
    assert item.pairing_id is not None  # work_items
    if item.step == "revoked":
        return await revoked(env, item.session_id, item.pairing_id)
    return await handover(env, item.session_id, item.pairing_id)
