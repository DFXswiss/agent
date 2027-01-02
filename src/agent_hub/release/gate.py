"""The checks of the release gate of ADR-1821 that the approval route and the merge executor share.

- `verify_approval`: an armored passkey SSHSIG verifies over exactly the release text with the approval key's P-256
  point, the platform's RP ID and its exact origin, user presence and user verification, no attested data, no
  extension and no `crossOrigin` (`deploy.sshsig.verify_webauthn`, ADR-849 section 1); its key fingerprint.
- `trusted_target`: the trusted configuration of the hub's host is loaded (`trust.current`; else `trust_unavailable`),
  the request names exactly its bound target, and that target is live in the workgroup with exactly the configured
  device key (else `target_untrusted`): a target a member created through the API never authorizes a release.
- `bound_target`: that one target for a reader of the workgroup (the rollout steps of section 11), None without it.
- `allowlisted`: an approval key counts only when its fingerprint is one of the receiving device's allowlisted keys
  (`trust.Trust.fingerprints`), else `key_not_allowlisted`.
- `verify_agent`, `agent_allowlisted`, `counted`: the same for the approval of a person's agent with full access
  (ADR-5312), which signs with its own Ed25519 key: the SSHSIG over the text, the device's list of the keys of agents
  (`trust.Trust.agent_fingerprints`), and the count in which an agent never adds to what its person gave.
- `check_merge`: the executor's check right before its single write of a merge into `main` of `dfxswiss/agent`
  (ADR-1821 section 5): the merge request is of origin `release` and linked to an ordered release request whose text
  still parses and names exactly its pull request and head; the trust holds and the request's target is still the
  bound one with the configured device key (else `release_untrusted`); the request has not expired
  (`release_expired`); stored approvals of `REQUIRED` distinct allowlisted fingerprints, each by a still active approval
  key of its person (`auth.approval_keys`: a sign-in passkey or a dedicated approval passkey), verify again over the
  text (else `release_unapproved`); and the hub's facts still name its head, base commit and merge tree
  (`release_stale`). Facts the hub does not have - none, older than `facts.MAX_AGE`, or no
  merge GitHub computed yet - are no change of the release: `FACTS_MISSING`, which the executor waits out for a
  bounded time and never writes on (`unseen`). Without the platform's relying party (`relying`, set by the executor's
  job from the hub's configuration) nothing verifies: `release_unapproved`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.auth.approval_keys import OF_AGENT, OF_APPROVAL
from agent_hub.crypto.errors import CryptoError
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.release import facts, targets, trust
from agent_hub.release.text import Release, parse

Connection = psycopg.Connection[Any]
REQUIRED = 1
"""Approvals of distinct allowlisted key fingerprints that order the merge (ADR-1821 section 4): the one place of the
number at the hub, for the approval route and for the executor's check."""
FACTS_MISSING = "review_facts_missing"
"""The hub has no fresh facts to compare the release with (`check_merge`): nothing is written; also the reason of a
merge request that ran out of time so (`agent_hub.merging.executor`), after which it may be approved again."""
_ORDERED = (
    "SELECT id, text, target, created_at FROM hub.release_request WHERE merge_request_id = %s AND org_id = %s"
    " AND wg_id = %s AND state = 'ordered' AND merge_owner"
)
_PROOFS = (
    "SELECT a.fingerprint, a.signature, p.public_key, a.person_id, a.agent_id FROM hub.release_approval a"
    " JOIN hub.release_request q ON q.id = a.release_id"
    f" CROSS JOIN LATERAL (SELECT k.public_key FROM ({OF_APPROVAL}) k WHERE a.agent_id IS NULL"
    f" UNION ALL SELECT g.sig_pub FROM ({OF_AGENT}) g WHERE a.agent_id IS NOT NULL) p"
    " WHERE a.release_id = %s AND EXISTS (SELECT 1 FROM hub.deploy_entry e WHERE e.target_id = q.target"
    " AND e.kind = 'signature' AND e.request = q.request_id AND e.fingerprint = a.fingerprint"
    " AND e.by_user = a.person_id AND e.by_agent IS NOT DISTINCT FROM a.agent_id)"
    " ORDER BY a.at, a.id"
)
"""The stored approvals of a request whose sealed signature entry the approving person stored in the device's mailbox
(device first): an approval without it, or with only another member's entry, never counts for the write. The approval
of an agent with full access (`a.agent_id`, ADR-5312) comes with the agent's own key while that agent is active
(`OF_AGENT`), and its entry is the one that agent stored."""


@dataclass(frozen=True)
class Relying:
    """The platform's RP ID and exact origin, as its passkeys are made for."""

    rp_id: str
    origin: str


class _Known:
    relying: Relying | None = None


def relying_of(config: Any) -> Relying:
    """The hub's relying party (`config.public`), for the approval route."""
    return Relying(rp_id=str(config.public.rp_id), origin=str(config.public.origin))


def relying(config: Any) -> Relying:
    """Keep the hub's relying party for the executor (`check_merge`, set by the executor's job) and answer it."""
    found = relying_of(config)
    _Known.relying = found
    return found


def forget() -> None:
    """Forget the relying party (tests): the executor then refuses every release."""
    _Known.relying = None


def fingerprint(point: bytes, rp: Relying) -> str:
    """The fingerprint of an approval key: `SHA256:` of its OpenSSH key blob (the line the operators compare)."""
    return sshsig.fingerprint(sshsig.sk_key_blob(point, rp.rp_id))


def verify_approval(signature: str, text: str, point: bytes, rp: Relying) -> str:
    """Verify one approval (module docstring); its key fingerprint, `signature_invalid` otherwise."""
    failed = False
    try:
        sshsig.verify_webauthn(
            sshsig.blob_of_armored(signature), text.encode("ascii"), point=point, application=rp.rp_id, origin=rp.origin
        )
    except CryptoError:
        failed = True
    if failed:
        raise HubError("signature_invalid")
    return fingerprint(point, rp)


def trusted_target(connection: Connection, wg: UUID, target: UUID) -> str | None:
    """Why `target` is not the trusted production target (module docstring), None when it is."""
    found = trust.current()
    if found is None:
        return "trust_unavailable"
    key = targets.device_signing_key(connection, wg, target)
    if target != found.target or key is None or key != found.device_key:
        return "target_untrusted"
    return None


def bound_target(connection: Connection, wg: UUID) -> UUID | None:
    """The one production target an operator bound on the hub's host, when it is live in `wg` with exactly the
    configured device key (`trusted_target`); None otherwise. The trust holds one target, so there are never several."""
    found = trust.current()
    if found is None or trusted_target(connection, wg, found.target) is not None:
        return None
    return found.target


def allowlisted(fingerprint_: str) -> bool:
    """The key of `fingerprint_` is one of the receiving device's allowlisted approval keys (memory only)."""
    found = trust.current()
    return found is not None and fingerprint_ in found.fingerprints


def agent_fingerprint(key: bytes) -> str:
    """The fingerprint of the approval key of an agent: `SHA256:` of the OpenSSH key blob of its Ed25519 key."""
    return sshsig.fingerprint(sshsig.ed25519_key_blob(key))


def verify_agent(signature: str, text: str, key: bytes) -> str:
    """Verify the approval of an agent with full access (ADR-5312): an armored Ed25519 SSHSIG of the agent's own key
    over exactly the release text in the namespace `dfx-deploy-prd`, as the receiving device verifies it with its
    `allowed_signers`; its key fingerprint, `signature_invalid` otherwise."""
    failed = False
    try:
        sshsig.verify_ed25519(sshsig.blob_of_armored(signature), text.encode("ascii"), key, sshsig.NS_PRD)
    except CryptoError:
        failed = True
    if failed:
        raise HubError("signature_invalid")
    return agent_fingerprint(key)


def agent_allowlisted(fingerprint_: str) -> bool:
    """The key of `fingerprint_` is one of the approval keys of agents the receiving device allowlists (memory only);
    a passkey of that fingerprint never counts here, nor an agent's key in `allowlisted`."""
    found = trust.current()
    return found is not None and fingerprint_ in found.agent_fingerprints


def listed(fingerprint_: str, agent: object) -> bool:
    """`allowlisted` for the key of a person (`agent` None), `agent_allowlisted` for the key of an agent."""
    return allowlisted(fingerprint_) if agent is None else agent_allowlisted(fingerprint_)


def counted(rows: Iterable[tuple[str, object, object]]) -> int:
    """How many approvals the rows `(fingerprint, person, agent)` of approvals that count make (ADR-5312 section 7):
    every distinct key of a person is one, and the approvals of the agents of one person are one together, and none
    beside an approval that person gave with a key of their own. An agent so never adds to what its person gave."""
    found = list(rows)
    keys = {fingerprint_ for fingerprint_, _person, agent in found if agent is None}
    persons = {person for _fingerprint, person, agent in found if agent is None}
    agents = {person for _fingerprint, person, agent in found if agent is not None}
    return len(keys) + len(agents - persons)


def _verified(proofs: list[tuple[Any, ...]], text: str, rp: Relying) -> int:
    """The number of approvals (`counted`) of allowlisted keys whose stored signature verifies again with its key's
    current value: the point of a person's passkey, or the own key of the agent that approved."""
    good: list[tuple[str, object, object]] = []
    for stored, signature, key, person, agent in proofs:
        try:
            if agent is None:
                found = verify_approval(str(signature), text, bytes(key), rp)
            else:
                found = verify_agent(str(signature), text, bytes(key))
        except HubError:
            continue
        if found == stored and listed(found, agent):
            good.append((found, person, agent))
    return counted(good)


def _parsed(text: str) -> Release | None:
    try:
        return parse(text)
    except HubError:
        return None


def _ordered(connection: Connection, row: tuple[Any, ...]) -> tuple[tuple[Any, ...], Release] | None:
    """The ordered release request of a merge request of origin `release` and its text, when the text still parses and
    names exactly the merge request's pull request and head; None otherwise."""
    ident, org, wg, number, head, origin = row[0], row[1], row[2], row[4], row[6], row[9]
    if origin != "release":
        return None
    found = connection.execute(_ORDERED, (ident, org, wg)).fetchone()
    release = None if found is None else _parsed(str(found[1]))
    if found is None or release is None or (release.pull, release.head) != (number, head):
        return None
    return tuple(found), release


def check_merge(connection: Connection, row: tuple[Any, ...], now: datetime) -> str | None:
    """The executor's check of a merge request into `main` of `dfxswiss/agent` (module docstring): None when it may be
    written, else `release_unapproved`, `release_untrusted`, `release_expired`, `release_stale` or `FACTS_MISSING`.
    `row` is a `merging.requests.COLUMNS` row."""
    org, wg = row[1], row[2]
    rp = _Known.relying
    ordered = None if rp is None else _ordered(connection, row)
    if rp is None or ordered is None:
        return "release_unapproved"
    found, release = ordered
    if trusted_target(connection, wg, found[2]) is not None:
        return "release_untrusted"
    if now >= release.not_after:
        return "release_expired"
    if _verified(connection.execute(_PROOFS, (found[0],)).fetchall(), release.text, rp) < REQUIRED:
        return "release_unapproved"
    moved = _moved(connection, org, found, release, now)
    if moved is None:
        return None
    return FACTS_MISSING if moved in facts.UNSEEN else "release_stale"


def _moved(connection: Connection, org: UUID, found: tuple[Any, ...], release: Release, now: datetime) -> str | None:
    """A change observed since the release request was created (also reverted since), else what the facts of now say."""
    return facts.moved_since(connection, org, release, found[3]) or facts.judge(connection, org, release, now)


def unseen(connection: Connection, row: tuple[Any, ...], now: datetime) -> bool:
    """Whether nothing but missing facts keeps the hub from judging the release of the merge request `row`."""
    ordered = _ordered(connection, row)
    return ordered is not None and _moved(connection, row[1], *ordered, now) in facts.UNSEEN
