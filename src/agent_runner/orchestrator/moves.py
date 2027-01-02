"""The claimed main orchestrator moves with its session to another VM (ADR-320 section 4; 05-runner.md section 17.7).

A session keeps its main orchestrator across a pause: the VM is stopped and kept, the keys stay on its disk and the
guest serves the tool again once the session runs. A VM switch (ADR-093), a VM made anew after a failed restart
(HOT-34) or a move for lack of room (HOT-48) give the session another VM; for that the runner keeps the orchestrator's
state, measures the claim in the session's VM and reports it to the hub, which orders the restore:

- `save(env, session, row)`: the guest of the session's running VM gives `{pairing_id, files}` of the claimed
  orchestrator (`state_conflict` until the tool claimed: nothing to save, `not_claimed`). The runner seals it under the
  task owner's newest credential key `CK_epoch` it holds (`seal_state`; no key: `cred_key_missing`, nothing saved) and
  keeps it in `runner.orchestrator_state` with the VM it came from and the SHA-256 of its plaintext. Never a workgroup
  key (ADR-082 section 6.6: the orchestrator reads every scope of its user), never the hub: the row stays on this
  device (the open deviation of ADR-320 section 4 this module only keeps working; ADR-538 P4 moves it).
- `step(env)` (after the reconcile items, `reconcile.step`), for every `handed_over` row whose session runs on a
  running VM: the guest's state is read (the measurement). Claimed: the state is kept again whenever it differs from the
  kept one (another VM, other bytes, another pairing) - so a move never restores the state read at the claim - and
  `claimed` is reported. Not claimed although this device saw the claim (it reported `claimed`, or keeps a state of
  the pairing): `missing` is reported with `kept` (whether a state of the pairing is kept here). Nothing else is
  decided here: the restore waits for the hub's order.
- `restore_ordered(env, session_id, pairing_id)`: the hub's item `restore` (`orchestrators`, `work.run_item`): the kept
  state is opened (`open_state`) and the guest of the session's VM takes it (`orchestrator_import`: it serves the
  tool's MCP server and reloads the session's agent with it, so the orchestrator's tools are back); the row then names
  that VM. The outcome goes to the hub with the claim: `restored` with `claimed`; `state_missing` (no state of the
  pairing here), `state_invalid` (it does not open) and `cred_key_missing` (its credential key epoch is not held here,
  so it cannot be opened on this device either) with `missing` and nothing kept (`UNKEPT`); any other failure with
  `missing` and the state still kept; a session that does not run reports nothing. How long a restore that keeps
  failing is ordered is the hub's bound, not the device's.
- `adopt(env, session_id, pairing_id)` (ADR-940 section 7, the owner's decision of 2026-12-22): the hub's `restore` for
  a new main session without a row here is the takeover of a parked orchestrator - the `handed_over` row of an ended
  main session of the same task and owner on this device, kept `work.TAKEOVER_SECONDS` by the sweep. Its state opens
  under the ended session's AAD only, goes into the new session's VM, and the row and a newly sealed state move to the
  new session. A new session that does not run reports nothing (the hub orders again); a failure of the guest reports
  `missing` with the state kept (the hub's bound ends it); a refusal by the device's own rows reports `missing` with
  nothing kept, and the hub revokes the agent.
- `vouches(conn, session_ids)`: the sessions whose orchestrator state is kept for the pairing they hold - the golden
  switch moves such a paused session although it has no context checkpoint (`contexts.vm_retire`); the orchestrator's
  retire hook holds every other `handed_over` session (`vm_retire.checkpoints`).

A claim read in the session's VM and a state put into it confirm that VM (`store.confirm`): until then no prompt is
handed to the session there (`gate`).

A report (`_report`) is the outbox item `orchestrator_claim` (`{session_id, pairing_id, claim, kept, outcome, at}`),
written with the row's `claim` and `claim_outcome` in one transaction and only when one of the two changed, so the
background sync carries each change once.

The AAD binds a ciphertext to its session, pairing, owner and epoch
(`P || "orchestrator-state\\0" || canonical({"epoch","owner","pairing","session"})`), so a row copied to another
session does not open.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any, cast

from agent_runner.crypto import aead
from agent_runner.crypto.encoding import P
from agent_runner.crypto.errors import CryptoError
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.orchestrator import store
from agent_runner.orchestrator.env import OrchestratorEnv
from agent_runner.orchestrator.work import FAILURES, RUNNING, TAKEOVER_SECONDS, fit
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sessions import records
from agent_runner.sessions.records import LocalSession
from agent_runner.vm import records as vm_records

LABEL = b"orchestrator-state\0"
CRED = "cred"
ITEM = "orchestrator_claim"
CLAIMED = "claimed"
MISSING = "missing"
RESTORED = "restored"
UNKEPT = frozenset({"state_missing", "state_invalid", "cred_key_missing"})
"""The outcomes of a restore whose state this device does not keep in a form it can open: none of the pairing here
(`state_missing`), one that does not open (`state_invalid`), or one sealed under a credential key epoch this device
does not hold (`cred_key_missing`). The measurement is reported as it is - missing, nothing kept (`kept` false) -, and
the hub, not the device, draws the consequence (`lost`, ADR-320 section 4)."""


def state_aad(session_id: str, pairing_id: str, owner_id: str, epoch: int) -> bytes:
    body = {"epoch": epoch, "owner": owner_id, "pairing": pairing_id, "session": session_id}
    return P + LABEL + json.dumps(body, sort_keys=True, separators=(",", ":")).encode("ascii")


def _canonical(state: Mapping[str, Any]) -> bytes:
    return json.dumps(dict(state), sort_keys=True, separators=(",", ":")).encode("utf-8")


def state_sha256(state: Mapping[str, Any]) -> str:
    """The SHA-256 of a state's canonical plaintext (`runner.orchestrator_state.state_sha256`)."""
    return hashlib.sha256(_canonical(state)).hexdigest()


def seal_state(key: bytes, state: Mapping[str, Any], *, session_id: str, owner_id: str, epoch: int) -> bytes:
    """`nonce || AES-256-GCM(CK_epoch, canonical(state), AAD)` of an exported state `{pairing_id, files}`."""
    return aead.seal_blob(key, _canonical(state), state_aad(session_id, str(state["pairing_id"]), owner_id, epoch))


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
            "SELECT pairing_id::text, owner_id::text, epoch, ct, vm_id, state_sha256 FROM runner.orchestrator_state"
            " WHERE session_id = %s",
            (session_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {
        "pairing_id": row[0],
        "owner_id": row[1],
        "epoch": int(row[2]),
        "ct": bytes(row[3]),
        "vm_id": row[4],
        "sha256": row[5],
    }


async def _running_vm(env: OrchestratorEnv, session: LocalSession | None) -> Any:
    if session is None or session.state not in RUNNING or session.vm_id is None or session.owner_id is None:
        return None
    vm = await vm_records.get(env.db, session.vm_id)
    return vm if vm is not None and vm.state == "running" else None


async def _export(env: OrchestratorEnv, vm: Any, session_id: str, pairing_id: str) -> dict[str, Any] | str:
    """The guest's state of the claimed orchestrator of `pairing_id`, else the outcome that ends the read."""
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


async def _keep(
    env: OrchestratorEnv, session: LocalSession, row: store.Pairing, vm: Any, state: Mapping[str, Any]
) -> str:
    """Seal `state` under the owner's newest credential key and keep it with its VM and digest; the outcome. Only while
    the session's row is still `handed_over` with this pairing (`withdrawn` else): a state read just before the pairing
    was revoked is never written back after `store.ended` or `store.forget` deleted it. The same transaction confirms
    `vm` (`store.confirm`), also before the claim was ever reported: on another VM the session is then no first
    connection, and its prompts are held there (`gate`)."""
    owner = str(session.owner_id)
    cred = await _newest_cred(env, owner)
    if cred is None:
        return "cred_key_missing"
    epoch, key = cred
    ct = seal_state(key, state, session_id=session.id, owner_id=owner, epoch=epoch)
    async with env.sessions.transaction() as conn:
        if not await store.hold(conn, session.id, row.pairing_id):
            return "withdrawn"
        await conn.execute(
            "INSERT INTO runner.orchestrator_state (session_id, pairing_id, owner_id, epoch, ct, vm_id, saved_at,"
            " state_sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id) DO UPDATE SET"
            " pairing_id = EXCLUDED.pairing_id, owner_id = EXCLUDED.owner_id, epoch = EXCLUDED.epoch, ct = EXCLUDED.ct,"
            " vm_id = EXCLUDED.vm_id, saved_at = EXCLUDED.saved_at, state_sha256 = EXCLUDED.state_sha256",
            (session.id, row.pairing_id, owner, epoch, ct, vm.id, env.now(), state_sha256(state)),
        )
        await store.confirm(conn, session.id, row.pairing_id, vm.id)
    return "saved"


async def save(env: OrchestratorEnv, session: LocalSession, row: store.Pairing) -> str:
    """Read and keep the claimed orchestrator's state of the session's running VM (module docstring); the outcome."""
    vm = await _running_vm(env, session)
    if vm is None:
        return "not_running"
    if await _newest_cred(env, str(session.owner_id)) is None:
        return "cred_key_missing"
    state = await _export(env, vm, session.id, row.pairing_id)
    if isinstance(state, str):
        return state
    return await _keep(env, session, row, vm, state)


async def restore(
    env: OrchestratorEnv, session: LocalSession, saved: Mapping[str, Any], *, sealed_for: str | None = None
) -> str | dict[str, Any]:
    """Put the saved state into the guest of the session's VM (module docstring); the outcome. `sealed_for`: the
    session the state was sealed for when it is not `session` (a parked orchestrator, `adopt`): the state then opens
    only under that session's AAD, and the opened state is answered instead of `RESTORED`, so the caller keeps it
    again for the new session."""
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
            session_id=sealed_for or session.id,
            pairing_id=saved["pairing_id"],
            owner_id=saved["owner_id"],
            epoch=saved["epoch"],
        )
    except CryptoError:
        return "state_invalid"
    if sealed_for is not None:
        # before the guest gets it, and also when its answer is lost: the session has no row yet (`adopt`), and nothing
        # of it may be stored once it serves the orchestrator
        async with env.sessions.transaction() as conn:
            await store.mark(conn, session.id, env.now())
        env.marked()
    try:
        async with await env.sessions.client(vm) as guest:
            await guest.orchestrator_import(session.id, state)
    except FAILURES as error:
        return f"restore_failed error={type(error).__name__}"
    if sealed_for is not None:
        return cast(dict[str, Any], state)
    async with env.sessions.transaction() as conn:
        await store.confirm(conn, session.id, saved["pairing_id"], vm.id)  # its row first, as in `_keep`
        await conn.execute("UPDATE runner.orchestrator_state SET vm_id = %s WHERE session_id = %s", (vm.id, session.id))
    return RESTORED


def _adoptable(new: LocalSession, old: LocalSession | None, saved: Mapping[str, Any] | None, now: Any) -> str | None:
    """Why the parked orchestrator of `old` may not go over to `new` (`adopt`), None when it may: both main sessions of
    the same task and owner on this device, `old` ended within `TAKEOVER_SECONDS`, its state kept for that owner."""
    if old is None or old.state not in ("stopped", "failed") or old.ended_at is None:
        return "not_parked"
    if (new.depth, old.depth) != (0, 0) or new.task_id != old.task_id:
        return "other_task"
    if new.owner_id is None or new.owner_id != old.owner_id:
        return "other_owner"
    if (now - old.ended_at).total_seconds() > TAKEOVER_SECONDS:
        return "expired"
    if saved is None or saved["owner_id"] != new.owner_id:
        return "state_missing"
    return None


async def adopt(env: OrchestratorEnv, session_id: str, pairing_id: str) -> str:
    """The hub's `restore` of `pairing_id` for a new main session that has no row here: the takeover of a parked
    orchestrator (ADR-940 section 7, the owner's decision of 2026-12-22; `agent_hub.agents.orchestrator` step 7). The
    hub is untrusted, so the device decides from its own rows (`_adoptable`, and `work.fit` for the new session: a
    running main session in the owner's private organization on this platform device): the parked row's state opens
    under the ended session's AAD, the new session's guest takes it, then the row and a newly sealed state belong to
    the new session (`store.move`, `_keep`) and `claimed` is reported. A new session that does not run (`not_running`)
    reports nothing and leaves the parked row, so the hub's next order retries; a failure of the guest
    (`restore_failed`) reports `missing` with the state kept, and the hub's restore bound ends one that keeps failing.
    A refusal by the device's own rows, or a state it cannot open (`UNKEPT`), reports `missing` with nothing kept, so
    the hub revokes the agent at once and the page "Orchestrator" connects the session anew."""
    async with env.sessions.transaction() as conn:
        session = await records.get(conn, session_id)
        parked = await store.parked_of(conn, pairing_id)
        old = None if parked is None else await records.get(conn, parked.session_id)
    if session is None:  # a session this device does not run: nothing to restore, nothing to report (as before)
        env.line(f"orchestrator_restore not_ours session_id={session_id}")
        return "not_ours"
    saved = None if parked is None else await saved_state(env, parked.session_id)
    if saved is not None and saved["pairing_id"] != pairing_id:
        saved = None
    reason = await fit(env, session) or _adoptable(session, old, saved, env.now())
    outcome: str
    if reason == "not_running":
        outcome = "not_running"  # transient: nothing reported, the parked row stays, the hub's next order retries
    elif reason is not None:
        outcome = "state_missing"
    else:
        assert parked is not None  # _adoptable
        assert saved is not None  # _adoptable
        opened = await restore(env, session, saved, sealed_for=parked.session_id)
        if isinstance(opened, str):
            outcome = opened.split(" ", 1)[0]
        else:
            async with env.sessions.transaction() as conn:
                await store.move(conn, parked, session_id, env.now())
            vm = await _running_vm(env, session)
            moved = store.Pairing(session_id=session_id, pairing_id=pairing_id, state="handed_over")
            if vm is not None:
                async with env.sessions.transaction() as conn:
                    await store.confirm(conn, session_id, pairing_id, vm.id)
                await _keep(env, session, moved, vm, opened)
            env.line(f"orchestrator_adopted session_id={session_id} from_session={parked.session_id}")
            await _report(env, moved, CLAIMED, kept=vm is not None, outcome=RESTORED)
            return RESTORED
    env.line(f"orchestrator_adopt {outcome} session_id={session_id} reason={reason or outcome}")
    if outcome == "not_running":
        return outcome
    # the report is for the new session, and it is remembered on the parked row, which stays in every path here: a
    # repeat of the same outcome writes nothing, as `restore_ordered` reports once per outcome (no hint loop)
    unowned = store.Pairing(
        session_id=session_id,
        pairing_id=pairing_id,
        state="handed_over",
        claim=None if parked is None else parked.claim,
        claim_outcome=None if parked is None else parked.claim_outcome,
    )
    recorded_on = None if parked is None else parked.session_id
    if reason is None and outcome not in UNKEPT:
        # a failure of the guest (`restore_failed`): the parked row and its state stay here, so the claim is missing
        # with the state kept, and the hub's bound ends a restore that keeps failing (KONZEPT E-76)
        await _report(env, unowned, MISSING, kept=True, outcome=outcome, recorded_on=recorded_on)
        return outcome
    unkept = outcome if outcome in UNKEPT else "state_missing"
    await _report(env, unowned, MISSING, kept=False, outcome=unkept, recorded_on=recorded_on)
    return outcome


async def _report(
    env: OrchestratorEnv,
    row: store.Pairing,
    claim: str,
    *,
    kept: bool,
    outcome: str | None,
    recorded_on: str | None = None,
) -> bool:
    """The outbox item `orchestrator_claim` with the row's new `claim` and `claim_outcome`, when one of them changed
    (module docstring); True when it was written. `recorded_on`: the session whose row remembers the report, when it is
    not `row`'s (a takeover reports for the new session and remembers it on the parked row, `adopt`)."""
    if (row.claim, row.claim_outcome) == (claim, outcome):
        return False
    body = {
        "session_id": row.session_id,
        "pairing_id": row.pairing_id,
        "claim": claim,
        "kept": kept,
        "outcome": outcome,
        "at": env.sessions.at(),
    }
    async with env.sessions.transaction() as conn:
        await env.sessions.outbox.enqueue(conn, ITEM, body)
        await store.reported(conn, recorded_on or row.session_id, row.pairing_id, claim, outcome)
    env.line(f"orchestrator_claim {claim} kept={str(kept).lower()} session_id={row.session_id}")
    return True


def _kept(saved: Mapping[str, Any] | None, pairing_id: str) -> bool:
    return saved is not None and saved["pairing_id"] == pairing_id


async def measure(env: OrchestratorEnv, row: store.Pairing) -> str | None:
    """Read the claim of `row`'s orchestrator in its session's running VM, keep a changed state and report a changed
    claim (module docstring, `step`); the outcome, None when the session does not run on a running VM."""
    async with env.sessions.transaction() as conn:
        session = await records.get(conn, row.session_id)
    vm = await _running_vm(env, session)
    if vm is None:
        return None
    assert session is not None  # _running_vm
    saved = await saved_state(env, row.session_id)
    kept = _kept(saved, row.pairing_id)
    state = await _export(env, vm, session.id, row.pairing_id)
    if isinstance(state, str):
        if state == "not_claimed" and (row.claim == CLAIMED or kept):
            await _report(env, row, MISSING, kept=kept, outcome=None if row.claim == CLAIMED else row.claim_outcome)
        return state.split(" ", 1)[0]
    outcome = "unchanged"
    if not kept or saved is None or saved["vm_id"] != vm.id or saved["sha256"] != state_sha256(state):
        outcome = await _keep(env, session, row, vm, state)
        env.line(f"orchestrator_state {outcome} session_id={row.session_id}")
        kept = kept or outcome == "saved"
    async with env.sessions.transaction() as conn:
        await store.confirm(conn, row.session_id, row.pairing_id, vm.id)  # its prompts may go on (`gate`)
    await _report(env, row, CLAIMED, kept=kept, outcome=row.claim_outcome)
    return outcome


async def step(env: OrchestratorEnv) -> list[str]:
    """`measure` for every `handed_over` row (module docstring); the outcomes of the sessions that run."""
    async with env.sessions.transaction() as conn:
        rows = await store.handed_over_rows(conn)
    outcomes = []
    for row in rows:
        outcome = await measure(env, row)
        if outcome is not None:
            outcomes.append(outcome)
    return outcomes


async def restore_ordered(env: OrchestratorEnv, session_id: str, pairing_id: str) -> str:
    """The hub's item `restore` (module docstring); the outcome code, also a log line."""
    async with env.sessions.transaction() as conn:
        session = await records.get(conn, session_id)
        row = await store.get(conn, session_id)
    if row is None:
        # a new main session without a pairing here: the takeover of a parked orchestrator (`adopt`)
        return await adopt(env, session_id, pairing_id)
    if row.pairing_id != pairing_id or row.state != "handed_over":
        env.line(f"orchestrator_restore not_ours session_id={session_id}")
        return "not_ours"
    saved = await saved_state(env, session_id)
    if session is None or not _kept(saved, pairing_id):
        outcome = "state_missing"
    else:
        assert saved is not None  # _kept
        outcome = str(await restore(env, session, saved)).split(" ", 1)[0]
    env.line(f"orchestrator_restore {outcome} session_id={session_id}")
    if outcome == RESTORED:
        await _report(env, row, CLAIMED, kept=True, outcome=outcome)
    elif outcome in UNKEPT:
        await _report(env, row, MISSING, kept=False, outcome=outcome)
    elif outcome != "not_running":
        await _report(env, row, MISSING, kept=True, outcome=outcome)
    return outcome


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
