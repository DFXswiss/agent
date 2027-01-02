"""The agent's own proof of an act its person proves with a passkey or a confirmation (ADR-4880, ADR-4749; at the hub
`agent_hub.agents.proof`).

A route that takes such a proof answers the agent's first request with the statement to sign: `{proof_id, act, agent,
challenge, content, expires, person, target}`. The tool signs it with the agent's own key and sends the request again
with `{proof_id, signature}`. It signs only what it asked for itself:

- `signed(account, asked, act=, target=, content=)`: the hub's statement must name exactly the act, the target and the
  content the command built from its own arguments (`content` is the object whose canonical JSON the hub hashed), this
  agent and its person; anything else is `hub_refused` `response_invalid` and nothing is signed. So a hub answer can
  never make the agent sign another act, another target or for another person.

The signature is made with the agent's key, never with the user's identity: the tool of an account that holds the
user's identity (`Account.identity`) is the person at the hub and is never asked for a proof.
"""

from __future__ import annotations

import hashlib
from typing import Any

from agent_platform.account import Account, unverified
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, canonical
from agent_runner.crypto.errors import CryptoError

FIELDS = frozenset({"proof_id", "act", "agent", "challenge", "content", "expires", "person", "target"})
"""The fields of the statement the hub answers (`agent_hub.agents.proof.issue`)."""


def signed(account: Account, asked: object, *, act: str, target: str, content: dict[str, Any]) -> dict[str, str]:
    """`{proof_id, signature}` for the statement `asked` (module docstring)."""
    if not isinstance(asked, dict) or set(asked) != FIELDS or not isinstance(asked["proof_id"], str):
        raise unverified("response_invalid")
    own = {
        "act": act,
        "agent": account.agent_id,
        "content": b64u_encode(hashlib.sha256(canonical(content)).digest()),
        "person": account.user_id,
        "target": target,
    }
    if any(asked[name] != value for name, value in own.items()):
        raise unverified("response_invalid")
    try:
        text = agent_crypto.act_text(
            act=act,
            agent_id=account.agent_id,
            challenge=b64u_decode(asked["challenge"]),
            content=b64u_decode(own["content"]),
            expires=asked["expires"],
            person=account.user_id,
            target=target,
        )
    except CryptoError:
        raise unverified("response_invalid") from None
    return {"proof_id": asked["proof_id"], "signature": agent_crypto.sign_text(account.agent.sig, text)}
