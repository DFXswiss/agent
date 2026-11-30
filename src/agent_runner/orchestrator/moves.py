"""The claimed main orchestrator moves with its session to another VM (ADR-111 section 4; 05-runner.md section 17.7).

A session keeps its main orchestrator across a pause: the VM is stopped and kept, the keys stay on its disk and the
guest serves the tool again once the session runs. A VM switch (ADR-093) gives the session another VM; for that the
runner keeps the orchestrator's state:

- `save(env, session, row)`: for a `handed_over` row whose session runs on a running VM and whose state was not read
  from that VM yet, the guest gives `{pairing_id, files}` of the claimed orchestrator (`state_conflict` until the tool
  claimed: nothing to save yet, `not_claimed`). The runner seals it under the task owner's newest credential key
  `CK_epoch` it holds (`seal_state`; no key: `cred_key_missing`, nothing saved) and keeps it in
  `runner.orchestrator_state` with the VM it came from. Never a workgroup key (ADR-082 section 6.6: the orchestrator
  reads every scope of its user), never the hub: the row stays on this device.
- `restore(env, session, saved)`: the session runs on another VM than the saved state's: the runner opens the state
  (`open_state`) and the guest of the new VM takes it (`orchestrator_import`); the row then names the new VM.
- `step(env)`: both for every `handed_over` row, after the reconcile items (`reconcile.step`).
- `vouches(conn, session_ids)`: the sessions whose orchestrator state is kept for the pairing they hold - the golden
  switch moves such a paused session although it has no context checkpoint (`contexts.vm_retire`).

The AAD binds a ciphertext to its session, pairing, owner and epoch
(`P || "orchestrator-state\\0" || canonical({"epoch","owner","pairing","session"})`), so a row copied to another
session does not open.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast

from agent_runner.crypto import aead
from agent_runner.crypto.encoding import P
from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import store
from agent_runner.orchestrator.env import OrchestratorEnv
from agent_runner.orchestrator.work import FAILURES, RUNNING
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.vm import records as vm_records

LABEL = b"orchestrator-state\0"
CRED = "cred"


def state_aad(session_id: str, pairing_id: str, owner_id: str, epoch: int) -> bytes:
    body = {"epoch": epoch, "owner": owner_id, "pairing": pairing_id, "session": session_id}
    return P + LABEL + json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")


def seal_state(key: bytes, state: Mapping[str, Any], *, session_id: str, owner_id: str, epoch: int) -> bytes:
    """`nonce || AES-256-GCM(CK_epoch, canonical(state), AAD)` of an exported state `{pairing_id, files}`."""
    plaintext = json.dumps(dict(state), sort_keys=True, separators=(",", ":")).encode("utf-8")
    return aead.seal_blob(key, plaintext, state_aad(session_id, str(state["pairing_id"]), owner_id, epoch))


def open_state(key: bytes, blob: bytes, *, session_id: str, pairing_id: str, owner_id: str, epoch: int) -> Any:
    """The state of `seal_state` (`decrypt_failed` for another key, session, pairing, owner or epoch)."""
    return json.loads(aead.open_blob(key, blob, state_aad(session_id, pairing_id, owner_id, epoch)))


async def _newest_cred(env: OrchestratorEnv, owner: str) -> tuple[int, bytes] | None:
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT epoch FROM runner.scope_key WHERE scope = %s AND scope_id = %s ORDER BY epoch DESC LIMIT 1",
            (CRED, owner),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        key = await load_scope_key(conn, env.sessions.storage_key, CRED, owner, int(row[0]))
    return int(row[0]), cast(bytes, key)  # the row exists: its key opens or the load raises


async def _cred(env: OrchestratorEnv, owner: str, epoch: int) -> bytes | None:
    async with env.sessions.transaction() as conn:
        return await load_scope_key(conn, env.sessions.storage_key, CRED, owner, epoch)


async def saved_state(env: OrchestratorEnv, session_id: str) -> dict[str, Any] | None:
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT pairing_id::text, owner_id::text, epoch, ct, vm_id FROM runner.orchestrator_state"
            " WHERE session_id = %s",
            (session_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {"pairing_id": row[0], "owner_id": row[1], "epoch": int(row[2]), "ct": bytes(row[3]), "vm_id": row[4]}


async def _running_vm(env: OrchestratorEnv, session: LocalSession | None) -> Any:
    if session is None or session.state not in RUNNING or session.vm_id is None or session.owner_id is None:
        return None
    vm = await vm_records.get(env.db, session.vm_id)
    return vm if vm is not None and vm.state == "running" else None


async def _export(env: OrchestratorEnv, vm: Any, session_id: str, pairing_id: str) -> dict[str, Any] | str:
    """The guest's state of the claimed orchestrator of `pairing_id`, else the outcome that ends the save."""
    try:
        async with await env.sessions.client(vm) as guest:
            state = await guest.orchestrator_export(session_id)
    except GuestRefused as refused:
        return "not_claimed" if refused.error == "state_conflict" else f"save_failed error={refused.error}"
    except FAILURES as error:
        return f"save_failed error={type(error).__name__}"
    if state.get("pairing_id") != pairing_id or not isinstance(state.get("files"), Mapping):
        return "save_invalid"
    return dict(state)


async def save(env: OrchestratorEnv, session: LocalSession, row: store.Pairing) -> str:
    """Read and seal the claimed orchestrator's state of the session's running VM (module docstring); the outcome."""
    vm = await _running_vm(env, session)
    if vm is None:
        return "not_running"
    owner = str(session.owner_id)
    cred = await _newest_cred(env, owner)
    if cred is None:
        return "cred_key_missing"
    state = await _export(env, vm, session.id, row.pairing_id)
    if isinstance(state, str):
        return state
    epoch, key = cred
    ct = seal_state(key, state, session_id=session.id, owner_id=owner, epoch=epoch)
    async with env.sessions.transaction() as conn:
        await conn.execute(
            "INSERT INTO runner.orchestrator_state (session_id, pairing_id, owner_id, epoch, ct, vm_id, saved_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET pairing_id ="
            " EXCLUDED.pairing_id, owner_id = EXCLUDED.owner_id, epoch = EXCLUDED.epoch, ct = EXCLUDED.ct,"
            " vm_id = EXCLUDED.vm_id, saved_at = EXCLUDED.saved_at",
            (session.id, row.pairing_id, owner, epoch, ct, vm.id, env.now()),
        )
    return "saved"


async def restore(env: OrchestratorEnv, session: LocalSession, saved: Mapping[str, Any]) -> str:
    """Put the saved state into the guest of the session's new VM (module docstring); the outcome."""
    vm = await _running_vm(env, session)
    if vm is None:
        return "not_running"
    key = await _cred(env, saved["owner_id"], saved["epoch"])
    if key is None:
        return "cred_key_missing"
    try:
        state = open_state(
            key,
            saved["ct"],
            session_id=session.id,
            pairing_id=saved["pairing_id"],
            owner_id=saved["owner_id"],
            epoch=saved["epoch"],
        )
    except CryptoError:
        return "state_invalid"
    try:
        async with await env.sessions.client(vm) as guest:
            await guest.orchestrator_import(session.id, state)
    except FAILURES as error:
        return f"restore_failed error={type(error).__name__}"
    async with env.sessions.transaction() as conn:
        await conn.execute("UPDATE runner.orchestrator_state SET vm_id = %s WHERE session_id = %s", (vm.id, session.id))
    return "restored"


async def step(env: OrchestratorEnv) -> list[str]:
    """`save` or `restore` for every `handed_over` row (module docstring); the outcomes, each also a log line."""
    async with env.sessions.transaction() as conn:
        cur = await conn.execute(
            "SELECT session_id::text, pairing_id::text, state FROM runner.orchestrator WHERE state = 'handed_over'"
            " ORDER BY session_id"
        )
        rows = [store.Pairing(session_id=r[0], pairing_id=r[1], state=r[2]) for r in await cur.fetchall()]
    outcomes = []
    for row in rows:
        async with env.sessions.transaction() as conn:
            session = await records.get(conn, row.session_id)
        saved = await saved_state(env, row.session_id)
        if session is None:
            continue
        if saved is not None and saved["pairing_id"] == row.pairing_id:
            if saved["vm_id"] == session.vm_id:
                continue
            outcome = await restore(env, session, saved)
        else:
            outcome = await save(env, session, row)
        env.line(f"orchestrator_state {outcome} session_id={row.session_id}")
        outcomes.append(outcome.split(" ", 1)[0])
    return outcomes


async def vouches(conn: Any, session_ids: list[str]) -> set[str]:
    """The sessions among `session_ids` whose `handed_over` orchestrator's state is kept here (module docstring)."""
    if not session_ids:
        return set()
    cur = await conn.execute(
        "SELECT o.session_id::text FROM runner.orchestrator o JOIN runner.orchestrator_state s"
        " ON s.session_id = o.session_id AND s.pairing_id = o.pairing_id"
        " WHERE o.state = 'handed_over' AND o.session_id = ANY(%s::uuid[])",
        (session_ids,),
    )
    return {row[0] for row in await cur.fetchall()}
