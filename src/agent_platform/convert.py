"""The conversion of an agent that still holds its user's identity into an agent with its own identity (ADR-082
sections 5 and 9.10), done before every command of such an account (`ensure`, from `Context.account`).

`GET /v1/agent/me` decides:

- `identity: "own"`: the hub converted the agent already (an earlier run stored it and was interrupted before it
  rewrote its state, or the hub answered after the tool stopped): the state takes the hub's `user_ct` and `gen`, after
  they open with this agent's key and `r` and the certificate verifies under the user's keys for this agent
  (`account.open_anchor`); the sealed identity is deleted from the state;
- `identity: "user"` with `migrate` (the user has a passkey): the conversion with the generation the hub names
  (`migrate_gen`). The certificate is signed with the identity the agent holds, the user's public keys are sealed to
  the agent under its own `r` (kept in the state as `converting` before it is sent, so a repeat after a crash sends
  the same `user_ct`, which the hub answers unchanged), every organization gets `agent_add{by: user}` with the wraps of
  every epoch held and the `CK` wraps (`delegate.delegation`), all in one `POST /v1/agent/identity`; then the state is
  rewritten as above. The certificate names the full access the agent has (ADR-4880, ADR-5003 section 6): until now it
  signs its person's acts on GitHub with the identity, afterwards with its own key, and the executor takes that only
  from an agent whose log names it (ADR-4749, group C); it may also connect others from then on without the person.
  Nobody else gains by it, because the identity that signs it can do all of that already. While a device of an
  organization does not read such a certificate (`OUTDATED`) the agent stays as it is, with everything it can do, and
  a later command converts it. Where the hub gives this agent no full access (`NO_FULL`), the certificate names no
  kind, as it did before, and the agent connects no other one;
- otherwise (the registering agent of an account of an agent alone): nothing.

The opened account is replaced by the converted one: from then on the agent signs as itself.
"""

from __future__ import annotations

from agent_platform import delegate, refusals
from agent_platform.account import OWN, Account, open_anchor, unverified
from agent_platform.errors import PlatformError
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError

CONVERTING = "converting"
OUTDATED = "peer_outdated"
"""The hub's refusal while a device of an organization reads no certificate that names a kind of access."""
NO_FULL = "signature_invalid"
"""The hub's refusal of a certificate that names full access for an agent it gives none."""


def _adopt(account: Account, user_ct: object, gen: object) -> Account:
    """Rewrite the state to the own identity (`user_ct`, `gen`) once they verify; the re-opened account."""
    state = {key: value for key, value in account.state.items() if key not in ("bundle_ct", CONVERTING)}
    state.update(user_ct=user_ct, gen=gen)
    try:
        anchor = open_anchor(account.agent, state)
    except (CryptoError, KeyError, TypeError, ValueError):
        raise unverified("identity_mismatch") from None
    if {"kem": anchor["kem"], "sig": anchor["sig"]} != account.user_pub:
        raise unverified("identity_mismatch")
    account.home.save(state)
    account.close()
    return Account.open(account.home, account.platform_root)


def _convert(account: Account, gen: int) -> Account:
    """The conversion with a certificate that names full access; the agent as it is while a device does not read that
    form, and a certificate of no kind where the hub gives the agent no full access (module docstring)."""
    try:
        return _send(account, gen, agent_crypto.ACCESS_FULL)
    except PlatformError as error:
        refused = error.fields.get("hub_error")
        if refused == OUTDATED:
            refusals.settled(error)  # the agent keeps the identity and with it every ability; a later command converts
            return account
        if refused != NO_FULL:
            raise
        refusals.again(error)
    return _send(account, gen, None)


def _send(account: Account, gen: int, access: str | None) -> Account:
    pending = account.state.get(CONVERTING)
    same = isinstance(pending, dict) and (pending.get("gen"), pending.get("access")) == (gen, access)
    kept = pending.get("user_ct") if isinstance(pending, dict) and same else None
    secret = b64u_decode(account.state["secret"], 32)
    pub = account.agent.public()

    def build(user_ct: str | None) -> delegate.Body:
        return delegate.delegation(
            account, agent_id=account.agent_id, pub=pub, gen=gen, secret=secret, user_ct=user_ct, access=access
        )

    first = build(kept)
    account.state[CONVERTING] = {"gen": gen, "user_ct": first["user_ct"], "access": access}
    account.home.save(account.state)

    built = [first]

    def send() -> delegate.Body:
        return account.call("POST", "/v1/agent/identity", built.pop() if built else build(first["user_ct"]))

    delegate.submit(account, send)
    return _adopt(account, first["user_ct"], gen)


def ensure(account: Account) -> Account:
    """The account converted if the hub asks for it (module docstring); a failure closes the account's client (its
    event loop and the loop's resolver threads) before it is passed on."""
    try:
        return _ensure(account)
    except BaseException:
        account.close()
        raise


def _ensure(account: Account) -> Account:
    if account.mode == OWN:
        return account
    me = account.call("GET", "/v1/agent/me")
    if me.get("identity") == OWN:
        return _adopt(account, me.get("user_ct"), me.get("gen"))
    gen = me.get("migrate_gen")
    if me.get("migrate") is not True or not isinstance(gen, int) or isinstance(gen, bool):
        return account
    return _convert(account, gen)
