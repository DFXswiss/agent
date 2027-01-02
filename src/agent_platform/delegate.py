"""The delegation of the user's rights to an agent with its own identity (ADR-082 sections 2, 5, 7 and 9; twin of the
web client's confirmation).

Two kinds of accounts delegate. One that holds the user's identity (mode "user") signs as the user: the registering
agent of an account of an agent alone when it confirms a further agent (`agents confirm`, `alone.py`) and an agent
paired before ADR-082 when it converts itself (`convert.py`). An agent with full access and its own identity (mode
"own") signs with its own key when it confirms a further agent (ADR-5003): the certificate names it (`v: 4`, `via`), the
entry carries the `chain` to the user's signature, and the new agent ends with it. `delegation` builds what
`POST /v1/me/agents` (new form) and `POST /v1/agent/identity` carry:

- `cert`: the signature of the user, or of the confirming agent, over the certificate text of the agent's ID, keys and
  generation;
- `user_ct`: the user's public keys and the certificate sealed to the agent under the handover secret `r`;
- `batches`: per organization of `GET /v1/me` one append batch `agent_add` by the same signer with the wraps the batch
  builder makes (`batch.build_batch`): every epoch the user holds of every scope it reads, to the agent; the entry is
  added `alongside` (ADR-432): the user's other agents stay, none is replaced or revoked;
- `cred_wraps`: every epoch of the user's `CK` the account holds, wrapped to the agent.

`submit` sends the body; after `seq_conflict` (a log moved on meanwhile) the logs are read again and everything is
built once more (ADR-082 section 9.12), at most `ATTEMPTS` times.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_platform import refusals
from agent_platform.account import Account
from agent_platform.batch import build_batch, make_wrap
from agent_platform.errors import PlatformError
from agent_platform.membership import platform_for
from agent_platform.orgs import ATTEMPTS, crypto_refusal, now_text
from agent_runner.crypto import agent as agent_crypto
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.wraps import CRED, WrapSlot

Body = dict[str, Any]


def _orgs(account: Account) -> list[str]:
    listed = account.me().get("orgs", [])
    return sorted(str(item["org_id"]) for item in listed if isinstance(item, dict) and "org_id" in item)


def _batch(account: Account, org: str, add: dict[str, object]) -> Body:
    log = account.org_log(org)
    try:
        built = build_batch(
            log,
            org=org,
            author=account.actor,
            identity=account.signer,
            fields=[add],
            ts=now_text(),
            held=account.keys(org),
            platform=platform_for(account, log.state, []),
            held_only=True,
            agent_history=True,
        )
    except CryptoError as error:
        raise crypto_refusal(error) from None
    return {"org": org, "expected_seq": built.expected_seq, "entries": built.entries, "wraps": built.wraps}


def delegation(
    account: Account,
    *,
    agent_id: str,
    pub: dict[str, str],
    gen: int,
    user_ct: str | None = None,
    secret: bytes,
    access: str | None = agent_crypto.ACCESS_FULL,
) -> Body:
    """`{gen, cert, user_ct, batches, cred_wraps}` for the agent `agent_id` with the keys `pub` (module docstring);
    `user_ct` given keeps a sealed anchor made before (a repeat must send the same one). `access` is the kind of access
    the signature names (ADR-4880, ADR-5003): `session` for an agent made from a session. None, which only the user's
    identity may sign, names no kind (`convert`, while a device of an organization reads none)."""
    user = account.user_id
    proof: dict[str, object] = {}
    if account.identity is not None and access is None:
        cert = agent_crypto.sign_cert(account.identity.sig, agent_id, pub, user, gen)
    elif account.identity is not None:
        proof, named = {"access": access}, agent_crypto.CERT_VERSION_ACCESS
        cert = agent_crypto.sign_cert(account.identity.sig, agent_id, pub, user, gen, version=named, access=access)
    else:
        chained = agent_crypto.CERT_VERSION_CHAINED
        proof = {"access": access, "chain": account.confirming_chain()}
        cert = agent_crypto.sign_cert(
            account.agent.sig, agent_id, pub, user, gen, version=chained, access=access, via=account.agent_id
        )
    kem = b64u_decode(pub["kem"], 32)
    if user_ct is None:
        user_ct = agent_crypto.seal_user(kem, secret, agent_id, user, user_pub=account.user_pub, cert=cert)
    # ADR-432: the new agent joins the user's other agents, none is replaced
    add = {
        "type": "agent_add",
        "subject": agent_id,
        "user": user,
        "pub": pub,
        "gen": gen,
        "cert": cert,
        "alongside": True,
        **proof,
    }
    batches = [_batch(account, org, add) for org in _orgs(account)]
    cred = [
        make_wrap(account.signer, WrapSlot(CRED, user, epoch, agent_id), kem, key)
        for epoch, key in sorted(account.cred_keys().items())
    ]
    return {"gen": gen, "cert": cert, "user_ct": user_ct, "batches": batches, "cred_wraps": cred}


def submit(account: Account, send: Callable[[], Body]) -> Body:
    """`send()` again on freshly read logs after `seq_conflict` (module docstring)."""
    number = 1
    while True:
        try:
            return send()
        except PlatformError as error:
            if error.fields.get("hub_error") != "seq_conflict" or number == ATTEMPTS:
                raise
            refusals.again(error)
        for org in _orgs(account):
            account.forget(org)
        number += 1
