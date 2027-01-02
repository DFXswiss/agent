"""The GitHub approval a release approval orders (ADR-1821 section 7): the hub's side of the device request
`github.release_review`.

GitHub's ruleset of `main` asks for one approving review. The person who approves a release with their passkey orders it
with the same act: the browser seals a request to the central executor (ADR-538) and hands it in with the approval
(`POST /v1/workgroups/{wg}/release-approvals`, `review`). The hub never sees the review's content; the central executor
checks everything itself, the passkey signature included, and submits the review through the platform's GitHub App in
the person's name (`agent_runner.github.release_review`). The person needs no GitHub account. No other device takes the
request, neither of the platform nor of an organization (`requests.store.CENTRAL_ONLY`).

- `release`: stores the request and thereby releases it to the executor, in the transaction in which the approval was
  verified and only when that approval orders the merge. `POST /v1/device-requests` refuses the kind
  (`requests.store.APPROVAL_ONLY`), so no other route creates one. A refused approval stores nothing. The request is
  created before the first audit row of the approval: every other path locks request rows before the audit chain.
- `keep`: ties the request to the release and the merge request it belongs to (`hub.release_review`).
- `ask`: whether the executor may write now (`POST /v1/device/requests/{id}/release-review`), below.
- `record`: the executor's outcome, a plain code beside its sealed answer, before the answer's audit row. `given` moves
  the pull request's `changed_at`, so the reader builds its facts anew (a live merge request makes them due first), and
  is one `pr.release_approval` audit row `reviewed`: the approving review stands at GitHub for this person's approval.
  Who writes is named with `ordered`; the hub cannot tell whether this request wrote or a review given before stands.
- `of_merge`: what the merge waits for (`agent_hub.merging.executor`); `views`: what the release page shows.

A request that ended or expired without an outcome is `review_unanswered`: nobody knows whether a review was written,
and the person may still approve at GitHub by hand, so the bounded wait of the merge goes on. The same holds when the
approval ordered no review (an older browser, no central executor online).

**The executor reads nothing at GitHub** (rule E-93, points 3 and 8). The hub judges from its own database
alone, kept by the job `release.facts`, and answers one of three states, always with the accounts whose approval of
exactly the released commit it keeps (`approved`, and `no_access` for those GitHub does not count) and with
`release`, the ID of the approved release request (`text.request_id`: the SHA-256 of the text whose passkey approval
the hub verified). The hub cannot open the sealed body, so the executor compares that ID with the text of the body
and writes for no other text: what the hub judged and what is written are the same release.


- `ended`: the text expired (`expired`), the pull request is not open from `staging` into `main` (`not_open`), its
  head (`stale_head`) or `main` (`stale_base`) is not the approved one or was another since the approval, or another
  approval of the release took the request's place (`replaced`, without a `release`), or the request had its
  `MAX_WRITES` writes and facts read after the last one are kept (`exhausted`), or the approval of the agent that
  signed the request does not count (`unapproved`, **The agent that approved**): no review is written any more;
- `wait`: the facts are missing or older than `facts.MAX_AGE` (`facts_missing`), or an earlier write for this commit
  is not confirmed (`unconfirmed`): the facts kept so far were not read later than `SETTLE` after it;
- `write`: one write, recorded as `written_at` in the same transaction, before the executor sends anything.

So a write whose answer was lost, also by a restart of the executor or before a renewed approval, is followed by
another one only once facts read after it show that no review came of it. The executor compares the lists with the App's
bot account, which its record names. The merge tree is not judged
here: it follows from the head and the base, and the merge checks it again (`gate.check_merge`).

**The agent that approved** (ADR-5312 section 9). A request that the person's agent with full access signed stands for
that agent's own approval of the release. The hub serves such a request only while the agent is active
(`requests.store.serves`), so the question of a revoked agent's request is refused and the executor writes nothing.
Beyond that `ask` answers `ended` with `unapproved` unless the agent's approval of this release still counts: the agent
is active with the generation the approval is stored with, its key is still its approval key, and the device still
allowlists that key (`standing`). Every answer names in `agent` the agent and the generation the approval is stored
with, null for a request the person signed; the executor compares both with the agent its verified log proves. An
executor that gets no answer writes nothing.

**Again after a failure.** A merge request that was refused for want of the review, or because the head did not pass the
merge assessment (`RENEWABLE`), does not use the release request up: while the text is valid and nothing moved, the
person fixes the cause and approves the same text again with a new gesture (`approvals.approve`), which passes only what
the page offers at that moment (`overview.admit`). That approval orders a new merge request, and `keep` puts its review
in the place of the last one; the row history keeps the earlier one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.auth.approval_keys import COUNTS
from agent_hub.automerge import release_hold
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.merging.policy import APPROVALS_MISSING
from agent_hub.personacts.outcomes import REFUSALS
from agent_hub.release import facts, gate
from agent_hub.release.text import REPO, parse
from agent_hub.requests import store

Connection = psycopg.Connection[Any]
KIND = store.RELEASE_REVIEW
GIVEN = "given"
APP, PERSON = "app", "person"
"""Who writes the approval and the merge of a release at GitHub (`written_by` of `pr.release_approval`): the platform's
GitHub App in the approving person's name, or the person's own account (`act`, ADR-3726)."""
FACTS_MISSING = gate.FACTS_MISSING
"""The hub had no fresh facts of the pull request while the review, or the merge after it, waited for them."""
SETTLE = timedelta(seconds=60)
"""How much later than a write the facts must have been read to show that no review came of it: the executor ends its
write at most 40 seconds after it asked (`agent_runner.github.release_review`, `GRANT_S` and `WRITE_S`), and GitHub
may still finish what it received."""
MAX_WRITES = 3
"""The most writes of one request the hub lets happen: a write is repeated only after facts that show no review."""
FAILURES = frozenset(
    {
        "review_not_connected",
        "review_no_access",
        "review_refused",
        "review_stale",
        "review_invalid",
        "review_unreachable",
        FACTS_MISSING,
    }
)
"""Why the central executor reports no review (`hub.release_review.outcome`)."""
OUTCOMES = FAILURES | {GIVEN}
UNANSWERED = "review_unanswered"
"""The request ended or expired without an outcome (module docstring); never stored."""
UNASSESSED = frozenset({"assessment_failed", "checks_not_green"})
"""The head did not pass the assessment (`merging.executor._failed`): a check that is red, missing or runs, an exception
that no longer holds (`release.exception`) or GitHub's own word on the merge (`release.merge_word`), each named among
the blockers of the request. Each can turn on the same head, so the same text can be approved again; where it needs
another head, the text is void."""
RENEWABLE = FAILURES | UNASSESSED | REFUSALS | {UNANSWERED, APPROVALS_MISSING}
"""The reasons of a refused merge request after which the same release text may be approved again (module
docstring); `REFUSALS`: the merge of the person's own account did not happen (ADR-3726)."""
RENEWS = "SELECT 1 FROM hub.merge_request WHERE id = %s AND state = 'refused' AND reason = ANY(%s)"
OF_MERGE = (
    "SELECT v.release_id IS NOT NULL, v.outcome, v.outcome_at, coalesce((f.facts ->> 'approvals')::integer > 0, false),"
    f" f.facts ->> '{release_hold.KEY}'"
    " FROM hub.merge_request m LEFT JOIN hub.release_review v ON v.merge_request_id = m.id"
    " LEFT JOIN hub.core_repo r ON r.org_id = m.org_id AND r.full_name = m.repo AND r.unlisted_at IS NULL"
    " AND r.coordinated"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = r.id AND f.number = m.number AND f.head_sha = m.head_sha"
    " WHERE m.id = %s"
)
"""The review of a merge request, and what the kept facts of its head say about the approval: unique keys only."""
VIEWS = (
    "SELECT v.release_id, v.outcome, v.outcome_at, d.state, d.expires_at FROM hub.release_review v"
    " JOIN hub.release_request q ON q.id = v.release_id AND q.merge_request_id = v.merge_request_id"
    " JOIN hub.device_request d ON d.id = v.request_id WHERE v.release_id = ANY(%s)"
)
"""The reviews of the releases' present merge requests: an approval given again without one shows none."""
RECORD = (
    "UPDATE hub.release_review v SET outcome = %s, outcome_at = %s FROM hub.release_request q"
    " WHERE v.request_id = %s AND v.outcome IS NULL AND q.id = v.release_id RETURNING q.org_id, q.number, q.id,"
    " q.wg_id, v.person_id, q.state, q.reason,"
    " (SELECT count(*) FROM hub.release_approval a WHERE a.release_id = q.id)"
)
ASKED = (
    "SELECT q.org_id, q.text, q.created_at, f.head_sha, f.approved_by, f.approved_no_access, f.read_at,"
    " (SELECT max(w.written_at) FROM hub.release_request s JOIN hub.release_review w ON w.release_id = s.id"
    " WHERE s.wg_id = q.wg_id AND s.number = q.number AND s.head = q.head), v.writes, q.request_id"
    " FROM hub.release_review v JOIN hub.release_request q ON q.id = v.release_id"
    " LEFT JOIN hub.release_fact f ON f.org_id = q.org_id AND f.number = q.number"
    " WHERE v.request_id = %s AND v.outcome IS NULL"
)
"""What `ask` judges beside `facts.check`: the approved text, the kept approvals and the newest write for the same
commit, also one of an earlier release request (the unique keys, and `release_request_number` for the few requests of
the pull request)."""
ONE_BY_ONE = (
    "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(q.wg_id::text || ':' || q.number || ':' || q.head, 1821))"
    " FROM hub.release_review v JOIN hub.release_request q ON q.id = v.release_id WHERE v.request_id = %s"
)
"""Two requests for the same commit (an earlier release text whose request still runs) are answered one after the
other, so the second sees the first one's write. Only `ask` takes this lock, after its request row, so it closes no
circle with another one."""
OF_AGENT = (
    f"SELECT a.agent_gen, a.fingerprint, {COUNTS} FROM hub.release_review v"
    " JOIN hub.release_approval a ON a.release_id = v.release_id AND a.person_id = v.person_id"
    " WHERE v.request_id = %s AND a.agent_id = %s ORDER BY a.at DESC LIMIT 1"
)
"""The newest approval the agent that signed the request gave for its release: the generation it is stored with, its
key's fingerprint and whether it still counts (`auth.approval_keys.COUNTS`). The unique key of the review and the few
approvals of its release."""
UNAPPROVED = "unapproved"
"""The request was signed by an agent whose approval of the release does not count (any more): no review is written."""
WRITES = "UPDATE hub.release_review SET written_at = %s, writes = writes + 1 WHERE request_id = %s"
MOVED = (
    "UPDATE hub.core_pull p SET changed_at = %(at)s FROM hub.core_repo r WHERE r.org_id = %(org)s"
    " AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated AND p.repo_id = r.id"
    " AND p.number = %(number)s"
    " AND (p.changed_at IS NULL OR p.changed_at < %(at)s)"
)


@dataclass(frozen=True)
class Review:
    """The review a merge request waits for: whether its approval ordered one, its outcome (None: none yet),
    its time, whether the facts of the head count an approval at GitHub, whoever gave it, and what those facts say about
    GitHub's hold (`agent_hub.automerge.release_hold`, None: nothing of the review)."""

    ordered: bool
    outcome: str | None
    at: datetime | None
    approved: bool
    hold: str | None

    @property
    def failure(self) -> str | None:
        """Why no review came, None once it was given or somebody approved at GitHub."""
        if self.approved or self.outcome == GIVEN:
            return None
        return self.outcome or (UNANSWERED if self.ordered else APPROVALS_MISSING)


def release(
    connection: Connection,
    user: UUID,
    envelope: dict[str, Any],
    now: datetime,
    *,
    slot: UUID,
    root_key: bytes,
    sender: UUID | None = None,
) -> store.RequestRow:
    """Store the sealed request of the approving person and release it to the central executor it is sealed to (module
    docstring; any other device is refused, `requests.store.require_central`, judged by the platform root key
    `root_key`); `slot` is the release request, so the reviews of two releases never replace each other. A request
    stored before is refused (`id_conflict`): it belongs to another approval. `sender`: the person's agent with full
    access that approved and signed the request, None for the person."""
    created = store.create_request(
        connection, user, envelope, now, slot=slot, root_key=root_key, kinds=store.APPROVAL_ONLY, sender=sender
    )
    if created.replayed:
        raise HubError("id_conflict")
    if created.row.follows:
        raise HubError("params_invalid", detail={"pointers": ["/review/header/follows"]})
    return created.row


def keep(connection: Connection, row: tuple[Any, ...], request: store.RequestRow, now: datetime) -> None:
    """The review of the ordered release request `row` (`approvals._COLUMNS`), in the place of the one of a merge
    request that was refused (`RENEWABLE`, module docstring); `written_at` stays, so the last write is
    confirmed before another one, and the writes are counted anew."""
    connection.execute(
        "INSERT INTO hub.release_review (release_id, org_id, wg_id, request_id, merge_request_id, person_id, device_id,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (release_id) DO UPDATE SET"
        " request_id = EXCLUDED.request_id, merge_request_id = EXCLUDED.merge_request_id,"
        " person_id = EXCLUDED.person_id, device_id = EXCLUDED.device_id, outcome = NULL, outcome_at = NULL,"
        " writes = 0, created_at = EXCLUDED.created_at",
        (row[0], row[2], row[3], request.id, row[7], request.user_id, request.device_id, now),
    )


def _judged(connection: Connection, row: tuple[Any, ...], now: datetime) -> tuple[str, str | None]:
    """The state and its reason (module docstring) for the row of `ASKED`."""
    org, text, created, _head, approved, _no_access, read_at, written, writes, _release = row
    release = parse(text)
    if now >= release.not_after:
        return "ended", "expired"
    moved = facts.moved_since(connection, org, release, created) or facts.check(connection, org, release, now)
    if moved in ("not_open", "stale_head", "stale_base"):
        return "ended", moved
    if moved == "facts_missing" or approved is None:
        return "wait", "facts_missing"
    if written is not None and read_at <= written + SETTLE:
        return "wait", "unconfirmed"
    if writes >= MAX_WRITES:
        return "ended", "exhausted"
    return "write", None


def standing(connection: Connection, request: UUID, agent: UUID | None) -> tuple[bool, dict[str, Any] | None]:
    """Whether the approval behind the request still lets a review be written, and the agent it is stored for
    (**The agent that approved**): always for a request the person signed; for one an agent signed only while that
    agent's own approval of the release counts and the device still allowlists its key."""
    if agent is None:
        return True, None
    found = connection.execute(OF_AGENT, (request, agent)).fetchone()
    if found is None or not found[2] or not gate.listed(found[1], agent):
        return False, None
    return True, {"id": str(agent), "gen": found[0]}


def ask(connection: Connection, request: UUID, now: datetime, *, agent: UUID | None = None) -> dict[str, Any]:
    """`POST /v1/device/requests/{id}/release-review`: what the central executor may do now for the locked, active
    request (module docstring); `write` is recorded before it is answered. `agent`: the agent that signed the request,
    None for one the person signed."""
    connection.execute(ONE_BY_ONE, (request,))
    row = connection.execute(ASKED, (request,)).fetchone()
    if row is None:
        return {"state": "ended", "reason": "replaced", "release": None, "approved": [], "no_access": [], "agent": None}
    holds, named = standing(connection, request, agent)
    state, reason = _judged(connection, row, now) if holds else ("ended", UNAPPROVED)
    if state == "write":
        connection.execute(WRITES, (now, request))
    ours = row[3] == parse(row[1]).head  # approvals of another head say nothing about this one
    return {
        "state": state,
        "reason": reason,
        "release": row[9],
        "approved": list(row[4] or []) if ours else [],
        "no_access": list(row[5] or []) if ours else [],
        "agent": named,
    }


def record(connection: Connection, request: UUID, outcome: str, now: datetime) -> None:
    """The executor's outcome of the request (module docstring); the first one stays."""
    found = connection.execute(RECORD, (outcome, now, request)).fetchone()
    if found is None or outcome != GIVEN:
        return
    org, number, release_id, wg, person, state, reason, count = found
    reread(connection, org, number, now)
    detail = {"event": "reviewed", "pull": int(number), "state": state, "reason": reason, "count": int(count)}
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=person,
            action="pr.release_approval",
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="release_request",
            target_id=str(release_id),
            detail=detail,
        ),
    )


def reread(connection: Connection, org: UUID, number: int, now: datetime) -> None:
    """Make the reader build the facts of the release pull request anew: it changed at `now` as far as the hub knows."""
    connection.execute(MOVED, {"at": now, "org": org, "repo": REPO, "number": number})


def renews(connection: Connection, merge_request: UUID) -> bool:
    """Whether the merge request ended refused for a reason of `RENEWABLE`, so the release may be approved again (module
    docstring)."""
    return connection.execute(RENEWS, (merge_request, sorted(RENEWABLE))).fetchone() is not None


def of_merge(connection: Connection, merge_request: UUID) -> Review:
    """The review the merge request of origin `release` waits for, also when its approval ordered none."""
    return Review(*cast(tuple[Any, ...], connection.execute(OF_MERGE, (merge_request,)).fetchone()))


def _state(outcome: str | None, at: datetime | None, state: str, expires: datetime, now: datetime) -> dict[str, Any]:
    if outcome is None:
        if state in store.ACTIVE and expires > now:
            return {"state": "waiting", "reason": None, "at": None}
        return {"state": "refused", "reason": UNANSWERED, "at": None}
    given = outcome == GIVEN
    return {
        "state": GIVEN if given else "refused",
        "reason": None if given else outcome,
        "at": format_time(cast(datetime, at)),
    }


def views(connection: Connection, releases: list[UUID], now: datetime) -> dict[UUID, dict[str, Any]]:
    """The state of the GitHub approval of each release request that ordered one (`github_approval`)."""
    rows = connection.execute(VIEWS, (releases,)).fetchall() if releases else []
    return {row[0]: _state(row[1], row[2], row[3], row[4], now) for row in rows}
