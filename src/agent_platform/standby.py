"""The recovery code an agent draws (ADR-5003 section 8, step A6): it opens a standby agent, never the identity.

The recovery code of a person opens their identity, which an agent with a key of its own does not hold. The code of such
an agent lets in an agent instead, and nobody has to be there for it, no browser and no passkey:

- `draw` (`recovery new`): the tool draws a code and derives from it alone everything an agent is: its ID, its keys and
  the secret of its handover (`derive`). It registers these keys as a pairing, confirms them with its own key like every
  agent it connects (`delegate.delegation`), and claims for it in the same request, as nobody runs that agent yet. The
  code is printed once and kept nowhere.
- `take` (`recover --hub`, when the hub knows no code of a person under it): the code gives the same keys again. The
  tool signs as that agent, checks the sealed anchor and the chain up to the user's signature as after every pairing,
  and stores it as the agent of this computer.

The standby agent is an agent like every other: the user sees it in the list of their agents and is told when it comes,
and revokes it there. It ends with the agent that drew the code, so a stolen key leaves no code behind.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_platform import delegate
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_platform.hub import segment
from agent_platform.pairing import Handover, Pairing
from agent_platform.state import Home
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import P, b64u_encode, require_bytes
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.kdf import CODE_BYTES, hkdf
from agent_runner.crypto.keys import Identity
from agent_runner.crypto.recovery import format_recovery_code, generate_recovery_code

LABEL_STANDBY = b"agent-standby\x00"
ID_MS = 1_798_761_600_000
"""The time in the ID of every standby agent (2027-01-01): the code names no time, so the ID tells none."""
ID_BYTES = 10
NAME = "Recovery code"
UNKNOWN = ("not_paired", "agent_revoked")
"""How the client names an agent the hub does not know, or not any more. The hub signs no answer for a key it never
knew: that one is `hub_refused` with `claimed` (`hub.HubClient`), and believing it here only ends the command."""


@dataclass(frozen=True)
class Standby:
    """What a code gives: the agent's ID and keys, and the secret its anchor is sealed under."""

    agent_id: str
    agent: Identity
    secret: bytes


def derive(code: bytes) -> Standby:
    """The standby agent of a code (HKDF with a label for each part, apart from every use of a person's code)."""
    require_bytes(code, CODE_BYTES, "recovery_code_length")

    def part(name: bytes, length: int = 32) -> bytes:
        return hkdf(code, P + LABEL_STANDBY + name, length=length)

    keys = Identity(
        X25519PrivateKey.from_private_bytes(part(b"kem")), Ed25519PrivateKey.from_private_bytes(part(b"sig"))
    )
    return Standby(uuid7(ID_MS, part(b"id", ID_BYTES)), keys, part(b"secret"))


def draw(account: Account) -> dict[str, Any]:
    """A new code and its standby agent, which this agent connects with its own key (module docstring)."""
    account.confirming_chain()  # refused before anything exists
    code = generate_recovery_code()
    made, user = derive(code), account.user_id
    pub = made.agent.public()
    opened = {"pairing_id": made.agent_id, "pub": pub, "pop": agent_crypto.sign_pop(made.agent, made.agent_id)}
    account.call("POST", "/v1/agent-pairings", opened)
    gen = account.call("GET", f"/v1/agent-pairings/{segment(made.agent_id)}").get("gen")
    if type(gen) is not int or gen < 1:
        raise unverified("response_invalid")
    label = {"name": NAME, "host": str(account.state["label"]["host"])}
    claim = agent_crypto.claim(made.secret, made.agent_id, user)
    fixed = {
        "pairing_id": made.agent_id,
        "label_ct": agent_crypto.seal_label(account.user_kem_public(), made.agent_id, user, label),
        "claim_hash": b64u_encode(agent_crypto.claim_hash(claim)),
        "claim": b64u_encode(claim),
    }
    account.home.check_journal()  # before a step at the hub that cannot be undone (ADR-082 section 9.14)

    def send() -> dict[str, Any]:
        own = delegate.delegation(account, agent_id=made.agent_id, pub=pub, gen=gen, secret=made.secret)
        return account.call("POST", "/v1/me/agents", {**fixed, **own})

    if delegate.submit(account, send).get("agent_id") != made.agent_id:
        raise unverified("response_invalid")
    return {
        "recovery_code": format_recovery_code(code),
        "standby_agent_id": made.agent_id,
        "confirmed_by": account.agent_id,
        "created": True,
        "secret_fields": ["recovery_code"],
    }


def take(  # noqa: PLR0917 - where the agent goes, whose hub it is, the code and how it is called here
    home: Home, origin: str, hub_key: dict[str, str], root: str, code: bytes, name: str, host: str, reason: str | None
) -> dict[str, Any]:
    """Store the standby agent of `code` as the agent of this computer; `invalid_argument` (`recovery_code_unknown`)
    when the hub knows none or it was revoked."""
    found = derive(code)
    pairing = Pairing(home, origin, name, host, reason=reason)
    pairing.agent, pairing.pairing_id = found.agent, found.agent_id
    pairing.hub_key, pairing.config_root = hub_key, root
    client = pairing.client()
    try:
        user = client.call("GET", "/v1/agent/me").get("user_id")
        if not is_uuid7(user):
            raise unverified("response_invalid")
        return pairing.complete(client, Handover(found.secret, root, str(user)))
    except PlatformError as error:
        if error.code in UNKNOWN or error.fields.get("claimed") == "key_unknown":
            raise PlatformError("invalid_argument", reason="recovery_code_unknown") from None
        raise
    finally:
        client.close()
