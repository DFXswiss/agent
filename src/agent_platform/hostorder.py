"""An order for the gate of the person's laptop, from the person's hosted orchestrator (ADR-5576).

The gate of the laptop bridge (`hostgate`) lives on the laptop, and the hub decides nothing of it. The person's hosted
orchestrator has its person's rights, so it sets that gate too - with an order it signs with its own key and the
laptop verifies itself:

- `send` (in the orchestrator's session: `host confirm`, `host allow`, `host revoke`): builds the order, signs it as
  the agent's own act (`agent_runner.crypto.agent.act_text`, act `host_gate`, the order's ID as the target, the
  SHA-256 of the order as the content, an end `LIFE` from now) and hands it to the hub (`PUT /v1/me/host` with
  `gate`). The hub checks the agent inside the transaction, records the act with agent and person, tells the person and
  holds the order in memory for the laptop's next poll; it never opens the laptop itself.
- `receive` (on the laptop, with every answer of a poll): judges the agents the gate's entries and the orders name
  (`agents`: active at the hub **and** holding the person's own certificate for full access, which the laptop verifies
  with the person's key it holds), removes exactly the entries of an agent that is no longer among them, and applies
  each order that verifies: signed by such an agent, for this person, not ended, and not seen before
  (`hostgate.first_hand_over`). An order that does not verify changes nothing.

What an order sets is bounded on the laptop, whatever the order says: an agent's `confirm off` ends after
`hostgate.MAX_PERMISSION_MINUTES` at the latest, a standing permission likewise, and every entry names its agent. The
person's own `confirm off` has no end and is not touched. With the person's setting `local_only` (`host local on`) no
order is taken at all.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from agent_platform import hostgate
from agent_platform.account import Account, unverified
from agent_platform.errors import PlatformError
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7

ACT = "host_gate"
LIFE = timedelta(minutes=15)
"""How long an order may be applied after it was signed."""
SKEW = timedelta(minutes=5)
ACTIONS = ("confirm", "allow", "revoke")
MAX_ORDERS = 16
"""Orders taken from one answer of a poll."""


def _text(order: Mapping[str, Any], challenge: bytes, expires: str) -> bytes:
    content = hashlib.sha256(canonical(dict(order))).digest()
    return agent_crypto.act_text(
        act=ACT,
        agent_id=order["agent"],
        challenge=challenge,
        content=content,
        expires=expires,
        person=order["user"],
        target=order["id"],
    )


def build(account: Account, fields: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """The signed order `{order, challenge, expires, sig}` of this agent for its person's laptop."""
    order = {"id": uuid7(), "user": account.user_id, "agent": account.agent_id, **fields}
    challenge, expires = os.urandom(agent_crypto.CHALLENGE_BYTES), format_time(now + LIFE)
    sig = agent_crypto.sign_text(account.agent.sig, _text(order, challenge, expires))
    return {"order": order, "challenge": b64u_encode(challenge), "expires": expires, "sig": sig}


def send(account: Account, fields: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """Hand an order to the hub for the laptop's next poll; `{sent, order, expires, online}` (`online`: the hub's view
    of the bridge, so the agent knows whether a laptop polls)."""
    message = build(account, fields, now)
    view = account.call("PUT", "/v1/me/host", {"gate": message})
    if not isinstance(view.get("online"), bool):
        raise unverified("response_invalid")
    return {"sent": True, "order": message["order"], "expires": message["expires"], "online": view["online"]}


def agents(account: Account) -> dict[str, bytes]:
    """The person's agents that may set this gate, with their signing keys: active at the hub, and the laptop itself
    verifies the person's certificate that names the agent, its keys and full access. The hub can take an agent out of
    this list; it cannot put one in."""
    try:
        user_sig = b64u_decode(account.user_pub["sig"], agent_crypto.RAW_KEY_BYTES)
    except (CryptoError, KeyError, TypeError):
        return {}
    listed = account.call("GET", "/v1/me/agents").get("agents")
    found: dict[str, bytes] = {}
    for row in listed if isinstance(listed, list) else []:
        if not isinstance(row, dict) or row.get("state") != "active" or not is_uuid7(row.get("agent_id")):
            continue
        try:
            access = agent_crypto.cert_access(
                user_sig,
                row.get("cert"),
                agent_id=row["agent_id"],
                pub=row.get("pub"),
                user_id=account.user_id,
                gen=row.get("gen"),
            )
            if access == agent_crypto.ACCESS_FULL:
                found[row["agent_id"]] = b64u_decode(row["pub"]["sig"], agent_crypto.RAW_KEY_BYTES)
        except (CryptoError, KeyError, TypeError):
            continue
    return found


def verified(message: object, keys: Mapping[str, bytes], user: str, now: datetime) -> dict[str, Any] | None:
    """The order of `message` when an agent of `keys` signed it for `user` and it has not ended; None otherwise."""
    if not isinstance(message, dict) or not isinstance(message.get("order"), dict):
        return None
    order = message["order"]
    try:
        if order.get("user") != user or order.get("agent") not in keys or not is_uuid7(order.get("id")):
            return None
        expires = parse_time(message.get("expires"))
        if not now - SKEW <= expires <= now + LIFE + SKEW:
            return None
        challenge = b64u_decode(message.get("challenge"), agent_crypto.CHALLENGE_BYTES)
        text = _text(order, challenge, message["expires"])
        agent_crypto.verify_text(keys[order["agent"]], message.get("sig"), text)
    except (CryptoError, KeyError, TypeError, ValueError):
        return None
    return dict(order)


def apply(account: Account, order: Mapping[str, Any], now: datetime) -> bool:
    """Set what a verified order names, within the laptop's own bounds; False for an order that names nothing valid."""
    home, agent, action = account.home, str(order["agent"]), order.get("action")
    minutes = order.get("minutes", hostgate.MAX_PERMISSION_MINUTES)
    task = order.get("task")
    try:
        if type(minutes) is not int:
            return False
        if action == "confirm" and order.get("state") in {"on", "off"}:
            hostgate.agent_confirm(home, agent, order["state"] == "off", minutes, now)
        elif action == "allow" and is_uuid7(task):
            hostgate.permit(home, str(task), str(order.get("category")), minutes, now, agent)
        elif action == "revoke" and (task is None or is_uuid7(task)):
            hostgate.revoke(home, None if task is None else str(task))
        else:
            return False
    except PlatformError as error:
        if error.code != "invalid_argument":
            raise
        return False
    return True


def receive(account: Account, found: Mapping[str, Any], now: datetime) -> frozenset[str] | None:
    """With one answer of a poll (module docstring): the agents whose entries count from now on, or None when the gate
    names no agent and no order came (nothing was asked). Entries of agents that are no longer among them are removed;
    a hub that cannot be asked removes nothing and lets no entry of an agent count (an empty set)."""
    home = account.home
    settings = hostgate.load(home)
    orders = found.get("gate")
    orders = orders[:MAX_ORDERS] if isinstance(orders, list) else []
    named = hostgate.agents_named(settings)
    if not named and not orders:
        return None
    named -= {account.agent_id}  # this computer's own agent set its entries here, as its person
    if not named and not orders:
        return frozenset({account.agent_id})
    try:
        keys = agents(account)
    except PlatformError:
        return frozenset({account.agent_id})
    hostgate.reset_agents(home, named - set(keys))
    if not settings.local_only:
        for message in orders:
            order = verified(message, keys, account.user_id, now)
            # an order handed over again is applied once; only a verified one is recorded
            if order is not None and hostgate.first_hand_over(home, str(order["id"]), now):
                with contextlib.suppress(PlatformError):
                    apply(account, order, now)
    return frozenset({account.agent_id, *keys})
