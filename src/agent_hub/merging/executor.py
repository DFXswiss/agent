"""The hub's single merge executor (ADR-1660 section 4): one pass, run by the job `merging.execute` on the hub only.

- **Serialized per base**: a pass claims, per organization, repository and base, the oldest queued request under a
  transaction-scoped advisory lock of that base with `FOR UPDATE SKIP LOCKED`, and only while no request of that base is
  `running` (the partial unique index `merge_request_running` holds it in the database as well), so two hub processes
  never run two merges into one base. The bases are taken oldest request first, without the bases of a frozen
  organization or with a running request (`_BASES`), so none starves and no tenant blocks another; an error of one
  request is logged and never stops the pass (its lease returns it to the queue).
- **Leased and fenced**: a claim holds `lease_until` (`LEASE_SECONDS`) and a fresh `claim_id`; every later write of the
  claim matches that `claim_id`, so a worker whose lease ran out and whose request another worker claimed again changes
  nothing and writes nothing. A running request whose lease ran out returns to `queued` with one more attempt.
- **Revalidated right before the write** (`revalidate`, in this order): a requested cancellation ends it `cancelled`,
  after an attempt only once the hub's facts settled it (`_settle`, `_unsettled_end`: `merged` with their proof, else
  `cancelled` after `CONFIRM_SECONDS`); a freeze puts it back to `queued` without an attempt, also one only the
  assessment saw (`policy.FROZEN`, `_failed`, ADR-2363); else it ends `refused` with `rights_lost`, `grant_revoked`,
  `order_ended`, `switch_off`, `opt_out` (a request of auto-merge's paths whose pull request has a link set `off`,
  `requests.PULL_OFF`), `task_closed`, `no_merge_account` or `link_conditions` (only a request the orchestration handed
  over, `requests.coordinator_hold`), `pull_unknown`, `not_open`, `base_mismatch`, `stale_head`,
  `assessment_unavailable`, `policy_changed`, or `assessment_failed` when the decision engine does not pass exactly
  this head with the pinned policy version - with the reason of the workgroup's own criteria instead when they refuse
  exactly the head
  (`branch_protected`, `checks_not_green`, `approvals_missing`; `policy.HEAD_CRITERIA`, ADR-1316 D-7). The checks run
  once before the assessment and once after it; the second time also renews the lease, which must still hold, so the
  write starts with a full lease (the writer answers within `policy.ANSWER_SECONDS`). A request into `main` of
  `dfxswiss/agent` takes the release gate's check instead of the pull request's facts (ADR-1821 section 5,
  `agent_hub.release.gate.check_merge`): origin `release`, a stored approval of an allowlisted key that verifies
  again over its text, with its sealed signature entry delivered to the device's mailbox by its approving person,
  else `release_unapproved`; not expired, else `release_expired`; its head, base and merge tree still the hub's facts
  and no closure, merge or other head the reader recorded since the request was created, also when reverted since
  (`agent_hub.release.facts.moved_since`), else `release_stale` - never written. Facts of the release the hub does
  not have right now (none, too old, or no merge GitHub computed) are no such change: the request waits for them
  as for the facts of its head (`release_gate.FACTS_MISSING`, below), unless the assessment refuses it anyway.
- **No merge over a recorded merge blocker** (owner decision of 2026-12-27, ADR-1153): the second check reads the review
  records of exactly the pinned head once more, last before the write, and each look at a request in the merge queue
  reads them as well (`_blocked`). A merge blocker any review recorded there, also since the assessment, ends the
  request `assessment_failed` with the blocker `merge_blockers`; a review that has recorded nothing yet holds nothing
  here.
- **Rules documents** (ADR-4767, `agent_hub.automerge.rulesrelease`): the second check, each look at a request in the
  merge queue and the check right before every send ask by themselves whether the pinned head changes rules documents
  with other files (`rules_mixed`) or without the release of an admin of the repository for exactly this head
  (`rules_release`), of every origin and whatever the assessment said. Either ends the request `assessment_failed` with
  that blocker.
- **A merge owner's exemption** (ADR-695, addendum of 2026-12-29): an assessment that lifted it (`Assessment.owned`,
  of every origin) binds the write to that person's authority now. The second check asks it once more, last before the
  write (`_owner_gone`, `owners.holds`), and the request keeps that it rests on it (`owner_exempt`), so each look at it
  in the merge queue asks it as well. An ended merge owner, a person who is no admin any more or a head written by
  somebody else puts the request back to `queued` without an attempt with the reason `owner_changed` (taken out of the
  merge queue first), and its next claim assesses the head again under the rules of everybody else.
- **A merge before its Review 2** (ADR-1153): an assessment that passed because Review 2 follows the merge
  (`Assessment.follows`) binds the write to the word that says so - an admin's release of the pull request or of its
  task, or the organization's setting - now. The second check, the check right before every send (`_proof`) and each
  look in the merge queue (`review2_follows`) ask the one fact of all three again (`_follow_gone`, `mergerules.FACT`):
  one taken back or set to `both` puts the request back to `queued` without an attempt with the reason
  `review_rule_changed`, and its next claim assesses the head again.
- **A link of an owner's pull request** (origin `requests.OWNER`): the checks also ask what `requests.owner_hold`
  judges - a link that auto-merge would take again (`link_opened`, the link decides), the default workgroup's merge
  account and the conditions of a link that survives its task (`link_conditions`).
- **Facts pending** (incident of 2026-12-22): an assessment that cannot judge the head because the hub has no fresh
  facts of it yet (`policy.FACTS_PENDING`) refuses nothing - no fact of the head failed. The request goes back to
  `queued` without an attempt, with the reason `facts_pending`, and is looked at in the executor's passes, at least
  `FACTS_RECHECK_SECONDS` apart (`_wait_queued`), without holding back a younger request of its base (`_claim`,
  `PENDING_PER_BASE`): it is claimed and assessed again once the kept facts of its head decide (`hubfacts.decidable`),
  or at once when its head, base, state or authority changed, so `revalidate` ends it (`_still_pending`); the reader
  builds the facts of a pull request a live request names first (`agent_hub.automerge.hubfacts.due`). Only a request
  older than `FACTS_WAIT_SECONDS` ends `assessment_failed` with the blocker `facts_pending`; a release request waits
  as long as for its GitHub approval (`_review_limit`) and ends `review_facts_missing`, after which the same release
  may be approved again (ADR-1821 section 7).
- **The facts assessed are the facts written on** (#4601): GitHub refuses a moved head, never a moved base, so a push
  to the base between the assessment and the write must be seen here. The assessment names the generation of the kept
  facts it judged (`Assessment.generation`); last in the second check, and again right before every send (`_proof`),
  exactly that build must still be kept, still decide (`hubfacts.decidable`) and, where the platform runs the light
  checks, still stand on the head the hub keeps of a listed base (`hubfacts.at_tip`). Else the request goes back to
  `queued` without an attempt and waits as above for the next build (`_facts_gone`).
- **One write**: the writer gets the pinned head as GitHub's expected head SHA, so GitHub itself refuses a moved head.
  An unclear answer or a lost lease is never written again blindly: the request returns to `queued`, and every later
  attempt first asks the writer whether the pull request is already merged at the pinned head and then ends `merged`
  without a write. After an unclear answer or a failed read it waits longer with every attempt (`_LONGER`: 1, 2 and 4
  minutes). After `MAX_ATTEMPTS` the request ends `failed` (`unclear` where the last write got no clear answer,
  `read_failed` where the reads after it failed, else `attempts_exhausted`), and only after that read too.
  A refusal reads nothing at GitHub (KONZEPT E-93 points 3 and 8, Review 2 of #4187 at 515e2272): no read where no
  write was sent, and none after the write. A refusal that cannot hide a merge - the first attempt, and an answer that
  is GitHub's definite refusal of the write just sent or a refusal before any write - is recorded at once. One that may
  hide a merge (`_hides`: an earlier write of the request may still have merged, the answer to a sent enqueue
  was unclear and GitHub's queue no longer held it, `queue_refused`, or a look at a sent enqueue found the pull request
  no longer open while GitHub's read did not show the merge yet, `MERGED_BY_QUEUE`) is decided by the hub's own facts
  alone, as
  `agent_hub.personacts.settle` decides a person's merge: the reader's row merged at exactly the pinned head and the
  mirror of GitHub's deliveries with its merge commit (`_MERGED_KNOWN`) end it `merged`; until they do it waits
  `queued` with `UNCONFIRMED` (no attempt, no write, looked at in every pass, also frozen or without a writer,
  `_settle_waiting`, `_unconfirmed_waits`), and after `CONFIRM_SECONDS` without them it ends `failed`
  (`MERGE_UNCONFIRMED`) - `cancelled` where a cancel marked it, which never ends it before (`WAITING`) -, never
  `refused` while the row holds the pinned head (Review 1 of #4332 at c75779de): the time the hub keeps of its read is
  the time it wrote the facts, not the time GitHub was asked, so an open row read before the merge may look newer than
  the answer, and no read of the facts at that head can rule a merge out.
  One rule decides every end of such a request (`_conclude`, `_unsettled_end`; the table of ADR-1660 section 4, Review 2
  of #4332 at ac68ad7f): a refusal of any check or of GitHub, also outside the known scope, of a request with an attempt
  is never recorded either, it waits as above; the wait counts from `unconfirmed_at`, which no claim, lease expiry or
  restart moves, and a lease that runs out keeps its waiting reason and adds no attempt (`_EXPIRED`), so nothing but
  the hub's facts or the end of the wait ever settles it. Among these facts is a later head in the reader's row
  (`_head_moved`): the pinned head was not merged then and never will be, so the request ends at once, `cancelled` after
  a cancel, else `refused` with `stale_head`. The whole table of its states and events, with the one
  outcome of each cell and the request of a person's own account that takes its place, stands in ADR-1660 section 4
  ("The states of a request that may hide a merge"); `tests/platform/hub/merging/test_uncertain_table.py` drives every
  order of its events against a model of that table alone.
  Auto-merge counts that end as unclear against the head and orders it again on the same facts while it is open, so
  `automerge.store.MAX_REFUSALS` bounds the requests of one head.
  The write carries the kept fact whether exactly the pinned head changes a workflow file (`scoped`: yes, no or not
  known): the writer asks for the permission `workflows` for yes and not known, and a merge that lacks it ends
  `refused` with `policy.WORKFLOWS_REFUSED`, never put back without end (ADR-1759 section 3).
- **The base is taken in** (`_based`, `agent_hub.merging.basetake`, ADR-1660 section 4): right before the write of a
  request of the hub's own paths. Where the head is behind the base, whatever the base changed, the hub merges the base
  into the head instead of the head into the base, once per head and base tip, and the request waits `queued` without an
  attempt until its head moves. The others of that base wait for that place.
  Right before that send everything is checked again, as before a merge write (`_take_lost`). A request that waits here
  takes no pass from the others of its base (`_goes_on`), and its wait ends after `basetake.HELD_SECONDS` also during a
  freeze or without a writer (`_settle_overdue`).
- **The merge result is checked** (`_based`, `agent_hub.merging.mergecheck`, ADR-1660 section 4): where the merge rule
  of the base says so this takes the place of the rule before. A request merges only where the light checks were green
  on what the base will have; else it waits `queued` without an attempt for the job `merging.check`, which checks
  several together.
- **In the merge queue** (ADR-1471): a base that requires GitHub's merge queue refuses the direct write; the writer
  enqueues the pinned head, and the request waits `queued` with the reason `enqueued` and `enqueued_at`, without an
  attempt (also an enqueue whose answer was lost: GitHub may hold it). It is looked at again at most every
  `RECHECK_SECONDS` (`looked_at`; at once after a cancel), never ahead of a request of its base that does not wait
  there, and a look claims nothing: it moves only `looked_at`, a bump column of the row history. A look reads first
  whether GitHub merged it (`merged`); else it runs every check but the assessment: while they hold and it still waits
  in the merge queue nothing changes, and when GitHub dropped it unmerged it counts an attempt (so `MAX_ATTEMPTS` bounds
  the enqueues) and takes the normal way again (assessed, written). When a check fails - a cancel, a
  freeze (whose organization's enqueued requests are still looked at, and claimed only to take them out), lost
  authority, a moved head, a
  new policy - the writer first takes it out of the merge queue, and it is settled only once GitHub no longer holds it
  there, without a further read at GitHub; while that is not known it stays enqueued. Where the writer took it out
  (`policy.REMOVED`), its queue did not merge it. Where GitHub no longer held it before that (`policy.GONE`), its queue
  may have merged it: the request waits for the hub's facts as above ("One write"), whichever check stopped it, without
  an attempt, unless the pull request has a later head by then, which ends that doubt (`_head_moved`). Missing facts of
  a release
  (`release_gate.FACTS_MISSING`) take it out as well, since nothing may be written without them, but refuse nothing
  before their limit (`_facts_limit`): out of the queue it waits for them as above (`facts_pending`).
- **Audited**: every transition is one `pr.merge_request` row (`requests.audit`).
- **An end is an event**: once the end of a request is committed, the coordinator's next step of its pull request is due
  (`requests.note_ended`), so what now holds the merge becomes a job without waiting for a sweep (ADR-3487 point 5).
- **Outside the core repositories** (switch `pull_records_outside_hub`): a request of the origin `requests.OUTSIDE`
  takes the same claim, checks, assessment and write; only its pull request's facts are the row of
  `hub.pull_record_pull` (`requests.OUTSIDE_PULL` in `_facts`), and the assessor judges it on the hub's own build of
  that row (`agent_hub.records.outside_merge`).

What stays open between the second check and the write (a revoke, a freeze or a merge blocker recorded in that moment)
is not honoured but for what the write rests on, asked again right before every send (`_proof`), nor is a push of the
base the hub has not heard of when the write is sent, nor one while the request waits in GitHub's merge queue; GitHub's
expected head still refuses a moved head. A cancel in that moment is honoured where a check still follows: for a request
of the hub's own paths in the core repositories, and not into a release base (`basetake.applies`), the check of the
base reads it, and nothing is written (`_based`); every other request has no such check. The check right before the send
(`_proof`) does not read it; where that check stops the write for another reason, the send never goes out, and the
cancel ends the request, or after an attempt leaves it to the hub's facts (`_settle`). One that comes after the last of
these checks is not honoured for that write. Nothing here
runs inside a request; every statement is keyed by an index (`20261218170000_merge_requests`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.automerge import asked, mergerules, owners, release_hold, rulesrelease, selfmerge
from agent_hub.coordinator import light
from agent_hub.crypto.ids import uuid7
from agent_hub.jobs import wake
from agent_hub.mergepolicy import constraints, kept
from agent_hub.merging import basetake, basewait, freeze, grants, mergecheck, policy, requests
from agent_hub.merging.github_writer import SCOPE_REFUSED, SCOPE_UNKNOWN, WriterError
from agent_hub.merging.policy import Assessment, Assessor, Pinned, ProofLost, Writer, Written
from agent_hub.orgs import rights
from agent_hub.release import exception as release_exception
from agent_hub.release import gate as release_gate
from agent_hub.release import merge_word
from agent_hub.release import review as release_review
from agent_hub.release import text as release_text

Connection = psycopg.Connection[Any]
Pool = ConnectionPool[Connection]
LOG = logging.getLogger("agent_hub.merging")
LEASE_SECONDS = 120
"""The lease of a claim: well above `policy.ANSWER_SECONDS` for the assessment and again for the write."""
MAX_ATTEMPTS = 3
BASES_PER_PASS = 20
REQUEUED = "frozen"
C = requests.COLUMNS
ID, ORG, WG, REPO, NUMBER, BASE, HEAD = 0, 1, 2, 3, 4, 5, 6
ACTOR, ORIGIN, GRANT, ORDER, VERSION, STATE, CANCEL, ATTEMPTS, LEASE, CLAIM = 8, 9, 10, 11, 12, 14, 16, 17, 18, 23
ENQUEUED_AT, LOOKED_AT = 24, 25
REASON, CREATED, UPDATED = 15, 20, 21
FACTS_RECHECK_SECONDS = 5
"""The least time before a request that waits for the hub's facts of its head (`policy.FACTS_PENDING`) is looked at
again; it is looked at in the executor's next pass after that (`merging.jobs.INTERVAL_SECONDS`, 10 seconds). The reader
builds the facts of a pull request a live request names first (`agent_hub.automerge.hubfacts.due`)."""
PENDING_PER_BASE = 5
"""The requests of one base waiting for facts that a pass looks at before it claims the next one of the base
(`_claim`): a waiting request never holds back a younger one of its base."""
WAITING_PER_BASE = 50
"""The requests of one base that wait for the hub's facts of a merge (`WAITING`) a claim looks at before it stops
(`_claim`, `_settle_waiting`): one whose facts came is not held back by older ones without them."""
LOOKS = PENDING_PER_BASE + 1
"""The requests one transaction of a claim looks at (`_claim_next`): the rows it looked at stay locked until it ends,
and a cancel of one of them waits for that."""
FACTS_WAIT_SECONDS = 1800
"""How long a request waits for the hub's facts of its head at most, from its creation; then it ends
`assessment_failed` with the blocker `facts_pending` (`_facts_pending`)."""
REVIEW_WAIT_SECONDS = 1800
"""How long a release request waits for the GitHub approval of its head at most, from its creation (ADR-1821 section 7,
`_review_wait`): the lifetime of the device request (15 minutes) and time to approve at GitHub by hand."""
REVIEW_GRACE_SECONDS = 120
"""How much longer it waits once the approval is given: the reader builds the facts that count it (`_review_limit`)."""
REVIEW_OVERLAP_SECONDS = 10
"""How long before a release request went back its review may have been answered unseen: the answer was on its way while
the request was judged (`_review_moved`)."""
WAITS = frozenset({policy.FACTS_PENDING, policy.REVIEW_PENDING})
"""The reasons a queued request is only looked at for (`_still_pending`), each with a limit of its own."""
GITHUB_HOLDS = frozenset({policy.NOT_MERGEABLE, merge_word.REVIEW, merge_word.UNCLEAR, merge_word.BLOCKED})
"""How a failed assessment says that GitHub does not merge the head: the assessment's own rule, or its true reason as
`release.exception` names it; whether the review alone is meant, the kept facts say (`release_hold`)."""
REVIEW_FAILS = GITHUB_HOLDS | {policy.APPROVALS_MISSING}
"""What fails while only the GitHub approval of a release is missing (`_review_wait`)."""
UNSETTLED = frozenset({policy.REVIEW_PENDING, release_review.UNANSWERED, policy.APPROVALS_MISSING})
"""What `_review_wait` says while no definite answer about the review is known (`_release_held`)."""
ENQUEUED = "enqueued"
"""The reason of a request the writer put into its base's merge queue (ADR-1471, `enqueued_at`): it waits `queued`
without an attempt (module docstring, "In the merge queue")."""
RECHECK_SECONDS = 60
"""How long an enqueued request waits between two looks at GitHub's merge queue, unless a cancel was asked."""
READ_FAILED = "read_failed"
"""The reason of a retried request whose read of GitHub keeps failing (`_unread`), and of its end once its attempts ran
out on such reads, also where the last one was answered and found no merge (`_exhausted`)."""
UNCLEAR = "unclear"
"""The reason of a request whose write got no clear answer (a server error, a timeout, a rate limit, a moved base;
`_back`), and of its end once its attempts ran out on such an answer (`_exhausted`)."""
assert frozenset({UNCLEAR, READ_FAILED}) == requests.PASSING_ENDS  # auto-merge counts neither against the head
BLOCKER = re.compile(r"[a-z][a-z0-9_]{0,39}")
"""The form of one code of `blockers` (migration `20261219171500_merge_request_blockers`)."""
UNWRITTEN = "writer_unavailable"
"""The reason of a request the writer could not even begin (its token did not come): back without an attempt."""
MERGE_UNCONFIRMED = "merge_unconfirmed"
UNCONFIRMED: dict[str, str] = {
    "github_refused": MERGE_UNCONFIRMED,
    policy.WORKFLOWS_REFUSED: "merge_unconfirmed_workflows",
}
"""The reason a request waits with after a refusal that may hide a merge (`_hides`), by the reason GitHub's refusal
named: queued, no attempt, decided by the hub's facts alone (module docstring, "One write")."""
UNCONFIRMED_WAITING = frozenset(UNCONFIRMED.values())
"""The waiting reasons of `UNCONFIRMED`: each ends `merged` by the facts or `failed` with `MERGE_UNCONFIRMED`."""
assert requests.UNCONFIRMED_WAITING == UNCONFIRMED_WAITING  # a cancel only marks these (`requests.cancel`)
CONFIRM_SECONDS = 600
"""How long a refusal that may hide a merge waits for the hub's facts of the pull request (`_MERGED_KNOWN`) at most,
from its refusal; a merge's delivery reaches the hub within seconds (`agent_hub.personacts.settle.UNCLEAR` alike)."""
PROVEN = "merge_proven"
"""What `_unsettled_end` answers where the hub's facts prove the merge of a request that may hide one: its waiting
reason written (`PROVEN_SETS`), the claim kept; never a reason of a request, the caller ends it `merged` outside its
transaction (`_proven`)."""
UNSETTLED_CODES = frozenset({"queue_refused"})
"""The writer's refusals that follow a sent write whose answer was unclear (`github_writer.AppWriter._settled`): GitHub
may have merged the queue entry before the writer's read, so the refusal may hide a merge."""
MERGED_BY_QUEUE = frozenset({"not_open"})
"""The checks a look at an enqueued request fails when GitHub's merge queue merged it (`_look`, `_out_of_queue`): the
reader's row of the pull request is no longer open. GitHub's read of the pull request may lag behind its queue's merge,
so after a sent enqueue such a refusal may hide a merge even without an attempt, and the hub's facts settle it
(ADR-1660 section 4; Review 1 of #4418, to-do 1). Before, the first enqueue ended `refused` `not_open`. An entry the
writer found gone waits for the facts after every check (`policy.GONE`, `_out_of_queue`)."""
_MERGED_KNOWN = (
    "SELECT p.state = 'merged' AND p.head_sha = %(head)s, g.merge_sha FROM hub.core_repo r"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " LEFT JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = p.number AND g.merged"
    " AND g.owner = split_part(r.full_name, '/', 1) AND g.head_sha = %(head)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""Whether the hub's own facts show the pull request merged at exactly the pinned head, the merge commit the mirror of
GitHub's deliveries names (KONZEPT E-93 point 8, `agent_hub.personacts.settle.DUE` alike): the unique name of a
listed `hub.core_repo`, the unique key of `hub.core_pull` and of `hub.gh_pull`, at most one row; no read of GitHub."""
LATER_SECONDS = 5
"""How much later than the request and its last write GitHub's time of another head must be before it counts
(`_head_moved`): GitHub gives whole seconds, and its clock and the hub's may differ a little. Below it the request waits
for the facts as before."""
_LATER_HEAD = (
    "SELECT EXISTS (SELECT 1 FROM hub.merge_request q JOIN hub.core_repo r ON r.org_id = q.org_id"
    " AND r.full_name = q.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = q.number"
    " WHERE q.id = %(id)s AND p.head_sha <> q.head_sha AND q.written_at IS NOT NULL"
    " AND p.updated_at > greatest(q.created_at, q.written_at) + %(later)s::interval)"
)
"""Whether the reader's row names another head, at a GitHub time (`updated_at`) more than `later` after the request was
created and after its last write went out (`written_at`, `_WRITTEN`): the primary key of the request, the unique name of
a listed `hub.core_repo` and the unique key of `hub.core_pull`, one row. Never for a request without that time: a hub
before the column may have written it and kept none, so no head is known to be later than its write (follow-up of
#5402). One no write went out for has the time of its creation there since its first claim (`_UNTOUCHED`)."""
_UNTOUCHED = (
    "written_at IS NULL AND attempts = 0 AND unconfirmed_at IS NULL AND person_act IS NULL AND updated_at = created_at"
)
"""A request nothing changed since it was created, so no hub wrote it before this claim (`_running`): its `written_at`
begins at its creation, and a head pushed after that ends its doubt at once also where the executor stopped before its
first send (follow-up of #5562). One in place of a tried request begins with an attempt (`requests._TRIED`) and keeps no
time; one with any change between its creation and its first claim keeps none either and waits for the facts. The limit:
`written_at` holds only the writes of hubs that know the column. Where a hub from before it runs beside this one while a
release starts, or comes back after it, and claims and writes the request later, that write leaves the earlier time, so
a head pushed between the two and taken back before that write can count as later (`_LATER_HEAD`; ADR-1660 note 21)."""
_CLAIMED = (
    "UPDATE hub.merge_request SET state = 'running', lease_until = %s, claim_id = %s, updated_at = %s,"
    " facts_since = CASE WHEN waits_for IS NULL THEN facts_since ELSE %s END, waits_for = NULL,"
    f" written_at = CASE WHEN {_UNTOUCHED} THEN created_at ELSE written_at END WHERE id = %s RETURNING {C}"
)
"""The claim of a queued request by its primary key (`_running`), under the lock of its base."""
_WRITTEN = "UPDATE hub.merge_request SET written_at = %s WHERE id = %s AND state = 'running' AND claim_id = %s"
"""The moment a write of the claimed request goes out (`_proof`), by its primary key (migration
`20270101221700_merge_request_written_at`)."""
_OUTSIDE_MERGED_KNOWN = (
    "SELECT state = 'merged' AND facts ->> 'head_sha' = %(head)s, facts ->> 'merge_commit' FROM hub.pull_record_pull"
    " WHERE org_id = %(org)s AND repo = %(repo)s AND number = %(number)s AND state IS NOT NULL"
)
"""`_MERGED_KNOWN` of a request of origin `requests.OUTSIDE`: the state, the head and the merge commit of the hub's own
read of a pull request outside the core repositories (`agent_hub.records.outside_read`, `facts_of`), never the head a
session registered; `pull_record_pull_key`, at most one row. Before the follow-up of #5209 no merge commit was kept, so
such a merge was never confirmed `merged`."""
_WAITING_REASONS = ", ".join(f"'{reason}'" for reason in sorted(UNCONFIRMED_WAITING))
_STOPS = f"cancel_requested AND enqueued_at IS NULL AND coalesce(reason, '') NOT IN ({_WAITING_REASONS})"
"""A running request a cancel marked whose lease runs out outside the merge queue and outside a wait for the hub's
facts (`_EXPIRED`): its worker may have merged it before it stopped."""
_EXPIRED = (
    f"UPDATE hub.merge_request SET attempts = CASE WHEN reason IN ({_WAITING_REASONS}) THEN attempts"
    " ELSE least(attempts + 1, 10) END, lease_until = NULL, claim_id = NULL, updated_at = %(now)s, state = 'queued',"
    f" reason = CASE WHEN enqueued_at IS NOT NULL OR reason IN ({_WAITING_REASONS}) THEN reason"
    f" WHEN {_STOPS} THEN '{MERGE_UNCONFIRMED}'"
    f" WHEN reason IN ('{UNCLEAR}', '{READ_FAILED}') THEN reason ELSE 'lease_expired' END,"
    f" unconfirmed_at = CASE WHEN {_STOPS} THEN coalesce(unconfirmed_at, %(now)s) ELSE unconfirmed_at END"
    " WHERE state = 'running' AND lease_until < %(now)s"
)
_EXPIRED = f"{_EXPIRED} RETURNING {C}"
"""A running request whose lease ran out goes back to `queued`: with one more attempt and `lease_expired`, but one in
the merge queue keeps its reason, and one that waits after a refusal that may hide a merge (`UNCONFIRMED_WAITING`, a
crash while `_confirmed` held it) keeps its waiting reason without an attempt, so the next claim settles it by the
hub's facts alone and never reads or writes at GitHub (Review 2 of #4332 at ac68ad7f, finding 1). It runs first in
every pass, also without a writer and for every organization: a lease that ran out holds its base for nobody, and
taking it back reads and writes nothing at GitHub, so a request that crashed in an earlier process never holds the
settlement of a waiting request of its base (`_settle_waiting`; Review 2 of #4445 at 3f45d4e5, finding 2). One a cancel
marked while it ran (`_STOPS`) is stopped as a cancel stops a queued request with an attempt
(`requests._STOP_TRIED`): it waits from now for the hub's facts with `MERGE_UNCONFIRMED` (`WAITING`), ends `merged`
with them and `cancelled` after `CONFIRM_SECONDS`, with or without a writer, never read at GitHub; before, it went
back with `lease_expired` and waited for a writer for ever, or a failed read ended it `cancelled` at once although its
worker may have merged it (follow-up of #4452, point 2). One that waited because GitHub gave no answer
(`requests.PASSING_ENDS`) keeps that reason with its longer wait (`_LONGER`), as in `_unwritten`: the stop says nothing
new, and at the last attempt the request ends with it (`_exhausted`), not `attempts_exhausted` for a stop of the hub.
For every other one `lease_expired` is all that is known: the claim ended what it waited for before, and what the
stopped worker met it recorded nowhere; the next claim asks GitHub only whether it merged (`_retried`). By
`merge_request_leased`."""
_WAIT_BEGAN = "SELECT coalesce(unconfirmed_at, updated_at) FROM hub.merge_request WHERE id = %s"
"""When the request began to wait after a refusal that may hide a merge (`unconfirmed_at`, set once by
`_wait_unconfirmed`; one that waited from before migration `20261229183000_merge_request_unconfirmed_at` counts from its
last change): the primary key, one row."""
WAITING = f"q.state = 'queued' AND q.enqueued_at IS NULL AND q.person_act IS NULL AND q.reason IN ({_WAITING_REASONS})"
"""A queued request that waits after a refusal that may hide a merge (`UNCONFIRMED_WAITING`), a cancel marked or not
(`requests.cancel`): settled by the hub's facts alone (`_confirmed`), never read or written at GitHub, so neither a
freeze nor a missing writer holds it (`_settle_waiting`): it ends `merged`, or once `CONFIRM_SECONDS` passed `cancelled`
after a cancel and `failed` without one (the table of ADR-1660 section 4; Review 1 of #4445, Review 2 of #4445 at
3f45d4e5). One in the merge queue (`enqueued_at`) is taken out of it by the writer first, as before. Word for word the
predicate of the partial index `merge_request_waiting` (migration `20261230013000_merge_request_waiting`), so the
statements of `_settle_waiting` read only the waiting requests, never the ordinary backlog."""
_ANY_WAITING = f"SELECT EXISTS (SELECT 1 FROM hub.merge_request q WHERE {WAITING})"
"""Whether a request waits for the hub's facts, also one another process put back (`basewait.learn`), by the partial
index `merge_request_waiting`."""
_WAITING_DUE = f"{WAITING} AND (q.looked_at IS NULL OR q.looked_at < %(recheck)s)"
"""A waiting request (`WAITING`) a pass may take: not one looked at within `RECHECK_SECONDS` (`%(recheck)s`). A look
whose facts settle nothing yet sets `looked_at` `RECHECK_SECONDS - FACTS_RECHECK_SECONDS` in the past (`_claim`,
`_wait_unconfirmed`), so the request is due again `FACTS_RECHECK_SECONDS` after that look."""
_PASS: LiteralString = "(%(recheck)s::timestamptz + interval '60 seconds')"
"""The time of the pass, from the parameter `_DUE` has anyway (`RECHECK_SECONDS`; a test keeps them equal)."""
_LONGER = (
    f"CASE WHEN q.reason IN ('{UNCLEAR}', '{READ_FAILED}')"
    f" THEN interval '{RECHECK_SECONDS} seconds' * (power(2, least(greatest(q.attempts, 1), {MAX_ATTEMPTS}) - 1) - 1)"
    " ELSE interval '0' END"
)
"""How much longer than `RECHECK_SECONDS` a request waits after a write without a clear answer (`UNCLEAR`) or a failed
read (`READ_FAILED`): the wait doubles with every attempt, so with `MAX_ATTEMPTS` it is 1, 2 and 4 minutes, and a GitHub
that fails for some minutes does not use up the attempts of a request within seconds."""
_DUE = (
    f"q.state = 'queued' AND q.person_act IS NULL AND (q.looked_at IS NULL OR q.looked_at < %(recheck)s - {_LONGER}"
    f" OR (q.cancel_requested AND q.looked_at < q.updated_at AND coalesce(q.reason, '') NOT IN ({_WAITING_REASONS}))"
    # a second at least: a request a pass just put back is never taken again by the same pass
    f" OR (q.looked_at < {_PASS} - interval '1 second' AND {basetake.session_over()}))"
    " AND (q.enqueued_at IS NOT NULL OR NOT EXISTS (SELECT 1 FROM hub.merge_freeze f"
    " WHERE f.org_id = q.org_id AND f.frozen))"
    # `%(recheck)s` is `RECHECK_SECONDS` before the pass
    f" AND NOT ({basetake.left_out(_PASS)}) AND NOT ({mergecheck.left_out(_PASS)})"
)
"""A queued request a pass may take: not one looked at within `RECHECK_SECONDS` - one waiting in the merge queue, or
one whose writer could not begin (`UNWRITTEN`) -, nor one within its longer wait after a write without a clear answer or
a failed read (`_LONGER`), unless a cancel came after that look (not one waiting for the hub's
facts, which a cancel does not settle: its look would find it due again at once and hold its base's other requests
back, `_claim`) or the work on its branch it waited for ended (`basetake.session_over`), and none of a
frozen organization but those in the merge queue, which the pass takes out of it (module docstring, "In the merge
queue"); those that wait for the hub's facts (`WAITING`), which no write reaches,
`_settle_waiting` takes in every pass. Not one that waits for a merge of the base into a head, its own or another one's
(`basetake.left_out`), or for the check of its merge result (`mergecheck.left_out`), so however many wait, none costs a
statement of its own. Never a merge the person's own account
writes (`person_act`, ADR-3726), which `agent_hub.personacts.settle` ends."""
_SINCE = "CASE WHEN q.enqueued_at IS NULL THEN q.created_at ELSE q.looked_at END"
_RANK = f"(q.enqueued_at IS NOT NULL), {_SINCE}"
"""The order of the queue: the oldest request that does not wait in the merge queue, else the enqueued one looked at
longest ago (index `merge_request_next`), so a request in the merge queue never holds the others back."""
_NOT_RUNNING = (
    " AND NOT EXISTS (SELECT 1 FROM hub.merge_request r WHERE r.org_id = q.org_id AND r.repo = q.repo"
    " AND r.base = q.base AND r.state = 'running')"
)
_BASES = (
    f"SELECT q.org_id, q.repo, q.base FROM hub.merge_request q WHERE {_DUE}"
    " AND (%(orgs)s::uuid[] IS NULL OR q.org_id = ANY(%(orgs)s::uuid[]))"
    f"{_NOT_RUNNING}"
    f" GROUP BY q.org_id, q.repo, q.base ORDER BY min({_SINCE}), q.org_id, q.repo, q.base"
    " LIMIT %(limit)s"
)
"""The bases a pass may claim, the most due request first (`_DUE`, `_RANK`): a base with a running request takes no
place, so it starves no other of the pass; only of the organizations the writer can write for now
(`policy.writable_orgs`, None for a writer without such a limit), so a request of an organization whose installation
is not ready is neither claimed nor put back nor audited, and takes no place of a ready one."""
_OLDEST = (
    f"SELECT {C} FROM hub.merge_request q WHERE q.org_id = %(org)s AND q.repo = %(repo)s AND q.base = %(base)s"
    f" AND {_DUE} ORDER BY {_RANK}, q.id LIMIT 1 FOR UPDATE SKIP LOCKED"
)
"""The next request of one base (`_DUE`, `_RANK`)."""
_WAITING_BASES = (
    f"SELECT q.org_id, q.repo, q.base FROM hub.merge_request q WHERE {_WAITING_DUE}{_NOT_RUNNING}"
    " GROUP BY q.org_id, q.repo, q.base ORDER BY min(q.created_at), q.org_id, q.repo, q.base LIMIT %(limit)s"
)
"""The bases of the waiting requests a pass may take (`_WAITING_DUE`), of every organization, the oldest first: read
by the partial index `merge_request_waiting` alone, so its cost follows the number of waiting requests, never the
ordinary backlog of the queue (Review 2 of #4445 at 3f45d4e5, finding 1); a base with a running request takes no place
(`merge_request_running`)."""
_OLDEST_WAITING = (
    f"SELECT {C} FROM hub.merge_request q WHERE q.org_id = %(org)s AND q.repo = %(repo)s AND q.base = %(base)s"
    f" AND {_WAITING_DUE} ORDER BY q.created_at, q.id LIMIT 1 FOR UPDATE SKIP LOCKED"
)
"""The oldest waiting request of one base (`_WAITING_DUE`), by `merge_request_waiting` in its order."""
TRIED = "q.state = 'queued' AND q.attempts > 0 AND q.enqueued_at IS NULL AND q.person_act IS NULL"
"""A queued request of the executor with an attempt (`_hides`): an earlier write of it may have merged - a lease taken
back after its worker stopped (`lease_expired`), an unclear answer, a read that failed. Word for word the predicate of
the partial index `merge_request_tried` (migration `20261230093000_merge_request_tried`)."""
_ANY_TRIED = f"SELECT EXISTS (SELECT 1 FROM hub.merge_request q WHERE {TRIED})"
"""Whether the proof of a merge may end a request with an attempt (`_settle_tried`, `basewait.learn`), by the partial
index `merge_request_tried`."""
_TRIED_REST = f"coalesce(q.reason, '') NOT IN ({_WAITING_REASONS})"
"""Not one that waits for the hub's facts already (`WAITING`, `_settle_waiting`)."""
TRIED_WINDOW = 200
"""The most requests with an attempt one pass looks at for the proof of their merge (`_TRIED_AFTER`): the window moves
on from pass to pass (`_tried_window`), so the work of a pass is bounded and every such request is looked at in turn,
however many wait without proof."""
_TRIED_AFTER = (
    f"SELECT q.id, q.created_at FROM hub.merge_request q WHERE {TRIED}"
    " AND (q.created_at, q.id) > (%(at)s, %(id)s) ORDER BY q.created_at, q.id LIMIT %(window)s"
)
"""The next `TRIED_WINDOW` requests with an attempt after the place the last pass reached: the partial index
`merge_request_tried` in its order (`created_at`, `id`), so the read stops after the window."""
_TRIED_PROVEN = (
    "SELECT id, org_id, repo, base, merge_sha FROM ("
    "SELECT q.id, q.org_id, q.repo, q.base, g.merge_sha, q.created_at FROM hub.merge_request q"
    " JOIN hub.core_repo r ON r.org_id = q.org_id AND r.full_name = q.repo AND r.unlisted_at IS NULL AND r.coordinated"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = q.number AND p.state = 'merged'"
    " AND p.head_sha = q.head_sha"
    " JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = q.number AND g.merged"
    " AND g.owner = split_part(r.full_name, '/', 1) AND g.head_sha = q.head_sha AND g.merge_sha IS NOT NULL"
    f" WHERE q.id = ANY(%(ids)s::uuid[]) AND q.origin <> '{requests.OUTSIDE}' AND {TRIED} AND {_TRIED_REST}"
    f"{_NOT_RUNNING} UNION ALL "
    "SELECT q.id, q.org_id, q.repo, q.base, o.facts ->> 'merge_commit', q.created_at FROM hub.merge_request q"
    " JOIN hub.pull_record_pull o ON o.org_id = q.org_id AND o.repo = q.repo AND o.number = q.number"
    " AND o.state = 'merged' AND o.facts ->> 'head_sha' = q.head_sha AND o.facts ->> 'merge_commit' IS NOT NULL"
    f" WHERE q.id = ANY(%(ids)s::uuid[]) AND q.origin = '{requests.OUTSIDE}' AND {TRIED} AND {_TRIED_REST}"
    f"{_NOT_RUNNING}) proven ORDER BY created_at, id LIMIT %(limit)s"
)
"""Of the window (`_TRIED_AFTER`, `ids`), the requests with an attempt (`TRIED`) whose merge the hub's own facts prove
at their pinned head, with the merge commit the mirror names (`_MERGED_KNOWN` alike): the primary key, then the unique
names of `hub.core_repo`, `hub.core_pull` and `hub.gh_pull`; for a request outside the core repositories the hub's own
read of its pull request (`_OUTSIDE_MERGED_KNOWN` alike, `pull_record_pull_key`; before the follow-up of #5251 none
proved it here). A base with a running request takes no place. Before, the
statement read every request with an attempt and limited only what it found (follow-up of #4452, point 5 of the second
analysis)."""
_TRIED_START = (datetime.min.replace(tzinfo=UTC), UUID(int=0))
_tried_from: list[tuple[datetime, UUID]] = []
"""Where the next window begins (`_tried_window`): empty for the first request. The executor's one pass at a time
moves it; a new process begins at the first."""


def _tried_window(connection: Connection) -> list[UUID]:
    """The next window of requests with an attempt (`_TRIED_AFTER`), from where the last pass stopped and on from the
    first one where the window passes the last, at most `TRIED_WINDOW`."""
    start = _tried_from[0] if _tried_from else _TRIED_START
    rows = connection.execute(_TRIED_AFTER, {"at": start[0], "id": start[1], "window": TRIED_WINDOW}).fetchall()
    rest = TRIED_WINDOW - len(rows)
    if rest and start != _TRIED_START:  # the end of the requests: the window goes on from the first one
        seen = {row[0] for row in rows}
        params = {"at": _TRIED_START[0], "id": _TRIED_START[1], "window": rest}
        rows += [row for row in connection.execute(_TRIED_AFTER, params).fetchall() if row[0] not in seen]
    _tried_from.clear()
    if len(rows) == TRIED_WINDOW:
        _tried_from.append((rows[-1][1], rows[-1][0]))
    return [row[0] for row in rows]


_TRIED_ONE = f"SELECT {C} FROM hub.merge_request q WHERE q.id = %s AND {TRIED} AND {_TRIED_REST} FOR UPDATE SKIP LOCKED"
"""One of them, locked for its claim (`_settle_tried`), unless a pass or a cancel holds it: the primary key."""
_RUNNING = "SELECT 1 FROM hub.merge_request WHERE org_id = %s AND repo = %s AND base = %s AND state = 'running'"
_ORDER_OPEN = "SELECT 1 FROM hub.auto_merge_order WHERE id = %s AND wg_id = %s AND ended_at IS NULL"
_SWITCH_OFF = "SELECT 1 FROM hub.auto_merge_release WHERE wg_id = %s AND NOT enabled"
"""The workgroup's auto-merge switch (ADR-695) is off, the emergency stop of every automatic merge; a workgroup
without a row has it on (owner decision of 2026-12-14, ADR-695 "merge by default", `automerge.store`)."""
FAILED = "assessment_failed"
"""The reason of a request the merge assessment refuses, its `blockers` naming every failing rule."""
BLOCKED = "merge_blockers"
"""The assessment's rule for the merge blockers of the head, which a request refused by `_blocked` names as well."""
_BLOCKERS_AT_HEAD = (
    "SELECT 1 FROM hub.core_repo r JOIN hub.pull_record b ON b.repo_id = r.id"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND b.number = %(number)s AND b.head_sha = %(head)s"
    " AND b.kind = 'review' AND b.blockers > 0"
    " UNION ALL"
    " SELECT 1 FROM hub.pull_record_pull p JOIN hub.pull_record b ON b.pull_id = p.id"
    " WHERE p.org_id = %(org)s AND p.repo = %(repo)s AND p.number = %(number)s AND b.head_sha = %(head)s"
    " AND b.kind = 'review' AND b.blockers > 0"
    " LIMIT 1"
)
"""A review record of the pinned head that names a merge blocker, whichever run it is, whoever recorded it and whatever
switch is on (owner decision of 2026-12-27, ADR-1153): a pull request of the core by `pull_record_review`, one outside
the core repositories by `pull_record_pull_key` and `pull_record_outside_review`; at most two rows each."""


_WORKFLOWS_AT_HEAD = (
    "SELECT f.facts -> 'changes_workflows' FROM hub.core_repo r JOIN hub.core_pull_facts f ON f.repo_id = r.id"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND f.number = %(number)s"
    " AND r.coordinated AND f.head_sha = %(head)s AND f.base_ref = %(base)s"
)
"""The kept fact whether exactly the pinned head changes a workflow file (`hubfacts.WORKFLOWS`) against exactly the
pinned base, of a pull request of the core repositories: by the unique name of a listed `hub.core_repo`
(`core_repo_listed_name`, `unlisted_at IS NULL`, so an unlisted row of the same name never matches; a repository read
only for the overview, `coordinated` false, is for coordination what an unlisted one is, ADR-1516 section 2, so its
facts never tell either) and the primary key
of `hub.core_pull_facts`, at most one row; head and base only filter that row."""
_WORKFLOWS_OUTSIDE = (
    "SELECT p.merge_facts -> 'changes_workflows' FROM hub.pull_record_pull p"
    " WHERE p.org_id = %(org)s AND p.repo = %(repo)s AND p.number = %(number)s AND p.merge_head = %(head)s"
    " AND p.merge_base = %(base)s"
)
"""The same of a pull request outside the core repositories (`requests.OUTSIDE`): the build kept on its own row
(`agent_hub.records.outside_merge`), by `pull_record_pull_key`, at most one row; head and base only filter it."""


def pinned(row: tuple[Any, ...]) -> Pinned:
    return Pinned(
        id=str(row[ID]),
        org=str(row[ORG]),
        repo=str(row[REPO]),
        number=int(row[NUMBER]),
        base=str(row[BASE]),
        head_sha=str(row[HEAD]),
        policy_version=row[VERSION],
        attempts=int(row[ATTEMPTS]),
        origin=str(row[ORIGIN]),
        person=row[ACTOR] is not None,
    )


def scoped(pool: Pool, row: tuple[Any, ...]) -> Pinned:
    """The request as the writer writes it (`pinned`), with `Pinned.workflows` from the kept facts of exactly its pinned
    head against its pinned base (`_WORKFLOWS_AT_HEAD`, `_WORKFLOWS_OUTSIDE`) in three states: True or False as those
    facts say, None where they do not tell - facts of another head or another base, none at all, a cut or unread file
    list, or an older build without the fact (ADR-1759 section 3). One statement by a unique key, read by the hub's job
    right before the write, never in a request (ADR-1191); no read of GitHub."""
    keys = {"org": row[ORG], "repo": row[REPO], "number": row[NUMBER], "head": row[HEAD], "base": row[BASE]}
    statement = _WORKFLOWS_OUTSIDE if row[ORIGIN] == requests.OUTSIDE else _WORKFLOWS_AT_HEAD
    with pool.connection() as connection:
        found = connection.execute(statement, keys).fetchone()
    told = found[0] if found is not None else None
    return replace(pinned(row), workflows=told if isinstance(told, bool) else None)


_UPDATE = "UPDATE hub.merge_request SET {sets} WHERE id = %s AND state = 'running' AND claim_id = %s RETURNING " + C
"""The change of a running request of one claim, by its key (`_update`)."""
END_SETS = "state = %s, reason = %s, blockers = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, ended_at = %s"
"""What `_end` sets (with `blockers`, ADR-1822): measured in `test_merging_timing.py`."""
WAIT_SETS = (
    "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, looked_at = %s,"
    " unconfirmed_at = coalesce(unconfirmed_at, %s)"
)
"""What `_wait_unconfirmed` sets: its wait begins only once (`unconfirmed_at`); measured in `test_merging_timing.py`."""
PROVEN_SETS = "reason = %s, unconfirmed_at = coalesce(unconfirmed_at, %s)"
"""What `_unsettled_end` sets on a running request whose merge the hub's facts prove (`PROVEN`): its waiting reason and
the begin of its wait, so facts gone before `_confirmed`, a crash or a lease that runs out (`_EXPIRED` keeps the
reason, no attempt) leave it waiting by the hub's facts alone; measured in `test_merging_timing.py`."""


def _update(connection: Connection, row: tuple[Any, ...], sets: str, params: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """Change the running request of the claim `row` holds; None when that claim no longer runs it (fenced)."""
    return cast(
        tuple[Any, ...] | None,
        connection.execute(_UPDATE.format(sets=sets), (*params, row[ID], row[CLAIM])).fetchone(),
    )


def blockers_of(reason: str | None, reasons: tuple[str, ...] = ()) -> list[str] | None:
    """The codes a refused request keeps as `blockers` (ADR-1822): every failing rule the assessment named, in its
    order, else the one reason; at most `requests.BLOCKERS_MAX`, only codes of the column's form."""
    found = [code for code in dict.fromkeys(reasons or ((reason,) if reason else ())) if BLOCKER.fullmatch(code)]
    return found[: requests.BLOCKERS_MAX] or None


def said(written: Written) -> dict[str, int | str] | None:
    """What GitHub said when it refused the write (`Written.status`, `Written.cause`) as the request's audit row keeps
    it (`github_status`, `github_cause`; `contracts/audit/pr.merge_request.json`); None for every other answer. Shown
    only: no decision of the executor reads it, and GitHub's text is never kept."""
    if written.status is None or written.cause is None:
        return None
    return {"github_status": written.status, "github_cause": written.cause}


def _end(
    connection: Connection,
    row: tuple[Any, ...],
    state: str,
    reason: str | None,
    now: datetime,
    *,
    reasons: tuple[str, ...] = (),
    told: dict[str, int | str] | None = None,
) -> bool:
    """End the claimed request; False when its claim no longer runs it (fenced: nothing written, nothing audited). A
    refused request keeps every blocker (`blockers_of`): `reasons`, the assessment's failing rules, else `reason`; its
    audit row what GitHub said (`told`, `said`)."""
    blockers = blockers_of(reason, reasons) if state == "refused" else None
    done = _update(connection, row, END_SETS, (state, reason, blockers, now, now))
    if done is None:
        return False
    result = "ok" if state == "merged" else "denied"
    requests.audit(connection, done, state, now=now, actor=None, result=result, said=told)
    return True


def _requeue(
    connection: Connection,
    row: tuple[Any, ...],
    reason: str | None,
    now: datetime,
    *,
    attempt: bool,
    told: dict[str, int | str] | None = None,
) -> None:
    """Return the claimed request to the queue; every caller holds the row of its claim locked (`_fresh`)."""
    done = _update(
        connection,
        row,
        "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s,"
        " attempts = least(attempts + %s, 10)",
        (reason, now, 1 if attempt else 0),
    )
    requests.audit(connection, cast(tuple[Any, ...], done), "requeued", now=now, actor=None, said=told)


def _automatic(row: tuple[Any, ...]) -> bool:
    """The hub asked for this merge by itself on one of auto-merge's paths, so a link set `off` holds it."""
    return row[ACTOR] is None and row[ORIGIN] in requests.AUTOMATIC


def _opted_out(connection: Connection, row: tuple[Any, ...]) -> bool:
    """Whether a link of the pull request of an automatic request (`_automatic`) is set `off` (`requests.PULL_OFF`)."""
    if not _automatic(row):
        return False
    found = connection.execute(
        f"SELECT {requests.PULL_OFF}", {"org": row[ORG], "repo": row[REPO], "number": row[NUMBER]}
    ).fetchone()
    return bool(found and found[0])


def _handoff_held(connection: Connection, row: tuple[Any, ...]) -> str | None:
    """What holds a merge the orchestration handed over (`requests.coordinator_hold`) or the hub's merge of an owner's
    pull request no task links (`requests.owner_hold`: a link that is open again, the merge account, a link's own
    conditions); None for every other origin."""
    if row[ORIGIN] == requests.OWNER:
        return requests.owner_hold(connection, org=row[ORG], wg=row[WG], repo=row[REPO], number=row[NUMBER])
    if row[ORIGIN] != requests.COORDINATOR:
        return None
    return requests.coordinator_hold(connection, org=row[ORG], wg=row[WG], repo=row[REPO], number=row[NUMBER])


OPT_OUT = "opt_out"
"""The reason of a request of auto-merge's paths whose pull request has a link set `off` (`_authority`, `_proof`)."""
OWNER_CHANGED = "owner_changed"
"""The reason of a request whose assessment lifted a merge owner's exemption while that person's authority no longer
holds the pull request (`_owner_gone`): back to `queued` without an attempt, so its next claim assesses the head again
under the rules of everybody else; never written on the exemption."""
_EXEMPT = "SELECT owner_exempt FROM hub.merge_request WHERE id = %s"
REVIEW_CHANGED = "review_rule_changed"
"""The reason of a request assessed to merge before its Review 2 while neither a release nor the organization's setting
says so any more (`_follow_gone`): back to `queued` without an attempt, so its next claim assesses the head again."""
RECHECKED = frozenset({OWNER_CHANGED, REVIEW_CHANGED})
"""The reasons that end what an assessment rested on and never the request (`_settle`)."""
_FOLLOWS = "SELECT review2_follows FROM hub.merge_request WHERE id = %s"
_RESTS_SET = "owner_exempt = %s, review2_follows = %s"
_FOLLOW_NOW: LiteralString = (
    "SELECT "
    + mergerules.FACT
    + " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = %(number)s"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND r.unlisted_at IS NULL AND r.coordinated"
)
"""The one fact every gate reads (`mergerules.FACT`), of the request's pull request by its keys as it is now."""


def _follow_gone(connection: Connection, row: tuple[Any, ...], follows: bool | None) -> bool:
    """Whether the request was assessed to merge before its Review 2 - `follows` from the assessment in hand, else
    (None) the request's `review2_follows` of its write - and no release and no setting says so now
    (`selfmerge.review2_after`): taken back, set to `both` or retargeted since. One statement by keys, only for such a
    request."""
    if follows is None:
        found = connection.execute(_FOLLOWS, (row[ID],)).fetchone()
        follows = found is not None and found[0] is True
    if not follows:
        return False
    keys = {"org": row[ORG], "repo": str(row[REPO]), "number": int(row[NUMBER])}
    fact = connection.execute(_FOLLOW_NOW, keys).fetchone()
    return fact is None or not selfmerge.review2_after({mergerules.KEY: fact[0]}, str(row[BASE]))


def _rests_gone(
    connection: Connection, row: tuple[Any, ...], assessment: Assessment | None, now: datetime, marked: list[UUID]
) -> str | None:
    """Why what the request's assessment rests on holds no more, None while it holds: a merge owner's exemption
    (`_owner_gone`) and the word that lets Review 2 follow the merge (`_follow_gone`); without the assessment in hand as
    the request keeps it of its write. `marked` as in `owners.holds`: the caller asks after its commit
    (`asked.after_commit`)."""
    owned, follows = (None, None) if assessment is None else (assessment.owned, assessment.follows)
    if _owner_gone(connection, row, owned, now, marked):
        return OWNER_CHANGED
    return REVIEW_CHANGED if _follow_gone(connection, row, follows) else None


def _owner_gone(
    connection: Connection, row: tuple[Any, ...], owned: bool | None, now: datetime, marked: list[UUID]
) -> bool:
    """Whether the request used a merge owner's exemption - `owned` from the assessment in hand, else (None) the
    request's `owner_exempt` of its write - and that person's authority no longer holds its pull request now
    (`owners.holds`: an ended merge owner, a person who is no admin any more, a head without the hub's record of the
    owner's write or written by somebody else, a newest kept read of the default branch older than `heads.MAX_AGE_S`
    at the hub's time `now`). One
    probe of the primary key, then the owner's fact by the keys of the pull request only for such a request."""
    if owned is None:
        found = connection.execute(_EXEMPT, (row[ID],)).fetchone()
        owned = found is not None and found[0] is True
    if not owned:
        return False
    outside = row[ORIGIN] == requests.OUTSIDE
    keys = {"org": row[ORG], "repo": str(row[REPO]), "number": int(row[NUMBER])}
    return not owners.holds(connection, **keys, now=now, marked=marked, outside=outside)


def _authority(connection: Connection, row: tuple[Any, ...], now: datetime) -> str | None:
    """Why the request's authority is gone, None while it holds: for a person `wg:write` (which needs an active
    membership of the organization) or the role of an admin (`grants.may_ask`; a release asks `wg:write` alone, as its
    approval does) and the pinned grant, or for a request without one that the person is still an admin who needs none
    for this base (`grants.admin_merges`, else `rights_lost`); for the hub's own paths the workgroup's
    auto-merge switch, for a merge order that the order is still open, and for auto-merge's paths that no link of the
    pull request is set `off` (`requests.PULL_OFF`, checked again right before the write: an opt-out holds for the pull
    request); for a merge the orchestration handed over also what its assessor does not read (`_handoff_held`)."""
    wg, actor, grant, order = row[WG], row[ACTOR], row[GRANT], row[ORDER]
    if actor is None:
        if connection.execute(_SWITCH_OFF, (wg,)).fetchone() is not None:
            return "switch_off"
        if order is not None and connection.execute(_ORDER_OPEN, (order, wg)).fetchone() is None:
            return "order_ended"
        if _opted_out(connection, row):
            return OPT_OUT
        return _handoff_held(connection, row)
    if row[ORIGIN] == release_text.ORIGIN:
        allowed = rights.can(connection, actor, rights.WG_WRITE, wg_id=wg)
    else:
        allowed = grants.may_ask(connection, wg, actor)
    if grant is None:
        allowed = allowed and grants.admin_merges(connection, row[ORG], actor, str(row[BASE]))
    if grant is None or not allowed:
        return None if allowed else "rights_lost"
    covered = grants.still_covers(connection, grant, wg=wg, person=actor, repo=row[REPO], base=row[BASE], now=now)
    return None if covered else "grant_revoked"


def _pull(connection: Connection, row: tuple[Any, ...]) -> requests.Pull | None:
    """The hub reader's facts of the request's pull request (`requests.pull`)."""
    outside = row[ORIGIN] == requests.OUTSIDE  # a pull request outside the core repositories: its own row
    owner = row[ORIGIN] == requests.OWNER  # an owner's pull request no task links: the default workgroup's
    return requests.pull(
        connection, org=row[ORG], wg=row[WG], repo=row[REPO], number=row[NUMBER], outside=outside, owner=owner
    )


def _head_moved(connection: Connection, row: tuple[Any, ...]) -> bool:
    """Whether the hub reader's row names another head than the pinned one, at a GitHub time later than the request and
    than its last write (`_LATER_HEAD`), so the pinned head was not merged by it: a request is created only for the head
    that row names, GitHub keeps the head of a merged pull request as it was, GitHub refuses a write pinned to another
    head, and a push takes the pull request out of the merge queue. Another head of an earlier or equal time proves
    nothing: of two pushes in one second the row may show the first one last, since a late delivery with the same time
    is stored (`pulls.handoff.write_pull`; Review 2 of #5251), and where the second one put the pinned head back, a
    write after both may have merged it (follow-up of #5291). A request whose write kept no time waits for the facts
    or the end of its wait instead (`_LATER_HEAD`). Never for a request of origin `requests.OUTSIDE`, and then
    no statement: the head of its row may be a push a session registered (`records.outside.NOTE`), not one the hub read
    at GitHub (follow-up of #5209)."""
    if row[ORIGIN] == requests.OUTSIDE:
        return False
    found = connection.execute(_LATER_HEAD, {"id": row[ID], "later": timedelta(seconds=LATER_SECONDS)}).fetchone()
    return bool(cast(tuple[bool], found)[0])


def _facts(connection: Connection, row: tuple[Any, ...]) -> str | None:
    """The first difference between the pinned pull request and the hub reader's facts of it, None when they agree."""
    found = _pull(connection, row)
    if found is None or not found.linked:
        return "pull_unknown"
    for reason, differs in (
        ("not_open", found.state != "open"),
        ("base_mismatch", found.base != row[BASE]),
        ("stale_head", found.head_sha != row[HEAD]),
    ):
        if differs:
            return reason
    return None


def revalidate(connection: Connection, row: tuple[Any, ...], now: datetime, assessor: Assessor) -> str | None:
    """The first reason the claimed request may not be written now (module docstring), None when every check holds."""
    if row[CANCEL]:
        return "cancelled"
    if freeze.frozen(connection, row[ORG]):
        return REQUEUED
    released = release_text.governs(str(row[REPO]), str(row[BASE]))  # ADR-1821: the release's own proof and facts
    reason = _authority(connection, row, now) or (
        release_gate.check_merge(connection, row, now) if released else _facts(connection, row)
    )
    if reason not in (None, release_gate.FACTS_MISSING):
        return reason
    current = assessor.version(connection, row[REPO], row[BASE])
    if current is None:
        return "assessment_unavailable"
    if row[VERSION] != current:
        return "policy_changed"
    return reason  # missing facts of a release come last: only they are waited for (`_cleared`)


def _settle(
    connection: Connection,
    row: tuple[Any, ...],
    reason: str,
    now: datetime,
    reasons: tuple[str, ...] = (),
    *,
    sent: bool = False,
) -> str:
    """Settle the claimed request a check stopped with `reason`; what it came to (`_conclude`). The request `row` is
    the one its caller read under the row lock (`_fresh`): a cancel it carries comes first, as in `revalidate`, also
    where the reason was found before the cancel came - by `_look` before `_out_of_queue`, or by the check right before
    the send (`_proof`, `_proof_lost`). Without an attempt no write of it can have merged - this claim sent nothing, or
    only what GitHub definitely refused (a merge call it refused for its merge queue or for the permission `workflows`
    before the check of the next send stopped it, `github_writer._answered`) -, so it ends `cancelled`, as the check
    would have ended it. With an attempt (`_hides`) an earlier write may merge, or a person merge by hand, after this
    claim read GitHub's answer (`_retried`), and that merge may be the very reason the send was stopped: the hub's
    facts settle it (`_unsettled_end`; Review 1 of #4907) - `merged` with the proof (`PROVEN`, which the caller ends
    with `_proven`), else it waits for them as every request a cancel stops after an attempt. So does one whose check
    saw the cancel itself (`reason` `cancelled`): GitHub's answer this claim read says nothing of the earlier write
    landing after it, and before the hub's reader learns of that merge its row cannot show it (follow-up of #4907,
    point 1; before, it ended `cancelled` at once for good). Before the follow-up of #4837 (point 1), a freeze, an
    exemption that went or facts that moved put the request back to `queued` with its mark, and without a writer and
    without proof it never ended. `sent`: a refusal of a request whose enqueue was sent may hide a merge GitHub's queue
    made (`_hides`, `_out_of_queue`); a cancel keeps the rule above."""
    if row[CANCEL]:
        if _hides(row):
            return _unsettled_end(connection, row, now, MERGE_UNCONFIRMED, begins=True)
        reason = "cancelled"
    if reason == REQUEUED:
        _requeue(connection, row, reason, now, attempt=False)
        return reason
    if reason in RECHECKED:
        # decided again from the start under the rules that hold now, never refused for it (`_rests_gone`)
        _update(connection, row, _RESTS_SET, (False, False))
        _requeue(connection, row, reason, now, attempt=False)
        return reason
    if reason == policy.FACTS_PENDING:
        return _facts_gone(connection, row, now)
    state = "cancelled" if reason == "cancelled" else "refused"
    return _conclude(connection, row, state, reason, now, reasons=reasons, sent=sent)


def _lock_base(connection: Connection, org: Any, repo: str, base: str) -> bool:
    """Take the base's advisory lock of this transaction; whether the base has no running request."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (f"base:{org}:{repo}:{base}",)
    )
    return connection.execute(_RUNNING, (org, repo, base)).fetchone() is None


def _running(connection: Connection, row: tuple[Any, ...], now: datetime) -> tuple[Any, ...]:
    values = (now + timedelta(seconds=LEASE_SECONDS), UUID(uuid7()), now, now, row[ID])
    claimed = cast(tuple[Any, ...], connection.execute(_CLAIMED, values).fetchone())
    requests.audit(connection, claimed, "claimed", now=now, actor=None)
    return claimed


def _claim(
    pool: Pool,
    now: datetime,
    org: UUID,
    repo: str,
    base: str,
    *,
    waiting: bool = False,
    recheck: datetime | None = None,
) -> tuple[Any, ...] | None:
    """Claim the oldest queued request of one base of an organization (module docstring), None when none may run;
    with `waiting` only one that waits for the hub's facts (`WAITING`, `_OLDEST_WAITING`), due by `recheck` instead of
    `RECHECK_SECONDS` before `now` where it is given (`_settle_waiting`). It looks at up to `WAITING_PER_BASE` of those,
    else at up to `PENDING_PER_BASE` + 1, in transactions of at most `LOOKS` each (`_claim_next`), so many that wait
    keep neither their rows nor the base locked for long; one looked at is no longer due, so no later transaction of
    the claim looks at it again. A request that waits in
    the merge queue is only looked at: it stays `queued`, and only its `looked_at` moves - a bump column of its row
    history, so waiting adds no version (migration `20261219035921_merge_request_enqueued`)."""
    due = now - timedelta(seconds=RECHECK_SECONDS) if recheck is None else recheck
    params = {"org": org, "repo": repo, "base": base, "recheck": due}
    most = WAITING_PER_BASE if waiting else PENDING_PER_BASE + 1
    for looked in range(0, most, LOOKS):
        found = _claim_next(pool, now, params, min(LOOKS, most - looked), waiting=waiting)
        if not isinstance(found, bool):
            return found
        if not found:
            return None
    return None


def _claim_next(
    pool: Pool, now: datetime, params: dict[str, Any], looks: int, *, waiting: bool
) -> tuple[Any, ...] | bool:
    """One transaction of `_claim`, under the base's lock: the request it took, False when none is due or the base has a
    running request, True when it looked at `looks` requests that all wait on, so another one may be due."""
    with pool.connection() as connection, connection.transaction():
        if not _lock_base(connection, params["org"], params["repo"], params["base"]):
            return False
        oldest = _OLDEST_WAITING if waiting else _OLDEST
        for _ in range(looks):
            row = connection.execute(oldest, params).fetchone()  # of a frozen organization only an enqueued one
            if row is None:
                return False
            if row[ENQUEUED_AT] is not None:
                looked = connection.execute(
                    f"UPDATE hub.merge_request SET looked_at = %s WHERE id = %s RETURNING {C}", (now, row[ID])
                ).fetchone()
                return cast(tuple[Any, ...], looked)
            again = _look_again(connection, row, now)
            if again is None and _unconfirmed_waits(connection, row, now):
                again = FACTS_RECHECK_SECONDS
            if again is None:
                return _running(connection, row, now)
            # no fresh facts of its head yet, a check that is still missing, or no facts that settle a refusal that may
            # hide a merge: only `looked_at` moves (a bump column - no version, no audit), so it is no longer due and
            # the next request of the base is taken in the same pass (Review 2 of #2043: a waiting request held back
            # every younger one of its base)
            connection.execute(
                "UPDATE hub.merge_request SET looked_at = %s WHERE id = %s",
                (now - timedelta(seconds=RECHECK_SECONDS - again), row[ID]),
            )
        return True


_WAITING_FROM = (
    ", f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, b.head_sha"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.core_branch b ON b.repo_id = p.repo_id AND b.name = p.base AND b.unlisted_at IS NULL"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND p.number = %(number)s"
)


def _waiting() -> LiteralString:
    """Whether the reader's row still holds the request's pinned state (open, its head, its base), and the columns
    `hubfacts.fresh` judges the kept facts by - the assessor's own test, the facts with whether a rule of the notice
    selects the repository now (`mergerules.NOTICE_OWED`, `hubfacts.evidence_owed`) -, and last the head the hub keeps
    of the base while it is listed (`hubfacts.at_tip`): the unique name of `hub.core_repo`, the unique key of
    `hub.core_pull`, the primary key of `hub.core_pull_facts`, the unique key of `hub.core_branch` (repository and
    name) and the probes of `mergerules.owes_notice`, one row at most."""
    from agent_hub.automerge import mergerules  # noqa: PLC0415 - auto-merge imports the merging area

    return (
        "SELECT p.state = 'open' AND p.head_sha = %(head)s AND p.base = %(base)s, p.head_sha, f.head_sha, "
        + mergerules.with_notice("f.facts", "f.repo_id")
        + _WAITING_FROM
    )


def _kept(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The reader's row and the kept facts of the request's pull request as they are now (`_waiting`)."""
    keys = {"head": row[HEAD], "base": row[BASE], "org": row[ORG], "repo": row[REPO], "number": row[NUMBER]}
    return cast(tuple[Any, ...] | None, connection.execute(_waiting(), keys).fetchone())


def _decides(found: tuple[Any, ...], repo: str, now: datetime) -> bool:
    """Whether a merge may be decided on the kept facts of the row `found` (`_kept`): as the assessor judges them
    (`hubfacts.decidable`), and judged at the head the hub keeps of the base (`hubfacts.at_tip`, #4601)."""
    from agent_hub.automerge import hubfacts, review_columns  # noqa: PLC0415 - auto-merge imports the merging area

    fresh = hubfacts.decidable(found[1:11], now, records=review_columns.records(), repo=repo)
    return fresh and hubfacts.at_tip(found[3], repo, found[11])


def _facts_moved(
    connection: Connection, row: tuple[Any, ...], generation: policy.Generation | None, now: datetime
) -> bool:
    """Whether the kept facts the request was assessed on (`Assessment.generation`) no longer carry its merge: another
    build is kept, or they decide nothing any more - a push to the base, a check, a review or an edit since the
    assessment made them old, or the head the hub keeps of the base is another one than they were judged at
    (`_decides`). GitHub refuses only a moved head, never a moved base, so nothing after this would (#4601). False
    without a generation, and then no statement."""
    if generation is None:
        return False
    found = _kept(connection, row)
    if found is None or found[0] is not True:
        return True  # `revalidate` names why at the next claim
    return (found[5], found[6]) != generation or not _decides(found, str(row[REPO]), now)


def _still_pending(connection: Connection, row: tuple[Any, ...], now: datetime) -> bool:
    """Whether the request goes on waiting for what it went back for, so it is not claimed (`_look_again`)."""
    return _look_again(connection, row, now) is not None


def _check_waits(connection: Connection, row: tuple[Any, ...], found: tuple[Any, ...], now: datetime) -> bool:
    """A request whose kept facts `found` (`_kept`) are fresh waits for a check that did not come back after the hub's
    base merge (`basetake.check_waits`), where that rule decides (`mergecheck.covers`). Not once facts built or kept
    since the request went back say that a check failed: it is claimed for them once, and the assessment refuses it. A
    build that began before and was kept after it carries the earlier time, but it cleared `looked_at`
    (`requests.facts_kept`)."""
    if not basetake.applies(row):
        return False
    if found[3].get("checks") == "failure" and (row[LOOKED_AT] is None or found[5] > row[UPDATED]):
        return False
    return mergecheck.covers(connection, row) is None and basetake.check_waits(connection, row, now)


def _look_again(connection: Connection, row: tuple[Any, ...], now: datetime) -> int | None:
    """After how many seconds a pass looks again at a request that goes on waiting, None for one that is claimed now.
    One whose facts are fresh and that only waits for a check (`_check_waits`) is due when new facts of its pull request
    are kept (`requests.facts_kept`, KONZEPT E-105), and after `RECHECK_SECONDS` as the net; every other one after
    `FACTS_RECHECK_SECONDS`.

    The request waits for the hub's facts of its head (`policy.FACTS_PENDING`), its wait has not run out
    (`FACTS_WAIT_SECONDS`), its authority holds, the reader's row still holds its pinned state, and the kept facts are
    not yet fresh as the assessor judges them or were judged at another head of the base than the hub keeps
    (`_decides`, whenever the build began - Review 2 of #2043: a build begun before the request went back is kept with
    that earlier time): it is not claimed again, so a wait of many
    passes writes one `claimed` and one `requeued` row. Anything else claims it at once, so it is assessed on the fresh
    facts, or `revalidate` ends a request whose head moved, whose pull request ended or whose authority went (Review 1
    of #2043: it would hold the pull request's one live request). While the switch `records_decide` is on, the facts
    are judged as the assessment judges them (`hubfacts.fresh` with `records`): facts of a build without the switch that
    may carry what a review comment decided keep the request waiting for the next build. A release request that waits
    for its GitHub approval (`policy.REVIEW_PENDING`) keeps the same rules with its own limit (`_review_limit`) and is
    claimed once that approval may have changed (`_review_moved`); one that waits for facts also waits for those of
    the release itself (`release_gate.unseen`)."""
    if row[REASON] not in WAITS or row[CANCEL]:
        return None
    if not _within(connection, row, now) or _authority(connection, row, now) is not None:
        return None
    found = _kept(connection, row)
    if found is None or found[0] is not True:
        return None
    fresh = _decides(found, str(row[REPO]), now)
    if row[REASON] == policy.REVIEW_PENDING:
        review = release_review.of_merge(connection, row[ID])
        waits = not _review_moved(row, review, found[5] if fresh else None)
    else:
        waits = not fresh or (row[ORIGIN] == release_text.ORIGIN and release_gate.unseen(connection, row, now))
        if not waits and _check_waits(connection, row, found, now):
            return RECHECK_SECONDS
    return FACTS_RECHECK_SECONDS if waits else None


def _merge_known(connection: Connection, row: tuple[Any, ...]) -> tuple[bool | None, str | None]:
    """Whether the hub's own facts show the request's pull request merged at exactly its pinned head - None when the
    hub keeps no facts of the pull request at all, so they can say neither -, and the merge commit the mirror names for
    it (`_MERGED_KNOWN`, `_OUTSIDE_MERGED_KNOWN`; None while the mirror names none)."""
    keys = {"org": row[ORG], "repo": row[REPO], "number": row[NUMBER], "head": row[HEAD]}
    statement = _OUTSIDE_MERGED_KNOWN if row[ORIGIN] == requests.OUTSIDE else _MERGED_KNOWN
    found = connection.execute(statement, keys).fetchone()
    if found is None:
        return None, None
    if found[0] is not True:
        return False, None
    return True, found[1]


def _unconfirmed_waits(connection: Connection, row: tuple[Any, ...], now: datetime) -> bool:
    """A request that waits after a refusal that may hide a merge (`UNCONFIRMED`) is not claimed while the hub's facts
    settle nothing yet: no merge commit known, no later head (`_head_moved`) and less than
    `CONFIRM_SECONDS` since its wait began (`_waited_out`) - also after a cancel, which only marks it, since the facts
    of a merge GitHub made may arrive late (Review 1 of #4445). Anything else claims it, and `_confirmed` settles
    it."""
    if row[REASON] not in UNCONFIRMED_WAITING:
        return False
    if _waited_out(connection, row, now):
        return False
    basewait.waits()  # before the read, as in `_unsettled_end`: a new process does not know yet that a request waits
    merged, sha = _merge_known(connection, row)
    return not (merged and sha is not None) and not _head_moved(connection, row)


def _waited_out(connection: Connection, row: tuple[Any, ...], now: datetime) -> bool:
    """Whether a request that waits after a refusal that may hide a merge waited `CONFIRM_SECONDS` since its wait began
    (`_WAIT_BEGAN`); one that does not wait yet did not (no statement)."""
    if row[REASON] not in UNCONFIRMED_WAITING:
        return False
    found = connection.execute(_WAIT_BEGAN, (row[ID],)).fetchone()
    return found is not None and cast(datetime, found[0]) <= now - timedelta(seconds=CONFIRM_SECONDS)


def _review_limit(review: release_review.Review) -> int:
    """How long a release request waits for its GitHub approval from its creation: `REVIEW_WAIT_SECONDS`, and a little
    longer (`REVIEW_GRACE_SECONDS`) once the approval is given, so one given at the very end is still counted."""
    given = review.approved or review.outcome == release_review.GIVEN
    return REVIEW_WAIT_SECONDS + (REVIEW_GRACE_SECONDS if given else 0)


def _facts_limit(connection: Connection, row: tuple[Any, ...]) -> int:
    """How long a request waits for the hub's facts of its head from its creation: `FACTS_WAIT_SECONDS`, and a release
    request as long as for its GitHub approval, whether it waits for that or for the facts that count it: an approval
    given at the very end makes the reader build the facts anew (`release.review.reread`)."""
    if row[ORIGIN] != release_text.ORIGIN:
        return FACTS_WAIT_SECONDS
    return _review_limit(release_review.of_merge(connection, row[ID]))


_SINCE_FACTS = "SELECT coalesce(facts_since, created_at) FROM hub.merge_request WHERE id = %s"


def _within(connection: Connection, row: tuple[Any, ...], now: datetime) -> bool:
    """Whether a request may still wait for the hub's facts of its head (`_facts_limit`): from its creation, or, where
    it waited because of its base, from the end of that wait (`facts_since`, `basetake`), which says nothing about the
    facts; where it was taken up again (`merging.resume`), from then on. The primary key, read only once the limit from
    its creation passed."""
    since = now - timedelta(seconds=_facts_limit(connection, row))
    if cast(datetime, row[CREATED]) > since:
        return True
    found = connection.execute(_SINCE_FACTS, (row[ID],)).fetchone()
    return found is not None and cast(datetime, found[0]) > since


def _review_moved(row: tuple[Any, ...], review: release_review.Review, built: datetime | None) -> bool:
    """Whether a release request that waits for its GitHub approval is due again: its review was answered since it
    went back (or right before, `REVIEW_OVERLAP_SECONDS`), or the reader built the facts of the head anew since
    (`built`, None while they are not fresh) - then an approval somebody gave at GitHub counts too."""
    since = cast(datetime, row[UPDATED])
    if review.at is not None and review.at > since - timedelta(seconds=REVIEW_OVERLAP_SECONDS):
        return True
    return built is not None and built > since


def _take(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """Claim a request that waits in the merge queue and was looked at (`_look`), for a write of its own; None when it
    no longer waits so or its base runs another request."""
    with pool.connection() as connection, connection.transaction():
        if not _lock_base(connection, row[ORG], row[REPO], row[BASE]):
            return None
        found = connection.execute(
            f"SELECT {C} FROM hub.merge_request WHERE id = %s AND state = 'queued' AND enqueued_at IS NOT NULL"
            " FOR UPDATE",
            (row[ID],),
        ).fetchone()
        return None if found is None else _running(connection, found, clock())


def _fresh(connection: Connection, row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The request as the claim `row` still holds it, locked; None when the claim no longer runs it (fenced)."""
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            f"SELECT {C} FROM hub.merge_request WHERE id = %s AND state = 'running' AND claim_id = %s FOR UPDATE",
            (row[ID], row[CLAIM]),
        ).fetchone(),
    )


_BASE_MOVED = (
    "UPDATE hub.core_pull SET changed_at = %(now)s WHERE (repo_id, number) IN (SELECT p.repo_id, p.number"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " WHERE r.org_id = %(org)s AND r.full_name = %(repo)s AND p.base = %(base)s AND p.number <> %(number)s"
    " AND (p.changed_at IS NULL OR p.changed_at < %(now)s)"
    " AND (%(every)s::boolean OR NOT EXISTS (SELECT 1 FROM hub.core_pull_facts f WHERE f.repo_id = p.repo_id"
    " AND f.number = p.number AND f.head_sha = p.head_sha AND f.facts -> 'migration_files' = 'false'::jsonb))"
    " ORDER BY p.repo_id, p.number FOR UPDATE OF p)"
)
"""The other open pull requests of a base that just moved, but, unless `every`, those whose head changes no migration:
their facts are older than their newest change now, so no decision takes them before the next build
(`hubfacts.fresh`)."""


def _base_moved(pool: Pool, now: datetime, row: tuple[Any, ...]) -> None:
    """Make the judgement of every other migration of the merged request's base old (ADR-855, addendum of 2026-12-26):
    two pull requests may add the same number, each sound on the base before the merge. In a repository whose light
    checks the platform runs, that of every other pull request of the base: the merge may have changed the definition
    of the checks they passed under (ADR-3826, #4579). It is kept before the request ends, and a base runs one request
    at a time, so the next one never sees the older judgement, however late GitHub's push event comes."""
    keys = {"org": row[ORG], "repo": row[REPO], "base": row[BASE], "number": row[NUMBER], "now": now}
    keys["every"] = light.platform_runs(str(row[REPO]))
    with pool.connection() as connection, connection.transaction():
        connection.execute(_BASE_MOVED, keys)
    _facts_outdated()


def _facts_outdated() -> None:
    """After the commit of what made kept facts old: their pages show at once that the hub reads them again
    (`agent_hub.pulls.told.outdated`, KONZEPT E-105)."""
    from agent_hub.pulls import told  # noqa: PLC0415 - the pulls area imports auto-merge, which imports this area

    told.outdated()


def _merged(
    pool: Pool,
    clock: Callable[[], datetime],
    row: tuple[Any, ...],
    sha: str,
    *,
    told: dict[str, int | str] | None = None,
) -> str:
    """End the claimed request `merged` with the merge commit `sha`; its audit row keeps what GitHub said when it
    refused just before the hub's facts proved the merge (`told`, `_proven`; follow-up of #4428). One time stands for
    the end and for the older judgements of the base (`_base_moved`), so facts built after it are newer than the merge
    (`basetake.stale`)."""
    now = clock()
    _base_moved(pool, now, row)
    with pool.connection() as connection, connection.transaction():
        done = _update(
            connection,
            row,
            "state = 'merged', reason = NULL, merge_sha = %s, lease_until = NULL, claim_id = NULL, updated_at = %s,"
            " ended_at = %s",
            (sha, now, now),
        )
        if done is None:
            return "lost"
        requests.audit(connection, done, "merged", now=now, actor=None, said=told)
    return "merged"


def _passes(assessment: Assessment, request: Pinned) -> bool:
    """The assessment passes exactly the pinned head under exactly the pinned policy version, with a method."""
    return (
        assessment.passes
        and assessment.head_sha == request.head_sha
        and assessment.policy_version is not None
        and assessment.policy_version == request.policy_version
        and assessment.method is not None
    )


def _failed(assessment: Assessment) -> str:
    """The reason of a failed assessment: the workgroup's own criteria's refusal of exactly the head
    (`policy.HEAD_CRITERIA`: `branch_protected`, `checks_not_green`, `approvals_missing`) as it is, so the request names
    what the head lacks; an assessment that found the organization frozen (`policy.FROZEN`, the stored decision's
    gate, ADR-2363) the requeue `REQUEUED`, also when the freeze ended before the second check, since nothing of the
    head failed; every other failure `assessment_failed`, its own reasons staying the decision engine's."""
    first = assessment.reasons[0] if assessment.reasons and not assessment.passes else None
    if first == policy.FROZEN:
        return REQUEUED
    return first if first in policy.HEAD_CRITERIA else FAILED


def _blocked(connection: Connection, row: tuple[Any, ...]) -> bool:
    """Whether a review of the pinned head recorded a merge blocker (`_BLOCKERS_AT_HEAD`)."""
    keys = {"org": row[ORG], "repo": row[REPO], "number": row[NUMBER], "head": row[HEAD]}
    return connection.execute(_BLOCKERS_AT_HEAD, keys).fetchone() is not None


def _rules(connection: Connection, row: tuple[Any, ...], now: datetime) -> str | None:
    """Which condition on the repository's rules documents holds the pinned head now (`rulesrelease.held`, ADR-4767),
    None when neither does: asked of every origin, whatever ordered the merge and whatever the assessment lifted."""
    return rulesrelease.held(
        connection,
        org=row[ORG],
        repo=str(row[REPO]),
        number=int(row[NUMBER]),
        head=str(row[HEAD]),
        base=str(row[BASE]),
        now=now,
        outside=row[ORIGIN] == requests.OUTSIDE,
    )


def _head_held(connection: Connection, row: tuple[Any, ...], now: datetime) -> str | None:
    """What the hub's own rows of the pinned head hold its write for, whatever the assessment said, as the blocker the
    request ends with: `BLOCKED` (`_blocked`) or one of `rulesrelease.HELD` (`_rules`)."""
    return BLOCKED if _blocked(connection, row) else _rules(connection, row, now)


def _unjudged(assessment: Assessment) -> bool:
    """The assessment could not judge the head for want of the hub's fresh facts (`policy.FACTS_PENDING`)."""
    return not assessment.passes and assessment.reasons == (policy.FACTS_PENDING,)


def _facts_pending(connection: Connection, assessment: Assessment, row: tuple[Any, ...], now: datetime) -> bool:
    """The head is not judged yet (`_unjudged`) and the request is younger than its limit (`_facts_limit`): it waits
    for the facts. An older one ends `assessment_failed` with the blocker `facts_pending` (a release request
    `review_facts_missing`, `_release_held`), so a reader that never builds them leaves no request queued for ever."""
    if not _unjudged(assessment):
        return False
    return _within(connection, row, now)


def _release_held(
    connection: Connection, row: tuple[Any, ...], assessment: Assessment, now: datetime, *, unseen: bool
) -> str | None:
    """What holds or ends a release request beside its assessment: `_review_wait`; a head whose facts never came
    (`_facts_pending`) ends with a definite failure of the review, else `review_facts_missing`, after which the same
    release may be approved again. With `unseen` the facts of the release itself are missing
    (`release_gate.FACTS_MISSING`): where the request would be written or go on waiting, it waits for them, within
    the same limit (`_facts_limit`), and then ends `review_facts_missing` too; what refuses it anyway still does at
    once. None for every other request."""
    if row[ORIGIN] != release_text.ORIGIN:
        return None
    if _unjudged(assessment):
        outcome = release_review.of_merge(connection, row[ID]).outcome
        return outcome if outcome in release_review.FAILURES else release_review.FACTS_MISSING
    held = _review_wait(connection, row, assessment, now)
    if not unseen or not (_passes(assessment, pinned(row)) if held is None else held in UNSETTLED):
        return held
    waits = cast(datetime, row[CREATED]) > now - timedelta(seconds=_facts_limit(connection, row))
    return policy.FACTS_PENDING if waits else release_review.FACTS_MISSING


def _review_wait(connection: Connection, row: tuple[Any, ...], assessment: Assessment, now: datetime) -> str | None:
    """What the GitHub approval of a release (ADR-1821 section 7) makes of its request: `policy.REVIEW_PENDING` while it
    waits, the reason that ends it, None when the assessment alone decides.

    It waits while nothing but the missing approval fails (`REVIEW_FAILS`), at most `_review_limit`. GitHub answers
    `blocked` for a missing review as for any other protection, so `GITHUB_HOLDS` count only while the kept facts say
    that the review alone holds the merge, or that GitHub is still computing (`release_hold`); a conflict, a red or
    missing required check and every other protection leave the assessment to refuse at once. Where nothing fails (the
    workgroup asks for no approval) it waits until the review is answered or the facts count an approval. A definite
    failure of the review ends the wait while the approval is known to be missing; when nothing fails, the write follows
    and GitHub's own rule decides. A rule of the base the hub does not know holds the merge as before, with a reason
    that names its type (`release_hold.RULE`)."""
    passes = _passes(assessment, pinned(row))
    failing = set(assessment.blockers or assessment.reasons)
    if not passes and (assessment.passes or not failing or not failing <= REVIEW_FAILS):
        return None
    found = release_review.of_merge(connection, row[ID])
    held = bool(GITHUB_HOLDS & failing) and found.hold not in release_hold.OWN  # by something else than the review
    if held:
        return found.hold
    if passes and (found.approved or found.outcome is not None):
        return None
    if found.outcome is not None and found.failure is not None:
        return found.failure
    if cast(datetime, row[CREATED]) > now - timedelta(seconds=_review_limit(found)):
        if found.approved and found.hold == release_hold.SETTLING:
            release_review.reread(connection, row[ORG], int(row[NUMBER]), now)  # GitHub's answer follows no event
        return policy.REVIEW_PENDING
    return None if passes else found.failure


def _wait_queued(connection: Connection, row: tuple[Any, ...], now: datetime, reason: str) -> None:
    """Back to `queued` without an attempt, due again after `FACTS_RECHECK_SECONDS` (`looked_at` set that far before
    the recheck of `_DUE`); audited `requeued` only when the request was not waiting for the same
    (`reason`, one of `WAITS`) already. Until a build
    of its head is kept it is only looked at, not claimed (`_still_pending`)."""
    looked = now - timedelta(seconds=RECHECK_SECONDS - FACTS_RECHECK_SECONDS)
    done = _update(
        connection,
        row,
        "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, looked_at = %s",
        (reason, now, looked),
    )
    if done is not None and row[REASON] != reason:
        requests.audit(connection, done, "requeued", now=now, actor=None)


def _facts_gone(connection: Connection, row: tuple[Any, ...], now: datetime) -> str:
    """Settle a request whose assessed facts moved before its write (`_facts_moved`): it waits for the next build of
    them without an attempt, and beyond its limit (`_within`) it ends as one whose facts never came does
    (`_facts_pending`, `_release_held`), so facts that keep moving hold no request for ever."""
    if _within(connection, row, now):
        _wait_queued(connection, row, now, policy.FACTS_PENDING)
        return policy.FACTS_PENDING
    if row[ORIGIN] == release_text.ORIGIN:
        return _conclude(connection, row, "refused", release_review.FACTS_MISSING, now)
    return _conclude(connection, row, "refused", FAILED, now, reasons=(policy.FACTS_PENDING,))


def _since_assessed(
    connection: Connection, row: tuple[Any, ...], assessment: Assessment, now: datetime, marked: list[UUID]
) -> tuple[str | None, tuple[str, ...]]:
    """What stops the write of a request that passed its assessment (`_cleared`), None when nothing does, with the
    blockers it names: a merge blocker recorded meanwhile or a rules document without its release (`FAILED`,
    `_head_held`), else what the write rests on (`_moved_since`)."""
    held = _head_held(connection, row, now)
    if held is not None:
        return FAILED, (held,)
    return _moved_since(connection, row, assessment, now, marked), ()


def _moved_since(
    connection: Connection, row: tuple[Any, ...], assessment: Assessment, now: datetime, marked: list[UUID]
) -> str | None:
    """Which part of what the write rests on holds no more since its assessment, None while all of it holds: an
    exemption that is no longer the person's or the word that let Review 2 follow the merge (`_rests_gone`: assessed
    again) and last the kept facts it was assessed on (`policy.FACTS_PENDING`, `_facts_moved`)."""
    gone = _rests_gone(connection, row, assessment, now, marked)
    if gone is not None:
        return gone
    return policy.FACTS_PENDING if _facts_moved(connection, row, assessment.generation, now) else None


CONSTRAINTS_CAME = "constraints_came"
"""What `_cleared` answers for a request whose only failing rule was `merge_criteria` when the constraints became
current between its assessment and its end (`_came`): back to `queued` without an attempt and without a reason."""


def _with_cause(reasons: tuple[str, ...], cause: constraints.Cause) -> tuple[str, ...]:
    """The failing rules of a refused request with, right behind `merge_criteria`, why the hub keeps no current
    constraints of the workgroup (`mergepolicy.kept.BLOCKERS`, whose sentence names the repair); unchanged when it
    keeps them."""
    if cause.state not in kept.BLOCKERS:
        return reasons
    at = reasons.index(constraints.CRITERIA) + 1
    return (*reasons[:at], kept.BLOCKERS[cause.state], *reasons[at:])


def _came(row: tuple[Any, ...], reasons: tuple[str, ...], cause: constraints.Cause) -> bool:
    """Whether a publication made the workgroup's constraints current while the request was assessed, and nothing else
    of it failed: the refusal would name a cause that is gone, and no later publication would take it up again
    (`merging.resume`). Only for one that became current since shortly before the claim (`RECHECK_SECONDS`), so a
    request the rule refuses for any other reason is refused."""
    if cause.state != kept.CURRENT or cause.since is None or reasons != (constraints.CRITERIA,):
        return False
    return cause.since > cast(datetime, row[UPDATED]) - timedelta(seconds=RECHECK_SECONDS)


def _ended(connection: Connection, row: tuple[Any, ...], reason: str, now: datetime, reasons: tuple[str, ...]) -> str:
    """Settle a request a check of `_cleared` failed. One that failed `merge_criteria` names why the hub keeps no
    current constraints (`_with_cause`), or is assessed again when they came meanwhile (`_came`)."""
    if constraints.CRITERIA in reasons:
        cause = constraints.settled_cause(connection, cast(UUID, row[WG]))
        if _came(row, reasons, cause):
            _requeue(connection, row, None, now, attempt=False)
            return CONSTRAINTS_CAME
        reasons = _with_cause(reasons, cause)
    return _settle(connection, row, reason, now, reasons)


def _cleared(
    pool: Pool,
    clock: Callable[[], datetime],
    row: tuple[Any, ...],
    assessor: Assessor,
    assessment: Assessment | None,
    *,
    assessed: Assessment | None = None,
) -> str | None:
    """Revalidate the claimed request in one transaction and settle it when a check fails; None when the write may
    follow. With `assessment` (the second check, right before the write) the lease must still hold, a failed assessment
    ends it after every other check (`assessment_failed` is the last reason, ADR-1660 section 4), and the lease is
    renewed for the write. `assessed` is the assessor's own answer: where it failed and a release's exception let it
    pass or left only the missing review of it, the exception is judged again here (ADR-1821 section 12); one that
    turned to passing only now refuses nothing and writes nothing: the request goes back to `queued`, and its next
    claim judges the head from the start. Missing facts of a release (`release_gate.FACTS_MISSING`) never
    let the write follow: the first check leaves them to the second, which waits for them once nothing else refuses
    (`_release_held`). Where the write would follow, the merge blockers of the head are read once more (`_blocked`): one
    recorded since the assessment refuses the request like the assessment's own rule `merge_blockers`, and so do the two
    conditions on rules documents (`_rules`, ADR-4767), which are asked here whatever the assessment said. Last of all
    the kept facts must still be the ones assessed and still decide (`_facts_moved`): else nothing of the head failed,
    and the request waits for the next build of them (`_facts_gone`)."""
    settled = _cleared_now(pool, clock, row, assessor, assessment, assessed=assessed)
    if settled == policy.REVIEW_PENDING:
        _facts_outdated()  # the wait may have asked for facts anew (`release_review.reread`)
    return settled


def _cleared_now(
    pool: Pool,
    clock: Callable[[], datetime],
    row: tuple[Any, ...],
    assessor: Assessor,
    assessment: Assessment | None,
    *,
    assessed: Assessment | None = None,
) -> str | None:
    """`_cleared` in its one transaction."""
    with asked.after_commit() as marked, pool.connection() as connection, connection.transaction():
        now = clock()
        fresh = _fresh(connection, row)
        if fresh is None or (assessment is not None and fresh[LEASE] <= now):
            return "lost"  # the lease ran out: another pass may hold the request; this one writes nothing
        reason = revalidate(connection, fresh, now, assessor)
        reasons: tuple[str, ...] = ()
        late = False  # the exception holds now and did not at the first look
        if assessment is not None and assessed is not None and not assessed.passes:
            again = release_exception.excepted(connection, pinned(fresh), assessed, now)
            late = again.passes and not assessment.passes
            assessment = again
        unseen = reason == release_gate.FACTS_MISSING
        if unseen:
            reason = None
        if reason is None and assessment is not None and (late or _facts_pending(connection, assessment, fresh, now)):
            _wait_queued(connection, fresh, now, policy.FACTS_PENDING)
            return policy.FACTS_PENDING
        held = None
        if reason is None and assessment is not None:
            held = _release_held(connection, fresh, assessment, now, unseen=unseen)
        if held is not None and held in WAITS:
            _wait_queued(connection, fresh, now, held)
            return held
        named = held is not None and held.startswith(release_hold.RULE)  # the assessment refuses, the rule names why
        if held is not None and not named:
            return _conclude(connection, fresh, "refused", held, now)
        if reason is None and assessment is not None and not _passes(assessment, pinned(fresh)):
            reason = held if named else _failed(assessment)
            reasons = () if assessment.passes else (assessment.blockers or assessment.reasons)
        elif reason is None and assessment is not None:
            reason, reasons = _since_assessed(connection, fresh, assessment, now, marked)
        if reason is not None:
            return _ended(connection, fresh, reason, now, reasons)
        if assessment is not None:
            # the write follows: whether it rests on a merge owner's exemption or goes before its Review 2, checked
            # again at every look in GitHub's merge queue (`_look`)
            until = now + timedelta(seconds=LEASE_SECONDS)
            rests = (until, assessment.owned, assessment.follows)
            _update(connection, fresh, "lease_until = %s, " + _RESTS_SET, rests)
        return None


def _exhausted(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> str:
    """End a request whose attempts ran out `failed`; the caller read before that GitHub did not merge it at the pinned
    head. The end keeps the reason the request waited with (the claim leaves it) where that says only that GitHub did
    not answer (`requests.PASSING_ENDS`): `UNCLEAR` after its last write, `READ_FAILED` where the reads before this one
    failed, so the automatic merge counts neither against the head. Else it is `attempts_exhausted`: a merge queue that
    dropped it, or workers that stopped; one that stopped after such an answer changes no reason (`_EXPIRED`). The last
    counted attempt that learned something names the end: two drops of the merge queue and
    then one failed read (`_unread`) end `read_failed` and are not counted, although GitHub dropped the head twice.
    The cancel is read from the request as it stands now (`_fresh`), not from the claim, as in `_unread`: one that came
    while that read ran stops the request, which waits for the hub's facts (`_unsettled_end`: `merged` with them,
    `cancelled` after `CONFIRM_SECONDS`) - before, it ended `failed` with a reason the automatic merge does not count,
    which ordered the cancelled head again (Review 2 of #4825). Without a cancel the hub's facts are read once more
    under the same lock, right before the end, since no later proof reaches an ended request: a merge that became known
    after that read of GitHub ends it `merged` (`_proven_now`; follow-up of #5402)."""
    with pool.connection() as connection, connection.transaction():
        now = clock()
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        if fresh[CANCEL]:
            ended = _unsettled_end(connection, fresh, now, MERGE_UNCONFIRMED, begins=True)
        elif _proven_now(connection, fresh, now, MERGE_UNCONFIRMED):
            ended = PROVEN
        else:
            ended = str(fresh[REASON]) if fresh[REASON] in requests.PASSING_ENDS else "attempts_exhausted"
            _end(connection, fresh, "failed", ended, now)
    return _proven(pool, clock, row, ended)


def _wait_in_queue(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> str:
    """Back to `queued`, still in the merge queue, without an attempt: GitHub did not say it left the queue, so the
    request is looked at again after `RECHECK_SECONDS` (`looked_at`), and the return is audited after its claim."""
    with pool.connection() as connection, connection.transaction():
        now = clock()
        done = _update(
            connection,
            row,
            "state = 'queued', lease_until = NULL, claim_id = NULL, updated_at = %s, looked_at = %s",
            (now, now),
        )
        if done is not None:
            requests.audit(connection, done, "requeued", now=now, actor=None)
    return "lost" if done is None else ENQUEUED


def _left_queue(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> tuple[Any, ...] | None:
    """The claimed request no longer waits in the merge queue, and GitHub dropped it unmerged (its queue check failed):
    one more attempt, so `MAX_ATTEMPTS` bounds the enqueues; None when the claim no longer runs it."""
    with pool.connection() as connection, connection.transaction():
        return _update(
            connection,
            row,
            "enqueued_at = NULL, reason = NULL, updated_at = %s, attempts = least(attempts + 1, 10)",
            (clock(),),
        )


def _look(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, writer: Writer) -> str:
    """A look at a request that waits in its base's merge queue (module docstring, "In the merge queue"), without a
    claim: `merged` when GitHub merged it; while every check but the assessment holds and it still waits there,
    nothing changes; when a check fails (a cancel, a freeze, lost authority, a moved head, a new policy, a merge blocker
    a review recorded at the head since or a rules document without its release, `_head_held`), it is claimed and taken
    out of the merge queue first
    (`_out_of_queue`); when GitHub dropped it unmerged, it is claimed, counts an attempt and takes the normal way
    again."""
    request = pinned(row)
    try:
        sha = writer.merged_at(request)
    except WriterError as error:  # never an exception of the pass: its claim already moved `looked_at` back
        return _unlooked(pool, clock, row, error)
    reason = held = None
    if sha is None:
        with asked.after_commit() as marked, pool.connection() as connection, connection.transaction():
            found = connection.execute(
                f"SELECT {C} FROM hub.merge_request WHERE id = %s AND state = 'queued' FOR UPDATE", (row[ID],)
            ).fetchone()
            if found is None:
                return "lost"
            now = clock()
            reason = revalidate(connection, found, now, assessor)
            held = None if reason is not None else _head_held(connection, found, now)
            if held is not None:
                reason = FAILED
            elif reason is None:  # one that ended: taken out of the merge queue and assessed again (`_out_of_queue`)
                reason = _rests_gone(connection, found, None, now, marked)
        if reason is None and writer.queued(request):
            return ENQUEUED
    taken = _take(pool, clock, row)
    if taken is None:
        return "lost"
    return _taken(pool, clock, taken, assessor, writer, sha=sha, reason=reason, held=held)


def _unlooked(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], error: WriterError) -> str:
    """A look whose read of GitHub the writer refused (`_look`). Outside the organization's known scope
    (`SCOPE_REFUSED`, ADR-1778) the request can never be served: it is claimed and ended `refused` (`not_found`), so
    it never again takes a place of a pass. Any other failure - also a scope not known yet (`SCOPE_UNKNOWN`) - changes
    nothing more: the claim of the look moved `looked_at`, so the request waits `RECHECK_SECONDS` behind the others."""
    if error.code != SCOPE_REFUSED:
        return error.code
    taken = _take(pool, clock, row)
    return "lost" if taken is None else _scope_end(pool, clock, taken)


def _scope_end(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> str:
    """End a claimed request outside the organization's known scope `refused` (`not_found`), out of the merge queue's
    bookkeeping (ADR-1778); one that may hide a merge waits for the hub's facts instead (`_conclude`)."""
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        out = _update(connection, fresh, "enqueued_at = NULL", ())
        ended = _conclude(connection, cast(tuple[Any, ...], out), "refused", SCOPE_REFUSED, clock())
    return _proven(pool, clock, row, ended)


def _unwritten(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> str:
    """A retried request whose read could not begin (`_retried`, `SCOPE_UNKNOWN`): back to `queued` without an attempt,
    looked at again after `RECHECK_SECONDS` (`_back`, `UNWRITTEN`). A reason that says GitHub did not answer
    (`requests.PASSING_ENDS`) stays, with its longer wait (`_LONGER`): nothing was learned since, and at the third
    attempt the next read ends the request with it (`_exhausted`), where `UNWRITTEN` made it `attempts_exhausted` and
    counted a restart of the hub during an outage against the head. A request a cancel marked after an attempt waits for
    the hub's facts instead, and their proof ends it `merged` (`_proven`)."""
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        reason = str(fresh[REASON]) if fresh[REASON] in requests.PASSING_ENDS else UNWRITTEN
        ended = _back(connection, fresh, Written(UNWRITTEN), clock(), unwritten=reason)
    return _proven(pool, clock, row, ended)


def _taken(
    pool: Pool,
    clock: Callable[[], datetime],
    taken: tuple[Any, ...],
    assessor: Assessor,
    writer: Writer,
    *,
    sha: str | None,
    reason: str | None,
    held: str | None,
) -> str:
    """The rest of a look (`_look`) under the claim it took: merged, out of the queue, or the normal way again."""
    if sha is not None:
        return _merged(pool, clock, taken, sha)
    if reason is not None:
        return _out_of_queue(pool, clock, taken, writer, reason, held=held)
    left = cast(tuple[Any, ...], _left_queue(pool, clock, taken))  # the claim was taken just now in this pass
    return _run(pool, clock, left, assessor, writer)


def _out_of_queue(
    pool: Pool,
    clock: Callable[[], datetime],
    row: tuple[Any, ...],
    writer: Writer,
    reason: str,
    *,
    held: str | None,
) -> str:
    """Settle an enqueued request a check stopped (`reason`), once GitHub no longer holds it in the merge queue
    (`_look`); `FAILED` names what the head is held for (`held`, `_head_held`). Nothing is read at GitHub after the
    writer's answer (KONZEPT E-93). Where the writer took the entry out (`policy.REMOVED`), it was still there, so the
    queue did not merge it, and the request ends as the check that stopped it says (`_settle`); before the follow-up of
    #5291 GitHub was asked once more whether it had merged the head. A release whose facts are missing waits for them
    within `_facts_limit`, as one never enqueued does (`_release_held`), and is assessed and written again once they are
    kept. Where GitHub no longer held it and this call did not take it out (`policy.GONE`), the queue dropped it or
    merged it, and GitHub's read of the pull request may not show that merge yet: whichever check stopped it, also a
    freeze or one that would only put it back, it waits for the hub's facts (`_unsettled_end`), written before anything
    else can fail, unless the hub's row names a later head by then (`_head_moved`), which ends it there at once."""
    try:
        left = writer.dequeue(pinned(row))
    except WriterError as error:
        if error.code == SCOPE_REFUSED:  # outside the organization's known scope: ended, never held (ADR-1778)
            return _scope_end(pool, clock, row)
        left = None
    if left is None:
        return _wait_in_queue(pool, clock, row)  # not known to be out: never settled while GitHub may merge it
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        out = cast(tuple[Any, ...], _update(connection, fresh, "enqueued_at = NULL", ()))
        now = clock()
        if left == policy.GONE:
            reason = _unsettled_end(connection, out, now, MERGE_UNCONFIRMED, begins=True)
        elif (
            reason == release_gate.FACTS_MISSING
            and not out[CANCEL]  # a cancel that came after the look ends it (`_settle`)
            and cast(datetime, out[CREATED]) > now - timedelta(seconds=_facts_limit(connection, out))
        ):
            reason = policy.FACTS_PENDING
            _wait_queued(connection, out, now, reason)
        else:
            sent = reason in MERGED_BY_QUEUE  # the enqueue was sent: GitHub's queue may have merged it (`_hides`)
            reason = _settle(connection, out, reason, now, () if held is None else (held,), sent=sent)
    return _proven(pool, clock, row, reason)


def _retried(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], writer: Writer) -> str | None:
    """A request after an unclear answer or a lost lease: never a second write of a done merge - `merged` when GitHub
    merged it at the pinned head, `failed` once its attempts ran out, None when it may be tried again."""
    try:
        sha = writer.merged_at(pinned(row))
    except WriterError as error:
        if error.code == SCOPE_REFUSED:  # outside the organization's known scope: ended (ADR-1778)
            return _scope_end(pool, clock, row)
        if error.code == SCOPE_UNKNOWN:  # the scope is not known yet: back without an attempt, nothing spent
            return _unwritten(pool, clock, row)
        return _unread(pool, clock, row)  # GitHub does not answer the read (the App cannot see the repository)
    if sha is not None:
        return _merged(pool, clock, row, sha)
    return _exhausted(pool, clock, row) if int(row[ATTEMPTS]) >= MAX_ATTEMPTS else None


def _unread(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...]) -> str:
    """A retried request whose read of GitHub fails (`_retried`): never written blindly, and never held without end -
    the hub's own facts that prove its merge end it `merged` (`_merge_known`); else a cancel stops it, and it waits for
    those facts as every request a cancel stopped after an attempt (`_unsettled_end`: `merged` with them, `cancelled`
    after `CONFIRM_SECONDS`), since its earlier write may have merged - before, the cancel ended it `cancelled` at once
    without looking at the facts the hub had (follow-up of #4452, point 2); after `MAX_ATTEMPTS` it ends `failed`
    (`read_failed`), else it waits, longer with every attempt (`_LONGER`). The cancel is read from the request as it
    stands now (`_fresh`), not from the claim: one that came while the read ran is honoured as well, never put back
    with `read_failed` and its mark, where it waited for a writer for ever. The facts are read under the same lock,
    right before the end they decide: read before it, a proof that came in between was lost with the request's last
    attempt (Review 2 of #5291)."""
    basewait.waits()  # before the read, as in `_unsettled_end`
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        merged, sha = _merge_known(connection, fresh)
        if not (merged and sha is not None):
            return _unread_end(connection, fresh, clock())
    return _merged(pool, clock, row, sha)


def _unread_end(connection: Connection, fresh: tuple[Any, ...], now: datetime) -> str:
    """What becomes of a retried request without an answer of GitHub and without a proof (`_unread`)."""
    if fresh[CANCEL]:
        return _unsettled_end(connection, fresh, now, MERGE_UNCONFIRMED, known=True, begins=True)
    if int(fresh[ATTEMPTS]) >= MAX_ATTEMPTS:
        _end(connection, fresh, "failed", READ_FAILED, now)
        return READ_FAILED
    done = _update(
        connection,
        fresh,
        "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, looked_at = %s,"
        " attempts = least(attempts + 1, 10)",
        (READ_FAILED, now, now),
    )
    requests.audit(connection, cast(tuple[Any, ...], done), "requeued", now=now, actor=None)
    return READ_FAILED


def _with_exception(pool: Pool, clock: Callable[[], datetime], request: Pinned, assessment: Assessment) -> Assessment:
    """The assessment without the checks of a release's head that did not pass and that its admins excepted (ADR-1821
    section 12, `release.exception.excepted`): it passes, or its missing review alone is left to wait for; every other
    one unchanged, without a statement for any other base."""
    if assessment.passes or not release_text.governs(request.repo, request.base):
        return assessment
    with pool.connection() as connection:
        return release_exception.excepted(connection, request, assessment, clock())


def _run(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, writer: Writer) -> str:
    """Carry out one claimed request (or look at one in the merge queue, `_look`); the state it ends in, or why it
    waits or was left."""
    if row[STATE] == "queued":
        return _look(pool, clock, row, assessor, writer)
    if row[REASON] in UNCONFIRMED_WAITING:  # a refusal that may hide a merge: the hub's facts settle it, never a write
        return _confirmed(pool, clock, row)
    request = pinned(row)
    if request.attempts > 0:
        done = _retried(pool, clock, row, writer)
        if done is not None:
            return done
    stopped = _cleared(pool, clock, row, assessor, None)
    if stopped is not None:
        return _proven(pool, clock, row, stopped)
    assessed = assessor.assess(request)
    assessment = _with_exception(pool, clock, request, assessed)
    stopped = _cleared(pool, clock, row, assessor, assessment, assessed=assessed)
    if stopped is not None:
        return _proven(pool, clock, row, stopped)
    stopped = _based(pool, clock, row, assessor)
    return _write(pool, clock, row, assessment, writer) if stopped is None else stopped


def _based(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor) -> str | None:
    """What the base holds back (`basetake.judge`), the last check before the write: None when the merge follows, else
    the reason the request ends or waits with. An ordered merge of the base into the head is committed with the request
    already back in the queue, and only then sent (`_take_base`). A cancel that came after the second check is read
    here, under the row lock and before the base is judged, and settled as `_settle` settles it: `cancelled` without
    an attempt, since nothing was sent, else the wait for the hub's facts (`_unsettled_end`). Before (review of #4997,
    point 2), `_wait_based` put it back to `queued` with its mark, and without a writer no pass ended it. Where the
    merge result is checked (`mergecheck.covers`), that rule decides instead, and nothing is merged into the head."""
    if not basetake.applies(row):
        return None
    found: basetake.Found | None = None
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        now = clock()
        if fresh[CANCEL]:  # the row lock is taken, the audit lock comes last in `_settle` (note 13)
            ended = _settle(connection, fresh, "cancelled", now)
        else:
            found = mergecheck.holds(connection, fresh, now)
            if found is None:
                return None
            ended = found.reason
            if ended in BASE_WAITS or ended == policy.FACTS_PENDING:
                _wait_based(connection, fresh, now, found)
            else:
                ended = _conclude(connection, fresh, "refused", ended, now, told=basetake.named(found))
    if found is None:
        return _proven(pool, clock, row, ended)  # `merged` where the hub's facts prove it (`PROVEN`)
    _told_wait(found.reason)
    if found.waits_for is not None and found.reason == basetake.PLACE:
        _told_long(row, now)
    if found.again is not None:
        _reread(pool, found.again, now)
    if found.call is not None:
        return _take_base(pool, clock, row, assessor, found.call)
    if found.reason in basetake.ENDS or found.reason == basetake.NOT_GREEN:
        basewait.moved()  # it gave its place free (`basetake._end`)
    return _proven(pool, clock, row, ended)


def _told_wait(reason: str) -> None:
    """Tell what brings a request forward that waits for its base with `reason`."""
    if reason == mergecheck.WAIT:
        wake(mergecheck.CHECK_JOB)
    if reason in basetake.WAITS or reason == policy.FACTS_PENDING:
        basewait.waits()


def _told_long(row: tuple[Any, ...], now: datetime) -> None:
    """Log a request that is put behind one more base merge although it was created `basetake.HELD_SECONDS` ago or
    earlier: a wait that never advances shows as a line per place, never per pass (`basetake.left_out`)."""
    waited = now - cast(datetime, row[CREATED])
    if waited >= timedelta(seconds=basetake.HELD_SECONDS):
        minutes = int(waited.total_seconds() // 60)
        LOG.warning(
            "merging.execute repo=%s base=%s pull=%s waits for its place, queued for %d minutes",
            *(row[REPO], row[BASE], row[NUMBER], minutes),
        )


def _reread(pool: Pool, pull: UUID, now: datetime) -> None:
    """Have the facts of a pull request built again (`basetake.reread`) in a transaction of its own, as `_base_moved`:
    the row of a pull request is never locked in the order opposite to the audit lock."""
    with pool.connection() as connection, connection.transaction():
        basetake.reread(connection, pull, now)


BASE_WAITS = basetake.WAITS | {mergecheck.WAIT}
"""The reasons a request goes back to `queued` with for its base (`_based`)."""
SOON = frozenset({policy.FACTS_PENDING, basetake.PLACE, basetake.TAKING})
"""The waits of the base that are due as soon as what they wait for is there; the others are looked at again after
`RECHECK_SECONDS`, `basetake.BUSY` also once the work ended (`_DUE`)."""


def _looked(reason: str, now: datetime) -> datetime:
    """The `looked_at` of a request that goes back to wait for the base with `reason` (`SOON`)."""
    return now - timedelta(seconds=RECHECK_SECONDS - FACTS_RECHECK_SECONDS) if reason in SOON else now


def _goes_on(row: tuple[Any, ...], ended: str) -> bool:
    """Whether the pass takes the next request of the base after this one: it only waits for the base or for the facts
    that say whether its head is behind, so it holds nobody back (`run_pass`)."""
    return ended in BASE_WAITS or (ended == policy.FACTS_PENDING and basetake.applies(row))


def _wait_based(connection: Connection, row: tuple[Any, ...], now: datetime, found: basetake.Found) -> None:
    """Back to `queued` without an attempt for the base: with the row the request waits for (`waits_for`), and the 30
    minutes for the hub's facts of the head begin anew, since these said nothing against it. `base_since` keeps the
    begin of a wait that is bounded (`basetake.HELD_SECONDS`). Audited `requeued` when the reason changes, with the
    head and the base tip for every ordered base merge (`basetake.said`), and with the check it waits for
    (`basetake.named`), also where it waited for facts before. One that waits for a check is due again as `_look_again`
    says, so that is one row per claim."""
    looked = _looked(found.reason, now) if found.check is None else now
    done = _update(
        connection,
        row,
        "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, looked_at = %s,"
        " waits_for = %s, facts_since = %s, base_since = %s",
        (found.reason, now, looked, found.waits_for, now, found.since),
    )
    told = basetake.named(found) if found.call is None else basetake.said(found.call)
    if done is not None and (told is not None or row[REASON] != found.reason):
        requests.audit(connection, done, "requeued", now=now, actor=None, said=told)


def _take_lost(
    pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, call: basetake.Call
) -> str | None:
    """Why an ordered base merge may not be sent now, None once its row is marked used for the send: every check of a
    merge write once more, on the request as it waits now. First the head is assessed anew (the holds, the order of the
    pull requests, the reviews, the checks), then, in one transaction committed before the send, the request still
    waits for exactly this call (`basetake.waiting`), its authority and its pull request hold (`revalidate`), nothing
    changed since that assessment (`_since_assessed`), and last the rule of the base merge itself
    (`basetake.stopped`)."""
    assessment = assessor.assess(pinned(row))
    with asked.after_commit() as marked, pool.connection() as connection, connection.transaction():
        now = clock()
        fresh = basetake.waiting(connection, row[ID], call)
        if fresh is None:
            return basetake.SUPERSEDED
        reason = revalidate(connection, fresh, now, assessor)
        if reason is None and not _passes(assessment, pinned(fresh)):
            reason = policy.FACTS_PENDING if _unjudged(assessment) else _failed(assessment)
        if reason is None:
            reason, _ = _since_assessed(connection, fresh, assessment, now, marked)
        return basetake.stopped(connection, fresh, call, now) if reason is None else reason


def _take_base(
    pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessor: Assessor, call: basetake.Call
) -> str:
    """Send an ordered base merge without a claim, a transaction or a lock, and record its answer (`basetake.settle`).
    The sender calls `check` right before the send, after its token is there, as the writer does before a merge write
    (`_proof`): whatever holds no more raises `ProofLost`, nothing is sent, and the order is taken back
    (`basetake.withdraw`). A sender that fails in any other way than its own answers says nothing: the call may have
    been made. After a refusal of GitHub the facts are built again, kept before the request ends, so a conflict or
    another head GitHub knows of reaches what comes next."""
    sender = cast(basetake.Sender, basetake.SENDER[0])  # `judge` ordered it with one in place

    def check() -> None:
        try:
            lost = _take_lost(pool, clock, row, assessor, call)
        except Exception:  # what is not checked is not sent
            LOG.exception("merging.execute base merge check failed")
            lost = basetake.UNSENT
        if lost is not None:
            raise ProofLost(lost)

    refused: str | None = None
    withdrawn: str | None = None
    try:
        refused = sender(call, check)
    except ProofLost as lost:
        withdrawn = str(lost)
    except Exception:  # never sent again for this head and base tip
        LOG.exception("merging.execute base merge failed")
    if refused not in (None, basetake.UNSENT):
        _reread(pool, call.pull, clock())
    with pool.connection() as connection, connection.transaction():
        now = clock()
        if withdrawn is None:
            ended = basetake.settle(connection, row[ID], call, refused, now)
        else:
            again = _looked(withdrawn, now) if withdrawn in AGAIN_LATER else None
            ended = basetake.withdraw(connection, row[ID], call, withdrawn, now, looked=again)
    if ended != basetake.TAKING:
        basewait.moved()  # the row holds its place no more
    return ended


AGAIN_LATER = frozenset({policy.FACTS_PENDING, basetake.BUSY, basetake.UNSENT})
"""Why a base merge was not sent that the next look does not settle by itself: the request waits for it (`_looked`);
after every other reason the next claim ends the request or judges it anew."""


def _write(
    pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessment: Assessment, writer: Writer
) -> str:
    """The merge write of an assessed request and the record of its answer (`_run`)."""
    # the kept fact of exactly the pinned head decides the permissions of the write (`scoped`, ADR-1759), and what the
    # write rests on is checked again right before every send (`_proof`)
    check = _proof(pool, clock, row, assessment)
    try:
        written = writer.merge(replace(scoped(pool, row), check=check), cast(str, assessment.method))
    except ProofLost as lost:  # that send never went out: settled as `_proof_lost` decides (`_settle`)
        return _proven(pool, clock, row, _proof_lost(pool, clock, row, str(lost)))
    except WriterError:  # its token did not come: nothing sent, or only what GitHub definitely refused (`_back`)
        written = Written(UNWRITTEN)
    return _record(pool, clock, row, written)


def _proof(
    pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], assessment: Assessment
) -> Callable[[], None]:
    """The check of what a write rests on, which the writer calls right before every send of the merge write
    (`Pinned.check`, follow-up of #4526, point S4): the conditions on rules documents, of every write (`_rules`,
    ADR-4767), for a merge the hub asked for by itself that no link of the pull request is set `off` (`_opted_out`,
    Review 2 of #4723: the setting may come while the writer fetches its token or renews it after a `401`), and, as
    `_since_assessed` asks them (`_moved_since`), a merge owner's exemption the assessment lifted
    (`owners.holds`, with the age of the newest kept read of the default branch, `heads.expire`), the word that lets
    Review 2 follow the merge, so a release taken back or a setting of `both` before the send stops it, and the kept
    facts it judged (`_facts_moved`, #4601: a push of the base may arrive while the writer fetches its token) in a
    transaction of its own, committed before the send, so no lock and no transaction is held across the network call and
    GitHub is not read (E-93); `ProofLost` with the reason when one of them holds no more. A change after the send
    leaves the merge as it is. That transaction locks the request of this claim first (`_fresh`, as `_cleared_now`
    does), then asks (`_send_lost`), and where all of it holds keeps the time of this send last (`_WRITTEN`, for
    `_head_moved`): whatever it waits for, a connection or the request's row, it waits for before it asks (follow-up of
    #5402). A claim that no longer runs the request sends nothing (`lost`)."""

    def check() -> None:
        with asked.after_commit() as marked, pool.connection() as connection, connection.transaction():
            fresh = _fresh(connection, row)
            lost = "lost" if fresh is None else _send_lost(connection, fresh, assessment, clock(), marked)
            if lost is None:
                connection.execute(_WRITTEN, (clock(), row[ID], row[CLAIM]))
        if lost is not None:
            raise ProofLost(lost)

    return check


def _send_lost(
    connection: Connection, fresh: tuple[Any, ...], assessment: Assessment, now: datetime, marked: list[UUID]
) -> str | None:
    """What stops the send of an assessed write of the locked request `fresh` now (`_proof`), None when nothing does:
    what refuses it (`_rules`, `_opted_out`) before what only moved (`_moved_since`), as `_proof_lost` settles it."""
    lost = _rules(connection, fresh, now)
    if lost is None and _opted_out(connection, fresh):
        lost = OPT_OUT
    return _moved_since(connection, fresh, assessment, now, marked) if lost is None else lost


def _proof_lost(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], reason: str) -> str:
    """Settle a request whose check right before the send failed (`_proof`), as `_cleared` does: back to `queued`
    without an attempt, for `RECHECKED` also without what it rested on (`_settle`), for facts that moved to wait for
    the next build of them (`_facts_gone`); refused for a link set `off` (`OPT_OUT`), and refused `FAILED` with the
    condition on rules documents that holds it (`rulesrelease.HELD`)."""
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        if reason in rulesrelease.HELD:
            return _settle(connection, fresh, FAILED, clock(), (reason,))
        return _settle(connection, fresh, reason, clock())


def _record(pool: Pool, clock: Callable[[], datetime], row: tuple[Any, ...], written: Written) -> str:
    """Record the writer's answer: `merged`; a refusal with no read of GitHub (module docstring, "One write"): at once
    where it cannot hide a merge - `refused` (`github_refused`, or `policy.WORKFLOWS_REFUSED` when the permission
    `workflows` is missing) -, else by the hub's own facts alone, `merged` or `failed` (`_conclude`); back to `queued`
    after an unclear one (one more attempt: `_retried`) and after an enqueue (`ENQUEUED`, none). Every audit row of a
    refusal of GitHub keeps its status and class (`said`); the decision is the same without them."""
    if written.outcome == "merged" and written.merge_sha is not None:
        return _merged(pool, clock, row, written.merge_sha)
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        told = said(written)
        if written.outcome != "refused":  # after a cancel an unclear answer waits for the facts (`_back`)
            ended = _back(connection, fresh, written, clock())
        else:
            # ADR-1778: outside the known scope; ADR-1759: the permission `workflows` is missing, named as such
            out_of_scope = written.code == SCOPE_REFUSED
            reason = SCOPE_REFUSED if out_of_scope else _refusal_reason(written)
            ended = _refused(
                connection, fresh, reason, clock(), released=not out_of_scope, code=written.code, told=told
            )
    return _proven(pool, clock, row, ended, told=told)  # a merge the hub's facts prove ends `merged`, never cancelled


def _refusal_reason(written: Written) -> str:
    """The reason a refusal of the writer is recorded with (`_record`): `policy.WORKFLOWS_REFUSED` when the permission
    `workflows` is missing, named as such (ADR-1759), else `github_refused`."""
    return policy.WORKFLOWS_REFUSED if written.code == policy.WORKFLOWS_REFUSED else "github_refused"


def _refused(
    connection: Connection,
    fresh: tuple[Any, ...],
    reason: str,
    now: datetime,
    *,
    released: bool,
    code: str | None = None,
    told: dict[str, int | str] | None = None,
) -> str:
    """End the claimed request `refused` with `reason` (`_conclude`, with the writer's `code` and what GitHub said,
    `told`); a release whose GitHub approval never came (`released`, its origin) with that failure first."""
    missing = release_review.of_merge(connection, fresh[ID]).failure if released and _released(fresh) else None
    if missing is not None:  # the GitHub approval of the release never came
        return _conclude(connection, fresh, "refused", missing, now, reasons=(missing, reason), code=code, told=told)
    return _conclude(connection, fresh, "refused", reason, now, code=code, told=told)


def _released(row: tuple[Any, ...]) -> bool:
    return bool(row[ORIGIN] == release_text.ORIGIN)


def _hides(row: tuple[Any, ...], code: str | None = None, *, sent: bool = False) -> bool:
    """Whether a refusal of the request may hide a merge (module docstring, "One write"): an earlier write of it may
    still have merged (an attempt before, `attempts`: an unclear answer, a lease that ran out, an enqueue GitHub
    dropped), it waits for the hub's facts already (`UNCONFIRMED_WAITING`, also after `_out_of_queue`), the answer to
    the enqueue it just sent was unclear and the writer's read no longer found the entry (`UNSETTLED_CODES`), or its
    enqueue was sent and the check that stopped it is one GitHub's merge of that entry causes itself (`sent`,
    `MERGED_BY_QUEUE`). The first write's definite refusal, and a refusal before any write, hide none."""
    return sent or int(row[ATTEMPTS]) > 0 or row[REASON] in UNCONFIRMED_WAITING or code in UNSETTLED_CODES


def _conclude(
    connection: Connection,
    fresh: tuple[Any, ...],
    state: str,
    reason: str,
    now: datetime,
    *,
    reasons: tuple[str, ...] = (),
    code: str | None = None,
    told: dict[str, int | str] | None = None,
    sent: bool = False,
) -> str:
    """The one place that ends a claimed request other than `merged` (the table of ADR-1660 section 4): a refusal that
    may hide a merge (`_hides`, `sent` as there) - of a check right before the write, of the scope, of the release's
    review or of GitHub - is never recorded, it is settled by the hub's facts alone (`_unsettled_end`); every other end
    as asked. What it came to: `reason`, or what `_unsettled_end` made of it. Its audit row keeps what GitHub said
    (`told`, `said`)."""
    if state == "refused" and _hides(fresh, code, sent=sent):
        waiting = fresh[REASON] if fresh[REASON] in UNCONFIRMED_WAITING else UNCONFIRMED.get(reason, MERGE_UNCONFIRMED)
        return _unsettled_end(connection, fresh, now, cast(str, waiting), told=told)
    _end(connection, fresh, state, reason, now, reasons=reasons, told=told)
    return reason


def _unsettled_end(
    connection: Connection,
    fresh: tuple[Any, ...],
    now: datetime,
    waiting: str,
    *,
    told: dict[str, int | str] | None = None,
    known: bool = False,
    begins: bool = False,
) -> str:
    """Settle a claimed request that may hide a merge without a read or a write at GitHub. First the hub's facts
    (`_merge_known`; skipped where the caller read them in this transaction, `known`): where they show the merge with
    its commit, the claim keeps the request running and its wait begins (`PROVEN_SETS`: `waiting`, `unconfirmed_at`),
    `PROVEN`, which the caller ends `merged` outside its transaction (`_proven`) - never cancelled or put back, where a
    cancel would end it at once (Review 2 of #4418 at fb803c50, finding 1). Facts gone before that and a lease that runs
    out meanwhile (`_EXPIRED` keeps a waiting reason) leave it waiting, never read or written at GitHub again (Review 1
    of #4428). Else, where the hub's row names a later head, the doubt is over (`_head_moved`): it ends at once,
    `cancelled` on a cancel, else `refused` with `stale_head`, so it holds no request of the new head back (`duplicate`;
    follow-up of #5209). Else, once `CONFIRM_SECONDS` passed since its wait began (`_waited_out`), whatever the facts
    show: `cancelled` on a cancel, else `failed` with `MERGE_UNCONFIRMED`, never `refused` (Review 1 of #4332 at
    c75779de);
    else it waits `queued` with `waiting` (`_wait_unconfirmed`, audited `requeued` when the wait `begins` now or its
    reason changes), also on a cancel, which never ends it before the limit, since the facts of a merge GitHub made may
    arrive late (Review 1 of #4445). Its audit row keeps what GitHub said, when it refused just now (`told`)."""
    if not known and _proven_now(connection, fresh, now, waiting):
        return PROVEN
    moved = _head_moved(connection, fresh)
    if moved or _waited_out(connection, fresh, now):
        if fresh[CANCEL]:
            _end(connection, fresh, "cancelled", "cancelled", now, told=told)
            return "cancelled"
        if moved:
            _end(connection, fresh, "refused", "stale_head", now, told=told)
            return "stale_head"
        _end(connection, fresh, "failed", MERGE_UNCONFIRMED, now, told=told)
        return MERGE_UNCONFIRMED
    return _wait_unconfirmed(connection, fresh, waiting, now, told=told, begins=begins)


def _proven_now(connection: Connection, fresh: tuple[Any, ...], now: datetime, waiting: str) -> bool:
    """Whether the hub's facts prove the merge of the locked request now (`_merge_known`); then the claim keeps it
    running with `waiting` (`PROVEN_SETS`), and its caller answers `PROVEN` (`_proven`). The wait is told before the
    read, so a proof this read does not see begins the next pass by its event (KONZEPT E-105; Review 2 of #5251)."""
    basewait.waits()
    merged, sha = _merge_known(connection, fresh)
    if not (merged and sha is not None):
        return False
    _update(connection, fresh, PROVEN_SETS, (waiting, now))
    return True


def _wait_unconfirmed(
    connection: Connection,
    fresh: tuple[Any, ...],
    waiting: str,
    now: datetime,
    *,
    told: dict[str, int | str] | None = None,
    begins: bool = False,
) -> str:
    """Back to `queued` with `waiting` (`UNCONFIRMED`), no attempt, looked at again in the executor's passes, as
    `_wait_queued` puts it back; its wait begins now unless it began before (`unconfirmed_at`, kept). Audited
    `requeued` when its reason changes, or when its wait `begins` with this return (after `PROVEN`, whose reason is
    written already). Its caller told the wait before it read the facts (`basewait.waits`)."""
    looked = now - timedelta(seconds=RECHECK_SECONDS - FACTS_RECHECK_SECONDS)
    done = _update(connection, fresh, WAIT_SETS, (waiting, now, looked, now))
    if done is not None and (begins or fresh[REASON] != waiting):
        requests.audit(connection, done, "requeued", now=now, actor=None, said=told)
    return waiting


def _confirmed(
    pool: Pool,
    clock: Callable[[], datetime],
    row: tuple[Any, ...],
    *,
    told: dict[str, int | str] | None = None,
    begins: bool = False,
) -> str:
    """Settle a claimed request that waits after a refusal that may hide a merge (`UNCONFIRMED`) by the hub's facts
    alone, never by a read or a write at GitHub: `merged` with the commit the mirror names, else `_unsettled_end` -
    after `CONFIRM_SECONDS` since its wait began `cancelled` on a cancel, else `failed` (`MERGE_UNCONFIRMED`), and
    otherwise it waits on, also when facts that showed the merge at the claim are gone at this read (Review 2 of #4332
    at ac68ad7f, finding 3): an open row may have been read before the merge, since the hub keeps the time it wrote the
    facts, not the time GitHub was asked. A merge the facts show later is not lost: the reader keeps the pull request
    merged, and auto-merge, which counts the end as unclear against the head (`automerge.store._against_head`), orders
    nothing for it any more (its condition `closed`). After `PROVEN` (`_proven`) its wait `begins` here where the facts
    are gone: audited `requeued` with what GitHub said (`told`)."""
    with pool.connection() as connection, connection.transaction():
        fresh = _fresh(connection, row)
        if fresh is None:
            return "lost"
        basewait.waits()  # before the read, as in `_unsettled_end`
        merged, sha = _merge_known(connection, fresh)
        if not (merged and sha is not None):
            waiting = cast(str, fresh[REASON])
            return _unsettled_end(connection, fresh, clock(), waiting, told=told, known=True, begins=begins)
    return _merged(pool, clock, row, sha, told=told)


def _proven(
    pool: Pool,
    clock: Callable[[], datetime],
    row: tuple[Any, ...],
    ended: str,
    *,
    told: dict[str, int | str] | None = None,
) -> str:
    """What a settled claim came to (`_conclude`), after its transaction: where `_unsettled_end` found the merge proven
    by the hub's facts (`PROVEN`), the claim still holds the request with its waiting reason, and `_confirmed` ends it
    `merged` with the commit the mirror names (`_merged`, which also makes the base's other judgements old,
    `_base_moved`) - or, where the facts are gone by then, lets its wait begin with what GitHub said (`told`); else
    `ended`."""
    return _confirmed(pool, clock, row, told=told, begins=True) if ended == PROVEN else ended


def _back(
    connection: Connection, fresh: tuple[Any, ...], written: Written, now: datetime, *, unwritten: str = UNWRITTEN
) -> str:
    """Back to `queued` after a write that merged nothing yet (`_record`): enqueued - also an enqueue GitHub may have
    taken (`code` `unclear`), looked at again -, not begun (`UNWRITTEN`, no attempt, with the reason `unwritten`, which
    a read that could not begin keeps, `_unwritten`) or unclear (one more attempt). An
    unclear answer to a request a cancel marked while it ran is no retry: its write may have merged, so it counts the
    attempt and waits for the hub's facts as a cancel after an attempt makes it (`_unsettled_end`; follow-up of #4452,
    point 2) - `PROVEN` where they prove the merge, which the caller ends `merged` (`_proven`). So does a retry a
    cancel marked whose writer could not begin (`UNWRITTEN`, also `SCOPE_UNKNOWN` of its read, `_unwritten`): before, it
    went back without looking at the cancel, and the next claim read GitHub before the cancel again, so a scope that
    stayed unknown held it open for ever (follow-up of #4452, point 4 of the second analysis). A first write a cancel
    marked whose writer could not begin ends `cancelled`: no attempt before, and this claim sent nothing, or only what
    GitHub definitely refused (`_settle`), so no write of it can have merged; before the follow-up of #4907 (point 2) it
    went back as `writer_unavailable` with its mark, and without a writer it never ended."""
    if written.outcome == UNWRITTEN and fresh[CANCEL]:
        if int(fresh[ATTEMPTS]) > 0:
            return _unsettled_end(connection, fresh, now, MERGE_UNCONFIRMED, begins=True)
        _end(connection, fresh, "cancelled", "cancelled", now)
        return "cancelled"
    if written.outcome == ENQUEUED:
        done = _update(
            connection,
            fresh,
            "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s,"
            " enqueued_at = %s, looked_at = %s",
            (ENQUEUED, now, now, now),
        )
        # an enqueue GitHub refused after it was sent (`code` `unclear`) keeps its status and class (`said`)
        requests.audit(connection, cast(tuple[Any, ...], done), "requeued", now=now, actor=None, said=said(written))
        return ENQUEUED
    if written.outcome == UNWRITTEN:  # back after `RECHECK_SECONDS` (`_DUE`), so a writer that keeps failing loops not
        done = _update(
            connection,
            fresh,
            "state = 'queued', reason = %s, lease_until = NULL, claim_id = NULL, updated_at = %s, looked_at = %s",
            (unwritten, now, now),
        )
        requests.audit(connection, cast(tuple[Any, ...], done), "requeued", now=now, actor=None)
        return unwritten
    return _unclear(connection, fresh, written, now)


def _unclear(connection: Connection, fresh: tuple[Any, ...], written: Written, now: datetime) -> str:
    """A write without a clear answer (`_back`): one more attempt, and the write may have merged. Its merge may have
    become known while the writer waited for that answer, when no wait was told and its event began no pass: so the
    hub's facts are read under this claim, after the wait is told (`_proven_now`), and a later event begins the next
    pass, which ends the request (`_settle_tried`; follow-up of #5402). Without the proof a request a cancel marked
    while it ran waits for the facts (`_unsettled_end`), every other one for its retry."""
    proven = _proven_now(connection, fresh, now, MERGE_UNCONFIRMED)
    if proven or fresh[CANCEL]:
        counted = cast(tuple[Any, ...], _update(connection, fresh, "attempts = least(attempts + 1, 10)", ()))
        if proven:
            return PROVEN
        return _unsettled_end(connection, counted, now, MERGE_UNCONFIRMED, told=said(written), known=True)
    # e.g. a server error or GitHub's moved base: due again only after its wait (`_LONGER`), counted from this look
    looked = cast(tuple[Any, ...], _update(connection, fresh, "looked_at = %s", (now,)))
    _requeue(connection, looked, UNCLEAR, now, attempt=True, told=said(written))
    return UNCLEAR


def _expire(pool: Pool, clock: Callable[[], datetime]) -> int:
    """Return the running requests whose lease ran out to the queue (`_EXPIRED`), each audited `lease_expired`; how
    many."""
    moved = 0
    with pool.connection() as connection, connection.transaction():
        now = clock()
        for expired in connection.execute(_EXPIRED, {"now": now}).fetchall():
            requests.audit(connection, expired, "lease_expired", now=now, actor=None)
            moved += 1
    if moved:
        basewait.waits()  # one of them may wait for the hub's facts now (`_STOPS`)
    return moved


def _settle_waiting(pool: Pool, clock: Callable[[], datetime]) -> int:
    """Settle the requests that wait for the hub's facts after a refusal that may hide a merge (`WAITING`), a cancel
    marked or not, of every organization, also a frozen one and without an available writer (Review 1 of #4445; Review
    2 of #4445 at 3f45d4e5): each is claimed only once its facts show the merge or `CONFIRM_SECONDS` passed
    (`_unconfirmed_waits`), and `_confirmed` ends it `merged`, `cancelled` or `failed` by the hub's own rows alone - no
    assessor, no writer, no read or write at GitHub. So such a request never waits for ever behind a freeze or a missing
    writer, holding its pull request against a new request (`duplicate`). Its statements read the partial index
    `merge_request_waiting` alone (`_WAITING_BASES`, `_OLDEST_WAITING`). Where an event that may have brought the facts
    began the pass (`basewait.news`: the reader's row, the mirror's merge commit, a new head), each of them looked at
    before this pass is due, also a moment ago (KONZEPT E-105); so it is in the first pass of a process, whatever event
    the one before it lost, and `news` tells the wait before the bases are read, so a proof that comes during that read
    begins the next pass (follow-up of #5402). Else one is due `FACTS_RECHECK_SECONDS` after its last look, which finds
    the end of a wait. A base is claimed again until none of its requests can be
    settled, at most `PENDING_PER_BASE` + 1 times; where a pass stopped at that bound or at `BASES_PER_PASS`, and it
    settled some, the next pass begins at once (follow-up of #5251; before, one request per base and pass). The number
    of requests it carried to a new state."""
    began = clock()
    wait = RECHECK_SECONDS - FACTS_RECHECK_SECONDS if basewait.news() else RECHECK_SECONDS
    recheck = began - timedelta(seconds=wait)  # a look of this pass is never before it (`_claim`, `_wait_unconfirmed`)
    with pool.connection() as connection:
        bases = connection.execute(_WAITING_BASES, {"limit": BASES_PER_PASS, "recheck": recheck}).fetchall()
    moved, more = 0, len(bases) == BASES_PER_PASS
    for org, repo, base in bases:
        for _ in range(PENDING_PER_BASE + 1):
            claimed = _claim(pool, clock(), org, repo, base, waiting=True, recheck=recheck)
            if claimed is None:
                break
            try:
                _confirmed(pool, clock, claimed)
            except Exception:  # one request's failure never stops the pass; `_EXPIRED` keeps its waiting reason
                LOG.exception("merging.execute waiting request failed")
            requests.note_ended(pool, claimed[ID])
            moved += 1
        else:
            more = True
    if more and moved:  # each such pass settles at least one, so they end
        basewait.moved()
    return moved


def _settle_tried(pool: Pool, clock: Callable[[], datetime]) -> int:
    """End `merged` the queued requests with an attempt whose merge the hub's own facts prove at their pinned head
    (`_TRIED_PROVEN`), of every organization, also a frozen one and without an available writer: a lease taken back
    after its worker stopped (`lease_expired`), an unclear answer or a failed read may hide a merge GitHub made, and
    such a request never waits for a writer for ever once the facts prove it (follow-up of #4452, point 2). Each is
    claimed under its base's lock as every claim is (`_lock_base`, `_running`) and ended with the commit the mirror
    names (`_merged`); no read or write at GitHub. Without the proof nothing changes here: with a writer the next claim
    reads GitHub's answer first (`_retried`), without one it waits as every ordinary request does, and an event that may
    bring the proof begins the next pass (`_ANY_TRIED`, Review 2 of #5291). How many ended."""
    with pool.connection() as connection:
        ids = _tried_window(connection)
        if ids:
            basewait.waits()  # before the read, as in `_unsettled_end`
        found = connection.execute(_TRIED_PROVEN, {"ids": ids, "limit": BASES_PER_PASS}).fetchall() if ids else []
    moved = 0
    for ident, org, repo, base, sha in found:
        with pool.connection() as connection, connection.transaction():
            if not _lock_base(connection, org, repo, base):
                continue
            row = connection.execute(_TRIED_ONE, (ident,)).fetchone()
            if row is None:
                continue
            merged, known = _merge_known(connection, row)
            if not (merged and known == sha):
                continue
            claimed = _running(connection, row, clock())
        try:
            ended = _merged(pool, clock, claimed, str(sha))
        except Exception:  # one request's failure never stops the pass; its lease returns it to the queue
            LOG.exception("merging.execute proven request failed")
            continue
        requests.note_ended(pool, claimed[ID])
        moved += ended == "merged"  # a claim fenced meanwhile (`lost`) or a failure carried nothing to a new state
    return moved


def _settle_overdue(pool: Pool, clock: Callable[[], datetime], orgs: frozenset[str] | None) -> int:
    """End the requests whose wait for the base lasted `basetake.HELD_SECONDS` and that no pass claims, since their
    organization is frozen or the writer cannot write for it now (`orgs`, `basetake.OVERDUE`): such a wait is bounded
    whatever holds the merges. Each is judged once more under its base's lock (`basetake.OVERDUE_NOW`): one whose wait
    is over by then stays queued. Else it is claimed, gives its place free and ends with the reason found there as a
    claim of the normal way would end it (`_conclude`), by the hub's own rows alone: no assessor, no read or write at
    GitHub. Without a statement while no request waits, for the base or for the hub's facts (`_ANY_WAITING`,
    `_ANY_TRIED`), but for a few passes of a new process (`basewait.asks`). How many ended."""
    if not basewait.asks():
        return 0
    with pool.connection() as connection:
        waiting = bool(cast(tuple[bool], connection.execute(basetake.ANY_WAIT).fetchone())[0])
        facts = any(cast(tuple[bool], connection.execute(asked).fetchone())[0] for asked in (_ANY_WAITING, _ANY_TRIED))
    basewait.learn(waiting or facts)
    if not waiting:
        return 0
    keys = {
        "orgs": None if orgs is None else sorted(orgs),
        "since": clock() - timedelta(seconds=basetake.HELD_SECONDS),
        "limit": BASES_PER_PASS,
    }
    with pool.connection() as connection:
        found = connection.execute(basetake.OVERDUE, keys).fetchall()
    moved = 0
    for ident, org, repo, base, *_ in found:
        try:
            with pool.connection() as connection, connection.transaction():
                if not _lock_base(connection, org, repo, base):
                    continue
                row = connection.execute(basetake.STILL, (ident,)).fetchone()
                still = connection.execute(basetake.OVERDUE_NOW, {**keys, "request": ident}).fetchone()
                if row is None or still is None:
                    continue
                now, pull, reason = clock(), still[5], still[6]
                basetake.free(connection, pull, now)
                claimed = _running(connection, row, now)
                ended = _conclude(connection, claimed, "refused", str(reason), now)
            try:
                _proven(pool, clock, claimed, ended)
            finally:  # its end is committed, whatever the proof says
                requests.note_ended(pool, claimed[ID])
        except Exception:  # one request's failure never stops the pass; what was not committed waits as before
            LOG.exception("merging.execute overdue request failed")
            continue
        moved += 1
    if moved:
        basewait.moved()  # the places they held are free
    return moved


def run_pass(
    pool: Pool,
    clock: Callable[[], datetime],
    *,
    assessor: Assessor | None = None,
    writer: Writer | None = None,
) -> int:
    """One pass of the executor (module docstring); the number of requests it carried to a new state. First it returns
    every request whose lease ran out (`_EXPIRED`), settles those that wait for the hub's facts (`_settle_waiting`),
    which no write reaches, ends `merged` those with an attempt whose merge the facts prove (`_settle_tried`), and ends
    the waits for the base that ran out where no claim does (`_settle_overdue`), all also without a writer. Else,
    without an available writer, it claims nothing and changes nothing more: every other queued request waits as it is
    (ADR-1660 section 7)."""
    found_assessor = policy.current() if assessor is None else assessor
    found_writer = policy.writer() if writer is None else writer
    moved = _expire(pool, clock) + _settle_waiting(pool, clock) + _settle_tried(pool, clock)
    orgs: frozenset[str] | None = frozenset()  # from memory: the organizations it can write for now
    if found_writer.available():
        orgs = policy.writable_orgs(found_writer)
    moved += _settle_overdue(pool, clock, orgs)
    if orgs is not None and not orgs:
        return moved
    with pool.connection() as connection:
        params = {
            "limit": BASES_PER_PASS,
            "recheck": clock() - timedelta(seconds=RECHECK_SECONDS),
            "orgs": None if orgs is None else sorted(orgs),
        }
        bases = connection.execute(_BASES, params).fetchall()
    for org, repo, base in bases:
        for _ in range(PENDING_PER_BASE + 1):  # a request that only waits for the base is followed by the next one
            claimed = _claim(pool, clock(), org, repo, base)
            if claimed is None:
                break
            moved += 1
            try:
                ended = _run(pool, clock, claimed, found_assessor, found_writer)
            except Exception:  # one request's failure never stops the pass; its lease returns it to the queue
                LOG.exception("merging.execute request failed")
                break
            finally:  # every claimed request, also one whose run failed after its end was committed
                requests.note_ended(pool, claimed[ID])
            if not _goes_on(claimed, ended):
                if ended == "merged":
                    mergecheck.merged(pool, claimed)
                break
    return moved
