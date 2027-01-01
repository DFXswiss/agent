"""Copied from src/agent_hub/agents/vectors.py.

Test vectors of the delegated agent access (11-agent-access.md section 3): `contracts/vectors/agent.json`.

Fingerprint, proof of possession, the handover secret with its bundle key, claim and claim hash, the identity sealed
to the agent and the label sealed to the user, and for a pairing from another computer (ADR-067) the agent code, the
handover sealed to the agent, the return code and the typed forms of a code, and for an account of an agent alone
(rule E-27, KOR-62) the registration and recovery texts with their signatures, and for the agent's own identity
(ADR-082) the delegation certificate and the user's anchor sealed to the agent, and for the main orchestrator on
platform hardware the device's signature over the session's keys and the owner's signature over the sealed handover,
and the statement an agent with full access signs for an act with the renewal of that access by its user (ADR-4880),
all with fixed keys, nonces and HPKE ephemeral keys. Negative vectors name an operation of `OPS` (this module), its
arguments and the expected error code; the generator refuses a vector whose code differs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_runner.crypto import aead, agent, hpke, invite, keys
from agent_runner.crypto.bundle import bundle_plaintext
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.vectors import ACTORS, Section, fixed, fixed_id, identity

Json = dict[str, Any]
AGENT_ID = fixed_id("agent/one")
OTHER_AGENT = fixed_id("agent/two")
ORIGIN = "https://agent.example"
OTHER_INVITE = "AAAAAAAAAAAAAAAAAAAAAA"
SIG = "signature_invalid"


def _b(value: object) -> bytes:
    return b64u_decode(value)


def _open_identity(a: Json) -> object:
    kem = keys.x25519_private(_b(a["agent_kem_sk"]))
    return agent.open_identity(kem, _b(a["secret"]), a["agent_id"], a["user_id"], a["sealed"])


OPS: dict[str, Callable[[Json], object]] = {
    "verify_pop": lambda a: agent.verify_pop(a["pairing_id"], _b(a["kem"]), _b(a["sig"]), a["pop"]),
    "open_identity": _open_identity,
    "open_label": lambda a: agent.open_label(
        keys.x25519_private(_b(a["user_kem_sk"])), a["agent_id"], a["user_id"], a["sealed"]
    ),
    "claim": lambda a: agent.claim(_b(a["secret"]), a["agent_id"], a["user_id"]),
    "check_label": lambda a: agent.check_label(a["label"]),
    "agent_code": lambda a: agent.agent_code(a["pairing_id"], a["fp"], _b(a["nonce"]), a["origin"]),
    "parse_code": lambda a: agent.parse_code(a["text"], a["length"]),
    "open_handover": lambda a: agent.open_handover(
        keys.x25519_private(_b(a["agent_kem_sk"])), a["agent_id"], a["user_id"], a["sealed"]
    ),
}


def _account_text(a: Json) -> bytes:
    return agent.account_text(
        agent_id=a["agent_id"],
        agent_kem=_b(a["agent_pub"]["kem"]),
        agent_sig=_b(a["agent_pub"]["sig"]),
        invite_id=a["invite_id"],
        method=a["method"],
        user_id=a["user_id"],
        user_kem=_b(a["pub"]["kem"]),
        user_sig=_b(a["pub"]["sig"]),
    )


def _recover_text(a: Json) -> bytes:
    return agent.recover_text(
        agent_id=a["agent_id"],
        agent_kem=_b(a["agent_pub"]["kem"]),
        agent_sig=_b(a["agent_pub"]["sig"]),
        challenge=_b(a["challenge"]),
        method=a["method"],
        user_id=a["user_id"],
    )


def _open_user(a: Json) -> object:
    kem = keys.x25519_private(_b(a["agent_kem_sk"]))
    return agent.open_user(kem, _b(a["secret"]), a["agent_id"], a["user_id"], a["sealed"])


OPS["open_user"] = _open_user
OPS["verify_cert"] = lambda a: agent.verify_cert(
    _b(a["signer"]),
    a["cert"],
    agent_id=a["agent_id"],
    pub=a["pub"],
    user_id=a["user_id"],
    gen=a["gen"],
    versions=tuple(a.get("versions", agent.CERT_VERSIONS)),
)
OPS["cert_access"] = lambda a: agent.cert_access(
    _b(a["signer"]), a["cert"], agent_id=a["agent_id"], pub=a["pub"], user_id=a["user_id"], gen=a["gen"]
)
OPS["chained_access"] = lambda a: agent.chained_access(
    _b(a["signer"]),
    a["cert"],
    a["chain"],
    agent_id=a["agent_id"],
    pub=a["pub"],
    user_id=a["user_id"],
    gen=a["gen"],
    stated=a.get("stated", False),
)
OPS["verify_account"] = lambda a: agent.verify_text(_b(a["signer"]), a["signature"], _account_text(a))
OPS["verify_recover"] = lambda a: agent.verify_text(_b(a["signer"]), a["signature"], _recover_text(a))
OPS["verify_orchestrator_key"] = lambda a: agent.verify_text(
    _b(a["signer"]), a["signature"], agent.orchestrator_key_text(a["fp"], a["pairing_id"], a["session_id"])
)
OPS["verify_orchestrator_handover"] = lambda a: agent.verify_text(
    _b(a["signer"]), a["signature"], agent.orchestrator_handover_text(a["ct"], a["pairing_id"], a["session_id"])
)


def _act_text(a: Json) -> bytes:
    return agent.act_text(
        act=a["act"],
        agent_id=a["agent_id"],
        challenge=_b(a["challenge"]),
        content=_b(a["content"]),
        expires=a["expires"],
        person=a["person"],
        target=a["target"],
    )


OPS["verify_act"] = lambda a: agent.verify_text(_b(a["signer"]), a["signature"], _act_text(a))


def negative(name: str, op: str, args: Json, error: str) -> Json:
    """A negative vector; `op(args)` must fail with exactly `error`."""
    try:
        OPS[op](args)
    except CryptoError as refused:
        if refused.code == error:
            return {"name": name, "op": op, "args": args, "error": error}
        raise RuntimeError(f"vector {name}: {refused.code} instead of {error}") from None
    raise RuntimeError(f"vector {name}: no error instead of {error}")


def build_remote(bot: keys.Identity, user: str, secret: bytes) -> tuple[Json, list[Json]]:
    """The remote section (ADR-067) and its negative vectors."""
    fp = agent.fingerprint(bot.kem_public(), bot.sig_public())
    nonce = fixed("agent-remote-nonce", agent.NONCE_BYTES)
    code = agent.agent_code(AGENT_ID, fp, nonce, ORIGIN)
    root_key = b64u_encode(fixed("agent-root-key"))
    info = agent.handover_info(AGENT_ID, user)
    sealed = agent.seal_handover(
        bot.kem_public(), AGENT_ID, user, secret, root_key, ephemeral=keys.x25519_private(fixed("agent-handover-eph"))
    )
    back = agent.return_code(secret, AGENT_ID, user)
    spaced = keys.x25519_private(fixed("agent-handover-eph-2"))
    loose = f'{{"k": "{root_key}", "r": "{b64u_encode(secret)}"}}'.encode()
    not_canonical = b64u_encode(hpke.seal(bot.kem_public(), info, loose, spaced))
    typed = [
        agent.format_code(code).lower(),
        f" {code[:3]} {code[3:7]}-{code[7:]} ",
        agent.format_code(back),
        "o0 iL1-abcde",
    ]
    opened = {"agent_kem_sk": b64u_encode(fixed("agent/kem")), "agent_id": AGENT_ID, "user_id": user, "sealed": sealed}
    code_args = {"pairing_id": AGENT_ID, "fp": fp, "nonce": b64u_encode(nonce), "origin": ORIGIN}
    remote = {
        "origin": ORIGIN,
        "nonce": b64u_encode(nonce),
        "code_input": b64u_encode(agent.code_input(AGENT_ID, fp, nonce, ORIGIN)),
        "agent_code": code,
        "agent_code_shown": agent.format_code(code),
        "handover": {
            "info": b64u_encode(info),
            "root_key": root_key,
            "plaintext": agent.handover_plaintext(secret, root_key).decode(),
            "ephemeral_sk": b64u_encode(fixed("agent-handover-eph")),
            "sealed": sealed,
        },
        "return_info": b64u_encode(agent.return_info(AGENT_ID, user)),
        "return_code": back,
        "return_code_shown": agent.format_code(back),
        "typed": [
            {"text": text, "length": length, "code": agent.parse_code(text, length)}
            for text, length in zip(typed, (10, 10, 8, 10), strict=True)
        ],
    }
    invalid = [
        negative(
            "code_nonce_short", "agent_code", {**code_args, "nonce": b64u_encode(fixed("n", 8))}, "header_invalid"
        ),
        negative("code_u", "parse_code", {"text": "ABCDE-FGHJU", "length": 10}, "header_invalid"),
        negative("code_short", "parse_code", {"text": "ABCD-EFGH", "length": 10}, "header_invalid"),
        negative("code_long", "parse_code", {"text": "ABCDE-FGHJK", "length": 8}, "header_invalid"),
        negative("code_symbol", "parse_code", {"text": "ABCD_EFGH", "length": 8}, "header_invalid"),
        negative("code_not_text", "parse_code", {"text": 12345678, "length": 8}, "header_invalid"),
        negative("handover_other_agent", "open_handover", {**opened, "agent_id": OTHER_AGENT}, "decrypt_failed"),
        negative("handover_other_user", "open_handover", {**opened, "user_id": ACTORS["bob"]}, "decrypt_failed"),
        negative(
            "handover_other_key",
            "open_handover",
            {**opened, "agent_kem_sk": b64u_encode(fixed("alice/kem"))},
            "decrypt_failed",
        ),
        negative("handover_not_canonical", "open_handover", {**opened, "sealed": not_canonical}, "header_invalid"),
    ]
    return remote, invalid


def build_own_account(bot: keys.Identity, alice: keys.Identity, user: str) -> tuple[Json, list[Json]]:
    """The section of an account of an agent alone (KOR-62) and its negative vectors."""
    code = fixed("agent-account-invite", 16)
    secrets = invite.invite_secrets(code)
    method = agent.METHOD_AGENT_SIGNATURE
    agent_pub, pub = bot.public(), alice.public()
    account = {"agent_id": AGENT_ID, "agent_pub": agent_pub, "invite_id": secrets.invite_id, "method": method}
    account |= {"user_id": user, "pub": pub}
    text = _account_text(account)
    inv_sig = agent.sign_text(secrets.signing, text)
    id_sig = agent.sign_text(alice.sig, text)
    agent_sig = agent.sign_text(bot.sig, text)
    challenge = fixed("agent-recover-challenge")
    recover = {"agent_id": AGENT_ID, "agent_pub": agent_pub, "challenge": b64u_encode(challenge), "method": method}
    recover |= {"user_id": user}
    recover_text = _recover_text(recover)
    recover_id = agent.sign_text(alice.sig, recover_text)
    recover_agent = agent.sign_text(bot.sig, recover_text)
    section = {
        "methods": list(agent.PROOF_METHODS),
        "account": {
            **account,
            "invite_code": b64u_encode(code),
            "pk_inv": secrets.pk_inv,
            "text": b64u_encode(text),
            "inv_sig": inv_sig,
            "id_sig": id_sig,
            "agent_sig": agent_sig,
        },
        "recover": {**recover, "text": b64u_encode(recover_text), "id_sig": recover_id, "agent_sig": recover_agent},
    }
    signed = {**account, "signer": pub["sig"], "signature": id_sig}
    recovered = {**recover, "signer": pub["sig"], "signature": recover_id}
    invalid = [
        negative("account_other_user", "verify_account", {**signed, "user_id": ACTORS["bob"]}, "signature_invalid"),
        negative("account_other_agent", "verify_account", {**signed, "agent_id": OTHER_AGENT}, "signature_invalid"),
        negative(
            "account_agent_sig_as_identity",
            "verify_account",
            {**signed, "signature": agent_sig},
            "signature_invalid",
        ),
        negative(
            "account_inv_sig_other_invite",
            "verify_account",
            {**signed, "signer": secrets.pk_inv, "signature": inv_sig, "invite_id": OTHER_INVITE},
            "signature_invalid",
        ),
        negative("account_unknown_method", "verify_account", {**signed, "method": "webauthn"}, "header_invalid"),
        negative(
            "recover_other_challenge",
            "verify_recover",
            {**recovered, "challenge": b64u_encode(fixed("agent-recover-other"))},
            "signature_invalid",
        ),
        negative("recover_other_agent", "verify_recover", {**recovered, "agent_id": OTHER_AGENT}, "signature_invalid"),
        negative(
            "recover_short_challenge",
            "verify_recover",
            {**recovered, "challenge": b64u_encode(fixed("c", 16))},
            "header_invalid",
        ),
        negative("recover_unknown_method", "verify_recover", {**recovered, "method": ""}, "header_invalid"),
    ]
    return section, invalid


def build_chain(bot: keys.Identity, alice: keys.Identity, user: str) -> tuple[Json, list[Json]]:
    """An agent that another agent with full access confirmed (ADR-5003): alice confirmed the first of two agents, the
    first the second, and the second signs for `bot`; and the negatives, each a way to come by more than that."""
    first, second = (identity(f"chain-{n}") for n in (1, 2))
    ids = [f"01a1ee56-5e00-7{n}42-9e24-f87629ad2977" for n in (8, 9)]
    named, by_agent = agent.CERT_VERSION_ACCESS, agent.CERT_VERSION_CHAINED

    def link(at: int, signer: keys.Identity, holder: keys.Identity, **form: object) -> Json:
        cert = agent.sign_cert(signer.sig, ids[at], holder.public(), user, at + 2, **form)  # type: ignore[arg-type]
        return {"cert": cert, "gen": at + 2, "id": ids[at], "pub": holder.public()}

    chain = [
        link(0, alice, first, version=named, access="full"),
        link(1, first, second, version=by_agent, access="full", via=ids[0]),
    ]

    def text(access: str, via: str = ids[1]) -> bytes:
        return agent.cert_text(AGENT_ID, bot.public(), user, 4, by_agent, access, via)

    def signed(access: str, via: str = ids[1], by: keys.Identity = second) -> str:
        return agent.sign_text(by.sig, text(access, via))

    good: Json = {"signer": alice.public()["sig"], "cert": signed("full"), "chain": chain, "agent_id": AGENT_ID}
    good |= {"pub": bot.public(), "user_id": user, "gen": 4}
    unnamed = [link(0, alice, first), chain[1]]
    section = {
        "chain": chain,
        "certs": [
            {"access": access, "text": b64u_encode(text(access)), "cert": signed(access), "v": by_agent}
            for access in agent.ACCESS
        ],
        "args": good,
        "stated": {**good, "chain": unnamed, "stated": True},
    }

    def bad(name: str, error: str = SIG, **changed: object) -> Json:
        return negative(f"chain_{name}", "chained_access", {**good, **changed}, error)

    weak = link(1, first, second, version=by_agent, access="session", via=ids[0])
    invalid = [
        bad("without_chain", chain=None),
        bad("first_names_no_kind", chain=unnamed),
        bad("first_of_a_session", chain=[link(0, alice, first, version=named, access="session"), chain[1]]),
        bad(
            "first_of_a_session_stated",
            chain=[link(0, alice, first, version=named, access="session"), chain[1]],
            stated=True,
        ),
        bad("first_signed_by_an_agent", chain=[link(0, second, first, version=named, access="full"), chain[1]]),
        bad("link_of_a_session", chain=[chain[0], weak]),
        bad("link_left_out", chain=chain[:1]),
        bad("links_swapped", chain=chain[::-1]),
        bad("other_user", user_id=ACTORS["bob"]),
        bad("other_user_key", signer=identity("bob").public()["sig"]),
        bad("other_agent", agent_id=OTHER_AGENT),
        bad("other_generation", gen=5),
        bad("other_keys", pub=identity("bob").public()),
        bad("names_another_signer", cert=signed("full", via=ids[0])),
        bad("signed_by_an_earlier_agent", cert=signed("full", by=first)),
        bad("signed_by_itself", cert=signed("full", by=bot)),
        bad("signed_by_the_user", cert=signed("full", by=alice)),
        bad("empty", "header_invalid", chain=[]),
        bad("too_long", "header_invalid", chain=chain * 5),
        bad("twice", "header_invalid", chain=[chain[0], chain[0]]),
        bad("holds_the_agent", "header_invalid", chain=[chain[0], {**chain[1], "id": AGENT_ID}]),
        bad("further_field", "header_invalid", chain=[{**chain[0], "x": "y"}, chain[1]]),
        bad("no_list", "header_invalid", chain={}),
    ]
    return section, invalid


def build_own_identity(bot: keys.Identity, alice: keys.Identity, user: str, secret: bytes) -> tuple[Json, list[Json]]:
    """The agent's own identity (ADR-082): the delegation certificate and the user's anchor, and their negatives."""
    gen = 1
    text = agent.cert_text(AGENT_ID, bot.public(), user, gen)
    cert = agent.sign_cert(alice.sig, AGENT_ID, bot.public(), user, gen)
    replacing = agent.CERT_VERSION_REPLACING
    old_text = agent.cert_text(AGENT_ID, bot.public(), user, gen, replacing)
    old_cert = agent.sign_cert(alice.sig, AGENT_ID, bot.public(), user, gen, version=replacing)
    version = agent.CERT_VERSION_ACCESS
    kinds = {
        access: (
            agent.cert_text(AGENT_ID, bot.public(), user, gen, version, access),
            agent.sign_cert(alice.sig, AGENT_ID, bot.public(), user, gen, version=version, access=access),
        )
        for access in agent.ACCESS
    }
    nonce, ephemeral = fixed("agent-user-nonce", 12), fixed("agent-user-eph")
    sealed = agent.seal_user(
        bot.kem_public(),
        secret,
        AGENT_ID,
        user,
        user_pub=alice.public(),
        cert=cert,
        nonce=nonce,
        ephemeral=keys.x25519_private(ephemeral),
    )
    info = agent.user_info(AGENT_ID, user)
    key = agent.bundle_key(secret, AGENT_ID, user)

    def resealed(plaintext: bytes, label: str) -> str:
        inner = aead.seal_blob(key, plaintext, info, fixed(f"agent-user-nonce/{label}", 12))
        return b64u_encode(hpke.seal(bot.kem_public(), info, inner, keys.x25519_private(fixed(f"agent-user/{label}"))))

    pub = alice.public()
    loose = f'{{"cert": "{cert}", "kem": "{pub["kem"]}", "sig": "{pub["sig"]}"}}'.encode()
    extra = f'{{"cert":"{cert}","kem":"{pub["kem"]}","name":"x","sig":"{pub["sig"]}"}}'.encode()
    certified: Json = {"signer": pub["sig"], "cert": cert, "agent_id": AGENT_ID, "pub": bot.public()}
    certified |= {"user_id": user, "gen": gen}
    opened = {
        "agent_kem_sk": b64u_encode(fixed("agent/kem")),
        "secret": b64u_encode(secret),
        "agent_id": AGENT_ID,
        "user_id": user,
        "sealed": sealed,
    }
    other = identity("bob").public()
    section = {
        "cert": {"agent_id": AGENT_ID, "user_id": user, "gen": gen, "pub": bot.public(), "text": b64u_encode(text)}
        | {"cert": cert, "v": agent.CERT_VERSION},
        # ADR-432: the form of ADR-082, still verified (in a log only where its entry permits it)
        "cert_replacing": {"text": b64u_encode(old_text), "cert": old_cert, "v": replacing},
        # ADR-4880: the form that names the kind of access, one per kind
        "cert_access": [
            {"access": access, "text": b64u_encode(named_text), "cert": named, "v": agent.CERT_VERSION_ACCESS}
            for access, (named_text, named) in kinds.items()
        ],
        "user_anchor": {
            "info": b64u_encode(info),
            "plaintext": agent.user_plaintext(pub, cert).decode(),
            "nonce": b64u_encode(nonce),
            "ephemeral_sk": b64u_encode(ephemeral),
            "sealed": sealed,
        },
    }
    invalid = [
        negative("cert_other_gen", "verify_cert", {**certified, "gen": 2}, "signature_invalid"),
        negative("cert_other_pub", "verify_cert", {**certified, "pub": other}, "signature_invalid"),
        negative("cert_other_user", "verify_cert", {**certified, "user_id": ACTORS["bob"]}, "signature_invalid"),
        negative("cert_other_agent", "verify_cert", {**certified, "agent_id": OTHER_AGENT}, "signature_invalid"),
        negative("cert_by_agent_key", "verify_cert", {**certified, "signer": bot.public()["sig"]}, "signature_invalid"),
        negative("cert_gen_zero", "verify_cert", {**certified, "gen": 0}, "header_invalid"),
        negative("cert_pub_extra_key", "verify_cert", {**certified, "pub": {**other, "x": "y"}}, "header_invalid"),
        negative(
            "cert_replacing_as_current",
            "verify_cert",
            {**certified, "cert": old_cert, "versions": [agent.CERT_VERSION]},
            "signature_invalid",
        ),
        negative(
            "cert_current_as_replacing", "verify_cert", {**certified, "versions": [replacing]}, "signature_invalid"
        ),
        negative("cert_unknown_version", "verify_cert", {**certified, "versions": [3]}, "header_invalid"),
        # a form that names a kind never passes for one that names none, and nobody but the user signs a kind
        negative("cert_access_as_plain", "verify_cert", {**certified, "cert": kinds["full"][1]}, SIG),
        negative(
            "cert_access_other_agent",
            "cert_access",
            {**certified, "cert": kinds["full"][1], "agent_id": OTHER_AGENT},
            SIG,
        ),
        negative(
            "cert_access_by_agent_key",
            "cert_access",
            {**certified, "cert": kinds["full"][1], "signer": bot.public()["sig"]},
            SIG,
        ),
        negative(
            "user_anchor_without_secret",
            "open_user",
            {**opened, "secret": b64u_encode(fixed("agent-other-secret"))},
            "decrypt_failed",
        ),
        negative("user_anchor_other_agent", "open_user", {**opened, "agent_id": OTHER_AGENT}, "decrypt_failed"),
        negative("user_anchor_other_user", "open_user", {**opened, "user_id": ACTORS["bob"]}, "decrypt_failed"),
        negative(
            "user_anchor_not_canonical", "open_user", {**opened, "sealed": resealed(loose, "loose")}, "header_invalid"
        ),
        negative(
            "user_anchor_extra_key", "open_user", {**opened, "sealed": resealed(extra, "extra")}, "header_invalid"
        ),
    ]
    return section, invalid


def build_orchestrator(bot: keys.Identity, alice: keys.Identity, sealed: str) -> tuple[Json, list[Json]]:
    """The main orchestrator on platform hardware (ADR-082 sections 6 and 9.8): the executing device signs the
    fingerprint of the session's keys, the task owner signs the handover sealed to them; and their negatives."""
    device = identity("device")
    session = fixed_id("session/orchestrator")
    fp = agent.fingerprint(bot.kem_public(), bot.sig_public())
    key_text = agent.orchestrator_key_text(fp, AGENT_ID, session)
    handover_text = agent.orchestrator_handover_text(sealed, AGENT_ID, session)
    key: Json = {"signer": device.public()["sig"], "fp": fp, "pairing_id": AGENT_ID, "session_id": session}
    key["signature"] = agent.sign_text(device.sig, key_text)
    handover: Json = {"signer": alice.public()["sig"], "ct": sealed, "pairing_id": AGENT_ID, "session_id": session}
    handover["signature"] = agent.sign_text(alice.sig, handover_text)
    other_fp = agent.fingerprint(alice.kem_public(), alice.sig_public())
    section = {
        "device": {"id": ACTORS["device"], **device.public()},
        "session_id": session,
        "key": {**key, "text": b64u_encode(key_text)},
        "handover": {**handover, "text": b64u_encode(handover_text)},
    }
    invalid = [
        negative("orchestrator_key_other_session", "verify_orchestrator_key", {**key, "session_id": AGENT_ID}, SIG),
        negative("orchestrator_key_other_fp", "verify_orchestrator_key", {**key, "fp": other_fp}, SIG),
        negative("orchestrator_key_other_pairing", "verify_orchestrator_key", {**key, "pairing_id": OTHER_AGENT}, SIG),
        negative("orchestrator_key_by_user", "verify_orchestrator_key", {**key, "signer": alice.public()["sig"]}, SIG),
        negative("orchestrator_key_fp_short", "verify_orchestrator_key", {**key, "fp": fp[:20]}, "header_invalid"),
        negative(
            "orchestrator_handover_other_session",
            "verify_orchestrator_handover",
            {**handover, "session_id": AGENT_ID},
            SIG,
        ),
        negative(
            "orchestrator_handover_other_ct",
            "verify_orchestrator_handover",
            {**handover, "ct": b64u_encode(fixed("other-ct", 64))},
            SIG,
        ),
        negative(
            "orchestrator_handover_by_device",
            "verify_orchestrator_handover",
            {**handover, "signer": device.public()["sig"]},
            SIG,
        ),
        negative(
            "orchestrator_handover_bad_id",
            "verify_orchestrator_handover",
            {**handover, "pairing_id": "x"},
            "header_invalid",
        ),
    ]
    return section, invalid


def build_act(bot: keys.Identity, alice: keys.Identity, user: str) -> tuple[Json, list[Json]]:
    """The statement an agent with full access signs with its own key for an act (ADR-4880), and its negatives: it
    holds for exactly one act, target, content, person, agent, challenge and end."""
    act: Json = {
        "act": "example_act",
        "agent_id": AGENT_ID,
        "challenge": b64u_encode(fixed("agent-act-challenge")),
        "content": b64u_encode(fixed("agent-act-content")),
        "expires": "2026-12-31T12:05:00.000Z",
        "person": user,
        "target": "example/target:1",
    }
    text = _act_text(act)
    signed = {**act, "signer": bot.public()["sig"], "signature": agent.sign_text(bot.sig, text)}
    other = b64u_encode(fixed("agent-act-other"))
    changes: list[tuple[str, Json, str]] = [
        ("other_act", {"act": "another_act"}, SIG),
        ("other_target", {"target": "example/target:2"}, SIG),
        ("other_content", {"content": other}, SIG),
        ("other_challenge", {"challenge": other}, SIG),
        ("later_end", {"expires": "2026-12-31T12:06:00.000Z"}, SIG),
        ("other_person", {"person": ACTORS["bob"]}, SIG),
        ("other_agent", {"agent_id": OTHER_AGENT}, SIG),
        ("under_the_persons_key", {"signer": alice.public()["sig"]}, SIG),
        ("name_malformed", {"act": "Example act"}, "header_invalid"),
        ("target_malformed", {"target": "a b"}, "header_invalid"),
        ("content_short", {"content": b64u_encode(fixed("x", 16))}, "header_invalid"),
        ("challenge_short", {"challenge": b64u_encode(fixed("x", 16))}, "header_invalid"),
        ("end_malformed", {"expires": "2026-12-31T12:05:00Z"}, "header_invalid"),
    ]
    invalid = [negative("act_" + name, "verify_act", {**signed, **change}, error) for name, change, error in changes]
    return {**signed, "text": b64u_encode(text)}, invalid


OPS["require_fresh"] = lambda a: agent.require_fresh(
    _b(a["signer"]),
    a["renewal"],
    agent_id=a["agent_id"],
    agent_sig=_b(a["agent_sig"]),
    gen=a["gen"],
    now=parse_time(a["now"]),
    user_id=a["user_id"],
)


def build_fresh(bot: keys.Identity, alice: keys.Identity, user: str) -> tuple[Json, list[Json]]:
    """The renewal of an agent's full access the user's identity signs (ADR-4880), and its negatives: missing, over, of
    another identity, for another agent or key, altered, and replayed after the last one the user signed."""
    bound: dict[str, Any] = {"agent_id": AGENT_ID, "agent_sig": bot.sig_public(), "gen": 1, "user_id": user}

    def renewal(until: str, issued: str = "2026-12-31T12:00:00.000Z", signer: keys.Identity = alice) -> Json:
        times: Json = {"fresh_until": until, "issued_at": issued}
        return {**times, "sig": agent.sign_text(signer.sig, agent.fresh_text(**bound, **times))}

    good = renewal("2027-01-01T12:00:00.000Z")
    args: Json = {**bound, "agent_sig": b64u_encode(bot.sig_public()), "signer": alice.public()["sig"]}
    args |= {"renewal": good, "now": "2026-12-31T18:00:00.000Z"}
    OPS["require_fresh"](args)
    text = agent.fresh_text(**bound, fresh_until=good["fresh_until"], issued_at=good["issued_at"])
    old = "access_not_fresh"
    changes: list[tuple[str, Json, str]] = [
        ("missing", {"renewal": None}, old),
        ("expired", {"now": good["fresh_until"]}, old),
        ("replayed_after_revocation", {"now": "2027-01-03T12:00:00.000Z"}, old),
        ("longer_than_a_day", {"renewal": renewal("2027-01-01T12:00:00.001Z")}, old),
        ("from_the_future", {"now": "2026-12-31T11:57:59.999Z"}, old),
        ("by_another_identity", {"renewal": renewal(good["fresh_until"], signer=identity("bob"))}, SIG),
        ("by_the_agent", {"renewal": renewal(good["fresh_until"], signer=bot)}, SIG),
        ("later_end", {"renewal": {**good, "fresh_until": "2027-01-01T12:00:01.000Z"}}, SIG),
        ("other_agent", {"agent_id": OTHER_AGENT}, SIG),
        ("other_key", {"agent_sig": alice.public()["sig"]}, SIG),
        ("other_gen", {"gen": 2}, SIG),
        ("other_user", {"user_id": ACTORS["bob"]}, SIG),
        ("extra_key", {"renewal": {**good, "x": "y"}}, "header_invalid"),
        ("end_malformed", {"renewal": {**good, "fresh_until": "2027-01-01T12:00:00Z"}}, "header_invalid"),
    ]
    invalid = [negative("fresh_" + name, "require_fresh", {**args, **change}, error) for name, change, error in changes]
    return {**args, "text": b64u_encode(text)}, invalid


def build_agent() -> Json:
    """Every format of 11-agent-access.md section 3."""
    bot, alice, user = identity("agent"), identity("alice"), ACTORS["alice"]
    kem_pub, sig_pub = bot.kem_public(), bot.sig_public()
    pop = agent.sign_pop(bot, AGENT_ID)
    secret = fixed("agent-secret")
    claim = agent.claim(secret, AGENT_ID, user)
    sealed = agent.seal_identity(
        kem_pub,
        secret,
        AGENT_ID,
        user,
        alice,
        nonce=fixed("agent-bundle-nonce", 12),
        ephemeral=keys.x25519_private(fixed("agent-bundle-eph")),
    )
    label = {"host": "Büro-Mac", "name": "Claude Code"}
    sealed_label = agent.seal_label(
        alice.kem_public(), AGENT_ID, user, label, keys.x25519_private(fixed("agent-label-eph"))
    )
    agent_sk = b64u_encode(fixed("agent/kem"))
    alice_sk = b64u_encode(fixed("alice/kem"))
    secret_text = b64u_encode(secret)
    opened = {"agent_kem_sk": agent_sk, "secret": secret_text, "agent_id": AGENT_ID, "user_id": user, "sealed": sealed}
    remote, remote_invalid = build_remote(bot, user, secret)
    own, own_invalid = build_own_account(bot, alice, user)
    own_identity, own_identity_invalid = build_own_identity(bot, alice, user, secret)
    orchestrator, orchestrator_invalid = build_orchestrator(bot, alice, remote["handover"]["sealed"])
    chain, chain_invalid = build_chain(bot, alice, user)
    act, act_invalid = build_act(bot, alice, user)
    fresh, fresh_invalid = build_fresh(bot, alice, user)
    return {
        "about": "Delegated agent access of 11-agent-access.md section 3 (ADR-056, remote pairing ADR-067, account "
        "of an agent alone KOR-62, own identity of the agent and the orchestrator on platform hardware ADR-082, "
        "kind of access and the agent's own proof of an act ADR-4880, agents confirmed by agents ADR-5003).",
        "agent": {"id": AGENT_ID, "kem_sk": agent_sk, "sig_sk": b64u_encode(fixed("agent/sig")), **bot.public()},
        "user": {"id": user, "kem_sk": alice_sk, **alice.public()},
        "fingerprint": agent.fingerprint(kem_pub, sig_pub),
        "pop": {"text": b64u_encode(agent.pop_text(AGENT_ID, kem_pub, sig_pub)), "signature": pop},
        "secret": {
            "secret": secret_text,
            "bundle_key": b64u_encode(agent.bundle_key(secret, AGENT_ID, user)),
            "claim": b64u_encode(claim),
            "claim_hash": b64u_encode(agent.claim_hash(claim)),
        },
        "identity": {
            "info": b64u_encode(agent.identity_info(AGENT_ID, user)),
            "plaintext": bundle_plaintext(alice).decode(),
            "nonce": b64u_encode(fixed("agent-bundle-nonce", 12)),
            "ephemeral_sk": b64u_encode(fixed("agent-bundle-eph")),
            "sealed": sealed,
        },
        "label": {
            "value": label,
            "info": b64u_encode(agent.label_info(AGENT_ID, user)),
            "ephemeral_sk": b64u_encode(fixed("agent-label-eph")),
            "sealed": sealed_label,
        },
        "remote": remote,
        "own_account": own,
        "own_identity": own_identity,
        "chain": chain,
        "orchestrator": orchestrator,
        "act": act,
        "fresh": fresh,
        "invalid": [
            negative(
                "pop_other_pairing",
                "verify_pop",
                {"pairing_id": OTHER_AGENT, "kem": bot.public()["kem"], "sig": bot.public()["sig"], "pop": pop},
                "signature_invalid",
            ),
            negative(
                "identity_without_secret",
                "open_identity",
                {**opened, "secret": b64u_encode(fixed("agent-other-secret"))},
                "decrypt_failed",
            ),
            negative("identity_other_user", "open_identity", {**opened, "user_id": ACTORS["bob"]}, "decrypt_failed"),
            negative("identity_other_agent", "open_identity", {**opened, "agent_id": OTHER_AGENT}, "decrypt_failed"),
            negative(
                "identity_other_key",
                "open_identity",
                {**opened, "agent_kem_sk": alice_sk, "sealed": sealed},
                "decrypt_failed",
            ),
            negative("identity_short", "open_identity", {**opened, "sealed": sealed[:40]}, "hpke_short"),
            negative(
                "label_to_agent_key",
                "open_label",
                {"user_kem_sk": agent_sk, "agent_id": AGENT_ID, "user_id": user, "sealed": sealed_label},
                "decrypt_failed",
            ),
            negative(
                "label_other_agent",
                "open_label",
                {"user_kem_sk": alice_sk, "agent_id": OTHER_AGENT, "user_id": user, "sealed": sealed_label},
                "decrypt_failed",
            ),
            negative(
                "secret_short",
                "claim",
                {"secret": b64u_encode(fixed("x", 16)), "agent_id": AGENT_ID, "user_id": user},
                "header_invalid",
            ),
            negative("label_bidi", "check_label", {"label": {"host": "a\u202eb", "name": "n"}}, "header_invalid"),
            negative("label_zero_width", "check_label", {"label": {"host": "h", "name": "n\u200b"}}, "header_invalid"),
            negative("label_newline", "check_label", {"label": {"host": "h\nx", "name": "n"}}, "header_invalid"),
            negative("label_empty", "check_label", {"label": {"host": "", "name": "n"}}, "header_invalid"),
            negative("label_padded", "check_label", {"label": {"host": " h", "name": "n"}}, "header_invalid"),
            negative("label_long", "check_label", {"label": {"host": "h" * 65, "name": "n"}}, "header_invalid"),
            negative(
                "label_extra_key", "check_label", {"label": {"host": "h", "name": "n", "x": "y"}}, "header_invalid"
            ),
            *remote_invalid,
            *own_invalid,
            *own_identity_invalid,
            *chain_invalid,
            *orchestrator_invalid,
            *act_invalid,
            *fresh_invalid,
        ],
    }


SECTIONS = [Section("agent", build_agent)]
