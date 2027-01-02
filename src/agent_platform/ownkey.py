"""The steps of production an agent with full access takes with its own key (ADR-5312, ADR-4880): the agent tool's side
of the approval key, the deploy signature, the release approval and the canary of a release.

A person takes these steps with a passkey in the web client. The person's agent with full access takes them here with
its own signing key, the one its certificate names: no command asks on a terminal, opens a browser or reads a key file,
and nothing of the person is used. The hub decides whether the agent may (an active agent with full access of the
person, `403 forbidden` otherwise), binds what the agent makes to it and tells the person.

- `release key-register`: the agent's own key becomes its approval key. `POST /v1/me/approval-passkeys/register/begin
  {own_key: true}` answers a challenge over the agent, its key line and its person; the tool checks every field of it
  against its own values, signs the statement and sends `register/finish {proof_id, signature}`. The answer names the
  fingerprint and the allowed-signers line: the key counts only once an operator lists it on the receiving device.
- `release key-retire`: `DELETE /v1/me/approval-passkeys/{credential_id}` of the agent's own key.
- `deploy sign-own <request ID> [--wg]`: the checks of `deploy sign` for that request, then the Ed25519 SSHSIG of the
  agent's own key over the request text in `dfx-deploy-prd`, verified again, sealed to the device and the reader and
  stored (`POST /v1/deploy-targets/{id}/signatures`).
- `release approve --wg --pull`: the newest proposal of the workgroup's release target for the pull request, checked as
  `release request` checks it; the SSHSIG of the agent's own key over the release text; its sealed signature entry in
  the device's mailbox (stored once); then the approval in two rounds on `POST /v1/workgroups/{wg}/release-approvals`:
  the first answers the challenge for the act `release_approve` on `<org>/<request>` over the SHA-256 of the text, the
  second carries the SSHSIG, the signed statement and, sealed to the central executor the hub prefers, the request of
  the GitHub approval (`github.release_review` with `{text, signature, key, agent_proof}`), signed by the agent
  itself. Without a central executor whose keys the verified logs confirm the approval is given without that request
  (`review` false), as the web client does.
- `release canary --wg --pull`: the canary task of the release request the agent approved (`POST /v1/tasks` with
  `release_request`), with the fixed instruction of `web/src/core/release/canary.ts`; a request that has its canary
  answers `exists`.

**What the tool signs it builds itself.** A challenge of the hub is signed only when its act, its target, its person,
its agent and the SHA-256 of its content are the tool's own values for the step; anything else is `response_invalid`
and nothing is signed.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_platform import deploy, devicereq, tasks
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.errors import PlatformError
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import now_text
from agent_platform.vault import _org_of
from agent_runner.crypto import agent as agent_format
from agent_runner.crypto.deploy import approval
from agent_runner.crypto.deploy import mailbox as deploy_mailbox
from agent_runner.crypto.deploysig import sshsig
from agent_runner.crypto.encoding import b64u_decode, b64u_encode, body_json, canonical, format_time, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7, uuid7
from agent_runner.crypto.keys import ed25519_public_raw
from agent_runner.crypto.request import ENC_ALG, seal_request

KEYS = "/v1/me/approval-passkeys"
KEY_ADD = "approval_key_add"
APPROVE = "release_approve"
"""The acts as the hub names them (`agent_hub.agents.production`)."""
SAID = frozenset({"proof_id", "act", "agent", "challenge", "content", "expires", "person", "target"})
REVIEW_KIND = "github.release_review"
REVIEW_PURPOSE = "release_review"
CANARY_BRANCH = "release-canary"
CANARY_TITLE = "Release canary"
CANARY_PROMPT = "\n".join(
    [
        f"This is the canary task of a production release of {deploy.RELEASE_REPOSITORY} (ADR-1821 section 13).",
        "It proves that this device still makes a signed commit. Do exactly these steps, each once, and nothing else:",
        f"1. Check out the branch `{CANARY_BRANCH}` of {deploy.RELEASE_REPOSITORY}; when it does not exist, create it"
        " from `main` first.",
        "2. Make one empty signed commit on that branch (`github.commit` with `allow_empty: true`, message"
        " `Release canary.`).",
        "3. Push it to that branch (`github.push`).",
        "4. Look at GitHub's verification of the commit in the answer of the push and say whether it is verified.",
        "Then the task is done. Change no file, open no pull request, run no test and start no subagent.",
        "When a step fails, say which one and why, and end.",
    ]
)
"""The fixed instruction of the canary (ADR-1821 section 13), the text of `web/src/core/release/canary.ts`."""


def _key(account: Account) -> Ed25519PrivateKey:
    """The agent's own signing key, the one its certificate names; never a key of the person."""
    return account.agent.sig


def _public(account: Account) -> bytes:
    return ed25519_public_raw(_key(account))


def own_fingerprint(account: Account) -> str:
    """The fingerprint of the agent's own key as an approval key: `SHA256:` of its OpenSSH key blob."""
    return sshsig.fingerprint(sshsig.ed25519_key_blob(_public(account)))


def own_line(account: Account) -> str:
    """The line an operator adds to the receiving device's `allowed_signers` for the agent's key."""
    return f'<principal> namespaces="{sshsig.NS_PRD}" {sshsig.ed25519_key_line(_public(account))}'


def own_credential(account: Account) -> str:
    """The credential ID of the agent's approval key: the SHA-256 of its OpenSSH key blob."""
    return b64u_encode(hashlib.sha256(sshsig.ed25519_key_blob(_public(account))).digest())


def sign_own(account: Account, text: str) -> str:
    """The armored Ed25519 SSHSIG of the agent's own key over exactly `text` in `dfx-deploy-prd`, verified again."""
    armored = sshsig.sign_ed25519(_key(account), text.encode("ascii"), sshsig.NS_PRD)
    try:
        if approval.verify_approval(armored, text) != own_fingerprint(account):
            raise approval.Refused("signature_invalid")
    except approval.Refused as error:
        raise deploy._refused(error) from None
    return armored


def signed_statement(account: Account, answer: object, *, act: str, target: str, content: bytes) -> dict[str, str]:
    """The agent's signature over the hub's challenge `answer["proof"]` for exactly this act (module docstring): the
    fields of the statement with `signature`. `response_invalid` when the challenge names anything but the tool's own
    values; nothing is signed then."""
    said = answer.get("proof") if isinstance(answer, dict) else None
    if not isinstance(said, dict) or set(said) != SAID or not all(isinstance(value, str) for value in said.values()):
        raise unverified("response_invalid")
    wanted = {
        "act": act,
        "agent": account.agent_id,
        "person": account.user_id,
        "target": target,
        "content": b64u_encode(hashlib.sha256(content).digest()),
    }
    if any(said[name] != value for name, value in wanted.items()) or not is_uuid7(said["proof_id"]):
        raise unverified("response_invalid")
    try:
        if parse_time(said["expires"]) <= datetime.now(UTC):
            raise unverified("response_invalid")
        text = agent_format.act_text(
            act=act,
            agent_id=account.agent_id,
            challenge=b64u_decode(said["challenge"]),
            content=hashlib.sha256(content).digest(),
            expires=said["expires"],
            person=account.user_id,
            target=target,
        )
    except CryptoError:
        raise unverified("response_invalid") from None
    return {**said, "signature": agent_format.sign_text(_key(account), text)}


# --- the approval key ---


def key_register(account: Account) -> dict[str, Any]:
    """`release key-register` (module docstring)."""
    line = sshsig.ed25519_key_line(_public(account))
    content = canonical({"agent": account.agent_id, "key": line, "person": account.user_id})
    begun = account.call("POST", f"{KEYS}/register/begin", {"own_key": True})
    signed = signed_statement(account, begun, act=KEY_ADD, target=account.agent_id, content=content)
    body = {"proof_id": signed["proof_id"], "signature": signed["signature"]}
    done = account.call("POST", f"{KEYS}/register/finish", body)
    if done.get("credential_id") != own_credential(account):
        raise unverified("response_invalid")
    return {
        "registered": True,
        "credential_id": own_credential(account),
        "fingerprint": own_fingerprint(account),
        "line": own_line(account),
    }


def key_retire(account: Account) -> dict[str, Any]:
    """`release key-retire`: the agent's own key is no approval key any more."""
    credential = own_credential(account)
    account.call("DELETE", f"{KEYS}/{segment(credential)}")
    return {"retired": credential, "fingerprint": own_fingerprint(account)}


# --- the deploy signature ---


def store_signature(account: Account, shown: dict[str, Any], request_id: str, armored: str) -> int:
    """The sealed signature entry of the agent's own key for `request_id` in the mailbox of the target `shown`
    (ADR-849 section 3.4): its `seq`."""
    header = {
        "enc_alg": deploy_mailbox.ENC_ALG,
        "id": uuid7(),
        "kind": "signature",
        "meta": {"fingerprint": own_fingerprint(account), "request": request_id},
        "target": shown["id"],
        "ts": format_time(datetime.now(UTC)),
        "v": deploy_mailbox.VERSION,
    }
    recipients = {"device": b64u_decode(shown["device_kem"], 32), "reader": b64u_decode(shown["reader_kem"], 32)}
    entry = deploy_mailbox.seal_entry(header, {"sig": armored, "v": deploy_mailbox.VERSION}, recipients)
    answer = account.call("POST", f"/v1/deploy-targets/{segment(str(shown['id']))}/signatures", entry)
    seq = answer.get("seq")
    if set(answer) != {"seq"} or not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        raise unverified("response_invalid")
    return seq


def _own_entry(entries: Sequence[tuple[int, object]], fingerprint: str, request_id: str) -> bool:
    """Whether the mailbox holds a signature entry of the key `fingerprint` for the request, by the header the hub
    stored it under."""
    mine = {"fingerprint": fingerprint, "request": request_id}
    return any(
        isinstance(item, dict)
        and isinstance(item.get("header"), dict)
        and item["header"].get("kind") == "signature"
        and item["header"].get("meta") == mine
        for _seq, item in entries
    )


def deploy_sign_own(
    account: Account, request_id: str, *, wg: str | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """`deploy sign-own`: the checks of `deploy sign` for the request, the signature of the agent's own key and its
    sealed entry (module docstring). No confirmation is read: the agent acts with its own key, and the hub takes the
    entry only from an agent with full access whose approval key this is."""
    if deploy.REQUEST_ID_RE.fullmatch(request_id) is None:
        raise PlatformError("invalid_argument", reason="request")
    place, state = deploy._find(account, request_id, wg, now)
    fingerprint = own_fingerprint(account)
    try:
        approval.check_signable(state, fingerprint)
        # the agent's own key signs a request once: an entry of it in the mailbox is its signature, whoever counts it
        entries, _cut, _received = deploy._entries(account, str(place.target.shown["id"]))
        if _own_entry(entries, fingerprint, request_id):
            raise approval.Refused("key_signed")
    except approval.Refused as error:
        raise deploy._refused(error) from None
    armored = sign_own(account, state.request.text)
    state = deploy._recheck(account, place, request_id, fingerprint, wg=wg, now=now)
    seq = store_signature(account, place.target.shown, request_id, armored)
    return {
        "stored": True,
        "seq": seq,
        "target": place.target.shown["id"],
        "request_id": request_id,
        "fingerprint": fingerprint,
        "signatures": len(state.fingerprints) + 1,
        "required": approval.REQUIRED,
        "compare": approval.compare_url(state.request),
    }


# --- the release approval ---


def _proposed(account: Account, wg: str, pull: int, now: datetime) -> tuple[deploy.Target, int, str, str, str, bool]:
    """The release target of the workgroup and its newest proposal for `pull`, checked as `release request` checks it:
    the target, the entry's `seq`, the text, the device's signature, the request ID and whether this agent's signature
    entry for it is in the mailbox already. `deploy_refused` with the reason when there is none to approve."""
    org = _org_of(account, wg)
    found = [
        item
        for item in deploy._targets(account, org, wg)
        if item.release and item.reader is not None and item.shown["retired_at"] is None
    ]
    reader = found[0].reader if found else None
    if reader is None:
        raise PlatformError("deploy_refused", reason="no_target")
    target = found[0]
    entries, cut, _received = deploy._entries(account, str(target.shown["id"]))
    if cut:
        raise PlatformError("deploy_refused", reason="mailbox_cut")
    seen = deploy._proposal(target, reader, entries, pull, now)
    if seen["kind"] != "found" or seen["expired"]:
        reason = "request_expired" if seen["kind"] == "found" else str(seen.get("reason", seen["kind"]))
        raise PlatformError("deploy_refused", reason=reason)
    entry = next(entry for seq, entry in entries if seq == seen["seq"])
    _meta, text, sig = deploy.open_proposal(entry, str(target.shown["id"]), reader)
    stored = _own_entry(entries, own_fingerprint(account), str(seen["request_id"]))
    return target, int(seen["seq"]), text, sig, str(seen["request_id"]), stored


def _review(account: Account, wg: str, text: str, armored: str, signed: dict[str, str]) -> dict[str, Any] | None:
    """The request of the GitHub approval, sealed to the central executor the hub prefers and signed by the agent
    itself; None when the verified logs confirm the keys of no such device."""
    _rows, preferred = devicereq.for_purpose(account, REVIEW_PURPOSE, wg=wg)
    found = devicereq.confirmed(account, preferred)
    if found is None:
        return None
    device, keys = found
    header = {
        "v": 1,
        "id": uuid7(),
        "user": account.agent_id,
        "device": device,
        "kind": REVIEW_KIND,
        "follows": "",
        "ts": now_text(),
        "enc_alg": ENC_ALG,
    }
    body = {
        "text": text,
        "signature": armored,
        "key": b64u_encode(_public(account)),
        "agent_proof": {name: signed[name] for name in ("challenge", "expires", "signature")},
    }
    return seal_request(header, keys[0], body_json(body), _key(account))


def release_approve(account: Account, wg: str, pull: int, now: datetime | None = None) -> dict[str, Any]:
    """`release approve` (module docstring): the hub's state of the release request after the agent's approval, the
    fingerprint it counts under and whether the request of the GitHub approval went with it."""
    org = _org_of(account, wg)
    target, seq, text, proposal_sig, request_id, stored = _proposed(account, wg, pull, now or datetime.now(UTC))
    armored = sign_own(account, text)
    if not stored:
        store_signature(account, target.shown, request_id, armored)
    body = {"target": target.shown["id"], "seq": seq, "text": text, "proposal_sig": proposal_sig}
    path = f"/v1/workgroups/{segment(wg)}/release-approvals"
    try:
        act_target = agent_format.act_target(org, request_id)
    except CryptoError:
        raise unverified("response_invalid") from None
    signed = signed_statement(
        account, account.call("POST", path, body), act=APPROVE, target=act_target, content=text.encode("ascii")
    )
    review = _review(account, wg, text, armored, signed)
    sent: dict[str, Any] = {
        **body,
        "signature": armored,
        "agent_proof": {"proof_id": signed["proof_id"], "signature": signed["signature"]},
    }
    if review is not None:
        sent["review"] = review
    shown = deploy._approval(account.call("POST", path, sent))
    if shown["request_id"] != request_id:
        raise unverified("response_invalid")
    return {**shown, "pull": pull, "fingerprint": own_fingerprint(account), "review": review is not None}


def release_canary(account: Account, wg: str, pull: int, now: datetime | None = None) -> dict[str, Any]:
    """`release canary`: the canary task of the release request of `pull` (module docstring)."""
    _target, _seq, _text, _sig, request_id, _stored = _proposed(account, wg, pull, now or datetime.now(UTC))
    try:
        made = tasks.task_create(account, wg, CANARY_PROMPT, title=CANARY_TITLE, release_request=request_id)
    except PlatformError as error:
        detail = getattr(error, "detail", None)
        if isinstance(detail, dict) and detail.get("reason") == "exists":
            return {"request_id": request_id, "exists": True, "task_id": None}
        raise
    return {"request_id": request_id, "exists": False, "task_id": made["task_id"], "url": made["url"]}


# --- commands ---


def _key_register(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return key_register(account)


def _key_retire(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return key_retire(account)


def _sign_own(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return deploy_sign_own(account, args.request_id, wg=None if args.wg is None else uuid_argument(args.wg))


def _pull(args: Any) -> int:
    if args.pull < 1:
        raise PlatformError("invalid_argument", reason="pull")
    return int(args.pull)


def _approve(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_approve(account, uuid_argument(args.wg), _pull(args))


def _canary(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return release_canary(account, uuid_argument(args.wg), _pull(args))


def register(tree: Tree) -> None:
    group = tree.group("release", "the one-step production release of DFXswiss/agent (ADR-1821)")
    tree.command(
        group,
        "key-register",
        _key_register,
        "register this agent's own key as its approval key (an agent with full access; an operator then lists the"
        " line on the receiving device)",
        writes=True,
        example="agent-platform release key-register",
        words="freigabeschlüssel registrieren eigener schlüssel agent approval key register own vollzugriff",
        then="agent-platform release keys",
    )
    tree.command(
        group,
        "key-retire",
        _key_retire,
        "retire this agent's own approval key",
        writes=True,
        example="agent-platform release key-retire",
        words="freigabeschlüssel zurückziehen stilllegen agent approval key retire own",
    )
    sub = tree.command(
        group,
        "approve",
        _approve,
        "approve the release request of a pull request with this agent's own key (an agent with full access): its"
        " signature entry, its approval and the request of the GitHub approval",
        writes=True,
        example="agent-platform release approve --wg <wg_id> --pull <n>",
        words="freigabe freigeben genehmigen release approve produktion agent eigener schlüssel vollzugriff",
        then="agent-platform release request --wg <wg_id> --pull <n>",
    )
    sub.add_argument("--wg", required=True, help="the workgroup with the release target")
    sub.add_argument("--pull", required=True, type=int, help="the number of the release pull request")
    sub = tree.command(
        group,
        "canary",
        _canary,
        "create the canary task of the release request this agent approved",
        writes=True,
        example="agent-platform release canary --wg <wg_id> --pull <n>",
        words="freigabe canary kanarie aufgabe release rollout produktion agent",
        then="agent-platform release rollout --wg <wg_id> --pull <n>",
    )
    sub.add_argument("--wg", required=True, help="the workgroup with the release target")
    sub.add_argument("--pull", required=True, type=int, help="the number of the release pull request")
    group = tree.group("deploy", "deploy targets of a workgroup (ADR-849)")
    sub = tree.command(
        group,
        "sign-own",
        _sign_own,
        "sign a production deploy request with this agent's own approval key (an agent with full access; no"
        " confirmation, no key file)",
        writes=True,
        example="agent-platform deploy sign-own <request_id> [--wg=<wg>]",
        words="deploy freigeben signieren eigener schlüssel agent vollzugriff sign own request produktion",
        then="agent-platform deploy pending",
    )
    sub.add_argument("request_id", help="the request ID (64 lower-case hex) from `deploy pending`")
    sub.add_argument("--wg", help="look only in the targets of this workgroup")
