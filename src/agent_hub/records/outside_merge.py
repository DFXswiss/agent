"""The hub's merge of the pull requests outside the core repositories (docs/platform/pull-request-records.md, "The hub
acts outside the core repositories"; migration `20261224121328_pull_record_pull_merge`), behind the switch
`pull_records_outside_hub` (`outside_read.acting`) and only while the merge executor runs (`merge_executor`,
`merge_inputs.enabled`).

This module adds no condition of its own: the rule and the conditions of the core repositories decide such a merge, and
the one merge executor carries it out.

1. **The facts** (`build_due`, at the end of each pass of the reader `pulls.read`, after `outside_read.read_due`): a row
   whose last read names it open, no draft, its checks `success` - or none, where GitHub can show none
   (`outside_ci.STANDS`) - and GitHub able to merge its head, with no open merge
   blocker and a Review 1 and a Review 2 record of its head without one (`BUILD_DUE`, one range of
   `pull_record_pull_merge_finished`), gets the facts of auto-merge of its head from the builder of the core
   repositories (`hubfacts.build` with `merge_inputs.with_inputs`, rows H-14 to H-56 and note 16 of
   docs/platform/github-request-inventory/hub.md) over the reader's client of the outside read, which shares the
   reader's rate guard. At most `PER_PASS` rows per pass and
   `HOUR_MAX` in any hour are built (`BUILDS`), a row never built first, then the oldest build; a row the installation
   no longer reaches or the organization lists is kept `out_of_scope` without a call and spends none of the budget. The
   build, or why there is none, is kept on the row (`KEEP`), and it is built again once the row changed after it or the
   build is older than `hubfacts.MAX_AGE_S` - for its age only while it is not held for good (`HELD_FOR_GOOD`, or a
   request of its head lives, `LIVE`; the review findings of #2558). The transaction that keeps a build also holds it
   with the reason of step 3 (`_judge`), so the status of a resting task (`agent_hub.attention.pulls`) does not lose the
   reason between two builds; a head whose request ended without the merge is held `held:asked` once nothing else is
   open.
2. **The assessment** (`judged`): the kept build becomes `conditions.Facts` as for a core pull request
   (`hubfacts.facts_of`), with Review 1 and Review 2 from the review records of the row's head (`clean` without a merge
   blocker, `defects` with one, `missing` without a record), and the guard counted as the gate's (`guard_source`
   `approval`) where the head has no guard status at all and the repository has no A38 guard - the hub's read found no
   trusted `.github/pr-guard.json` on its default branch (`guard_file` false) -, since there the records stand in for
   the comments a guard would count; a repository with the file waits for its guard's status as a core pull request
   does. The wait for a person (`agent_hub.personwaits`) and an earlier pull request that is still open
   (`agent_hub.automerge.holds`) are those of the hub's rows now. In a repository without the A38 guard the build found
   no file (`config` `{}`), so the profile of the trusted state would be `undeclared` or `main_direct` and no head a
   `feature`: there the assessment takes the profile the records stand in for (`stand_in`, `assess.Inputs.profile`,
   #2687), whose stage of a feature branch is `feature`, and the rules of auto-merge admit only an allowed base
   (`develop` without the file). A file that exists but does not read or judge, and a read that does not name
   `guard_file` false, keep the profile of the trusted state, so the head waits (fail closed). `assess.assess` judges it
   with `conditions()` - the hub's merge of every finished pull request (`Conditions.self_merge`, switch
   `hub_self_merge`) - and with the merge blockers of the head's records; `engine.passes` and `engine.failing` read the
   verdict as for a core pull request. A head without any check run or status fails the rule `checks` and is named
   `no_checks` (`NO_CHECKS`): nothing is green without a check, so the hub asks for its merge only once checks of
   it passed, and until then only a person merges it. Only where GitHub says that it can show none for the head
   (`agent_hub.records.outside_ci`: Actions is off, or no workflow runs for the pull request) do the two clean review
   records of exactly that head stand in for the checks (`_stands`; ADR-695, addendum of 2027-01-02), and where Actions
   is off for the guard as well, which is a workflow. That verdict is the build's own (`_with_ci`): each build of such
   a head asks GitHub anew and keeps the answer among its facts, so it is never older than the build, and one that did
   not read holds the head. The records replace nothing else: where the build's lists may lack an entry, name a check,
   or a required workflow is open, red or did not read, the verdict of the build on the checks stays.
   Such a draft has nobody who lifts it, since its session waits for checks: the hub marks it ready, or
   holds it with the reason (`_lift`). Where GitHub did not say it, the head waits and is named `ci_unread`
   (`outside_ready.CI_UNREAD`). Any other head whose read
   names no check gets no build, so the read itself holds it with that reason once nothing else is missing, and takes
   the hold back when a check appears (`unchecked`, `UNCHECKED`). Where a review record is what was missing, the job
   `records.outside_follow`, which every record wakes after its commit, holds it right then, and ends the hold after a
   record with a merge blocker or a start of the light checks (`finished_later`). A check GitHub's webhook names at such
   a head ends it at once as well (`outside_checks`, `appeared`).
3. **The request** (`run_pass`, the job `records.outside_merge` every `INTERVAL_SECONDS`): a row with a build of its
   current head that was not asked yet (`CANDIDATES`, one range of `pull_record_pull_merge_ready`) is held by its
   primary key without waiting (`HELD`); when the installation still reaches its repository, the organization does not
   list it, its base is no release base (`released`: `main`, `master`, `staging` and `merging.is_release`, which
   `requests.enqueue_automatic` refuses as well; it keeps `release_base` only once no rule a person waits for is open,
   `open_to_a_person`), the
   hub's newest read names the build's base (`base_refusal`: a pull request retargeted after its build, also to a
   release base, is held `base_moved` or `release_base`), the assessment passes and no link of the pull request is set
   `off` (`requests.OUTSIDE_OFF`; else `opt_out`, `OPT_OUT`, a hold that ends with the last such `off`: in the
   transaction of the setting that takes it back, else right after the change by the job `records.outside_follow`,
   both with `requests.RELEASE` and announced to the open page, never with a build of the hour's budget; that of a
   head asked before turns into `held:asked`), the merge executor is asked once per
   head (`requests.enqueue_automatic`, origin `requests.OUTSIDE`, `ASKED`); else the row keeps why (`HOLD`,
   `held:<reason>`, `named`) until its next build. The first page of the pull request's records shows that hold and who
   can merge it (`merger`: the first open condition does not say that, so the base, an earlier ask and every condition
   of the build do), and it is audited `pr.merge_held` with the same: once while a rebuild finds the same hold of the
   head again (`_judge`, against the hold the row has when the build is kept, `PREVIOUS`), and at most once per build
   for one the job itself meets (`_ask`). A pull request whose queue another work holds (the executor, a person's
   cancel) is asked again by the next pass (`BUSY`): the ask waits 20 ms at most and keeps nothing. While a build of its
   head waits without a hold, the read counts the row busy (`outside_read._BUSY`), so a retarget is read within a
   minute.
4. **The executor** claims, revalidates and writes the request as any other: its pull request's facts are the row
   (`requests.OUTSIDE_PULL`, whose base is the build's only while the hub's newest read names the same base, so a
   retarget after the request is refused `base_mismatch` on revalidation), its assessment is `assessed` (the executor's
   assessor routes the origin here, after the
   workgroup's kept criteria), and the writer of the shared provider admits such a repository only while the switch is
   on (`access`). A request into `main` of `dfxswiss/agent` is refused by `requests._insert` in any case.

**Whose pull request** (the owner's decision of 2026-12-26, `agent_hub.automerge.admins`): the hub asks for the merge
only of a pull request an admin's task created (`admins.OUTSIDE`); every other one is kept `held:not_admin` for a
person, since no merge order reaches outside the core repositories. Such a pull request leaves draft by the Ready
check H3e on a session's request (`agent_hub.records.outside_ready`), and by the hub's own decision only where GitHub
can show no check for its head (`_lift`, under the same check). A pull request of
a person whose pull requests the hub merges at once (the owner's decision of 2026-12-28, `owners.OUTSIDE`, fact
`from_owner`) is no longer held for a protected path or as `not_admin`; a fork still is (`LEFT_TO_A_PERSON`, decision D3
of ADR-695).

Until #2550 is on the base branch, `conditions()` finds neither `agent_hub.automerge.selfmerge` nor
`Conditions.self_merge` and answers the conditions without it (`SELF_MERGE`); the to-do of #2558 replaces that with the
direct call once #2550 is merged.

Statements (none while GitHub is called; ADR-1191): `UNCHECKED` per read of a row, with `HELD`, `BARE`, `ROW`
and `HOLD` only where it holds the row, and with `HELD` and `CHECKED` only where it ends that hold;
and `OWN_BRANCH_HELD` where it does neither, with `HELD`, itself again, `ROW` and `JUDGED` for a row it finds, which the
job `records.outside_follow` sends for a row that was locked then;
`FINISHED_LATER` per 20 rows and pass of the job `records.outside_follow`, with those of a new hold or `CHECKED` per row
it finds, and `HELD`, `APPEARED`, `UNCHECKED` and `CHECKED`, or `CHECK_TOLD`, per row a delivery named a check of;
`UNCHECKED`, `outside_ready.HELD`, `ROW` and `outside.LISTED` per draft `_lift` judges, twice where it changes
something, with `outside_ready.MARK`, `outside_ready.DUE_NOW`, `CHECKED` or those of a new hold;
`BUILD_DUE` per pass of the reader, `PREVIOUS` and `KEEP` per row and, for a build, `HELD`,
`REQUESTED` of an asked head, `outside.LISTED`, `ROW` and `HOLD`; `CANDIDATES`, `HELD`, `outside.LISTED`,
`ROW`, the statements of `requests.enqueue_automatic`, and `ASKED` or `HOLD` per pass of the job;
`AGAIN` with `ROW` and `JUDGED` per row it finds, `requests.RELEASE`, `outside_follow.ADMIT`, `outside_follow.FOLLOW`
and `outside_follow.LEFT` per pass of the job `records.outside_follow`; and `ROW` with the workgroup's criteria per
assessment of the executor.
"""

from __future__ import annotations

import dataclasses
import importlib
import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta
from time import monotonic
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import github_access, personwaits
from agent_hub.attention.pulls import only_a_person
from agent_hub.audit.chain import AuditRow, append_audit, wait_audit_lock
from agent_hub.automerge import admins, holds, hubfacts, owners
from agent_hub.automerge import store as automerge
from agent_hub.automerge.conditions import CHECKS, Conditions, Facts
from agent_hub.automerge.rules import checks
from agent_hub.automerge.rules.read import is_holding
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.jobs import Job, next_pass
from agent_hub.mergepolicy import assess as merge_assess
from agent_hub.mergepolicy import contract as merge_contract
from agent_hub.mergepolicy import engine as merge_engine
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.mergepolicy.constraints import UNREAD
from agent_hub.mergepolicy.profile import Profile
from agent_hub.merging import is_release, requests
from agent_hub.merging.policy import FACTS_PENDING, Assessment, Pinned
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records import (
    outside,
    outside_checks,
    outside_ci,
    outside_follow,
    outside_hold,
    outside_read,
    outside_ready,
)

LOG = logging.getLogger("agent_hub.records")
PER_PASS = 1
"""The most rows one pass of the reader builds (`BUILD_DUE`)."""
HOUR_MAX = 30
"""The most builds in any hour of this process (`BUILDS`): each reads GitHub as a build of a core pull request does."""
INTERVAL_SECONDS = 10.0
FOLLOW_SECONDS = 10.0
"""The interval of the job `records.outside_follow`, which its wakes begin (`follow`): only the safety net of a lost
one."""
RETRIES = (0.1, 0.2, 0.4, 0.8)
"""The seconds after which that job looks again for a row another transaction held, one entry per try, the last one for
every later try: the row follows within a second after that transaction ended."""
WAKE_SECONDS = 2.0
"""How long after the end of a timed pass a wake may belong to a row that pass found behind: a writer wakes the job
right after its commit (`_lost`)."""
AGAIN_ROWS = 10
"""The most rows one transaction of `judge_again` judges, each with `ROW` and one write."""
LIMIT = 20
"""The most rows with a build one pass of the job reads (`CANDIDATES`)."""
NO_CHECKS = outside_ready.NO_CHECKS
"""The name of the failing rule `checks` of a head without any check run or status (module docstring, step 2)."""
SELF_MERGE = "agent_hub.automerge.selfmerge"
"""The module of #2550 that keeps the switch `hub_self_merge` (`conditions`)."""
HELD_PREFIX = "held:"
BUSY = "busy"
"""The outcome of an ask that met another work on the pull request's queue (`_enqueued`); never kept as a hold."""
AUDIT = "pr.merge_held"
LEFT_TO_A_PERSON = ("fork", "base_not_allowed", "protected_path", "rules_release")
"""The failing rules that keep the hub from merging the head, and no person (`named`); the hub knows nobody's right in
such a repository in advance, so rules documents have no release here (ADR-4767, `agent_hub.automerge.rulesrelease`)."""
RELEASE_BASES = ("main", "master", "staging")
"""The bases the hub's own merge outside the core list never asks for (`released`): the release bases of
`merging.is_release` and `master`, the default branch of many repositories outside it, which stays with a person."""
STAND_IN_PATH = (("develop", "staging"), ("staging", "main"))
"""The release path of the profile the records stand in for (`stand_in`): the platform's own path, so a pull request
from a branch of it, or into a release base, is never a feature."""
STAND_IN_REASON = (
    "no trusted .github/pr-guard.json outside the core list: the review records stand in for the guard, and only a"
    " feature branch into an allowed base is a feature"
)


def released(base: str) -> bool:
    """`base` is one of `RELEASE_BASES` or a release base of `merging.is_release`, compared in lower case."""
    return base.lower() in RELEASE_BASES or is_release(base)


def stand_in(default_branch: str) -> Profile:
    """The profile of a repository outside the core list without a trusted `.github/pr-guard.json` (module docstring,
    step 2): the records stand in for the guard (`guard_source` `approval`), no CI is declared beyond the checks of the
    head, and the path is `STAND_IN_PATH`. A feature branch into any other base is a `feature`, whose rules of
    auto-merge then admit only an allowed base (`auto_merge.bases`, `develop` without the file); a branch of the path or
    a release base is not."""
    return Profile("three_stage", default_branch, STAND_IN_PATH, False, "approval", False, STAND_IN_REASON)


def _profile(config: object, read: Mapping[str, Any]) -> Profile | None:
    """The profile `inputs_of` names: `stand_in` only where the build found no file (`config` `{}`) and the hub's newest
    read agrees (`guard_file` false); None, the profile of the trusted state, everywhere else, so a file that exists
    but does not read or judge holds the head."""
    if config != {} or read.get("guard_file") is not False:
        return None
    return stand_in(str(read.get("default_branch") or ""))


LIVE: LiteralString = (
    "COALESCE((SELECT q.state FROM hub.merge_request q WHERE q.org_id = p.org_id AND q.repo = p.repo"
    " AND q.number = p.number AND q.head_sha = p.head_sha ORDER BY q.created_at DESC, q.id DESC LIMIT 1), '')"
    " IN ('queued', 'running', 'merged')"
)
"""The newest merge request of the row's head waits, runs or merged it; false once it ended without the merge (one probe
of `merge_request_newest`)."""
BUILD_DUE: LiteralString = (
    "SELECT p.id, p.repo, p.number, p.head_sha, p.org_id, p.facts FROM hub.pull_record_pull p"
    " WHERE p.org_id = %(org)s AND p.state = 'open' AND (p.facts ->> 'draft') = 'false'"
    " AND ((p.facts ->> 'checks') = 'success' OR " + outside_ci.STANDS + ") AND (p.facts ->> 'mergeable') = 'clean'"
    " AND (p.facts ->> 'head_sha') = p.head_sha AND p.open_blockers = 0"
    " AND (p.merge_built_at IS NULL OR p.merge_built_at < p.updated_at"
    " OR (p.merge_built_at < %(stale)s AND COALESCE(p.merge_failure, '') <> 'held:opt_out'"
    " AND NOT (p.merge_head IS NOT DISTINCT FROM p.head_sha AND ((p.merge_failure IS NULL"
    " AND p.merge_asked IS NOT DISTINCT FROM p.head_sha AND " + LIVE + ")"
    " OR COALESCE(p.merge_failure, '') IN ('held:release_base', 'held:stage', 'held:asked', 'held:rules_release')"
    " OR (COALESCE(p.merge_failure, '') = 'held:person' AND NOT ("
    + owners.NAMED_SINCE
    + " AND "
    + owners.OUTSIDE
    + "))"
    " OR (COALESCE(p.merge_failure, '') = 'held:waits_for' AND " + personwaits.WAITS + ")"
    " OR (COALESCE(p.merge_failure, '') = 'held:earlier_open' AND " + holds.OUTSIDE + ")"
    " OR (COALESCE(p.merge_failure, '') = 'held:no_change_yet' AND COALESCE(p.facts ->> 'no_change_yet', '') = 'true')"
    " OR (COALESCE(p.merge_failure, '') = 'held:not_admin' AND NOT " + admins.OUTSIDE + ")))))"
    " AND " + outside.BLOCKERS_1 + " = 0 AND " + outside.BLOCKERS_2 + " = 0"
    " ORDER BY p.merge_built_at NULLS FIRST, p.id LIMIT %(limit)s"
)
"""The rows of one organization due for a build (module docstring, step 1), a row never built first, then the oldest
build: one range of `pull_record_pull_merge_finished` (migration `20270102010000_pull_record_pull_no_ci`, which holds
the heads GitHub can show no check for as well, `outside_ci.STANDS`), each record by its unique index
(`outside.BLOCKERS_1`). A build of the row's head that is held for good (`HELD_FOR_GOOD`: a release base, a merge only a
person gives, a pair of branches off the profile's path, a head asked before or rules documents alone), or
whose head is asked and not held while its request lives (`LIVE`), is not rebuilt for its age, only once
the row changed (the review findings of #2558 and #2665).
One held for an earlier pull request (`held:earlier_open`) is rebuilt for its age once that one is no longer open
(`holds.OUTSIDE`), one held for a person (`held:waits_for`) once a person ended the wait (`agent_hub.personwaits`), one
held for a link set `off` (`held:opt_out`) never while that hold stands - its end is no build's work
(`requests.RELEASE`) -, one held for a head without a change (`held:no_change_yet`) once
the hub's read counts one, and one of no admin
(`held:not_admin`) once its person is an admin (`admins.OUTSIDE`), so a long wait spends none of the hour's
builds. A build held for a person (`held:person`) is rebuilt for its age once, when its pull request comes from a person
whose pull requests the hub merges at once (`owners.OUTSIDE`) and that person was named after the build
(`owners.NAMED_SINCE`): for such a person a protected path no longer waits for one (the owner's decision of 2026-12-28,
`agent_hub.automerge.owners`). A build held after the naming (a fork, a base outside the list) stays with a person, so
it is not rebuilt for its age again."""
HELD_FOR_GOOD = ("held:release_base", "held:person", "held:stage", "held:asked", "held:rules_release")
"""The holds of a build `BUILD_DUE` rebuilds only once the row changed: none changes while the head and the read stay
(the base of the build, the verdict `person` of a head in no class, the stage of the profile the build's trusted state
and the read decide, a head the hub asked for before and never asks for again, `ASKED_BEFORE`, and a head that changes
rules documents alone, which has no release here, `LEFT_TO_A_PERSON`)."""
ASKED_BEFORE = "asked"
"""The reason of a build that passes although the hub asked for the merge of its head before and that request ended: the
hub asks once per head, so a person merges it (`_judge`)."""
_STARTED: LiteralString = (
    "COALESCE(p.light_head = p.head_sha AND CASE WHEN p.light_outcome IS NULL"
    " THEN p.light_at > p.read_at AND (p.facts -> 'light_workflows') <> '[]'::jsonb"
    " AND (p.facts ->> 'head_ref') IS NOT NULL ELSE p.light_outcome = 'claimed'"
    " OR (p.light_outcome = 'done' AND p.light_at >= p.read_at) END, false)"
)
"""The hub starts the light checks of the row's head, or started them, since its last read (`outside_light`): a start
asked for after that read which the read does not rule out, one that is being sent now, or one sent after that read
began (`light_at` of `outside_light.OUTCOME` and `outside_read.WRITE` is then no earlier than `read_at`; another change
of the row after the read says nothing of it). That `none` of the read says nothing of the checks the start brings, so
only the next read does."""
_BLOCKED: LiteralString = (
    "(COALESCE(p.open_blockers, 0) > 0 OR COALESCE(" + outside.BLOCKERS_1 + ", 0) > 0"
    " OR COALESCE(" + outside.BLOCKERS_2 + ", 0) > 0)"
)
"""A review record of the row's head names an open merge blocker, whatever the hub read of GitHub."""
_CI_UNREAD: LiteralString = (
    "((p.facts ->> 'checks') = 'none' AND starts_with(COALESCE(p.facts ->> 'no_ci', ''), 'unread:'))"
)
"""The head has no check, and GitHub did not say whether it can show one (`outside_ci.UNREAD`)."""
_LACKS_A_CHECK: LiteralString = (
    "(p.state = 'open' AND (p.facts ->> 'checks') = 'none' AND (p.facts ->> 'mergeable') = 'clean'"
    " AND (p.facts ->> 'head_sha') = p.head_sha AND (p.facts ->> 'base_ref') IS NOT NULL AND p.open_blockers = 0"
    " AND p.merge_asked IS DISTINCT FROM p.head_sha"
    " AND " + outside.BLOCKERS_1 + " = 0 AND " + outside.BLOCKERS_2 + " = 0 AND NOT " + _STARTED + ")"
)
"""The head lacks nothing but a check and, where it is one, the end of the draft."""
_UNCHECKED: LiteralString = (
    "CASE WHEN COALESCE(" + _LACKS_A_CHECK + " AND (p.facts ->> 'draft') = 'true' AND " + outside_ci.STANDS + ", false)"
    " THEN 'ready' WHEN COALESCE(" + _LACKS_A_CHECK + " AND NOT COALESCE(" + outside_ci.STANDS + ", false)"
    " AND ((p.facts ->> 'draft') = 'false' OR " + _CI_UNREAD + "), false)"
    " THEN CASE WHEN COALESCE(p.merge_failure = CASE WHEN " + _CI_UNREAD + " THEN 'held:ci_unread'"
    " ELSE 'held:no_checks' END AND p.merge_head = p.head_sha"
    " AND p.merge_base = (p.facts ->> 'base_ref'), false) THEN NULL ELSE 'hold' END"
    " WHEN starts_with(p.merge_failure, 'held:') AND p.merge_facts = '{}'::jsonb AND (COALESCE("
    "((p.facts ->> 'draft') = 'true' AND NOT COALESCE(" + outside_ci.STANDS + " OR " + _CI_UNREAD + ", false))"
    " OR (p.facts ->> 'checks') IN ('pending', 'success', 'failure')"
    " OR ((p.facts ->> 'checks') = 'none' AND (p.facts ->> 'mergeable') <> 'unknown'), false)"
    " OR " + _STARTED + " OR " + _BLOCKED + ") THEN 'end' END"
)
UNCHECKED: LiteralString = "SELECT " + _UNCHECKED + " FROM hub.pull_record_pull p WHERE p.id = %s"
"""What the hub knows of a row that gets no build because GitHub names no check at its head or because it is a draft
(module docstring, step 2), by its primary key:

- `ready`: a draft that lacks nothing but its end, for which GitHub can show no check (`outside_ci.STANDS`): the hub
  marks it ready or holds it with the reason (`_lift`);
- `hold`: everything else `BUILD_DUE` asks is there, a check may still come or GitHub did not say whether one can, and
  the row does not say so yet; a draft only in the second case, since the first one is the session's to lift;
- `end`: a hold without a build (`BARE`) is no longer true; else null.

A check, or a draft no such hold stands on, ends it whatever else the read cannot tell, and so do a start of the light
checks since the read (`_STARTED`) and a merge blocker (`_BLOCKED`), also after a read that failed. Otherwise a read
that failed or cannot tell the checks or the mergeability changes nothing, so a hold does not come and go while GitHub
computes them."""
FINISHED_LATER: LiteralString = (
    "SELECT f.id, f.later, f.word FROM ((SELECT p.id, p.updated_at > p.read_at AS later, " + _UNCHECKED + " AS word"
    " FROM hub.pull_record_pull p WHERE p.org_id = %(org)s AND p.id > %(after)s AND p.state = 'open'"
    " AND (p.facts ->> 'checks') = 'none' AND (p.facts ->> 'mergeable') = 'clean'"
    " AND " + _UNCHECKED + " IN ('hold', 'ready')"
    " ORDER BY p.id LIMIT %(limit)s) UNION ALL (SELECT p.id, p.updated_at > p.read_at, 'end'"
    " FROM hub.pull_record_pull p WHERE p.org_id = %(org)s AND p.id > %(after)s AND p.state = 'open'"
    " AND p.merge_facts = '{}'::jsonb"
    " AND " + _UNCHECKED + " = 'end' ORDER BY p.id LIMIT %(limit)s)) f ORDER BY f.id LIMIT %(limit)s"
)
"""The rows of one organization without a build an event after their last read may change (`UNCHECKED`, the third
column), after the ID `after`: one that lacks nothing else now and does not say so yet, a draft the hub may lift, or one
held so for which that is no longer the reason. The second column says whether the row changed after its last read. One
range each of `pull_record_pull_unchecked` and of `pull_record_pull_bare` (migration
`20270102010000_pull_record_pull_no_ci`)."""
APPEARED: LiteralString = (
    "UPDATE hub.pull_record_pull SET facts = jsonb_set(facts, '{checks}', '\"pending\"'), updated_at = %(now)s"
    " WHERE id = %(id)s AND head_sha = %(head)s AND (facts ->> 'head_sha') = %(head)s AND (facts ->> 'checks') = 'none'"
)
"""A delivery of GitHub named a check at the head the last read found none at (`outside_checks`), by the row's primary
key: `pending`, since one check does not say how the others end. The change makes the row due for the next read
(`outside_read.DUE`), which names their state."""
BARE: LiteralString = (
    "UPDATE hub.pull_record_pull SET merge_head = head_sha, merge_base = facts ->> 'base_ref',"
    " merge_facts = '{}', merge_failure = NULL, merge_built_at = %(now)s WHERE id = %(id)s"
)
"""The head and the base of the newest read in place of a build, with no facts: what a hold without a build stands on
(`no_checks`, `ci_unread`, and every hold of a draft the hub would lift, `_lift`)."""
CHECKED: LiteralString = (
    "UPDATE hub.pull_record_pull SET merge_head = NULL, merge_base = NULL, merge_facts = NULL, merge_failure = NULL,"
    " merge_built_at = NULL WHERE id = %s"
)
"""The end of that hold: the row is as never built, so the job asks nothing for it and green checks build it first."""
CHECK_TOLD: LiteralString = (
    "UPDATE hub.pull_record_pull SET merge_head = NULL, merge_base = NULL, merge_facts = NULL, merge_failure = NULL,"
    " merge_built_at = NULL, updated_at = %(now)s WHERE id = %(id)s AND head_sha = %(head)s AND merge_head = %(head)s"
    " AND starts_with(merge_failure, 'held:') AND merge_facts = '{}'::jsonb"
)
"""The same end, of any hold without a build (`BARE`), by a check a delivery named (`outside_checks`) where the newest
read cannot say that the head has none: it failed or could not tell, so `APPEARED` has nothing to write. The change
makes the row due for the next read."""
OWN_BRANCH_HELD: LiteralString = (
    "SELECT org_id, repo, number, hold FROM hub.pull_record_pull WHERE id = %s"
    " AND hold IN ('held:no_checks', 'held:ci_unread')"
    " AND merge_facts = '{}'::jsonb AND merge_by = 'person' AND facts @> '{\"own_branch\": true}'::jsonb"
)
"""A row whose hold `no_checks` or `ci_unread` stays with a person although the newest read tells that its head is a
branch of the repository itself (`outside_read.OWN_BRANCH`), by its primary key: the hold may have been judged on a read
that took it for a fork's (`_judged_own`). It locks nothing: asked before the row is held (`HELD`), and again after."""
OWN: outside_checks.Told[UUID] = outside_checks.Told()
"""Such rows another transaction held when the reader came to them, which the job `records.outside_follow` judges once
they are free (`own_branches`), in the hub process alone: nothing in the row says that its judgement is due. A process
that ends before leaves such a hold with a person until the next read of the pull request judges it (`unchecked`)."""
PREVIOUS: LiteralString = "SELECT merge_head, merge_failure FROM hub.pull_record_pull WHERE id = %s FOR NO KEY UPDATE"
"""The head and the outcome of the build `KEEP` replaces, by the row's primary key, held to the end of the transaction:
read after GitHub answered, so a hold the job kept meanwhile is known."""
KEEP: LiteralString = (
    "UPDATE hub.pull_record_pull SET merge_head = COALESCE(%(head)s, merge_head),"
    " merge_base = COALESCE(%(base)s, merge_base), merge_facts = COALESCE(%(facts)s, merge_facts),"
    " merge_failure = %(failure)s, merge_built_at = %(now)s WHERE id = %(id)s"
)
"""A build on the row by its primary key, or its failure beside the last build (as `hubfacts.keep` keeps it)."""
ROW: LiteralString = (
    "SELECT p.state, p.head_sha, p.merge_head, p.merge_base, p.merge_facts, p.merge_failure, p.merge_built_at,"
    " p.updated_at, p.id, p.number, p.facts, "
    + outside.BLOCKERS_1
    + ", "
    + outside.BLOCKERS_2
    + ", "
    + holds.OUTSIDE
    + ", "
    + admins.OUTSIDE
    + ", "
    + personwaits.WAITS
    + ", p.merge_asked, "
    + owners.OUTSIDE
    + ", "
    + requests.OUTSIDE_OFF
    + " FROM hub.pull_record_pull p WHERE p.org_id = %s AND p.repo = %s AND p.number = %s"
)
"""The row of a pull request (`pull_record_pull_key`) with its build, the hub's read and the merge blockers of its
Review 1 and Review 2 that decide for its head (`outside.BLOCKERS_1`; null without a record), and
whether an earlier pull request its text names is open (`holds.OUTSIDE`), whether it comes from an admin
(`admins.OUTSIDE`), whether it waits for a person (`personwaits.WAITS`), the head the merge
executor was asked for, whether it comes from a person whose pull requests the hub merges at once
(`owners.OUTSIDE`, `OWNED`) and whether a link of it is set `off` (`requests.OUTSIDE_OFF`, `OFF`)."""
ADMIN = 14
"""The index of `admins.OUTSIDE` in a row of `ROW`."""
OWNED = 17
"""The index of `owners.OUTSIDE` in a row of `ROW`."""
OFF = 18
"""The index of `requests.OUTSIDE_OFF` in a row of `ROW`."""
OPT_OUT = "opt_out"
"""The reason of a build that passes while a link of the pull request is set `off` (`_refusal`): the hub does not merge
it until a person takes that back, a person still can. The executor asks the same again right before its write
(`requests.PULL_OFF`)."""


def _owned(row: Any) -> bool:
    """The row of `ROW` names a pull request of a person whose pull requests the hub merges at once; a shorter row (of
    a caller that reads no such column) names none."""
    return len(row) > OWNED and row[OWNED] is True


def _off(row: Any) -> bool:
    """The row of `ROW` names a pull request with a link set `off`; every caller reads the whole row."""
    return row[OFF] is True


CANDIDATES: LiteralString = (
    "SELECT id FROM hub.pull_record_pull WHERE merge_head IS NOT NULL AND merge_failure IS NULL AND state = 'open'"
    " AND merge_built_at >= %(fresh)s AND merge_head = head_sha AND merge_asked IS DISTINCT FROM head_sha"
    " AND merge_facts <> '{}'::jsonb ORDER BY merge_built_at, id LIMIT %(limit)s"
)
"""The rows with a build of their head not asked yet (module docstring, step 3), the oldest build first: one range of
`pull_record_pull_merge_ready`. A hold without a build (`BARE`) that a setting or a role ended leaves no build."""
HELD: LiteralString = (
    "SELECT id, org_id, wg_id, repo, number, head_sha, merge_base, merge_head, merge_asked, merge_failure, task_id"
    " FROM hub.pull_record_pull WHERE id = %s FOR NO KEY UPDATE SKIP LOCKED"
)
"""One row by its primary key, held to the end of the job's claim; none while another process holds it."""
REQUESTED: LiteralString = "SELECT " + LIVE + " FROM hub.pull_record_pull p WHERE p.id = %s"
"""Whether the merge request of the row's head lives (`LIVE`), by the row's primary key."""
ASKED: LiteralString = (
    "UPDATE hub.pull_record_pull SET merge_asked = %(head)s WHERE id = %(id)s AND merge_head = %(head)s"
)
"""The head the merge executor was asked for, on the row by its primary key."""
HOLD: LiteralString = (
    "UPDATE hub.pull_record_pull SET merge_failure = %(failure)s, merge_by = %(who)s, by_person = %(person)s"
    " WHERE id = %(id)s AND merge_head = %(head)s"
)
"""Why the hub asks nothing for the build of the row's head, until its next build (`KEEP`), and the two parts of who can
merge it (`merger`)."""
AGAIN: LiteralString = (
    "SELECT p.id, p.repo, p.number, p.hold FROM hub.pull_record_pull p WHERE "
    + outside_follow.UNJUDGED
    + f" ORDER BY p.id LIMIT {AGAIN_ROWS} FOR NO KEY UPDATE OF p SKIP LOCKED"
)
"""The next held rows of the organization `judge_again` judges, held to the end of its transaction."""
JUDGED: LiteralString = (
    "UPDATE hub.pull_record_pull SET by_person = %(person)s,"
    " refused_by = CASE WHEN hold IN ('held:ready_refused', 'held:light_refused') THEN %(who)s ELSE refused_by END,"
    " merge_by = CASE WHEN hold IN ('held:ready_refused', 'held:light_refused') THEN merge_by ELSE %(who)s END"
    " WHERE id = %(id)s"
)
"""The two parts of who can merge the hold the row shows (`merger`), by its primary key."""


def _code(text: object) -> str:
    """A code of `merge_failure`'s form (`^[a-z][a-z0-9_:]{0,63}$`); `failed` for anything else."""
    found = str(text).lower()[:64]
    valid = found[:1].isalpha() and all(char.isalnum() or char in "_:" for char in found)
    return found if valid and found.isascii() else "failed"


def self_merge() -> bool:
    """Whether the hub merges every finished pull request of an admin by itself (`selfmerge.on` of #2550, switch
    `hub_self_merge`); False while the base branch has no such module (module docstring)."""
    try:
        module = importlib.import_module(SELF_MERGE)
    except ModuleNotFoundError:
        return False
    return bool(module.on())


def conditions() -> Conditions:
    """The conditions of an outside pull request's merge: none a link asks for beside its `off` (`OPT_OUT`), with
    `self_merge` while the hub
    merges every finished pull request of an admin by itself (`self_merge`) and `Conditions` names it."""
    if not self_merge() or "self_merge" not in Conditions.__dataclass_fields__:
        return Conditions()
    changes: dict[str, Any] = {"self_merge": True}
    return dataclasses.replace(Conditions(), **changes)


def _word(blockers: object) -> str:
    """Review 1 or Review 2 of the head in the words of `Facts`: `missing` without a record, `clean` without a merge
    blocker, `defects` with one."""
    if not isinstance(blockers, int) or isinstance(blockers, bool):
        return "missing"
    return "clean" if blockers == 0 else "defects"


def _stands(read: Mapping[str, Any], kept: Mapping[str, Any], head: object) -> bool:
    """The review records of `head` stand in for its checks: the hub's newest read of it says that GitHub can show none,
    and so does the build `kept` by its own read (`outside_ci.stands` of both, `_with_ci`), whose lists read whole and
    name none (`checks.UNSEEN`). The build's `checks` is exactly `none` then: what a required workflow makes of it
    (`pending`, `failure`) is a verdict of its own and stays."""
    agreed = outside_ci.stands(read) and outside_ci.stands(kept)
    return agreed and read.get("head_sha") == head and kept.get(checks.UNSEEN) is True


def facts_of(row: Any, now: datetime, repo: str | None = None) -> Facts | None:
    """The `Facts` of the row's build (module docstring, step 2) of `repo` (None where the caller names none); None
    while it has no build of its current head without a failure, younger than `hubfacts.MAX_AGE_S` and after the row's
    last change, or while the build lacks the evidence the current one would judge (`hubfacts.evidenced`, Review 2 of
    #4212): a mark of another version never counts. Such a repository takes no rule of the notice (`_build`) and its
    light checks are no platform's, so it owes no mark, and a build of the current hub writes none for it."""
    state, head, built, _base, kept, failure, built_at, updated_at = row[:8]
    if built != head or not isinstance(kept, Mapping) or failure is not None or built_at is None:
        return None
    if built_at < now - timedelta(seconds=hubfacts.MAX_AGE_S) or built_at < updated_at:
        return None
    if not hubfacts.evidenced(kept, repo):
        return None
    facts = {name: value for name, value in kept.items() if name != outside_ci.KEY}  # no fact of the core builder
    found = hubfacts.facts_of(hubfacts.Kept(UUID(str(row[8])), int(row[9]), str(head), facts, False), conditions())
    read = row[10] if isinstance(row[10], Mapping) else {}
    # the records stand in for the guard only in a repository without it: no trusted `.github/pr-guard.json` on its
    # default branch (`guard_file` false); one with the file, or whose file does not read, waits for its guard
    # where Actions is off the guard, a workflow as well, never reports: there the records stand in for it too
    off = kept.get(outside_ci.KEY) == outside_ci.ACTIONS_OFF
    without = _stands(read, kept, head)
    unguarded = read.get("guard_file") is False or (without and off)
    guarded = found.guard == "missing" and found.guard_source != "approval" and unguarded
    if without:
        found = dataclasses.replace(found, checks="success")
    return dataclasses.replace(
        found,
        open=found.open is True and state == "open",
        review1=_word(row[11]),
        review2=_word(row[12]),
        guard_source="approval" if guarded else found.guard_source,
        waits_for=row[15] is True,
        earlier_open=row[13] is True,
        from_admin=row[14] is True,
        from_owner=_owned(row),
    )


def _blockers(row: Any) -> int | None:
    """The merge blockers of the head's review records (`engine.HEAD_BLOCKERS`); None without a record."""
    found = [value for value in (row[11], row[12]) if isinstance(value, int) and not isinstance(value, bool)]
    return sum(found) if found else None


def inputs_of(row: Any, repo: str, now: datetime) -> merge_assess.Inputs:
    """The assessment's inputs of the row of `repo` (module docstring, step 2), as `engine.inputs_of` builds them for a
    core pull request."""
    facts = facts_of(row, now, repo)
    kept = row[4] if isinstance(row[4], Mapping) else {}
    read = row[10] if isinstance(row[10], Mapping) else {}
    kept_inputs = kept.get(merge_inputs.KEY) if facts is not None else None
    config = kept_inputs.get("config") if isinstance(kept_inputs, Mapping) else None
    gate = kept_inputs.get("release_gate") if isinstance(kept_inputs, Mapping) else None
    return merge_assess.Inputs(
        repo=repo,
        number=int(row[9]),
        head_ref=str(read.get("head_ref") or ""),
        base_ref=str(row[3] or ""),
        default_branch=str(read.get("default_branch") or ""),
        config=config if isinstance(config, dict) else None,
        policy=merge_engine._policy(),
        facts=facts,
        now=now,
        conditions=conditions(),
        unread=None if facts is not None else str(row[5] or "not_read_yet"),
        release_gate=gate if isinstance(gate, str) else None,
        classes=True,
        open_blockers=_blockers(row),
        profile=None if facts is None else _profile(config, read),
    )


def judged(row: Any, repo: str, now: datetime) -> tuple[merge_contract.Assessment, tuple[str, ...]]:
    """The assessment of the row of `repo` and its failing rules in its order, `checks` named `NO_CHECKS` or `CI_UNREAD`
    for a head without any check (module docstring, step 2), by the read, or by the build's own verdict where the read
    says that GitHub can show none. Any other failing `checks` comes from a check or a required workflow of the build
    and keeps its name."""
    found = merge_assess.assess(inputs_of(row, repo, now))
    read = row[10] if isinstance(row[10], Mapping) else {}
    facts = facts_of(row, now, repo)
    kept = row[4] if isinstance(row[4], Mapping) else {}
    shown = read.get("checks") == "none" and not outside_ci.stands(read)
    name = outside_ready.no_checks(read if shown else kept)
    none = shown or (facts is not None and facts.checks == "none")
    codes = tuple(name if code == "checks" and none else code for code in merge_engine.failing(found))
    return found, codes


def named(codes: tuple[str, ...]) -> str:
    """The failing rule the row keeps: the first one a person's merge waits for as well, and one of `LEFT_TO_A_PERSON`
    only while nothing else is open, so such a hold says that only a person's merge is missing."""
    return next((code for code in codes if code not in LEFT_TO_A_PERSON), codes[0])


def _left_to_a_person(row: Any, repo: str) -> bool:
    """Whether the hub never merges the head of the `ROW` row by itself, whatever else is open and whatever its links
    and persons say (`by_person`): a release base of the build or of the newest read, a head the hub asked for before, a
    pull request the assessment never lets the hub merge unattended (in no class, a pair of branches off the profile's
    path) and one of `BY_A_PERSON`. The build is judged as of its own time, so its age says nothing; without its facts
    only the first two count. A file of the profile that did not read decides no pair of branches and no allowed base
    yet, but a head of a fork, and a protected path of a pull request of no owner (`owners`), stay with a person
    whatever it says. Without a build (`BARE`) the read tells neither a protected path nor the allowed bases of a guard
    file, so such a head counts as the hub's until green checks bring its build."""
    read = row[10] if isinstance(row[10], Mapping) else {}
    if row[16] == row[1] or released(str(row[3] or "")) or released(str(read.get("base_ref") or "")):
        return True
    if row[4] == {}:  # no build (`BARE`): the read tells a fork and, without the guard file, the base and the path
        path = {branch for pair in STAND_IN_PATH for branch in pair}
        bare = read.get("guard_file") is False
        other = read.get("base_ref") not in hubfacts.DEFAULT_BASES or read.get("head_ref") in path
        fork = read.get("head_ref") is None and read.get(outside_read.OWN_BRANCH) is not True
        return fork or (bare and other)
    # judged as an admin's pull request without an `off`: the two change without a build (`by_person`)
    fresh = (*row[:5], None, row[6], row[6], *row[8:ADMIN], True, *row[ADMIN + 1 : OFF], False)
    try:
        facts = None if row[6] is None else facts_of(fresh, row[6], repo)
        if facts is None:
            return False
        found, codes = judged(fresh, repo, row[6])
    except (
        Exception
    ):  # the build of another version of the hub may fail in any way to read here: the page still answers
        LOG.warning("records.outside_merge facts of row=%s do not read", row[8], exc_info=True)
        return False
    if any(rule.code == "stage" and rule.outcome == "unknown" for rule in found.rules):
        # a fork stays with a person for everybody, a protected path only for a pull request of no owner
        return facts.fork or (facts.protected and not _owned(row))
    return found.authorization != "unattended" or not merge_contract.BY_A_PERSON.isdisjoint(codes)


def by_person(row: Any) -> bool:
    """Whether the links and the persons of the `ROW` row leave its merge to a person now: a link set `off`, until a
    person takes that back, or no admin's and no owner's pull request. `outside_follow.FOLLOW` writes the same again
    whenever one of them changes."""
    return _off(row) or (row[ADMIN] is not True and not _owned(row))


def kept_merger(row: Any, repo: str, hold: str) -> str:
    """Who can merge the head of the `ROW` row of `repo` the hub holds with `hold` (`held:<reason>`) as far as its links
    and persons do not decide (`by_person`): `person`, or `hub` once nothing is open any more."""
    return "person" if only_a_person(hold) or _left_to_a_person(row, repo) else "hub"


def merger(row: Any, repo: str, hold: str) -> tuple[str, str, bool]:
    """Who can merge the head of the `ROW` row of `repo` the hub holds with `hold`, `person` or `hub`, and the two parts
    the row keeps of it: `kept_merger` and `by_person`."""
    kept, person = kept_merger(row, repo, hold), by_person(row)
    return ("person" if person else kept), kept, person


def merger_at(connection: Any, org: UUID, repo: str, number: int, hold: str) -> tuple[str, str, bool] | None:
    """`merger` of `hold` for the pull request `number` of `repo` (`ROW` by its key), None without its row. After a
    write GitHub or the hub's writer refused (`held:ready_refused`, `held:light_refused`) a person does that one step,
    and the hub merges like any other head it may merge."""
    row = connection.execute(ROW, (org, repo, number)).fetchone()
    return None if row is None else merger(row, repo, hold)


def _withheld(found: merge_contract.Assessment) -> str:
    """The reason of an assessment without a failing rule that does not let the hub merge (`engine.withheld`)."""
    own = found.stage != "feature" or any(found.provenance.get(name) is True for name in merge_engine.AUTHORS)
    return merge_engine.withheld(found.verdict, own)


def assessed(pool: Any, request: Pinned, now: datetime, criteria: merge_engine.Criteria, switches: Any) -> Assessment:
    """The executor's assessment of a request of the origin `requests.OUTSIDE` (module docstring, step 4), with the
    reasons of `engine.HubAssessor`: `pull_unknown` while the switch is off or without a row, `FACTS_PENDING` while the
    build is not fresh, the workgroup's kept criteria first, else the first failing rule."""
    if switches is None or not outside_read.acting(switches):
        return Assessment(False, "", merge_engine.VERSION, None, ("pull_unknown",))
    with pool.connection() as connection:
        row = connection.execute(ROW, (UUID(request.org), request.repo, request.number)).fetchone()
        refused = None if row is None else criteria(connection, request)
    if row is None:
        return Assessment(False, "", merge_engine.VERSION, None, ("pull_unknown",))
    found, codes = judged(row, request.repo, now)
    if found.verdict == "unknown" and found.first_failing == "facts" and refused in (None, UNREAD):
        return Assessment(False, "", merge_engine.VERSION, None, (FACTS_PENDING,))
    if refused is not None:
        return Assessment(False, "", merge_engine.VERSION, None, (refused,), blockers=(refused, *codes))
    if merge_engine.passes(found, request, request.origin):
        method = found.provenance.get("merge_method")
        owned = found.provenance.get("from_owner") is True  # the merge owner's exemption was lifted
        return Assessment(True, request.head_sha, merge_engine.VERSION, method, (), owned=owned)
    reason = codes[0] if codes else _withheld(found)
    return Assessment(False, found.head_sha or "", merge_engine.VERSION, None, (reason,), blockers=codes or (reason,))


def access(scope: Any, switches: Any) -> Callable[[Any, str], bool | None]:
    """The merge writer's scope (`github_writer.AppWriter`, `access`): the organization's scope (`Scope.permission`),
    and while the hub acts outside the core repositories also a repository its installation reaches and the organization
    does not list (`outside_ready.reached`), from memory and all of one answer of GitHub (`Scope.seen`); None while that
    answer does not decide on the repository."""

    def permitted(org_id: Any, repo: str) -> bool | None:
        seen: github_access.Seen = scope.seen()
        found = seen.permission(org_id, repo)
        if found is not False or switches is None or not outside_read.acting(switches):
            return found
        return outside_ready.reached(seen, org_id, repo) and not seen.lists(org_id, repo)

    return permitted


BUILDS = outside_read.Budget(HOUR_MAX)
"""The builds of this process (`build_due`; tests make their own)."""


def _build_due(context: Any, scope: Any, now: datetime, limit: int) -> list[Any]:
    """The rows `BUILD_DUE` names, at most `limit`."""
    stale = now - timedelta(seconds=hubfacts.MAX_AGE_S)
    params = {"org": UUID(str(scope.org_id)), "stale": stale, "limit": limit}
    with transaction(context.pool) as connection:
        return list(connection.execute(BUILD_DUE, params).fetchall())


def _in_scope(scope: Any, row: Any) -> bool:
    """The installation still reaches the row's repository and the organization does not list it, from memory."""
    repo = str(row[1])
    return bool(outside_ready.reached(scope, row[4], repo)) and not scope.lists(scope.org_id, repo)


async def _build(read: Any, row: Any, now: datetime) -> tuple[hubfacts.Built | None, str | None]:
    """The build of one row in scope (module docstring, step 1), or why there is none; a hold of the budget is
    raised. A repository the organization does not list takes no merge rule (`mergerules._LISTED`), so none of its heads
    owes the verified verdict on its heavy test rows (ADR-3478): a commit status of that name counts as it stands."""
    from agent_hub.automerge.store import PROTECTED_PATHS  # noqa: PLC0415 - the store imports the decision's modules

    repo, number = str(row[1]), int(row[2])
    try:
        with hubfacts.one_build():  # the rows of a pass share the reader, never the checks of a commit
            built = await hubfacts.build(read, repo, number, protected=PROTECTED_PATHS, now=now)
            built = await merge_inputs.with_inputs(read, repo, built)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None, _code(error.code)
    except hubfacts.Unbuilt as error:
        return None, _code(error.code)
    except hubfacts.Moved:
        return None, "moved"
    return built, None


async def _with_ci(app: Any, row: Any, built: hubfacts.Built, now: datetime) -> hubfacts.Built:
    """`built` with the build's own verdict whether GitHub can show a check for its head (`outside_ci.KEY`), where the
    row's read `BUILD_DUE` named says that it can show none: asked after the lists of checks and never taken from an
    earlier read (`fresh`), so a setting changed since counts with this build. A rate limit is raised, and no build is
    kept."""
    read = row[5] if isinstance(row[5], Mapping) else {}
    if not outside_ci.stands(read):
        return built
    asked = {**read, "head_sha": built.head_sha, "base_ref": built.base_ref}
    found = await outside_ci.verdict(app, str(row[1]), asked, now, fresh=True)
    return dataclasses.replace(built, facts={**built.facts, outside_ci.KEY: found})


def keep_params(row: Any, built: hubfacts.Built | None, failure: str | None, now: datetime) -> dict[str, Any]:
    """The parameters of `KEEP` for one row `BUILD_DUE` named and its build."""
    return {
        "id": row[0],
        "head": None if built is None else built.head_sha,
        "base": None if built is None else built.base_ref,
        "facts": None if built is None else Jsonb(built.facts),
        "failure": failure,
        "now": now,
    }


async def build_due(context: Any, app: Any, scope: Any, budget: outside_read.Budget = BUILDS) -> int:
    """One pass of the build (module docstring, step 1) with the reader's client of the outside read and the
    installation's `scope`; the number of rows built, each counted against `budget` (`HOUR_MAX`). Nothing while the
    switches are off, without a client, before GitHub named the installation's repositories or while the hour's budget
    is spent."""
    if app is None or scope is None or not outside_read.acting_in(context) or not scope.known:
        return 0
    if not merge_inputs.enabled(context.config.features):
        return 0
    now = context.clock()
    limit = min(PER_PASS, budget.room(now))
    rows = _build_due(context, scope, now, limit) if limit > 0 else []
    # the answers a SHA fixes are shared with the builds of the core list (ADR-370 addendum of 2026-12-26)
    read = hubfacts.AppRead(app, context.clock, settled=hubfacts.SETTLED)
    for row in rows:
        built: hubfacts.Built | None = None
        failure: str | None = outside_read.OUT_OF_SCOPE
        if _in_scope(scope, row):  # a row out of scope reads nothing of GitHub, so it spends none of the budget
            budget.spend(now)
            built, failure = await _build(read, row, now)
            if built is not None:
                built = await _with_ci(app, row, built, now)
        with outside_hold.announced(context.pool) as connection:
            if built is not None:  # its judgement may audit a hold: the audit lock comes before the row (`_one`)
                wait_audit_lock(connection)
            previous = connection.execute(PREVIOUS, (row[0],)).fetchone()
            connection.execute(KEEP, keep_params(row, built, failure, context.clock()))
            if built is not None:
                before = previous[1] if previous is not None and previous[0] == built.head_sha else None
                _judge(connection, row[0], context.clock(), scope, before)
    return len(rows)


def _judge(connection: Any, row_id: Any, now: datetime, scope: Any, before: str | None) -> None:
    """Hold the build just kept in the same transaction when the hub will not ask for its merge (module docstring, step
    1), so the row never names less than before the build; `before` the hold of the head the build replaced. While a
    request of its head lives, nothing is held: the executor judges that build itself (`assessed`). A failure is logged
    and leaves the build to the job."""
    try:
        with connection.transaction():
            row = connection.execute(HELD, (row_id,)).fetchone()
            if row is None or row[7] != row[5]:
                return
            asked = row[8] == row[5]
            if asked and connection.execute(REQUESTED, (row_id,)).fetchone()[0]:
                return
            reason = _refusal(connection, row, now, scope) or (ASKED_BEFORE if asked else None)
            if reason is not None:
                _hold(connection, row, reason, now, before)
    except Exception:  # the build stays kept, the job judges it
        LOG.exception("records.outside_merge judge row=%s failed", row_id)


def _hold(connection: Any, row: Any, reason: str, now: datetime, before: str | None = None) -> None:
    """Keep on the held `row` why the hub asks nothing for its build and who can merge it (`HOLD`; `merger`, from the
    row by key), audited `pr.merge_held` with the same unless the hold is the one `before` the build."""
    held = _code(HELD_PREFIX + reason)
    who, kept, person = merger(connection.execute(ROW, (row[1], row[3], row[4])).fetchone(), str(row[3]), held)
    connection.execute(HOLD, {"id": row[0], "head": str(row[5]), "failure": held, "who": kept, "person": person})
    if held == before:
        return
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT,
            result="ok",
            org_id=row[1],
            wg_id=row[2],
            task_id=row[10],
            target_kind="pull_record_pull",
            target_id=str(row[0]),
            detail={"number": int(row[4]), "reason": held.removeprefix(HELD_PREFIX), "merged_by": who},
        ),
    )


def unchecked(context: Any, row_id: Any) -> None:
    """After a read of the row `row_id` (`outside_read.read_due`): hold a head that lacks nothing but a check, or take
    that hold back (`UNCHECKED`), without a call of GitHub and without a build. Nothing under the switches of `sweep`; a
    failure is logged and left to the next read. It waits for no row another transaction holds, so it holds up no later
    read (ADR-4525 section 2): the job `records.outside_follow` is woken and looks again until the row is free, for the
    hold and its end in the row itself (`finished_later`), for its own branch by the ID in `OWN` (`own_branches`). A
    draft for whose head GitHub can show no check is lifted or held here as well (`_lift`)."""
    if not outside_read.acting_in(context) or not merge_inputs.enabled(context.config.features):
        return
    try:
        with transaction(context.pool) as connection:  # most reads change nothing, so they take no audit lock
            row = connection.execute(UNCHECKED, (row_id,)).fetchone()
        found = "gone" if row is None else row[0]
        if found == "end":
            found = _checked(context, row_id)
    except Exception:  # one row's failure never stops the reads
        LOG.exception("records.outside_merge unchecked row=%s failed", row_id)
        return
    if found == "hold":
        found = _unchecked(context, row_id)
    elif found == "ready":
        found = _lift(context, row_id)
    elif found is None and _judged_own(context, row_id) == "locked":
        OWN.add([row_id])
        found = "locked"
    if found == "locked":
        outside_hold.wake()


def _judged_own(context: Any, row_id: Any, *, follow: bool = True) -> str | None:
    """Judge again who can merge a head held for a missing check once the read tells its own branch (`OWN_BRANCH_HELD`),
    and write and announce it only where the answer changed (`follow` as of `outside_hold.announced`). The reason stays,
    so nothing is audited and nobody waits for the audit lock. `locked` while another transaction holds such a row and
    `failed` after a failure, which is logged, as of `_unchecked`; else None."""
    try:
        with outside_hold.announced(context.pool, follow=follow) as connection:
            if connection.execute(OWN_BRANCH_HELD, (row_id,)).fetchone() is None:  # most rows, without a lock
                return None
            if connection.execute(HELD, (row_id,)).fetchone() is None:
                return "locked"
            row = connection.execute(OWN_BRANCH_HELD, (row_id,)).fetchone()  # as the last transaction left the row
            found = None if row is None else merger_at(connection, row[0], str(row[1]), int(row[2]), str(row[3]))
            if found is not None and found[1] == "hub":
                connection.execute(JUDGED, {"id": row_id, "who": found[1], "person": found[2]})
        return None
    except Exception:
        LOG.exception("records.outside_merge own branch of row=%s failed", row_id)
        return "failed"


def own_branches(context: Any) -> Finished:
    """Judge the rows of `OWN` again, which another transaction held when a read told their own branch. One that is
    still held or whose write failed stays for the next pass."""
    outcomes = {row_id: _judged_own(context, row_id, follow=False) for row_id in OWN.take()}
    found = _finished(outcomes)
    OWN.add(found.locked | found.failed)
    return found


def _checked(context: Any, row_id: Any) -> Any:
    """End the hold `no_checks` of the row and announce it, unless `UNCHECKED` says something else once the row is
    held, which it answers; `locked` while another transaction holds the row. The end is not audited, so nobody waits
    for the audit lock."""
    with outside_hold.announced(context.pool) as connection:
        if connection.execute(HELD, (row_id,)).fetchone() is None:
            return "locked"
        row = connection.execute(UNCHECKED, (row_id,)).fetchone()  # as the last transaction left the row
        found = None if row is None else row[0]
        if found == "end":
            connection.execute(CHECKED, (row_id,))
    return found


def _unchecked(
    context: Any, row_id: Any, *, follow: bool = True, change: outside_follow.Change = outside_follow.unnamed
) -> str | None:
    """What `UNCHECKED` says of the row, written and announced (`follow` as of `outside_hold.announced`) and named to
    `change`: `hold`, `end`, None when it says nothing any more, `locked` while another transaction holds the row -
    nobody waits for it with the audit lock -, `failed` after a failure, which is logged and never stops the other
    rows."""
    try:
        with change() as written, outside_hold.announced(context.pool, follow=follow) as connection:
            wait_audit_lock(connection)  # before the row (`_one`)
            before = connection.execute(HELD, (row_id,)).fetchone()
            if before is None:
                return "locked"
            [(found,)] = connection.execute(UNCHECKED, (row_id,)).fetchall()
            if found == "end":
                connection.execute(CHECKED, (row_id,))
            elif found == "hold":
                read = connection.execute(ROW, (before[1], before[3], before[4])).fetchone()[10]
                _bare(connection, before, outside_ready.no_checks(read), context.clock())
            if found is None:
                return None
            written([row_id])
            return str(found)
    except Exception:
        LOG.exception("records.outside_merge unchecked row=%s failed", row_id)
        return "failed"


def _bare(connection: Any, before: Any, reason: str, now: datetime) -> None:
    """Hold the row `before` (`HELD`) with `reason` without a build (`BARE`)."""
    connection.execute(BARE, {"id": before[0], "now": now})
    row = connection.execute(HELD, (before[0],)).fetchone()
    _hold(connection, row, reason, now, before[9] if before[7] == before[5] else None)


READY_AGAIN = ("stale", "expired")
"""The outcomes of a Ready that was never written (`outside_write`): once its reason is gone, the hub marks it again."""
READY_ENDED = "ready_ended"
"""The hold of a draft whose Ready at this head ended, although GitHub still shows a draft: the hub tries it once per
head, so a person marks it ready. The page names a refused one `ready_refused` instead (`outside_hold`)."""


def _lift_refusal(connection: Any, kept: outside_ready.Kept, row: Any, scope: Any) -> str | None:
    """Why the hub does not lift the draft `kept` (`row` of `ROW`) by itself, by its newest read and its records: what
    its Ready on a session's request asks (`outside_ready.reason`), then, once nothing else is open, what leaves the
    merge to a person - the base, a fork, an `off` of a link, no admin's and no owner's pull request."""
    if not outside_ready.reached(scope, kept.org_id, kept.repo):
        return outside_read.OUT_OF_SCOPE
    if outside.listed(connection, kept.org_id, kept.repo) is not None:
        return outside_read.OUT_OF_SCOPE
    read = kept.facts or {}
    # judged as of the read, so its age says nothing here: an old one is read again before the hub acts (`_lift_step`)
    as_of = kept.read_at or datetime.min
    found = outside_ready.reason(kept, head_sha=kept.head_sha, task=kept.task_id, own=None, now=as_of)
    if found is not None:
        return found
    base = str(read.get("base_ref"))
    fork = read.get("head_ref") is None and read.get(outside_read.OWN_BRANCH) is not True
    left = (
        ("release_base", released(base)),
        ("base_not_allowed", base not in hubfacts.DEFAULT_BASES),
        ("fork", fork),
        (OPT_OUT, _off(row)),
        ("not_admin", row[ADMIN] is not True and not _owned(row)),
    )
    return next((reason for reason, holds_it in left if holds_it), None)


def _lift_step(connection: Any, row_id: Any, scope: Any, now: datetime) -> tuple[str, str] | None:
    """What `_lift` does with the row now: (`hold`, its reason), (`end`, "") of a hold that is over, (`ready`, "") to
    mark it, (`locked`, "") while another transaction holds it; None when nothing changes. A read too old to act on is
    asked for again (`outside_ready.DUE_NOW`), and the next one decides."""
    if connection.execute(UNCHECKED, (row_id,)).fetchone() != ("ready",):
        return None
    found = connection.execute(outside_ready.HELD, (row_id,)).fetchone()
    if found is None:
        return "locked", ""
    kept = outside_ready.kept_of(found)
    row = connection.execute(ROW, (kept.org_id, kept.repo, kept.number)).fetchone()
    same = row[4] == {} and row[2] == kept.head_sha and row[3] == (kept.facts or {}).get("base_ref")
    before = row[5] if same else None
    outcome = kept.ready_outcome or ""
    reason: str | None = None
    settled = False
    if kept.ready_head == kept.head_sha and outcome not in READY_AGAIN:
        # on its way, or ended after the last read, which may be older than the Ready it wrote
        unseen = kept.read_at is None or kept.read_at < row[7]
        settled = not outcome or outcome in outside_ready.IN_FLIGHT or unseen
        reason = None if settled else READY_ENDED
    else:
        reason = _lift_refusal(connection, kept, row, scope)
    if reason is not None:
        return None if before == HELD_PREFIX + reason else ("hold", reason)
    if before is not None:
        return "end", ""
    if not settled and outside_ready.fresh(kept, now) is not None:
        return "ready", ""
    if not settled:
        outside_ready.due_now(connection, kept, outside_ready.FACTS_UNAVAILABLE, now)
    return None


def _lift(
    context: Any, row_id: Any, *, follow: bool = True, change: outside_follow.Change = outside_follow.unnamed
) -> str | None:
    """Mark a finished draft ready for whose head GitHub can show no check (`outside_ready.mark`; the hub's writer
    writes it, `outside_write`), or hold it with the reason, so none waits unnoticed: nobody else lifts it, since its
    session waits for checks that never come. The same outcomes as `_unchecked`, and `ready`. Most passes change
    nothing, so the first look takes no audit lock."""
    scope = github_access.scope_for(context.config)
    if scope is None:
        return None
    try:
        now = context.clock()
        with transaction(context.pool) as connection:
            step = _lift_step(connection, row_id, scope, now)
        if step is None or step[0] == "locked":
            return None if step is None else "locked"
        with change() as written, outside_hold.announced(context.pool, follow=follow) as connection:
            wait_audit_lock(connection)  # before the row (`_one`)
            before = connection.execute(HELD, (row_id,)).fetchone()
            step = None if before is None else _lift_step(connection, row_id, scope, now)
            if before is None or step is None:
                return "locked" if before is None else None
            word, reason = step
            if word == "hold":
                _bare(connection, before, reason, now)
            elif word == "end":
                connection.execute(CHECKED, (row_id,))
                outside_hold.wake()  # nothing holds it any more: the next pass marks it
            else:
                kept = outside_ready.kept_of(connection.execute(outside_ready.HELD, (row_id,)).fetchone())
                operation = UUID(uuid7(int(now.timestamp() * 1000)))
                outside_ready.mark(connection, kept, head=kept.head_sha, operation=operation, actor=None, now=now)
                LOG.info("records.outside_merge ready repo=%s number=%d", kept.repo, kept.number)
            written([row_id])
            return word
    except Exception:  # one row's failure never stops the others
        LOG.exception("records.outside_merge lift row=%s failed", row_id)
        return "failed"


class Finished(NamedTuple):
    """What one `finished_later`, `appeared` or `own_branches` left."""

    locked: frozenset[UUID]
    """The rows another transaction still holds."""
    failed: frozenset[UUID]
    """The rows whose write failed."""


def finished_later(context: Any, org: UUID, finds: _Finds) -> Finished:
    """Hold the heads of `org` a review record finished after their last read, for which GitHub names no check, and end
    that hold where a merge blocker or a start of the light checks came since (`FINISHED_LATER`), so the page says so
    with that event and not with the next read (KONZEPT E-105). It goes on past a row another transaction holds or whose
    write failed, so neither keeps the rows behind it waiting. The rows that changed after their last read go to
    `finds`, also one it could not write."""
    outcomes: dict[UUID, str | None] = {}
    after = UUID(int=0)
    while True:
        with transaction(context.pool) as connection:
            rows = connection.execute(FINISHED_LATER, {"org": org, "after": after, "limit": LIMIT}).fetchall()
        for row_id, later, word in rows:
            change = finds.change if later else outside_follow.unnamed
            write = _lift if word == "ready" else _unchecked
            outcome = outcomes[row_id] = write(context, row_id, follow=False, change=change)
            if later and outcome in ("locked", "failed"):
                finds.unwritten([row_id])
        if len(rows) < LIMIT:
            return _finished(outcomes)
        after = rows[-1][0]


def _finished(outcomes: Mapping[UUID, str | None]) -> Finished:
    locked, failed = (
        frozenset(row_id for row_id, outcome in outcomes.items() if outcome == name) for name in ("locked", "failed")
    )
    return Finished(locked, failed)


def _appeared(context: Any, row_id: UUID, head: str) -> str | None:
    """Write the check a delivery named at the `head` of the row (`APPEARED`) and end its hold `no_checks` in the same
    transaction, announced; also a hold whose newest read does not say that the head has no check (`CHECK_TOLD`).
    `locked` and `failed` as of `_unchecked`. Neither is audited, so nobody waits for the audit lock."""
    told = {"id": row_id, "head": head, "now": context.clock()}
    try:
        with outside_hold.announced(context.pool, follow=False) as connection:
            if connection.execute(HELD, (row_id,)).fetchone() is None:
                return "locked"
            if connection.execute(APPEARED, told).rowcount == 0:
                return "end" if connection.execute(CHECK_TOLD, told).rowcount else None
            if connection.execute(UNCHECKED, (row_id,)).fetchone() == ("end",):
                connection.execute(CHECKED, (row_id,))
            return "end"
    except Exception:
        LOG.exception("records.outside_merge check of row=%s failed", row_id)
        return "failed"


def appeared(context: Any) -> Finished:
    """Bring the rows up to date for whose head a delivery of GitHub named a check since the pass before
    (`outside_checks.TOLD`). A row another transaction holds or whose write failed is told again for the next pass."""
    outcomes: dict[UUID, str | None] = {}
    for row_id, head in outside_checks.TOLD.take():
        outcome = _appeared(context, row_id, head)
        if outcome in ("locked", "failed"):
            outcomes[row_id] = outcome  # of two heads of a row the one that is not written yet
            outside_checks.TOLD.add([(row_id, head)])
    return _finished(outcomes)


def base_refusal(read: object, base: str) -> str | None:
    """Why the base of the hub's newest read (`facts.base_ref`, `outside_read.QUERY`) stops a merge at the base of the
    build `base` (module docstring, step 3; the review findings of #2558): `base_unread` when the read names none,
    `release_base` for a release base, `base_moved` for another base than the build's, so a pull request retargeted
    after its build is never asked; None when the read names the build's base."""
    found = read.get("base_ref") if isinstance(read, Mapping) else None
    if not isinstance(found, str):
        return "base_unread"
    if released(found):
        return "release_base"
    return None if found == base else "base_moved"


def open_to_a_person(row: Any, now: datetime) -> str | None:
    """The first open rule of the row's build into a release base that a person's merge waits for
    (`contract.OPEN_TO_A_PERSON`), so `release_base` says that only a person's merge is missing; `facts` without a
    fresh build."""
    facts = facts_of(row, now)
    if facts is None:
        return "facts"
    rules = ((code, test) for code, test in CHECKS if code in merge_contract.OPEN_TO_A_PERSON)
    return next((code for code, missing in rules if missing(facts, conditions(), now)), None)


def _refusal(connection: Any, row: Any, now: datetime, scope: Any) -> str | None:
    """Why the job asks the merge executor for nothing for the held `row` (module docstring, step 3), None when it
    asks."""
    org, repo, base, head = UUID(str(row[1])), str(row[3]), str(row[6]), str(row[5])
    if not outside_ready.reached(scope, org, repo) or outside.listed(connection, org, repo) is not None:
        return outside_read.OUT_OF_SCOPE
    found = connection.execute(ROW, (org, repo, int(row[4]))).fetchone()
    if found is None:
        return "pull_unknown"
    if released(base):
        return open_to_a_person(found, now) or "release_base"
    moved = base_refusal(found[10], base)
    if moved is not None:
        return moved
    assessment, codes = judged(found, repo, now)
    if assessment.verdict == "merge" and assessment.head_sha == head:
        return OPT_OUT if _off(found) else None
    return named(codes) if codes else _withheld(assessment)


def _enqueued(connection: Any, row: Any, now: datetime) -> str | None:
    """Ask the merge executor for the held `row`'s head once (`requests.enqueue_automatic`); its refusal's reason, None
    when it was asked.

    The caller holds the audit lock (`_one`). Others take it last: a request holds the lock of the pull request
    (`requests.lock_pull`), and the executor and a person's cancel hold the row of the live request, which the insert
    of the ask waits for (the unique key `merge_request_live`). So the ask waits for no lock longer than
    `automerge.HAND_OVER_LOCK_TIMEOUT`, as the hand-over of auto-merge: a pull request another one works on is `BUSY`,
    and its savepoint leaves nothing behind."""
    head = str(row[5])
    key = f"o{UUID(str(row[0])).hex}{head[:20]}"
    previous = connection.execute("SELECT current_setting('lock_timeout')").fetchone()[0]
    try:
        with connection.transaction():
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (automerge.HAND_OVER_LOCK_TIMEOUT,))
            requests.enqueue_automatic(
                connection,
                UUID(str(row[2])),
                origin=requests.OUTSIDE,
                repo=str(row[3]),
                number=int(row[4]),
                base=str(row[6]),
                head_sha=head,
                key=key,
                now=now,
            )
            connection.execute("SELECT set_config('lock_timeout', %s, true)", (previous,))
    except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
        return BUSY
    except HubError as error:
        return _code((error.detail or {}).get("reason") or error.code)
    return None


def _ask(connection: Any, row: Any, now: datetime, scope: Any) -> str:
    """Step 3 of the module docstring for a held row: `asked`, the reason it keeps, `gone` when the build or the ask
    changed since the pass read it, or `BUSY`, which keeps nothing: the next pass asks again."""
    head = str(row[5])
    if row[7] != head or row[8] == head or row[9] is not None:
        return "gone"
    reason = _refusal(connection, row, now, scope) or _enqueued(connection, row, now)
    if reason == BUSY:
        return BUSY
    if reason is not None:
        _hold(connection, row, reason, now)
        return reason
    connection.execute(ASKED, {"id": row[0], "head": head})
    return "asked"


def _one(pool: Any, pending: Any, now: datetime, scope: Any) -> str:
    """Step 3 of the module docstring for one row; the name it is counted by. The audit lock comes before the row, as in
    a registration and in `outside_write.settle`: the other order could end in a deadlock that loses a hold or a
    refusal."""
    try:
        with outside_hold.announced(pool) as connection:
            wait_audit_lock(connection)
            row = connection.execute(HELD, (pending[0],)).fetchone()
            return "locked" if row is None else _ask(connection, row, now, scope)
    except Exception:  # one row's failure is logged and never stops the others
        LOG.exception("records.outside_merge row=%s failed", pending[0])
        return "error"


def run_pass(pool: Any, now: datetime, scope: Any) -> dict[str, int]:
    """One pass of the job (module docstring, step 3); the count of each outcome. A row whose hold the job
    `records.outside_follow` ended is asked again here on its build while that is fresh."""
    fresh = now - timedelta(seconds=hubfacts.MAX_AGE_S)
    with transaction(pool) as connection:
        rows = connection.execute(CANDIDATES, {"fresh": fresh, "limit": LIMIT}).fetchall()
    counted: dict[str, int] = {}
    for pending in rows:
        name = _one(pool, pending, now, scope)
        counted[name] = counted.get(name, 0) + 1
    if counted:
        LOG.info("records.outside_merge %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass while the hub acts outside the core repositories and its merge executor runs (module
    docstring); off, nothing."""
    if not outside_read.acting_in(context) or not merge_inputs.enabled(context.config.features):
        return {}
    return run_pass(context.pool, context.clock(), github_access.scope_for(context.config))


def judge_again(pool: Any, org: UUID) -> int:
    """Judge who can merge the held pull requests of `org` no judgement of that kind is kept of
    (`outside_follow.UNJUDGED`), from the facts the row has; the number judged. A setting or a role that commits
    meanwhile wakes the job, whose next pass lets these rows follow as well."""
    judged_rows = 0
    while True:
        with outside_hold.announced(pool, follow=False) as connection:
            rows = connection.execute(AGAIN, {"org": org}).fetchall()
            for row_id, repo, number, hold in rows:
                found = merger_at(connection, org, str(repo), int(number), str(hold))
                _who, kept, person = ("person", "person", False) if found is None else found
                connection.execute(JUDGED, {"id": row_id, "who": kept, "person": person})
        judged_rows += len(rows)
        if len(rows) < AGAIN_ROWS:
            return judged_rows


@dataclasses.dataclass
class _Watch:
    """What the job `records.outside_follow` knows of how its passes began, in the process alone, as the relay of the
    webhooks does (`agent_hub.webhooks.relay._Watch`)."""

    started: bool = False
    """Whether a pass of this process ran: its first one writes what changed while no process listened, no lost
    wake."""
    owed: bool = False
    """Whether the pass before failed as a whole and was no timed one: what began it counts for the next one too."""
    excused: frozenset[UUID] = frozenset()
    """The rows no pass could write so far, because the write failed or another transaction held the row, and whose
    change is accounted for: what began the pass that found them counts for them, or that pass was a timed one and named
    them in `late`. Each until it is written, and no other row."""
    tries: int = 0
    """The passes in a row that left a row another transaction held."""
    broken: dict[UUID, int] = dataclasses.field(default_factory=dict)
    """How often the write of each row failed since it was written last. A pass that found the row locked neither counts
    nor forgets it, and no other row uses up its tries."""
    late: list[tuple[UUID, float]] = dataclasses.field(default_factory=list)
    """The rows no wake announced that a pass found, written or not, each with the end of that pass (`monotonic`): a
    wake of theirs may still come, so a later pass judges them (`_lost`). A row found again after it was written, also
    in the same pass, had another change and stands here once more (`_Finds`)."""


WATCH = _Watch()
SEEN = (
    "records.outside_follow row=%s behind without a wake so far: the timed pass noticed it, and a later line of this"
    " process says whether its event was lost; without one the process ended first"
)
"""The log line of each such row at once, before the transaction that writes it commits: `_Watch.late` ends with the
process, and a row that was written is not found again, so this line is what stays of it after a restart."""
LOST = (
    "records.outside_follow row=%s found by the timed pass: no wake announced the change of a link, a role or a"
    " review record (a defect of the event path)"
)
"""The log line of a hold only a timed pass found behind (KONZEPT E-105, CONTRIBUTING.md, the hard rule of events,
point 6)."""
IN_DOUBT = (
    "records.outside_follow row=%s found by the timed pass: a wake came right after it, of this change or of"
    " another one (a defect of the event path, if of another one)"
)
"""The log line of such a hold when a wake followed within `WAKE_SECONDS`: a wake does not say what changed, so it may
be the one of this hold, whose change had just committed, or hide that there was none."""


class _Finds:
    """The rows one pass finds behind and nobody accounted for yet (`WATCH.excused`): one entry for each transaction
    that writes a row, as each followed a change of its own, and one for a row it leaves unwritten. What excuses a row
    excuses it once. Each is logged (`SEEN`) and kept (`WATCH.late`) as it is found, a written one before its commit,
    so neither the end of the process nor a failure later in the pass loses one. A pass that is not `timed` finds
    nothing: a wake began it, or it writes what changed while no process listened."""

    def __init__(self, timed: bool) -> None:
        self.timed = timed
        self.first = len(WATCH.late)
        self.excused = set(WATCH.excused)
        """What still excuses a row in this pass."""
        self.opened: set[UUID] = set()
        """The rows accounted for in this pass that it has not written."""

    def _find(self, row: UUID) -> None:
        if row in self.excused:
            self.excused.discard(row)
            return
        LOG.warning(SEEN, row)
        WATCH.late.append((row, monotonic()))

    @contextmanager
    def change(self) -> Iterator[outside_follow.Written]:
        """One transaction that writes rows (`outside_follow.Change`). When it fails, its rows are named already, so
        the next write of each is of the same change."""
        rows: list[UUID] = []
        kept = False

        def written(found: Iterable[UUID]) -> None:
            if self.timed:
                for row in found:
                    rows.append(row)
                    self._find(row)

        try:
            yield written
            kept = True
        finally:
            if not kept:
                self.opened.update(rows)

    def unwritten(self, rows: Iterable[UUID]) -> None:
        """Rows that still have to follow, each once."""
        for row in rows if self.timed else ():
            if row not in self.opened:
                self._find(row)
                self.opened.add(row)

    def end(self, left: frozenset[UUID] | None) -> None:
        """The pass is over: its rows wait for their wake from now on, and those that are `left` and accounted for are
        excused in the next pass. None after a failure, which tells nothing of the other rows: what excused them
        stays."""
        ended = monotonic()
        found = [row for row, _at in WATCH.late[self.first :]]
        WATCH.late[self.first :] = [(row, ended) for row in found]
        if left is None:
            if self.timed:
                WATCH.excused = frozenset(self.excused | self.opened)
        else:
            WATCH.excused = left & WATCH.excused.union(found) if self.timed else left


def _lost(now: float, wake: float | None) -> None:
    """Log each row a timed pass found behind (`WATCH.late`), once it can be judged. `wake`: when the first wake came
    since the pass before this one began, None without one until `now`. One that came at once (`WAKE_SECONDS`) may be
    of the change of the row, or of another one (`IN_DOUBT`), however long that pass went on; a later one is of
    another change, and the event of the row was lost (`LOST`). So no wake hides a lost event. While the wake may still
    be on its way, a pass that only looks again for another row (`_retry`) judges nothing."""
    until = now if wake is None else wake
    waiting = []
    for row, found in WATCH.late:
        recent = until - found <= WAKE_SECONDS
        if recent and wake is None:
            waiting.append((row, found))
        else:
            LOG.warning(IN_DOUBT if recent else LOST, row)
    WATCH.late = waiting


def _retry(locked: frozenset[UUID], failed: frozenset[UUID]) -> None:
    """Ask for the next pass after the shortest wait a row needs: while another transaction holds one, and for each of
    the first `len(RETRIES)` failures of a row (`WATCH.broken`). After these a row that fails asks for no early pass any
    more and waits for the timer. That bounds what it asks for, not how often it is tried: every pass tries every row,
    also one that a locked row or a wake began."""
    WATCH.tries = WATCH.tries + 1 if locked else 0
    WATCH.broken = {row: WATCH.broken.get(row, 0) + (row in failed) for row in failed | (locked & WATCH.broken.keys())}
    steps = [min(WATCH.tries, len(RETRIES))] if locked else []
    steps += [WATCH.broken[row] for row in failed if WATCH.broken[row] <= len(RETRIES)]
    if steps:
        next_pass(outside_hold.FOLLOW_JOB, RETRIES[min(steps) - 1])


def follow(context: Any) -> int:
    """The job `records.outside_follow`, woken by whoever changed a link or a role or gave a review record
    (`outside_hold.wake`): the holds follow now (`outside_follow.settle`, and `finished_later` for a head without a
    check), under the switches of `sweep`; the number of holds ended. A row another
    transaction holds is no reason to wait for the timer: the next pass begins after the next of `RETRIES`, until
    nothing is left. What the timer alone finds was announced by nobody and is logged, at once (`SEEN`) and once it is
    judged (`_lost`)."""
    if not outside_read.acting_in(context) or not merge_inputs.enabled(context.config.features):
        return 0
    scope = github_access.scope_for(context.config)
    if scope is None:
        return 0
    now = monotonic()  # before the look for a wake: one that is noted after it came later than this
    wake = outside_hold.first_wake()
    _lost(now, wake)
    timed = WATCH.started and wake is None and not WATCH.owed
    WATCH.started, WATCH.owed = True, not timed
    org, finds = UUID(str(scope.org_id)), _Finds(timed)
    left: frozenset[UUID] | None = None
    try:
        checks = appeared(context)
        finished = finished_later(context, org, finds)
        own = own_branches(context)
        again = judge_again(context.pool, org)
        done = outside_follow.settle(context.pool, org, finds.change)
        finds.unwritten(done.left)
        if done.ended:  # a draft whose last hold ended with a setting or a role is marked ready now
            # it looks at every such row again, so what it left is what is open; `settle` named its rows already
            finished = finished_later(context, org, _Finds(timed=False))
        locked = finished.locked | checks.locked | own.locked | done.left
        failed = finished.failed | checks.failed | own.failed
        left = failed | locked
    finally:
        finds.end(left)
    WATCH.owed = False
    _retry(locked, failed)
    if done.ended or again:
        LOG.info("%s ended %d holds, judged %d again", outside_hold.FOLLOW_JOB, len(done.ended), again)
    return len(done.ended)


JOBS = (
    Job("records.outside_merge", INTERVAL_SECONDS, sweep, initial_delay_seconds=INTERVAL_SECONDS),
    Job(outside_hold.FOLLOW_JOB, FOLLOW_SECONDS, follow, initial_delay_seconds=INTERVAL_SECONDS, wakeable=True),
)
