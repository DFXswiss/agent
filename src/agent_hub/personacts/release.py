"""A release of DFXswiss/agent a person gives as they may on github.com (ADR-3726, ADR-1821 section 16).

The approval stays what it is: the device's release text, signed with an allowlisted passkey (`release.approvals`). What
changes is what else it takes. A person whose own account may merge the release pull request on GitHub needs no merge
grant of the platform and passes its conditions over, each by its name, in the same step:

- **Open** (`merge`): the person's own account merges the pull request with a merge commit, as the release text says
  (`METHOD`). Only what makes the text wrong refuses: not open, no fresh facts, no merge GitHub computed. The freeze,
  the overview, the checks, the reviews and the workgroup's criteria are conditions, and so is what GitHub's own rules
  hold - a required check, a missing review, a rule, a head behind its base: GitHub judges at the write whether the
  account may pass them.
- **Merged on GitHub** (`rollout`): the person merged there, and the approval orders the rollout of exactly that merge
  alone. The hub takes it when its own facts show the pull request merged at the text's head (`merged_as`); it writes
  nothing on GitHub. A person with a merge grant of `main` needs no named account for it, everybody else a *confirmed*
  one (`rights`): nothing on GitHub judges this act at a write. The device's gate checks the merge commit itself.

`offer` is what the release page offers, stored for every kind of person by the job `personacts.offers` and selected by
`offered`; `admit` is the same judgement for the approval route, made anew from the tables, `order`
stores the act and its merge request (origin `release`, `merge_request.person_act`), `held` is asked before the write:
the same check of the approval the merge executor makes before its own (`release.gate.check_merge`) and the person's
write access to the workgroup, since only the merge grant is not asked for.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.merging import freeze, grants, requests
from agent_hub.orgs import rights as org_rights
from agent_hub.personacts import rights, store
from agent_hub.personacts.store import Judged, Scope
from agent_hub.release import exception, facts, gate, merge_word
from agent_hub.release.text import BRANCH, HEAD_BRANCH, Release, parse, repo_now
from agent_hub.requests import store as device_requests

Connection = psycopg.Connection[Any]
METHOD = "merge"
ON_GITHUB = "merged_on_github"
"""The one condition of a rollout: the platform did not merge the release."""
UNCONFIRMED = "account_unconfirmed"
GRANTED = "granted"
"""The kind of a person with a merge grant of `main`, who needs no account for a rollout (`offer`)."""
NOBODY, NEVER = UUID(int=0), datetime.min.replace(tzinfo=UTC)
"""The scope of a pull request read for no person."""
_OFFER = (
    "SELECT o.offer, o.conditions_total FROM hub.release_own o"
    " JOIN hub.core_repo r ON r.org_id = o.org_id AND r.full_name = %s AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = o.number AND p.head_sha = o.offer ->> 'head'"
    " WHERE o.wg_id = %s AND o.number = %s"
)
"""The stored offer of a release, while it is one for the present head."""
_MERGED = (
    "SELECT p.state, p.base, p.head, p.head_sha, g.merge_sha, f.head_sha, f.parent_base, f.tree"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = p.number AND g.merged"
    " AND g.owner = split_part(r.full_name, '/', 1) AND g.head_sha = p.head_sha"
    " LEFT JOIN hub.release_fact f ON f.org_id = r.org_id AND f.number = p.number"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The pull request, GitHub's merge commit of it and the last facts read while it was open, each by its key: the merge
commit only where the mirror names it for the head the reader keeps, so the rollout never records the merge of another
head (Review 2 of #4452, finding 4, `settle.DUE` alike)."""
_ORDERED = (
    "SELECT 1 FROM hub.release_request q JOIN hub.merge_request m ON m.id = q.merge_request_id"
    " WHERE q.wg_id = %s AND q.number = %s AND q.head = %s AND m.state = 'merged' AND q.not_after > %s LIMIT 1"
)
"""The release of this head was ordered already, by whichever way, under a text that is still valid: once every such
text expired, a new valid text may roll the recorded merge out again (`approvals._order`, follow-up of #4452, point 3
of the second analysis). The release requests of one number and head of a workgroup: a handful."""
_REFUSED = "SELECT 1 FROM hub.merge_request WHERE id = %s AND state IN ('refused', 'cancelled', 'failed')"
_HELD = (
    "SELECT q.text, q.wg_id, m.cancel_requested, a.passed_over, m.id FROM hub.person_act a"
    " JOIN hub.release_request q ON q.id = a.release_id"
    " JOIN hub.merge_request m ON m.person_act = a.id AND m.state = 'queued' AND m.id = q.merge_request_id"
    " WHERE a.id = %s FOR UPDATE OF m"
)
"""Locked until the write is recorded: a cancel (`merging.requests`) comes before it, or finds it written."""
_REQUEST = f"SELECT {requests.COLUMNS} FROM hub.merge_request WHERE id = %s"


@dataclass(frozen=True)
class Given:
    """The person's act in the body of a release approval (`release.models.ActBody`)."""

    passed_over: tuple[str, ...]
    request: dict[str, Any] | None
    """The sealed `github.person_act`; None for a rollout, which writes nothing on GitHub."""
    account: int | None = None
    """The GitHub account the page named (`store.ACCOUNT_CHANGED`), None from a client that names none."""

    @property
    def rollout(self) -> bool:
        return self.request is None


@dataclass(frozen=True)
class Shown:
    """What `release.overview` holds of the pull request: open from `staging` into `main`, its facts fresh and of its
    head, GitHub's merge computed, and the kept overview of exactly this pair."""

    open: bool
    fresh: bool
    computed: bool
    current: bool


@dataclass(frozen=True)
class Admitted:
    """A judged act of an approval: the person's right, the conditions passed over, a rollout's merge commit."""

    right: rights.Right
    conditions: tuple[str, ...]
    merged: str | None = None


def conditions(
    connection: Connection, org: UUID, shown: Shown, found: exception.Found | None, *, draft: bool
) -> Judged:
    """What holds the person's own merge of the open release (module docstring), without the person's right. The `draft`
    is named by the hub's own row, so also while the assessment of the head is unread: the merge marks it ready."""
    if not shown.open:
        return Judged("not_open")
    if not shown.fresh:
        return Judged("facts_missing")
    if not shown.computed:
        conflict = found is not None and merge_word.CONFLICT in found.merge
        return Judged(merge_word.CONFLICT if conflict else merge_word.UNCLEAR)
    codes = [
        code
        for code, applies in (
            ("draft", draft),
            ("frozen", freeze.frozen(connection, org)),
            ("overview_missing", not shown.current),
        )
        if applies
    ]
    if found is None or found.state == exception.UNREAD:
        return Judged(None, (*codes, store.UNREAD))
    codes += found.blockers
    if found.workgroup is not None:
        codes.append(found.workgroup)
    if found.state != exception.GREEN:
        codes.append(f"checks_{found.state}")
    codes += [f"{check.state}: {check.name}" for check in found.open]
    return Judged(None, tuple(dict.fromkeys(codes)), store.NEEDS[store.MERGE])


def merged_as(connection: Connection, org: UUID, number: int, release: Release | None = None) -> tuple[str | None, str]:
    """The merge commit GitHub made of the release pull request, or None and why not. With `release` it must be the
    release of the text: the same head, and where the last facts of that head are kept also their base and tree."""
    row = connection.execute(_MERGED, {"org": org, "repo": repo_now(), "number": number}).fetchone()
    if row is None or tuple(row[:3]) != ("merged", BRANCH, HEAD_BRANCH):
        return None, "not_merged"
    head, sha, fact_head, fact_base, tree = row[3:]
    if release is not None and head != release.head:
        return None, "stale_head"
    if sha is None:
        return None, "facts_missing"
    known = release is not None and fact_head == release.head and tree is not None
    if known and (fact_base, tree) != (cast(Release, release).base, cast(Release, release).tree):
        return None, "stale_tree"
    return str(sha), ""


def _granted(connection: Connection, scope: Scope, wg: UUID) -> bool:
    """The person holds a live merge grant of `main`."""
    return grants.covering(connection, wg, person=scope.person, repo=repo_now(), base=BRANCH, now=scope.now) is not None


def _rollout_right(connection: Connection, scope: Scope, wg: UUID, right: rights.Right) -> str | None:
    """Why the person may not order the rollout of a merge made on GitHub, None when they may (module docstring)."""
    if _granted(connection, scope, wg):
        return None
    return right.refusal(store.NEEDS[store.MERGE]) or (None if right.confirmed else UNCONFIRMED)


def drafted(connection: Connection, org: UUID, number: int) -> bool:
    """The release pull request is a draft, as the hub keeps it."""
    pull = store.pull(connection, Scope(NOBODY, org, NEVER), repo_now(), number)
    return pull is not None and pull.draft


def _unready(pull: store.Pull | None) -> bool:
    """A draft whose node ID the hub does not keep yet: the merge would have to mark it ready first and could not."""
    return pull is not None and pull.draft and pull.node_id is None


def offer(
    connection: Connection,
    org: UUID,
    number: int,
    shown: Shown,
    found: exception.Found | None,
    *,
    wg: UUID,
    now: datetime,
) -> dict[str, Any]:
    """What the release page offers every kind of person (`rights.KINDS`): the act, what is passed over with it, and one
    refusal per kind, also with a confirmed account (`rights.CONFIRMED`) and for a rollout with a merge grant of `main`
    (`GRANTED`), for the head it names. The job `personacts.offers` stores it, and `offered` selects from it."""
    pull = store.pull(connection, Scope(NOBODY, org, NEVER), repo_now(), number)
    node, head = (None, None) if pull is None else (pull.node_id, pull.head_sha)
    if shown.open:
        judged = conditions(connection, org, shown, found, draft=pull is not None and pull.draft)
        reason = judged.refusal or ("facts_missing" if _unready(pull) else None)
        return _offer(store.MERGE, reason, judged.conditions, head=head, needs=judged.needs, node=node)
    sha, unmerged = merged_as(connection, org, number)
    if sha is None:
        return _offer(store.ROLLOUT, unmerged, (), head=head)
    ordered = pull is not None and connection.execute(_ORDERED, (wg, number, pull.head_sha, now)).fetchone() is not None
    return _offer(store.ROLLOUT, "request_ordered" if ordered else None, (ON_GITHUB,), head=head)


def _offer(
    act: str,
    reason: str | None,
    held: Sequence[str],
    *,
    head: str | None,
    needs: str = "write",
    node: str | None = None,
) -> dict[str, Any]:
    refusals: dict[str, str | None] = {GRANTED: reason}
    for right in rights.KINDS:
        refusal = reason or right.refusal(needs)
        refusals[right.kind + rights.CONFIRMED] = refusal
        refusals[right.kind] = refusal or (UNCONFIRMED if act == store.ROLLOUT else None)
    return {"act": act, "conditions": list(held), "refusals": refusals, "node_id": node, "head": head}


def offered(connection: Connection, scope: Scope, number: int, *, wg: UUID, first: int | None = None) -> dict[str, Any]:
    """`own` of the overview: the stored offer (`offer`, KONZEPT E-101) for the asking person's kind; `facts_missing`
    until the first one of the present head is stored. It names every condition the person passes over, for a client
    sends this list with the approval; only for a request that asks for the `first` ones it holds so many, the draft
    always first (`conditions`), and says how many are stored (`conditions_total`, kept by a trigger: migration
    `20261229050500_condition_totals`)."""
    right = rights.shown(connection, scope.person, scope.org, repo_now())
    row = connection.execute(_OFFER, (repo_now(), wg, number)).fetchone()
    unread: dict[str, Any] = {"act": store.MERGE, "conditions": [], "refusals": None, "node_id": None}
    stored, total = (unread, 0) if row is None else row
    refusals = stored["refusals"]
    kind = right.kind + (rights.CONFIRMED if right.confirmed else "")
    if stored["act"] == store.ROLLOUT and _granted(connection, scope, wg):
        kind = GRANTED
    return {
        "act": stored["act"],
        "refusal": "facts_missing" if refusals is None else refusals[kind],
        "conditions": stored["conditions"][:first],
        **({} if first is None else {"conditions_total": total}),
        "right": store.shown_right(right),
        "node_id": stored["node_id"],
    }


def admit(
    connection: Connection, scope: Scope, judged: Judged, given: Given, *, merged: str | None, wg: UUID
) -> Admitted:
    """The act of an approval, refused with the page's own reason: `403 forbidden` for the person's right, `409
    conflict` for the rest; a present condition the person did not name is `conditions_changed`. The person's record
    and account stay as they are until the approval is stored (`store.hold`)."""
    store.hold(connection, scope.person, scope.now)
    right = rights.of(connection, scope.person, scope.org, repo_now(), scope.now)
    store.same_account(right, given.account)
    if judged.refusal is not None:
        raise HubError("conflict", detail={"reason": judged.refusal})
    refusal = _rollout_right(connection, scope, wg, right) if given.rollout else right.refusal(judged.needs)
    if refusal is not None:
        raise HubError("forbidden", detail={"reason": refusal})
    if store.uncovered(judged.conditions, given.passed_over):
        raise HubError("conflict", detail={"reason": "conditions_changed", "open_conditions": list(judged.conditions)})
    return Admitted(right, judged.conditions, merged)


def ended(connection: Connection, merge_request: UUID) -> bool:
    """The merge the release ordered before ended without a merge, so a rollout of the merge made on GitHub follows."""
    return connection.execute(_REFUSED, (merge_request,)).fetchone() is not None


def request(
    connection: Connection, scope: Scope, envelope: dict[str, Any], *, slot: UUID, root_key: bytes
) -> device_requests.RequestRow:
    """Store the sealed request of the merge; `slot` is the release request (as `release.review.release`)."""
    created = device_requests.create_request(
        connection,
        scope.person,
        envelope,
        scope.now,
        slot=slot,
        root_key=root_key,
        kinds=device_requests.PERSON_ACT_ONLY,
    )
    if created.replayed or created.row.follows:
        raise HubError("id_conflict")
    return created.row


def order(
    connection: Connection,
    scope: Scope,
    release: Release,
    admitted: Admitted,
    *,
    wg: UUID,
    slot: UUID,
    key: str,
    request: UUID | None,
    ended: list[UUID],
) -> tuple[Any, ...]:
    """Store and audit the act of the completing approval and insert its merge request: queued for the person's own
    merge, or merged already for a rollout. The caller holds `merging.requests.lock_pull` and notes the requests this
    one ends (`ended`) after its commit (`merging.requests.note_ended`)."""
    asked = store.Asked(
        act=store.ROLLOUT if admitted.merged is not None else store.MERGE,
        repo=repo_now(),
        number=release.pull,
        base=BRANCH,
        head_sha=release.head,
        method=None if admitted.merged is not None else METHOD,
    )
    pull = store.pull(connection, scope, repo_now(), release.pull)
    if asked.act == store.MERGE and _unready(pull):
        raise HubError("conflict", detail={"reason": "facts_missing"})
    node = None if pull is None else pull.node_id
    act = store.insert(
        connection, scope, asked, admitted.right, admitted.conditions, request=request, node_id=node, release=slot
    )
    # an own merge pins no grant: hub code that knows no person's act refuses such a request (`grant_revoked`) and
    # never writes it with the App
    grant = None
    if admitted.merged is not None:
        grant = grants.covering(connection, wg, person=scope.person, repo=repo_now(), base=BRANCH, now=scope.now)
    merge = requests.insert_release(
        connection,
        org=scope.org,
        wg=wg,
        repo=repo_now(),
        number=release.pull,
        base=BRANCH,
        head=release.head,
        actor=scope.person,
        grant=grant,
        key=key,
        now=scope.now,
        act=requests.Act(act[0], admitted.merged, ended),
    )
    store.audit(connection, act, "ordered", scope.now)
    if admitted.merged is not None:  # nothing is written on GitHub, so nobody answers it
        store.audit(connection, store.finish(connection, act[0], scope.now), "ended", scope.now)
    return merge


SOUND = Shown(open=True, fresh=True, computed=True, current=True)
"""What `facts.check` proves of the pull request; the overview only explains a release, so it holds no write."""


def held(connection: Connection, act: UUID, scope: Scope) -> str | None:
    """Why the merge of the release is not written any more, None while it may be: another approval took its place or
    it was cancelled, the person lost the workgroup, the text expired, the facts moved, the approval, its key or its
    target does not hold any more (`gate.check_merge`), or a condition came up the person did not pass over; never
    for a check that moved (`store.uncovered`)."""
    row = connection.execute(_HELD, (act,)).fetchone()
    if row is None:
        return "replaced"
    text, wg, cancelled, passed_over, merge = row
    release = parse(text)
    if cancelled:
        return "cancelled"
    if not org_rights.can(connection, scope.person, org_rights.WG_WRITE, wg_id=wg):
        return store.RIGHTS_LOST
    if scope.now >= release.not_after:
        return "expired"
    ordered = cast(tuple[Any, ...], connection.execute(_REQUEST, (merge,)).fetchone())
    moved = facts.check(connection, scope.org, release, scope.now) or gate.check_merge(connection, ordered, scope.now)
    if moved is not None:
        return moved
    found = exception.read(connection, scope.org, release.pull, scope.now, wg)
    draft = drafted(connection, scope.org, release.pull)
    judged = conditions(connection, scope.org, SOUND, found, draft=draft)
    new = store.uncovered(judged.conditions, passed_over, ordered=True)
    return judged.refusal or ("conditions_changed" if new else None)
