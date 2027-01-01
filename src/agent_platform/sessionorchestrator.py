"""`session orchestrator`: a running session on DFX hardware becomes one of the user's orchestrators (ADR-5003, twin of
the web client's `core/agents/orchestrator.ts`; 11-agent-access.md section 11).

An agent with full access does what its user's page does, with its own key where the page signs with the user's. The
agent of an account without a passkey holds the account's identity and signs with it as the page does; the session's
agent gets an identity of its own there as well, never a copy of the account's:

1. `POST /v1/sessions/{id}/orchestrator` asks the session's runner for keys; the tool reads the session's pairing until
   it is open, at most `WAIT_S`.
2. Nothing the hub says about the keys is believed: the organization must be the user's private one in the verified log
   (private, founded by the user, no other active user), the keys must have the fingerprint the pairing names, and
   `device_sig` must be the signature of the session's device under its key from the verified platform log. Else
   `pairing_failed` (`pairing_mismatch`), and nothing is signed.
3. The agent signs the certificate of the session's agent for exactly the kind of access it gets - `session`, or `full`
   for the user's hosted orchestrator - and adds it to every organization (`delegate.delegation`). It ends with this
   agent, unless the account's identity signed it.
4. It seals the handover to the session's key and signs it; the session's runner checks that signature under the same
   signer's key from its own verified log.

The session then claims its access by itself; `agents list` shows it. A repeat for a session that is an orchestrator
already, or whose handover is on the way, changes nothing.
"""

from __future__ import annotations

import secrets as random
import time
from typing import Any

from agent_platform import delegate
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import session_row
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import USER, OrgState

POLL_S, WAIT_S = 1.0, 60.0
SECRET_BYTES = 32
LABEL = {"name": "Session on DFX hardware", "host": "DFX"}
"""What the agent list calls it until the session's agent names itself: what it is, never an ID (ADR-073)."""
NEXT = "agent-platform agents list"


def _view(account: Account, method: str, session: str) -> dict[str, Any]:
    path = f"/v1/sessions/{segment(session)}/orchestrator"
    answer = account.call(method, path, {}) if method == "POST" else account.call(method, path)
    if answer.get("session_id") != session or not isinstance(answer.get("available"), bool):
        raise unverified("response_invalid")
    return answer


def _pairing(view: dict[str, Any]) -> dict[str, Any] | None:
    found = view.get("pairing")
    return found if isinstance(found, dict) else None


def _waited(account: Account, view: dict[str, Any], session: str) -> dict[str, Any]:
    """The view once the session's pairing is there (module docstring, step 1)."""
    until = time.monotonic() + WAIT_S
    while _pairing(view) is None:
        if view["available"] is not True:
            raise PlatformError("hub_refused", hub_error="orchestrator_unavailable", reason=view.get("reason"))
        if time.monotonic() >= until:
            raise PlatformError("pairing_timeout")
        time.sleep(POLL_S)
        view = _view(account, "GET", session)
    return view


def private_of(state: OrgState, user: str) -> bool:
    """The organization is the user's private one: founded with the user's key, the user its only active user."""
    own = state.principals.get(user)
    if not state.private or own is None or own.sig != state.founder:
        return False
    return all(p.kind != USER or not p.active or p.id == user for p in state.principals.values())


def checked(account: Account, view: dict[str, Any], session: str) -> tuple[str, dict[str, str]]:
    """The pairing's ID and keys, as the session's device signed them (module docstring, step 2)."""
    org = find_org(account, str(session_row(account, session)["session"]["wg_id"]))
    if not private_of(account.org_log(org).state, account.user_id):
        raise PlatformError("hub_refused", hub_error="orchestrator_unavailable", reason="not_private")
    found, platform = _pairing(view) or {}, account.platform()
    try:
        pairing_id = uuid_argument(str(found.get("pairing_id")))
        pub = agent_crypto.public_keys(found.get("pub"))
        fp = agent_crypto.fingerprint(b64u_decode(pub["kem"], 32), b64u_decode(pub["sig"], 32))
        since = platform.devices.get(str(view.get("device_id")))
        device = None if since is None else platform.certification(since)
        if device is None or device.decertified_seq is not None or found.get("fp") != fp:
            raise CryptoError("signature_invalid")
        signed = agent_crypto.orchestrator_key_text(fp, pairing_id, session)
        agent_crypto.verify_text(b64u_decode(device.sig, 32), found.get("device_sig"), signed)
    except (CryptoError, PlatformError):
        raise PlatformError("pairing_failed", reason="pairing_mismatch") from None
    return pairing_id, pub


def _access(account: Account, session: str) -> str:
    """The kind of access the hub gives the session's agent: full for the user's hosted orchestrator alone. The hub and
    every reader of the log refuse a certificate that names more than that."""
    hosted = account.call("GET", "/v1/me/orchestrator").get("orchestrator")
    newest = hosted.get("session") if isinstance(hosted, dict) else None
    named = newest.get("session_id") if isinstance(newest, dict) else None
    return agent_crypto.ACCESS_FULL if named == session else agent_crypto.ACCESS_SESSION


def make(account: Account, session: str) -> dict[str, Any]:
    """`session orchestrator` (module docstring)."""
    session = uuid_argument(session)
    if account.identity is None:
        account.confirming_chain()  # refused before the session draws keys for nothing
    root = account.platform_root
    if root is None:
        raise PlatformError("state_damaged")
    view = _waited(account, _view(account, "POST", session), session)
    found = _pairing(view) or {}
    if found.get("state") != "open":
        return {"session_id": session, "agent_id": found.get("pairing_id"), "changed": False, "next": NEXT}
    pairing_id, pub = checked(account, view, session)
    gen = account.call("GET", f"/v1/agent-pairings/{segment(pairing_id)}").get("gen")
    if type(gen) is not int or gen < 1:
        raise unverified("response_invalid")
    access, secret, user = _access(account, session), random.token_bytes(SECRET_BYTES), account.user_id
    fixed = {
        "pairing_id": pairing_id,
        "label_ct": agent_crypto.seal_label(account.user_kem_public(), pairing_id, user, LABEL),
        "claim_hash": b64u_encode(agent_crypto.claim_hash(agent_crypto.claim(secret, pairing_id, user))),
    }
    account.home.check_journal()  # before a step at the hub that cannot be undone (ADR-082 section 9.14)

    def send() -> dict[str, Any]:
        own = delegate.delegation(account, agent_id=pairing_id, pub=pub, gen=gen, secret=secret, access=access)
        return account.call("POST", "/v1/me/agents", {**fixed, **own})

    if delegate.submit(account, send).get("agent_id") != pairing_id:
        raise PlatformError("hub_refused", reason="response_invalid")
    ct = agent_crypto.seal_handover(b64u_decode(pub["kem"], 32), pairing_id, user, secret, root)
    sig = agent_crypto.sign_text(account.signer.sig, agent_crypto.orchestrator_handover_text(ct, pairing_id, session))
    account.call("POST", f"/v1/agent-pairings/{segment(pairing_id)}/orchestrator-handover", {"ct": ct, "sig": sig})
    return {
        "session_id": session,
        "agent_id": pairing_id,
        "confirmed_by": account.agent_id,
        "access": access,
        "changed": True,
        "next": NEXT,
    }


def _make(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return make(account, args.session)


def register(tree: Tree) -> None:
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "orchestrator",
        _make,
        "make a running session on DFX hardware one of your user's orchestrators",
        example="agent-platform session orchestrator --session <session_id>",
        words="orchestrator session hauptorchestrator machen verbinden approve make",
    )
    sub.add_argument("--session", required=True, help="the running main session, in the user's private organization")
