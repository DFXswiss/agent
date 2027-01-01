"""Release approvals of DFXswiss/agent (ADR-1821 sections 3 to 6): one approval with an allowlisted approval key on the
release pull request `staging` -> `main` is the single merge order (`gate.REQUIRED` distinct keys).

`POST /v1/workgroups/{wg}/release-approvals` (`wg:write`, a person in the browser or their agent with full access,
never a session: `403 mode_needs_instruction`) takes `{target, seq, text, proposal_sig, credential_id, signature}`: the
release text the device of deploy target `target` proposed as entry `seq` of its sealed mailbox (ADR-849), the device's
signature over it
that the browser read from the reader's box, and one approval - a WebAuthn assertion of one of the caller's active
approval keys (`auth.approval_keys`: the passkey they sign in with, or a dedicated approval passkey) over exactly that
text, wrapped as an SSHSIG. The hub checks, in this order, and stores nothing on a refusal:

1. the text parses strictly (`text.parse`, `400 request_invalid`);
2. the caller holds a live release grant of `dfxswiss/agent` into `main` in this workgroup (`403 forbidden`,
   `no_grant`; a grant of `develop` or `staging` covers nothing here);
3. a request of this text in this workgroup is not void (`409 conflict`, `request_void`);
4. the trusted configuration of the hub's host holds (`409 conflict`, `trust_unavailable`) and `target` is exactly
   its bound production target, live in this workgroup with exactly its configured device key (`target_untrusted`,
   `gate.trusted_target`, `release.trust`); the mailbox holds proposal entry `seq` of `target` in this workgroup
   (`proposal_unknown`) whose `meta.request` is the text's SHA-256 and whose `meta.not_after` is the text's, and
   `proposal_sig` is the device's Ed25519 SSHSIG over the text in the namespace `dfx-deploy-proposal`
   (`proposal_mismatch`) - read through `targets`;
5. the text has not expired (`expired`) and the organization's merges are not frozen (`frozen`); after step 6, nothing
   the release page locks holds the head (`overview.admit`, section 12): the overview read, no conflict, the checks
   green - or an exception of an admin of the organization that names every check that did not pass, none of them one
   GitHub requires (`exception.admit`), stored with the approval; the missing approving review at GitHub holds nothing
   here, since the approval gives it (below);
6. the hub's own facts of the pull request (`facts.check`): open from `staging` into `main` (`not_open`), the text's
   head (`stale_head`), facts read within `facts.MAX_AGE` (`facts_missing`), `main` at the text's base (`stale_base`),
   GitHub's merge with exactly the text's parents and tree (`stale_tree`); and for a stored request what the reader
   recorded since its creation (`facts.moved_since`): a closure or merge (`not_open`) or another head (`stale_head`),
   also when it is reverted now;
7. the request is still open, not ordered (`request_ordered`), or its merge request was refused for a reason after
   which the same text may be approved again (`review.RENEWABLE`);
8. `credential_id` is an active approval key of the caller whose stored public key is a point of P-256
   (`400 credential_invalid`, `auth.approval_keys`), and `signature` verifies over exactly the text with its point,
   the platform's RP ID and exact origin, UP, UV, no AT/ED, no crossOrigin (`401 signature_invalid`,
   `gate.verify_approval`);
9. the key's fingerprint is one of the device's allowlisted keys (`403 forbidden`, `key_not_allowlisted`), no
   approval of the request has it yet (`key_used`), and the gesture was never used before, in no encoding (`key_used`,
   `hub.release_gesture`, `_gesture`);
10. the device's mailbox of `target` holds the sealed signature entry of this key over this request, stored by the
    approving person (`409 conflict`, `signature_undelivered`, `delivered`): the device has its approval before the hub
    counts it, so no merge is ordered unless every counted approval was delivered by its own person (the owner's order,
    device first).

A retry after a lost reply - the caller's stored approval of the same request with the same credential and exactly the
same signature - is answered right after step 2 with the request's stored state, whatever happened since (open,
ordered with its one merge request, void): `200`, no second count, never `key_used`, no new gesture. The same holds
for an approval given again (`hub.release_approval_again`). Such a repeat only reads: it takes no lock and its
transaction writes nothing (`agent_hub.audit.recorder.unchanged`); the one write left is the request pipeline's own
audit row `request.write` (ADR-063 section 1). Only the same text is such a repeat: the same gesture in another encoding
- another line wrapping, a needless leading zero of an integer, the other valid form `n - s` of the ECDSA value - is
refused `key_used` once its signature verified, since the key's fingerprint and the ECDSA value `r` of a gesture stay
the same in every encoding (`_gesture`) and the primary key of `hub.release_gesture` admits each pair once (Review 2 of
#4452, finding 1: before, such a text counted as a new gesture and could order a renewal without a new one).

A request whose facts moved (`not_open`, `stale_*`) or that expired becomes `void` in the background as soon as the
hub observes it (`stale.sweep`, the job `release.facts`), and here, as defence in depth, in its own commit before
the refusal; it keeps its approvals (E-66) and never counts again; the next proposal is a new text with a new nonce.
A stored approval counts only while its key is still allowlisted and still active - the sign-in passkey not removed, the
dedicated one not retired - (`_counts`, at every count); the approval that makes `gate.REQUIRED` distinct counting
fingerprints creates, in the same transaction, the one merge request of ADR-1660 for exactly the text's pull request,
base `main` and head (`merging.requests`, origin `release`, the approving person and grant, linked as
`merge_request_id`), and the request is `ordered`; with fewer it stays `open` and another allowlisted key may approve.

The approval that orders the merge also releases the sealed device request `review` of its body, in the same
transaction, to the central executor: the GitHub approval of exactly this commit, which the platform's GitHub App writes
in the approving person's name (ADR-1821 section 7, `review`). The person needs no GitHub account for it.
An approval that does not order the merge releases nothing, and a `review` the hub refuses refuses the whole approval.

When that GitHub approval could not be given, or the head did not pass the merge assessment (`review.RENEWABLE`), the
merge request ends refused, and the person approves the same request again after fixing the cause, with a new gesture
and while the text is valid and nothing moved: every check above runs again, the stored approvals still count, a key
that approved already adds none - its new gesture is kept in the append-only `hub.release_approval_again`, which
nothing counts, with the exception given with it -, and a new merge request is ordered in the place of the refused one
(`review`, "Again after a failure"), so nobody waits for another proposal of the device.

**As the person may on GitHub** (`act`, ADR-3726, section 16; `agent_hub.personacts.release`): a person whose own
account may merge the release pull request needs no grant (step 2) and passes the freeze and what the page locks over
by name (step 5, `overview.admit_own`); the release's text, its device, its facts and the passkey stay as they are.
The completing approval releases the sealed `github.person_act`, and the person's account writes the merge. Without a
request it is the approval of a release that was merged on GitHub: step 6 asks for that merge at exactly the text's
head (`release.merged_as`), and the merge request is `merged` from the start, so the rollout follows as after every
other release.

**The person's agent with full access** (ADR-5312 section 7; `_own`, `_signed`, `_proven`) approves through the same
route with its own key and makes no gesture. Its approval key is its own Ed25519 signing key, registered as such
(`auth.approval_agent`), so it names no `credential_id`. It calls twice:

- without `signature` and `agent_proof`: after steps 1 and 2 the hub answers `{proof}`, the challenge of
  `agents.proof` for the act `release_approve` on this request in its organization, over exactly the text;
- with `signature` - the Ed25519 SSHSIG of its own key over the text in the namespace `dfx-deploy-prd`, which the
  receiving device verifies with its `allowed_signers` as it verifies a person's - and `agent_proof {proof_id,
  signature}`, its signature over the statement of that challenge.

Every step above holds for it as for its person, with the person's rights and grant: step 8 verifies the SSHSIG with
the agent's own key (`gate.verify_agent`; `400 credential_invalid` for an agent without an active approval key), step 9
asks the device's list of the keys of agents (`gate.agent_allowlisted`), and step 10 asks for the signature entry this
agent stored. The proof is the last step, after every row lock of the approval: only the person's active agent with
full access passes (`401 key_revoked`, `403 forbidden`), its challenge is used once and only for this text, and a
refusal rolls the whole approval back. The stored approval names the agent, its generation and the proof, and counts
only while that agent is active with its approval key (`auth.approval_keys.COUNTS`): the revocation of the agent ends
it before a merge or a rollout that has not happened. An agent's approval never adds to one its person gave
(`gate.counted`). A retry on the same proof is answered with the stored state. The audit rows carry `proof: agent_key`
and the agent beside the person, and the person is told after the commit (`Approved.told`). A session or an agent
paired to one stays refused (`403 mode_needs_instruction`, `agents.scope.PRODUCTION_STEPS`).

Every write is one `pr.release_approval` audit row with the person, the fingerprint of the approving key and who
writes at GitHub (`written_by`), and with no text, signature or public key.

`GET /v1/workgroups/{wg}/release-approvals?repo=&number=` (`wg:read`): the newest `SHOWN` requests of that pull request
in the workgroup, newest first, and `target`, the production target an operator bound when it is live in this workgroup
(`gate.bound_target`), else null: a client shows the rollout steps of no other target. Every route reads the hub's own
tables only (ADR-1191).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_core.signing import b64url_decode, b64url_encode
from agent_hub.agents import production, proof
from agent_hub.audit.chain import AuditRow, held, hold
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.approval_keys import COUNTS, active_key, usable
from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import sshsig
from agent_hub.errors import HubError
from agent_hub.merging import freeze, grants, requests
from agent_hub.notifications.rules import Notification
from agent_hub.orgs import rights
from agent_hub.personacts import release as personal
from agent_hub.personacts.store import Scope
from agent_hub.release import exception, facts, gate, overview, review, targets
from agent_hub.release.text import BRANCH, REPO, Release, parse
from agent_hub.requests.store import RequestRow

Connection = psycopg.Connection[Any]
AUDIT = "pr.release_approval"
READ_AUDIT = "read.workgroup.release_approvals"
SHOWN = 20
"""The newest requests of one pull request `GET` answers."""
VOIDING = frozenset({"not_open", "stale_head", "stale_base", "stale_tree", "expired"})
"""The refusals that void an open request: its facts moved or it expired (ADR-1821 section 6)."""
_COLUMNS = "id, request_id, org_id, wg_id, number, state, reason, merge_request_id, created_at"
_READ_BY_TEXT = f"SELECT {_COLUMNS} FROM hub.release_request WHERE wg_id = %s AND request_id = %s"
"""The request of a text in a workgroup, for a repeat that changes nothing (`_repeat`)."""
_BY_TEXT = f"SELECT {_COLUMNS} FROM hub.release_request WHERE wg_id = %s AND request_id = %s FOR UPDATE"
"""The request of a text in a workgroup, locked (a module constant, so the row-lock scan sees the table it locks)."""
_APPROVALS = (
    f"SELECT a.release_id, a.fingerprint, a.person_id, a.at, a.signature, {COUNTS}, a.agent_id"
    " FROM hub.release_approval a WHERE a.release_id = ANY(%s) ORDER BY a.at, a.id"
)
"""The stored approvals of requests, each with whether its key is still an active approval key - of its person, or of
the agent with full access that gave it (`auth.approval_keys.COUNTS`) - and that agent, null for a person's own."""
_LIST = (
    f"SELECT {_COLUMNS} FROM hub.release_request WHERE wg_id = %s AND number = %s"
    " ORDER BY created_at DESC, id DESC LIMIT %s"
)
_REPEATED = (
    "SELECT 1 FROM hub.release_approval WHERE release_id = %(release)s AND person_id = %(user)s"
    " AND credential_id = %(credential)s AND signature = %(signature)s UNION ALL"
    " SELECT 1 FROM hub.release_approval_again WHERE release_id = %(release)s AND person_id = %(user)s"
    " AND credential_id = %(credential)s AND signature = %(signature)s LIMIT 1"
)
"""The stored approval of a retry (`_stored`), the first one of its key or one given again: the unique index
`(release_id, fingerprint)` and the index `release_approval_again_release` find the request's few rows."""
_REPEATED_PROOF = (
    "SELECT 1 FROM hub.release_approval WHERE release_id = %(release)s AND person_id = %(user)s"
    " AND proof_id = %(proof)s UNION ALL"
    " SELECT 1 FROM hub.release_approval_again WHERE release_id = %(release)s AND person_id = %(user)s"
    " AND proof_id = %(proof)s LIMIT 1"
)
"""The stored approval of a retry of an agent (`_stored`): the one given on the same proof. The signature of an
agent's key over a text is the same every time, so its proof tells a retry from an approval given again."""
_AGAIN = (
    "INSERT INTO hub.release_approval_again (id, release_id, org_id, wg_id, person_id, credential_id, fingerprint,"
    " signature, at, agent_id, agent_gen, proof_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
"""The gesture of an approval given again with a key that approved before: recognized in a retry, never counted."""
_GESTURE = (
    "INSERT INTO hub.release_gesture (fingerprint, gesture, approval_id, org_id, wg_id, at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING approval_id"
)
"""Keep the gesture of a verified approval (`_gesture`): nothing where the key and `r` were used before (its primary
key), so the caller refuses it."""
_GESTURE_USED = "SELECT 1 FROM hub.release_gesture WHERE fingerprint = %s AND gesture = %s"
"""Whether the gesture was used before: the primary key, at most one row."""
_UNPARSED = (
    "SELECT coalesce(a.signature, b.signature) FROM hub.release_gesture g"
    " LEFT JOIN hub.release_approval a ON a.id = g.approval_id"
    " LEFT JOIN hub.release_approval_again b ON b.id = g.approval_id"
    " WHERE g.fingerprint = %s AND NOT g.parsed LIMIT %s"
)
"""The stored signatures of the key whose gesture the database could not read (`parsed` false, migration
`20261230080000_release_gesture`), at most `UNPARSED_BOUND` + 1: the partial index `release_gesture_unparsed` and the
primary keys of both approval tables, none in the usual case."""
UNPARSED_BOUND = 16
"""The most stored signatures of one key the database could not read that an approval reads itself
(`_used_unparsed`); beyond it the key counts as used, so the work of an approval stays bounded and fails closed
(follow-up of #4452, point 5 of the second analysis)."""
_RECORDS = (
    "SELECT %(merge)s::uuid UNION SELECT o.id FROM hub.merge_request r JOIN hub.merge_request o"
    " ON o.org_id = r.org_id AND o.repo = r.repo AND o.number = r.number AND o.head_sha = r.head_sha"
    " AND o.state = 'merged' WHERE r.id = %(merge)s"
)
"""The merge request and every `merged` record of the same organization, repository, number and head: the primary key
and the partial index `merge_request_merged_head`. The rows of earlier hub code may hold two records of one merge
(ADR-1660 section 4, note 15), and the rollout refers to the oldest one alone (`requests._MERGED_AT`)."""
_HOLDING = (
    f"WITH m (id) AS ({_RECORDS}) SELECT q.merge_request_id = %(merge)s, q.not_after FROM m"
    " JOIN hub.release_request q ON q.merge_request_id = m.id AND q.merge_owner AND q.id <> %(release)s"
    " UNION ALL SELECT false, q.not_after FROM m"
    " JOIN hub.release_request q ON q.merge_request_id = m.id AND NOT q.merge_owner AND q.id <> %(release)s"
)
"""Every other release request ordered with a record of the merge (`_RECORDS`), whether it owns the merge request, and
the end of its text: the owners by the unique index `release_request_merge` (migration
`20261230120000_release_request_refers`), the texts that refer to one by the partial index `release_request_refers`
(migration `20261230215000_release_request_one_rollout`). Before, only the owner was read, so while a second text that
referred to the merge was still valid a third one could order the rollout once more (follow-up of #4464); and only
the texts of the oldest record were read, so where an older hub had left two records, a valid text of the newer one
did not hold a new rollout (Review 2 of #4614)."""


def _used_unparsed(connection: Connection, fingerprint: str, used: bytes) -> bool:
    """Whether a stored approval of the key whose gesture the database could not read (`_UNPARSED`) is the gesture
    `used`: the hub reads it with its own parse (`_gesture`). A text that parse rejects carries no `r` the hub ever
    verified, so no signature that verifies now can be its gesture in another encoding. More than `UNPARSED_BOUND` such
    signatures of the key count as used: the key is refused `key_used` rather than read without bound."""
    found = connection.execute(_UNPARSED, (fingerprint, UNPARSED_BOUND + 1)).fetchall()
    if len(found) > UNPARSED_BOUND:
        return True
    for (signature,) in found:
        try:
            gesture = _gesture(str(signature))
        except (CryptoError, ValueError, OverflowError):
            continue
        if gesture == used:
            return True
    return False


def _gesture(signature: str) -> bytes:
    """What no encoding of a verified approval's signature changes: the ECDSA value `r` of its WebAuthn assertion, 32
    bytes big-endian - fixed by the verification, new with every signature the passkey makes. Only after
    `gate.verify_approval`, which parsed the same structure."""
    inner = sshsig.parse_webauthn(sshsig.parse(sshsig.blob_of_armored(signature)).signature)
    return inner.r.to_bytes(32, "big")


_KEY = active_key("%(credential)s", "%(user)s")
"""The public key of the caller's active approval key (step 8)."""


@dataclass(frozen=True)
class Approval:
    """The body of `POST .../release-approvals` (`models.ApprovalBody`), checked further here."""

    target: UUID
    seq: int
    text: str
    proposal_sig: str
    credential_id: str
    """The person's approval key; empty from an agent, whose approval key is its own key (`_own`)."""
    signature: str
    """The approval: the passkey SSHSIG of a person, or the Ed25519 SSHSIG of an agent's own key; empty in the call
    of an agent that asks for the challenge of its proof."""
    proof: tuple[UUID, str] | None = None
    """The proof of an agent with full access (`agents.proof`): its ID and the agent's signature over its statement."""
    exception: Mapping[str, str] | None = None
    """The checks that did not pass and that the person excepts, each with the state the page showed
    (`exception.admit`); None without an exception."""
    review: dict[str, Any] | None = None
    """The sealed `github.release_review` of the approving person (`review.release`), None without one."""
    act: personal.Given | None = None
    """The person's own act on GitHub (module docstring), never beside `exception` or `review`."""

    @property
    def rollout(self) -> bool:
        return self.act is not None and self.act.rollout


@dataclass(frozen=True)
class Approved:
    """The outcome of `approve`: the answer, or the refusal to raise after the caller committed; the device request
    this approval released, whose device the route tells after the commit; and the merge requests its order ended
    (`requests.Act`), which the route notes after the commit (`requests.note_ended`)."""

    answer: dict[str, Any] | None = None
    refusal: HubError | None = None
    released: RequestRow | None = None
    ended: tuple[UUID, ...] = ()
    told: tuple[Notification, ...] = ()
    """The notification of the person whose agent approved (`agents.notify.agent_act`): the route publishes it after
    the commit."""


def _audit(
    connection: Connection,
    row: tuple[Any, ...],
    event: str,
    *,
    user: UUID,
    now: datetime,
    count: int,
    own: production.Bound | None = None,
    **named: str,
) -> None:
    """One `pr.release_approval` row: the event, the pull request, the state, the reason and the count; of an approval
    also the fingerprint of the approving key (`fingerprint`) and of the order who writes at GitHub (`written_by`). An
    approval of an agent with full access (`own`) names that agent beside the person and says `proof: agent_key`, so
    it is never taken for a gesture of the person. Never the text, a signature or a public key (02-data-model.md
    section 2.9). Kept back inside `approve`'s `held` block until the next append, which comes after the locks of the
    order (`audit.chain.hold`), and appended at once elsewhere."""
    by: dict[str, str] = {} if own is None else {**proof.DETAIL, "agent": str(own.agent_id)}
    hold(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=cast(UUID, row[2]),
            wg_id=cast(UUID, row[3]),
            target_kind="release_request",
            target_id=str(row[0]),
            detail={
                "event": event,
                "pull": int(row[4]),
                "state": row[5],
                "reason": row[6],
                "count": count,
                **named,
                **by,
            },
            agent_id=None if own is None else own.agent_id,
        ),
    )


_MERGES = f"SELECT {requests.COLUMNS}, person_act IS NOT NULL FROM hub.merge_request WHERE id = ANY(%s)"


def _merge_views(connection: Connection, ids: list[UUID]) -> dict[UUID, tuple[dict[str, Any], bool]]:
    """The merge requests, each with whether the approving person's own account merges, or merged, the release."""
    rows = connection.execute(_MERGES, (ids,)).fetchall() if ids else []
    return {cast(UUID, row[0]): (requests.view(row[:-1]), bool(row[-1])) for row in rows}


def _counts(fingerprint: str, active: bool, agent: object = None) -> bool:
    """A stored approval counts only while its key is still allowlisted (`gate.listed`, the trust in memory: the list
    of passkeys for a person's key, the list of the keys of agents for the key of the agent `agent`) and is still an
    active approval key (ADR-1821 section 4): a key withdrawn, removed or retired since never counts again, nor the
    key of an agent that is revoked."""
    return bool(active) and gate.listed(fingerprint, agent)


def _count(rows: list[tuple[Any, ...]]) -> int:
    """The approvals the `_APPROVALS` rows make that count now (`_counts`, `gate.counted`)."""
    return gate.counted((row[1], row[2], row[6]) for row in rows if _counts(row[1], row[5], row[6]))


DELIVERED = (
    "SELECT 1 FROM hub.deploy_entry WHERE target_id = %s AND kind = 'signature' AND request = %s AND fingerprint = %s"
    " AND by_user = %s AND by_agent IS NOT DISTINCT FROM %s LIMIT 1"
)
"""The sealed signature entry of one key over one request in the device's mailbox (ADR-849 section 3.4), stored by the
approving person, or by their agent that approves: one probe of the partial index `deploy_entry_signature` (its few
rows of the key filtered by `by_user` and `by_agent`)."""


def delivered(  # noqa: PLR0917 - one entry: where, of which request and key, and who stored it
    connection: Connection, target: UUID, request_id: str, fingerprint: str, person: UUID, agent: UUID | None = None
) -> bool:
    """The device's mailbox of `target` holds the sealed signature of the key `fingerprint` over the request, stored by
    `person` - the authenticated person who gives the approval - or, for the approval of their agent with full access,
    by exactly that `agent`: the device can fetch it before the hub orders anything (the owner's order: no merge unless
    delivery has happened), and an entry another member or another agent stored never counts."""
    return connection.execute(DELIVERED, (target, request_id, fingerprint, person, agent)).fetchone() is not None


def counting(connection: Connection, ids: list[UUID]) -> dict[UUID, int]:
    """The number of stored approvals of each request that count now (`_count`), one indexed statement."""
    found: dict[UUID, list[tuple[Any, ...]]] = {ident: [] for ident in ids}
    if ids:
        for row in connection.execute(_APPROVALS, (ids,)).fetchall():
            found[row[0]].append(row)
    return {ident: _count(rows) for ident, rows in found.items()}


def _views(connection: Connection, rows: list[tuple[Any, ...]], now: datetime) -> list[dict[str, Any]]:
    """The answer form of requests (`api/objects.json#/$defs/release_approval_request`), with their approvals, merge
    requests and GitHub approvals (three more indexed statements for any number of requests)."""
    if not rows:
        return []
    found: dict[UUID, list[dict[str, Any]]] = {cast(UUID, row[0]): [] for row in rows}
    given: dict[UUID, list[tuple[Any, ...]]] = {ident: [] for ident in found}
    lapsed: dict[UUID, str | None] = dict.fromkeys(found)
    for stored in connection.execute(_APPROVALS, (list(found),)).fetchall():
        release, fingerprint, person, at, _signature, active, agent = stored
        # an approval of the person's agent names the fingerprint of the agent's key, never one of a passkey
        found[release].append({"fingerprint": fingerprint, "person_id": str(person), "at": format_time(at)})
        given[release].append(stored)
        if not _counts(fingerprint, active, agent) and lapsed[release] is None:
            lapsed[release] = KEY_RETIRED if not active else KEY_NOT_ALLOWLISTED
    counting = {ident: _count(rows) for ident, rows in given.items()}
    merges = _merge_views(connection, [row[7] for row in rows if row[7] is not None])
    reviews = review.views(connection, [row[0] for row in rows if row[7] is not None], now)
    views = []
    for row in rows:
        merge, own = merges.get(row[7], (None, False))
        views.append(
            {
                "request_id": row[1],
                "pull": int(row[4]),
                "approvals": found[row[0]],
                # the approvals that count now: none of a void request, whose approvals never count again (ADR-1821
                # section 6), whatever the allowlist says later; its `pr.release_approval {event: void}` row keeps the
                # count at the void
                "count": 0 if row[5] == "void" else counting[row[0]],
                "state": row[5],
                "reason": _reason(row, merge, lapsed[row[0]]),
                "merge_request": merge,
                "own_act": own,
                "github_approval": reviews.get(row[0]),
            }
        )
    return views


KEY_NOT_ALLOWLISTED = "key_not_allowlisted"
KEY_RETIRED = "key_retired"


def _reason(row: tuple[Any, ...], merge: dict[str, Any] | None, lapsed: str | None) -> str | None:
    """Why the request does not go on as it stands, a lower-case code, None while nothing holds it: a void request's
    reason (`stale_head`, `expired`, ...); a refused merge request's reason (`release_unapproved`,
    `release_untrusted`, ...); else why a stored approval no longer counts (`key_not_allowlisted`, `key_retired`)."""
    if row[5] == "void":
        return cast(str, row[6])
    if merge is not None and merge["state"] in ("refused", "failed") and merge["reason"]:
        return str(merge["reason"])
    return lapsed


def list_requests(
    connection: Connection, user: UUID, wg: UUID, *, repo: str, number: int, now: datetime
) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/release-approvals?repo=&number=` (module docstring)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    if repo.lower() != REPO:
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    rows = connection.execute(_LIST, (wg, number, SHOWN)).fetchall()
    target = gate.bound_target(connection, wg)
    return {"requests": _views(connection, rows, now), "target": None if target is None else str(target)}


def _void(connection: Connection, row: tuple[Any, ...], reason: str, *, user: UUID, now: datetime) -> None:
    """Void the open request `row` (module docstring); it keeps its approvals."""
    done = connection.execute(
        f"UPDATE hub.release_request SET state = 'void', reason = %s, updated_at = %s WHERE id = %s"
        f" AND state = 'open' RETURNING {_COLUMNS}",
        (reason, now, row[0]),
    ).fetchone()
    if done is not None:
        _audit(connection, done, "void", user=user, now=now, count=counting(connection, [row[0]])[row[0]])


def _proposal(connection: Connection, wg: UUID, body: Approval, release: Release) -> None:
    """Step 4 of the module docstring."""
    untrusted = gate.trusted_target(connection, wg, body.target)
    if untrusted is not None:  # the one production target an operator bound on the hub's host (`release.trust`)
        raise HubError("conflict", detail={"reason": untrusted})
    meta = targets.proposal_meta(connection, wg, body.target, body.seq)
    key = targets.device_signing_key(connection, wg, body.target)
    if meta is None or key is None:
        raise HubError("conflict", detail={"reason": "proposal_unknown"})
    if meta.request != release.request_id or meta.not_after != release.not_after:
        raise HubError("conflict", detail={"reason": "proposal_mismatch"})
    failed = False
    try:
        blob = sshsig.blob_of_armored(body.proposal_sig)
        sshsig.verify_ed25519(blob, release.text.encode("ascii"), key, sshsig.NS_PROPOSAL)
    except CryptoError:
        failed = True
    if failed:
        raise HubError("conflict", detail={"reason": "proposal_mismatch"})


def _moved(
    connection: Connection, org: UUID, release: Release, row: tuple[Any, ...] | None, now: datetime
) -> str | None:
    """Steps 5 and 6: the expiry, the facts of now, and for a stored request what the reader observed since its
    creation, also when reverted now (`facts.moved_since`); None when nothing moved."""
    if now >= release.not_after:
        return "expired"
    moved = facts.check(connection, org, release, now)
    if moved is None and row is not None:
        moved = facts.moved_since(connection, org, release, cast(datetime, row[8]))
    return moved


def _given(
    connection: Connection,
    row: tuple[Any, ...] | None,
    body: Approval,
    release: Release,
    fingerprint: str,
    *,
    user: UUID,
    renews: bool,
    agent: UUID | None = None,
) -> list[tuple[Any, ...]]:
    """Steps 9 and 10 after the key's checks: the request's stored approvals, refusing the same key with another
    signature (`key_used`; a repetition was answered before every other check), a request no longer open
    (`request_ordered`) and an approval whose sealed signature entry the approving person `user` did not store in the
    device's mailbox (`signature_undelivered`, device first; an entry another member stored never counts). The first two
    refuse nothing when the approval `renews` a request whose merge was refused (`review.renews`)."""
    given = [] if row is None else connection.execute(_APPROVALS, ([row[0]],)).fetchall()
    if not renews and any(item[1] == fingerprint for item in given):
        raise HubError("conflict", detail={"reason": "key_used"})
    if not renews and row is not None and row[5] != "open":
        raise HubError("conflict", detail={"reason": "request_ordered"})
    if not delivered(connection, body.target, release.request_id, fingerprint, user, agent):
        raise HubError("conflict", detail={"reason": "signature_undelivered"})
    return list(given)


def _stored(connection: Connection, row: tuple[Any, ...], user: UUID, body: Approval) -> bool:
    """The caller's approval with exactly this credential and signature is stored for the request `row` already: a
    retry after a lost reply, answered with the stored state whatever happened since (ordered, merged, void). Of an
    agent it is the approval stored on the same proof (`_REPEATED_PROOF`)."""
    if body.proof is not None:
        params = {"release": row[0], "user": user, "proof": body.proof[0]}
        return connection.execute(_REPEATED_PROOF, params).fetchone() is not None
    raw = b64url_decode(body.credential_id)
    if raw is None:
        return False
    params = {"release": row[0], "user": user, "credential": raw, "signature": body.signature}
    return connection.execute(_REPEATED, params).fetchone() is not None


def _keep(connection: Connection, gesture: tuple[Any, ...], used: bytes) -> None:
    """Store a verified approval; given again with a key that approved before, the stored one stays and still counts,
    and the new gesture goes to `hub.release_approval_again`, where it adds none. First its gesture `used` (`_gesture`):
    one used before, also by a call that committed while this one ran, is refused `key_used`, and the transaction
    writes nothing of it."""
    kept = (gesture[6], used, gesture[0], gesture[2], gesture[3], gesture[8])
    if connection.execute(_GESTURE, kept).fetchone() is None:
        raise HubError("conflict", detail={"reason": "key_used"})
    added = connection.execute(
        "INSERT INTO hub.release_approval (id, release_id, org_id, wg_id, person_id, credential_id, fingerprint,"
        " signature, at, agent_id, agent_gen, proof_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (release_id, fingerprint) DO NOTHING RETURNING id",
        gesture,
    ).fetchone()
    if added is None:
        connection.execute(_AGAIN, gesture)


def _repeat(
    connection: Connection, statement: str, *, user: UUID, wg: UUID, release: Release, body: Approval, now: datetime
) -> tuple[tuple[Any, ...] | None, Approved | None]:
    """The request of the text (`statement`: read or locked) and, for a retry of a stored approval, its answer: the
    stored state, no second count, no new gesture, nothing written."""
    row = connection.execute(statement, (wg, release.request_id)).fetchone()
    if row is None or not _stored(connection, row, user, body):
        return row, None
    unchanged()
    return row, Approved(_views(connection, [row], now)[0])


def _point(connection: Connection, user: UUID, credential: str) -> bytes:
    """Step 8: the point of the caller's active approval key `credential` (unpadded base64url)."""
    raw = b64url_decode(credential)
    if raw is None or b64url_encode(raw) != credential:
        raise HubError("credential_invalid")
    row = connection.execute(_KEY, {"credential": raw, "user": user}).fetchone()
    if row is None or not usable(bytes(row[0])):
        raise HubError("credential_invalid")
    return bytes(row[0])


def _own(connection: Connection, principal: Principal | None, user: UUID, body: Approval) -> production.Bound | None:
    """Who approves: None for a person, who names their approval key and sends its signature; for an agent the agent
    itself with its own approval key (`agents.production.own_bound`, `400 credential_invalid` without an active one),
    which names no credential. A body of the other form is `400 request_invalid`."""
    if principal is None or principal.kind != "agent":
        if not body.credential_id or not body.signature or body.proof is not None:
            raise HubError("request_invalid", detail={"pointers": ["/credential_id"]})
        return None
    agent = principal.attributes.get("agent_id")
    if body.credential_id or not isinstance(agent, UUID) or (body.proof is None) != (not body.signature):
        raise HubError("request_invalid", detail={"pointers": ["/agent_proof"]})
    own = production.own_bound(connection, agent, user)
    if own is None:
        raise HubError("credential_invalid")
    return own


def _ask(org: UUID, release: Release) -> proof.Ask:
    """What an agent proves to approve a release: the act `release_approve` on the request of the text in its
    organization, over exactly the text."""
    return proof.Ask.in_org(production.APPROVE, org, release.request_id, release.text.encode("ascii"))


def _signed(  # noqa: PLR0917 - one approval: whose, which body and text, the relying party and the agent
    connection: Connection, user: UUID, body: Approval, release: Release, rp: gate.Relying, own: production.Bound | None
) -> tuple[str, bytes]:
    """Steps 8 and 9 up to the gesture: the fingerprint of the key whose signature verifies over the text and that the
    device allowlists, and what marks this approval as given once. Of a person the passkey and its gesture
    (`_gesture`); of an agent its own key (`gate.verify_agent`, the list of the keys of agents) and its proof, whose
    challenge the hub accepts once (`_proven`)."""
    if own is None:
        point = _point(connection, user, body.credential_id)
        fingerprint = gate.verify_approval(body.signature, release.text, point, rp)
    else:
        fingerprint = gate.verify_agent(body.signature, release.text, own.sig_pub)
    if not gate.listed(fingerprint, own):  # a registered key counts only once the device allowlists it
        raise HubError("forbidden", detail={"reason": "key_not_allowlisted"})
    if own is not None and body.proof is not None:
        return fingerprint, hashlib.sha256(b"agent_proof:" + body.proof[0].bytes).digest()
    used = _gesture(body.signature)
    if connection.execute(_GESTURE_USED, (fingerprint, used)).fetchone() is not None or _used_unparsed(
        connection, fingerprint, used
    ):
        raise HubError("conflict", detail={"reason": "key_used"})  # the same gesture in another encoding
    return fingerprint, used


def _proven(  # noqa: PLR0917 - one proof: who, whose key, which proof, which act and the time
    connection: Connection,
    principal: Principal | None,
    own: production.Bound | None,
    body: Approval,
    ask: proof.Ask,
    now: datetime,
) -> list[Notification]:
    """The proof of the agent that approves, as the last step of the approval, after every row lock of it (the audit
    lock, then the agent's row: `agents.fullaccess`, **Locks**): its signature over the hub's challenge for exactly
    this text (`proof.prove`: `401 signature_invalid`, `400 challenge_mismatch` for one used or expired, `401
    key_revoked`, `403 forbidden` for an agent without full access), the act on it (`proof.act_on`), and the agent is
    still the one the approval names, with the same approval key (`400 credential_invalid`). A refusal here rolls the
    whole approval back. The notification of the person; nothing for a person's own approval."""
    if principal is None or own is None or body.proof is None:
        return []
    agent = proof.prove(connection, principal, body.proof[0], ask, body.proof[1], now)
    told = proof.act_on(connection, agent.agent_id, agent.user_id, body.proof[0], ask, now)
    if production.own_bound(connection, own.agent_id, own.user_id) != own:
        raise HubError("credential_invalid")
    return told


def _insert_request(
    connection: Connection, *, org: UUID, wg: UUID, body: Approval, release: Release, user: UUID, now: datetime
) -> tuple[Any, ...]:
    row = connection.execute(
        "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,"
        " proposal_sig, issued, not_after, state, created_by, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s,"
        f" %s, %s, %s, %s, %s, %s, %s, %s, 'open', %s, %s, %s) RETURNING {_COLUMNS}",
        (
            UUID(uuid7(int(now.timestamp() * 1000))),
            release.request_id,
            org,
            wg,
            release.pull,
            release.base,
            release.head,
            release.tree,
            body.target,
            body.seq,
            release.text,
            body.proposal_sig,
            release.issued,
            release.not_after,
            user,
            now,
            now,
        ),
    ).fetchone()
    return cast(tuple[Any, ...], row)


def _order(
    connection: Connection,
    row: tuple[Any, ...],
    release: Release,
    *,
    grant: UUID | None,
    scope: Scope,
    admitted: personal.Admitted | None,
    request: RequestRow | None,
    ended: list[UUID],
) -> tuple[Any, ...]:
    """The merge order of the approval that completes the count (module docstring), in the caller's transaction;
    an order given again is keyed by the refused merge request it follows. `ended` collects the merge requests the
    order ends (`Approved.ended`)."""
    key = release.request_id[:48] if row[7] is None else cast(UUID, row[7]).hex
    if admitted is not None:
        merge = personal.order(
            connection,
            scope,
            release,
            admitted,
            wg=cast(UUID, row[3]),
            slot=cast(UUID, row[0]),
            key=f"release-{key}",
            request=None if request is None else request.id,
            ended=ended,
        )
    else:
        merge = requests.insert_release(
            connection,
            org=scope.org,
            wg=cast(UUID, row[3]),
            repo=REPO,
            number=release.pull,
            base=BRANCH,
            head=release.head,
            actor=scope.person,
            grant=grant,
            key=f"release-{key}",
            now=scope.now,
        )
    holding = connection.execute(_HOLDING, {"merge": merge[0], "release": row[0]}).fetchall()
    owned = any(owner for owner, _not_after in holding)
    if (owned and merge[14] != "merged") or any(scope.now < not_after for _owner, not_after in holding):
        # the record of this merge is the order of another release text (`requests._end_proven`,
        # `requests._MERGED_AT`) that can still be carried out: its merge still decides, or a text that owns or refers
        # to a record of the merge is still valid for its rollout - one valid approval, one rollout, whatever text asks
        raise HubError("conflict", detail={"reason": "request_ordered"})
    # a recorded merge whose every ordering text expired: this text refers to that one record without owning it, so a
    # valid text can always roll the merge out, and the merge keeps one record (follow-up of #4452, point 3 of the
    # second analysis); the trigger `release_request_one_rollout` refuses the same in the database to a hub that
    # still reads the owner alone
    done = connection.execute(
        "UPDATE hub.release_request SET state = 'ordered', merge_request_id = %s, merge_owner = %s, updated_at = %s"
        f" WHERE id = %s RETURNING {_COLUMNS}",
        (merge[0], not owned, scope.now, row[0]),
    ).fetchone()
    return cast(tuple[Any, ...], done)


def _merged_there(connection: Connection, org: UUID, release: Release, now: datetime) -> tuple[str | None, str | None]:
    """Steps 5 and 6 of a rollout: the merge commit GitHub made of the text's release, or why there is none."""
    if now >= release.not_after:
        return None, "expired"
    sha, reason = personal.merged_as(connection, org, release.pull, release)
    return sha, reason or None


def _admitted(
    connection: Connection, scope: Scope, wg: UUID, release: Release, body: Approval, *, merged: str | None
) -> tuple[exception.Excepted | None, personal.Admitted | None]:
    """Step 5 after the facts: the exception of the approval, or the person's own act."""
    if body.act is not None:
        return None, overview.admit_own(connection, scope, wg, release, body.act, merged=merged)
    if freeze.frozen(connection, scope.org):
        raise HubError("conflict", detail={"reason": "frozen"})
    given = overview.admit(connection, scope.org, wg, release, body.exception, user=scope.person, now=scope.now)
    return given, None


def _renews(connection: Connection, row: tuple[Any, ...] | None, merged: str | None, *, own: bool) -> bool:
    """The approval orders again after a refused merge (`review.renews`); the rollout of a merge made on GitHub
    follows every order that ended without a merge. The person's own act (`own`) also orders again while the request
    it ordered only waits for the hub's facts (`requests.gives_way`): the executor's request a cancel stopped (Review 2
    of #4445 at 3f45d4e5, finding 4: before, the key that approved it was refused `key_used` and the text
    `request_ordered`), the person's GitHub refused, or the person's a cancel marked before its write. Its insert ends
    that request first, so the platform never holds the person's next merge back where GitHub lets it through. A
    renewal still needs the person's verified signature of the text with an allowlisted key of their own (`approve`), a
    repetition of a stored signature is answered from the store and orders nothing (`_repeat`), and the new request
    carries the uncertainty of the one it ends (`unconfirmed_at`), so no merge is ordered twice by the platform."""
    if row is None or row[7] is None:
        return False
    if own and requests.gives_way(connection, row[7]):
        return True
    return review.renews(connection, row[7]) or (merged is not None and personal.ended(connection, row[7]))


def _release(
    connection: Connection, scope: Scope, body: Approval, *, slot: UUID, root_key: bytes, agent: UUID | None = None
) -> RequestRow | None:
    """The device request the ordering approval releases to the central executor, None without one. `agent`: the agent
    with full access that approves, which signed the request of the review itself."""
    if body.act is not None and body.act.request is not None:
        return personal.request(connection, scope, body.act.request, slot=slot, root_key=root_key)
    if body.review is None:
        return None
    return review.release(connection, scope.person, body.review, scope.now, slot=slot, root_key=root_key, sender=agent)


def approve(
    connection: Connection,
    user: UUID,
    wg: UUID,
    body: Approval,
    *,
    now: datetime,
    rp: gate.Relying,
    root_key: bytes,
    session: bool = False,
    principal: Principal | None = None,
) -> Approved:
    """`POST /v1/workgroups/{wg}/release-approvals` (module docstring): the answer, or the refusal to raise after the
    caller committed (a void request is kept void). `root_key`: the platform root key that judges the central executor
    of the review (`review.release`). `principal`: the caller, whose agent with full access approves with its own
    proof (**The person's agent with full access**)."""
    rights.require(connection, user, rights.WG_WRITE, wg_id=wg, write=True)
    if session:
        raise HubError("mode_needs_instruction")
    release = parse(body.text)
    org = cast(UUID, rights.wg_org(connection, wg))
    grant = grants.covering(connection, wg, person=user, repo=REPO, base=BRANCH, now=now)
    if grant is None and body.act is None:
        raise HubError("forbidden", detail={"reason": "no_grant"})
    own, ask = _own(connection, principal, user, body), _ask(org, release)
    if principal is not None and own is not None and body.proof is None:
        return Approved({"proof": proof.issue(connection, principal, ask, now)})  # the challenge of the agent's proof
    if own is not None:
        body = replace(body, credential_id=b64url_encode(production.key_id(own.sig_pub)))
    _, repeated = _repeat(connection, _READ_BY_TEXT, user=user, wg=wg, release=release, body=body, now=now)
    if repeated is not None:  # before any lock: a row lock alone would make the transaction write
        return repeated
    requests.lock_pull(connection, org, REPO, release.pull)
    row, repeated = _repeat(connection, _BY_TEXT, user=user, wg=wg, release=release, body=body, now=now)
    if repeated is not None:  # the same call, stored while this one waited for the lock
        return repeated
    if row is not None and row[5] == "void":
        raise HubError("conflict", detail={"reason": "request_void"})
    _proposal(connection, wg, body, release)
    merged, moved = (
        _merged_there(connection, org, release, now)
        if body.rollout
        else (None, _moved(connection, org, release, row, now))
    )
    if moved is not None:
        if row is not None and moved in VOIDING:
            _void(connection, row, moved, user=user, now=now)
        return Approved(refusal=HubError("conflict", detail={"reason": moved}))
    scope = Scope(user, org, now)
    excepted, admitted = _admitted(connection, scope, wg, release, body, merged=merged)
    fingerprint, used = _signed(connection, user, body, release, rp, own)
    by = None if own is None else own.agent_id
    renews = _renews(connection, row, merged, own=body.act is not None)
    given = _given(connection, row, body, release, fingerprint, user=user, renews=renews, agent=by)
    if row is None:
        row = _insert_request(connection, org=org, wg=wg, body=body, release=release, user=user, now=now)
    # a renewal starts the approvals anew, so its exception is compared with none given before
    exception.same(connection, row[0], 0 if renews else len(given), excepted)
    count = _count([*given, (row[0], fingerprint, user, now, body.signature, True, by)])
    orders = count >= gate.REQUIRED  # else the request stays open: another allowlisted key may still approve
    ended: list[UUID] = []
    # every audit row of the approval is kept back (`held`) until the order took its row locks: the global audit lock
    # comes last, as in the settlements, which lock a merge request's row and then audit (follow-up of #4452, point 2
    # of the second analysis: the rollout held the audit lock from its first row and then waited for that row)
    with held(connection):
        # the device request before the first audit row, as every other path locks them (`review`, module
        # docstring); its own audit row is kept back as well (`requests.store.create_request`), and so are those of the
        # device requests it expires or replaces (`requests.store.audit_state`, Review 1 of #4464)
        released = _release(connection, scope, body, slot=row[0], root_key=root_key, agent=by) if orders else None
        gesture = (
            UUID(uuid7(int(now.timestamp() * 1000))),
            row[0],
            org,
            wg,
            user,
            b64url_decode(body.credential_id),
            fingerprint,
            body.signature,
            now,
            by,
            None if own is None else own.gen,
            None if body.proof is None else body.proof[0],
        )
        _keep(connection, gesture, used)
        exception.store(
            connection,
            approval=gesture[0],
            release=row[0],
            org=org,
            wg=wg,
            person=user,
            number=release.pull,
            head=release.head,
            found=excepted,
            now=now,
        )
        _audit(connection, row, "approved", user=user, now=now, count=count, own=own, fingerprint=fingerprint)
        if orders:
            row = _order(
                connection, row, release, grant=grant, scope=scope, admitted=admitted, request=released, ended=ended
            )
            if released is not None and body.review is not None:
                review.keep(connection, row, released, now)
            named = {"fingerprint": fingerprint, "written_by": review.APP if admitted is None else review.PERSON}
            _audit(connection, row, "ordered", user=user, now=now, count=count, own=own, **named)
        told = _proven(connection, principal, own, body, ask, now)
    return Approved(_views(connection, [row], now)[0], released=released, ended=tuple(ended), told=tuple(told))
