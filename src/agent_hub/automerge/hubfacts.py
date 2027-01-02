"""The facts of auto-merge, built by the hub from its own reader (ADR-1316 P5, decision A; ADR-695 section 10).

Before, the watching device read the facts of every candidate's head with the shared company installation on every
tick of its keeper (`agent_runner.github.automerge.read_facts`), which spent the budget every session operation needs
(incident of 2026-12-15). Now the hub reads them itself, with its own read-only App (ADR-1137) and the hub's copies of
the device's rules (`agent_hub.automerge.rules`, each with a parity test against its original):

- **Read** (`AppRead`, `rules.read.GitHubRead`): REST `GET`s of the reader's App client (`GitHubApp.rest`), each a
  conditional request with the ETag of its last answer - a `304` costs no budget -, a paged list read page by page
  (`per_page` 100), a file of a branch decoded from base64. Every answer that carries code - a comparison, a pull
  request's files with patches, a commit with its files, a git blob - is read without its ETag and kept in no
  client's cache (`github_app.carries_code`, E-67; task 01a29f27, where such answers filled the production reader's
  cache), so each such read costs budget; the configuration files of a branch stay kept, one counted read per tip.
  A git blob (`BLOBS`, the baselines of the visual carry, ADR-1525) is not kept even for the pass; the carry therefore
  keeps the PNG verdict of each blob SHA (`guard_reviews.VERDICTS`, no content) and reads a blob once, not on every
  build. The other code-bearing answers stay only for the pass that read them (below), which ends with its builds. One
  `AppRead` serves the builds of one pass and gives an answer it read in the last `MEMO_S` again without a request:
  the rules of a build read the pull request, its files and the checks of its head several times, and the builds of a
  repository its branch rules and the files of its base (incident of 2026-12-22); only the last read of the pull
  request, which finds a head that moved, always asks (`AppRead.fresh`; where the deliveries prove the head, only a
  build that judged the text or the base's definition asks), and a git blob is never kept there either.
  The builds share only what no delivery about a commit or a pull request changes (`_COMMON_RE`). The checks, statuses
  and workflow runs of a commit and the lists of a pull request belong to the build that asked them (`one_build`): two
  pull requests can have one head, and a workflow run that arrived between their builds was missing in the second one's
  facts, which then said `light_missing` (ADR-2939, follow-up of #3313).
  The code-bearing answers fixed by their own SHAs - a commit and a comparison of two commits - stay across passes
  without any patch (`SETTLED`): before, every rebuild of facts that merely aged read them again as counted reads of
  the REST budget, since none of them has an ETag (follow-up of #2576, 2026-12-24); now a head that did not move
  costs none of them. The files of a pull request come from the comparison of its base's and its head's SHA, whose
  paths, states and counts stay without any code (`AppRead._pull_files`): GitHub's own list names no head in its path,
  so a kept one could serve another head (three reviews of #2617), and it is read, one counted read per 100 entries,
  only where no comparison is asked for the files (a fork, or `COMPARE_FILES` counted files or more) or the comparison
  does not read, names other figures than GitHub for the pull request, or has `COMPARE_FILES` entries or more, which
  may be cut, also for fewer counted files (a type change is two entries and one file, `_file_facts`). The comparison
  of the same pair asked only for its merge base (`declared.merge_base`) takes no file from its page and is asked
  whatever the count.
- **A file a repository does not have** (`AppRead._file`): GitHub's `404` carries no ETag, so it cost each rebuild one
  counted read per missing file; now it is kept, for good at a commit's SHA and confirmed by the free listing of its
  directory at a branch.
- **Checks of a draft** (`heldchecks`, `HELD`): the check runs, statuses and workflow runs of a draft's head come from
  the hub's own rows of the webhooks while these are current by that module's rules; the lists of every pull request a
  merge may follow for, and of GitHub's merge commit, are read from GitHub.
- **Build** (`build`): the facts of the pull request's current head in the words of the facts contract, step by step
  as `read_facts` read them, with the same failing value of each fact that does not read; a failure of the codes of
  `rules.read.HOLDING` is raised, never a failing value. Not built: `criteria`, which the hub's merge executor checks
  right before its write with the workgroup's kept constraints (`agent_hub.mergepolicy.constraints.KeptCriteria`,
  ADR-1316 D-7 as amended on 2026-12-19; no device checks it since WP-29a), and the facts of a link (`named_checks`,
  the head and facts keys), which the decision takes from the kept row and `hub.core_check` (`facts_of`).
- **Triage** (ADR-1467): the build of the pull request of a task in the working mode `coordinator` (`Due.coordinated`)
  adds the fact `triage`, the coordinator's view of the red checks (`agent_hub.coordinator.checks`), and while the
  switch `hub_pr_orchestration` is on the build of every pull request does: the planner re-runs a red run only on it
  (`agent_hub.prflow.facts`), also of a measuring run or of a pull request no task leads. Auto-merge's decision does
  not read it (`facts_of` takes only the fields of `Facts`).
- **Merge assessment** (ADR-1688): while the switch `merge_executor` is on, every build adds the inputs of the merge
  assessment (`agent_hub.mergepolicy.inputs`, the key `merge_policy`: the trusted profile and the state of the
  release gate the organization's setting names for the base, and of every check its rulesets require); auto-merge's
  decision does not read them either.
- **Fork approval** (ADR-1661 step 5): the build of a fork's head adds the fact `fork_approval` (`FORK_APPROVAL`,
  `fork_approval`): whether the trusted `.github/pr-guard.json` enables `workflow_approval`, whether the opener is
  listed in its `one_review_authors`, whether the guard's report waiver of a public repository holds
  (`public_ci_on_github`), whether the head changes no workflow, action or `.github/pr-guard.json`, whether the guard
  enforces A38 on the base (`evaluate_a38_scope`) and whether no counted review comment is one the visual baseline
  carry keeps from an earlier head (`REVIEWS_ON_HEAD`). The pull request orchestration approves the held runs of the
  head on it (`agent_hub.prflow.facts`); auto-merge's decision does not read it.
- **Release hold** (ADR-1821 section 7): the build of the release pull request into `main` of DFXswiss/agent that
  GitHub does not report as clean adds the fact `review_hold` (`agent_hub.automerge.release_hold`) when only the
  missing approving review holds it, which a merge request of origin `release` waits for; auto-merge's decision does
  not read it.
- **Ignored test rows** (ADR-3374): where the merge rule of the repository and the base asks for it
  (`mergerules.repairing`), the build of a pull request that ignores a row of the list of test runs longer than its
  base does judges the time and the task its entry names
  (`agent_hub.automerge.ignores`); what does not hold is a failed check of the head.
- **Control checks judged by the hub** (ADR-3826): where the organization's merge rule selects the database change
  notice for the repository (`mergerules.noticing`, read once when the build is taken, `_Job.noticing`) the build
  judges `rules.database_notice.CHECK` from the pull request text and the changed files it read itself
  (`database_notice.judge`), whether or not the trusted lifecycle still requires its workflow; the hub dispatches no
  workflow of such a repository, so no run would come. One that did not pass is a failed check of the head (`checks`,
  `red_checks`, `triage`, `checks.LIGHT_ALONE`), named with its reason under `check_details.HELD`, while what the light
  checks alone say stays beside it (`ignores.LIGHT_KEY`); the triage keeps what it says of the other checks, so no
  repair job goes out while they still run. While the workflow has no run on the head and the lifecycle names exactly
  the one check the judgement implements (`database_notice.stands_for`), the judgement, passed or not, stands in for
  that run and its check wherever the lifecycle is read (`_stands_in`: `lifecycle_open`, `light_missing`,
  `not_started`, `checks.RUNNING`, `triage`, and the light-check rule through `judged`); a run of it that exists, or
  another or renamed job of it, decides as before. The judgement alone is no check that ran.
- **Skipped runs of deleted workflows** (ADR-695, addendum of 2026-12-31): a branch from before its base deleted a
  workflow still starts it. The check suite of such a run is left out (`_left_out`) only when GitHub concluded each of
  its workflow runs and each of its listed check runs `skipped`, GitHub's lists of the jobs of these runs prove each of
  the check runs to be one of the jobs (`_jobs_alone`; GitHub adds a check run a workflow writes with its token to any
  suite of GitHub Actions on the commit), no list of them was cut (`Cut`), and for the file of each
  workflow run three answers at one commit, the tip of the base, hold: the listing of the workflows does not name it
  (`_base_workflows`), the comparison with the head names all files of the pull request (`_file_facts`) and it neither
  as new nor as old name (`_changed_at`), and the trusted lifecycle, at the tip of the default branch, names it nowhere
  as one that counts (`_configured`); a default branch that is not the base must not list it either. Whatever is
  unknown keeps the run a check of the head, and so does a path or an ID out of GitHub's form (`_is_path`,
  `_WORKFLOW_FILE_RE`, `_github_id`, `ODD_SUITE`); a comparison or a list of jobs that proves nothing is asked again by
  the next build (`UNFIT`). What the task is told of a run that stays a check, `_place` says alone, with the table of
  all causes, and for how long at most as unread, `Doubt`. The end of the build reads those tips again, and where one
  is another commit or does not read, or where the repository has another default branch now, the build is `Moved`
  (`_still`): the head stays held until the next build, which judges the new state. The workflow runs are read for a
  head with a skipped check run whatever the lifecycle names. A push to the base makes the kept facts due like every change of it ("Due"),
  so a held pull request needs no push of its own.
- **Light checks the platform runs** (ADR-3826, amendment of 2026-12-28): a head of a repository of
  `coordinator.light.PLATFORM` needs the aggregate status of the CI controller (`light.STATUS`, `agent/ci`) on the head
  itself, whatever its lifecycle requires. It counts only from the controller's account (`light.controller`) and only
  under the digest of the base's current `.agent/ci.json` in front of its description (`_aggregate`, with the words of
  `rules.gate`: `status_of`, `version_of`, `version_in`, as `green_of` and `own_states` count it): the controller's
  newest status of that context replaces whatever GitHub's combined status shows for it, so a status of another
  account neither passes nor fails the head. Without one that counts `checks` does not pass, `light_missing` is true,
  and it is named as not started, or, where something else stands there, held with its reason under
  `check_details.HELD` (`_aggregate_missing`): another account's status, one of an earlier definition (the controller
  checks the head again under the current one) or what did not read. A pending or failed one of the controller counts
  like every status. Before, only the run of the required workflow that never came kept such a head from merging
  before its light checks had begun. The build judges one consistent state (Review 2 of #3884): the definition at
  the tip of the base branch, whose SHA the build reads itself (`_tip`, `_definition`), as the controller does, not at
  GitHub's `base.sha` of the pull request, which does not follow the branch (#4579), and never by the base's name;
  GitHub's list of the head's statuses newest first, page by page only until the controller's newest one, each page
  asked only after the one before it was answered (no page after the first is warmed, `_ahead`) and the order checked
  (`_newest_own`); and that list only where its newest status of the context is the one the head's combined status,
  or the mirror in its place, shows (`_agrees`). Where they disagree nothing counts better than the worst of them and
  the build notes `DISAGREED`; where the aggregate did not read it notes `UNREAD`: either build is not remembered and
  is built again at the waits of `told.AGAIN_S`. A definition GitHub does not find at the tip counts as none only once
  it said so twice, `DEFINITION_SETTLES_S` apart (`AppRead._defines`, #4601). The controller may report
  the aggregate as a check run of the platform's App instead of a status, or as both (ADR-871 section 10): its newest
  check run of that name counts under the same rules, with the digest in its `external_id`, and where both stand
  `_deciding` says which one counts. Of
  every other check of the App, and that of the migrations, a run that did not pass is left out of the head's lists
  where a clearly newer green status of the App stands beside it, or where it says it is no check any more
  (`_counting`), so every judgement of the head counts the same ones. The statuses and the App's own check runs of the
  checks the base's definition at that same tip names `heavy`, or named so at GitHub's `base.sha` and has removed
  since, are left out, also for GitHub's word `unstable`: no heavy check runs in the CI, so what stands there is a
  leftover (`_heavy`, ADR-4552). The facts keep their contexts
  (`leftovers.KEY`), so the stored CI of the pull request, a workgroup's constraint on green checks and the checks a
  link names leave the same statuses out without a read of their own.
- **The last read** (`build`, `_still`): the build ends with a read of the pull request asked of GitHub; a head, a
  base, a text or a number of changed files other than those the build judged raises `Moved`, so no facts stay judged
  on older inputs (an edit of the text that removes the line of the notice, at the same head). A build that judged the
  notice or the aggregate reads it at GitHub whatever the deliveries prove (`_last_read`), compares GitHub's figures of
  the files as well, and raises `Moved` where the base branch, whose tip it reads again, moved to a commit whose
  definition differs (`_tip_judged`); a base that moved with the same definition keeps the build, so a busy
  `develop` starves none. The facts keep the tip read last (`BASE_TIP`), and the merge executor writes no merge while
  the hub knows another head of a listed base (`at_tip`, #4601). A build that left out skipped runs of deleted
  workflows also reads the pull request at GitHub and raises `Moved` for every other tip and for another default
  branch, in any repository; one read of the base's tip serves both, and its facts keep that tip as well, so a push
  that brings the workflow back stops the merge before the next build.
  A build whose base the notice's rule selects also proves that a moved base left the files it judged as they were:
  the comparison of the new base's SHA with the head must name exactly those files (`_files_moved`), else `Moved`,
  since another merge base can swap an ordinary file for a migration with the same figures (Review 2 of #3884). A
  list out of form on either side (an entry not as GitHub sends it, such as a renamed file without its old name or
  with its own name as old name, or a path named twice other than as a removal and an entry that makes it anew)
  proves no file and moves it as well; a build whose own list is out of form judges the notice as for a cut list and
  compares nothing (`_formed`, `_formed_files`, `_judged_files`, Reviews 2 of #4212, #4245 and #4264). GitHub counts
  the two entries of a type change as one file (`_file_count`, Review 1 of #4264). The next pass builds again from
  what GitHub answers then.
- **Rows of the heavy runs** (ADR-3478): every build names their state (`checks.ROWS`). Where a merge rule of the
  repository asks for it (`mergerules.verified_rows`), only the light workflow's own report on exactly this head
  decides it (`agent_hub.automerge.heavyrows`); elsewhere a commit status of that name counts as it stands.
- **Visual carry by records** (docs/platform/pull-request-records.md, the kind `visual_review`): while the switch
  `records_decide` is on, `build_due` reads the visual review records of the due heads in one statement and the build
  of a head that has some adds the fact `visual_carried` (`agent_hub.automerge.visual_carry`), which the review
  columns count (`review_columns`).
- **Class by records** (docs/platform/pull-request-records.md, "What follows a record instead of a comment"): while
  the switch `records_decide` is on, no review comment confirms a declared class: the build keeps a declared class
  whose mechanical checks hold as `none` with `class_unconfirmed` and the class it owes (`head_class`, the fact
  `class_owed`), and every decision on the kept facts takes the confirmations from the counted review records of the
  head in the statement that reads the review columns (`review_columns.confirmed_class`).
- **Draft hold by records** (docs/platform/pull-request-records.md, "With the record deciding"): while the switch
  `records_decide` is on, no review comment releases a person's draft hold: the build keeps a hold that holds with the
  time the person set it (`rules.draft_hold.held_since`, the fact `draft_held_at`), and every decision on the kept
  facts releases it when the Review 1 record of exactly the head is newer, read in the same statement
  (`review_columns.released`).
- **Built with the switch** (`review_columns.BUILT`): every build while `records_decide` is on marks its facts, and
  while it is on facts without the mark that may carry a class or the end of a hold only a review comment decided are
  not `fresh` (`review_columns.comment_decided`), so no decision takes them from a build of the switch off - in a
  repository in scope, where the records decide (`Kept.in_scope`); out of scope the comments decide, so such facts stay
  fresh there as before. The build itself runs only in scope: `due` takes only pull requests of a listed, coordinated
  repository (`r.unlisted_at IS NULL AND r.coordinated`, the expression of `Kept.in_scope`), so the class, the hold
  and the mark of the switch are never built for a repository out of scope.
- **Kept** (`hub.core_pull_facts`, one row per pull request, `keep`): the head, the base, the facts, whether the
  check runs and statuses of the head and of GitHub's merge commit read (`checks_read`), the merge commit's SHA, the
  time of the build and the reader's newest time of the pull request it was built after (`source_read_at`), or the
  failure that left no facts. The check runs and statuses are kept once (E-67): the head's are the reader's
  `hub.core_check` rows, the merge commit's are written there as rows of its SHA by the build (`_merge_checks`); a
  link's named checks are computed from those rows when it is decided (`named_checks`).
- **Due** (`due`): an open pull request of a listed core repository that a link of an open task names (an involvement
  row with a task link of `hub.core_pull_task`, ADR-1137 section 6) and that is not set `off`, or the pull request of
  a task with the working mode `coordinator` (ADR-1417, `_COORDINATED`), or one a live merge request of the hub's
  merge executor names (ADR-1688, `_REQUESTED`), or the release pull request `staging` -> `main` of DFXswiss/agent
  (ADR-1821, `_RELEASE`), or the one a measuring run wrote (ADR-2852, `_MEASURED`), or, while `records_decide` is on,
  one whose current head has a review record (`_RECORDED`: the orchestration assesses every open pull request on these
  facts, also one no task link names), when it has no row yet, its head moved, the reader recorded
  a change since the build (`hub.core_pull.changed_at` - a change of the pull request's row, of a check run or status of
  its head or of an A38 review comment, by the reconciliation, a read or a webhook delivery, or a delivered
  GitHub review (`pulls.handoff.OUTDATED`) - after `source_read_at`; a reconciliation that changes nothing is none),
  or the build is older than `REBUILD_S` (GitHub's merge commit and the
  workflow runs, which the reader does not follow; mostly `304`s) or names no state of the rows of the heavy runs or no
  evidence of the current version (`_UNNAMED`), as the build of an earlier release - never on every pass; a pull
  request that cannot be merged as it is ages after `REBUILD_UNMERGEABLE_S` instead. The builds go by `_RANK`, the
  least recently built first within a rank: a live merge request or the release, then one that may be
  finished by the reader's own rows (both reviews clean at the head, no failed check) or was taken out of draft, a head
  without facts (no build yet, a moved head), any other change since the build, and only then the rebuilds of facts that
  merely aged, a finished pull request's first. Reviewed pull requests whose facts are older than `RENEW_S` take turns
  with the mere changes (`_RENEW_TURN`, `_RENEWAL_RANK`; incident of 2026-12-26: on a busy day the changes never
  ended, so the facts of the finished ones expired and the hub merged none of them).
  At the start of each pass the reader builds the changes, up to `URGENT_PER_PASS` (`urgent`), then, after its own
  reads, up to `PER_PASS` of all; `CONCURRENT` builds read at once, and each takes the next due pull request when it
  starts, so a change written meanwhile is the next build (incident of
  2026-12-22: least recently built first alone, about two builds a minute for 360 open pull requests that nearly all
  changed, left a finished pull request in a queue of an hour; incident of 2026-12-24: the rebuilds of the finished pull
  requests that merely aged came before every other change and filled every pass of seven builds one after another, so
  the facts of changed heads were an hour old or never built). The reader measures what waits (`look`) and logs an
  error for a head whose change waits longer than `LATE_S` or whose facts are older than `BOUND_S`. The facts of every
  open pull request, a draft included, stay within `BOUND_S`: older than `OVERDUE_S` they take the renewals' turns after
  the reviewed ones, and the job `pulls.ready` builds them while nothing a merge waits for is due (`OVERDUE_PER_CALL`).
  While its guard is slow one build reads at a time and, but for one renewal every `SLOW_RENEW_S`, only changes are
  built. The builds run on the reader's loop and budget (`agent_hub.pulls.reader`), in the lane `read` of
  the hub's meter, and REST (resource `core`) but for one GraphQL read: the merge settings of a repository whose REST
  answer hides them (`AppRead.merge_settings`). The build of a coordinator's pull request whose head GitHub
  reports as conflicting also lists the files both sides changed, while the switch `coordinator_base_merge` is on
  (`_CONFLICTED`, `agent_hub.coordinator.basemerge`, ADR-1469); auto-merge decides nothing on that list.
- **Decided on** (`kept_many`, `facts_of`): the `conditions.Facts` of a link of a core repository for the decision,
  from the row of its pull request only while it is `fresh`: built for exactly the current head
  (`hub.core_pull.head_sha`) without a failure since, at most `MAX_AGE_S` ago, after the reader's newest change of the
  pull request (`changed_at` not after `source_read_at`: a review that requests changes, a red check or a red guard
  written after the build's read makes the facts stale until the next build), and while the reader reads the
  repository (not throttled, no read error, no failed read but GitHub's rate limit), and never while they name no state
  of the rows of the heavy runs (`checks.ROWS`), nor while their judged evidence is of another version or, for a
  repository whose light checks the platform runs or that a rule of the notice selects now, of none
  (`EVIDENCE_CHECK`, `evidenced`, `mergerules.NOTICE_OWED`), nor while GitHub had not
  computed the merge state (`decidable`, `MERGEABLE_UNREAD`). A Ready alone does not make the facts of its head old:
  they take the new draft and the merge state GitHub answers then (`agent_hub.automerge.readied`, `_carry`, ADR-3487);
  every other change does, also one beside the Ready. Else none - the decision then
  names why (`agent_hub.automerge.reads`: the reader's state first, then the build's failure, else `not_read_yet`), and
  nothing is ordered. The head key is the hub's own (`head_key`: the repository, the number and the head SHA hashed),
  the facts key the hash of the facts it decided on (`facts_key`); orders carry the head SHA in the clear as well
  (ADR-1137 section 8: the hub sees the core repositories' pull requests in the clear).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import contextvars
import copy
import hashlib
import importlib
import itertools
import json
import logging
import re
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import MappingProxyType
from typing import Any, LiteralString, TypeGuard, cast
from urllib.parse import quote
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import (
    admins,
    basestate,
    buildhours,
    check_details,
    declared,
    heavyrows,
    heldchecks,
    holds,
    ignores,
    mergerules,
    mirrored,
    owners,
    readied,
    release_hold,
    review_columns,
    rulesrelease,
    selfmerge,
    standing,
    takenin,
    unchanged,
    visual_carry,
)
from agent_hub.automerge.conditions import Conditions, Facts, without_review
from agent_hub.automerge.rules import checks, database_notice, gate, guard_config, methods, migrations, paths, reviews
from agent_hub.automerge.rules.read import Params, is_holding
from agent_hub.automerge.rules.visual_copy import APP_LOGINS
from agent_hub.coordinator import basemerge, noted
from agent_hub.coordinator import checks as coordinator_checks
from agent_hub.coordinator import light as platform_light
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.deliveryledger import ledger
from agent_hub.dfx_app import ci_checks, display
from agent_hub.features import FINDING_CLASSES, HUB_PR_ORCHESTRATION
from agent_hub.ghmirror import ci as mirror_checks
from agent_hub.jobs import wake
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.openpulls import noted as guard_noted
from agent_hub.operations.releases import RELEASE_BASES, RELEASE_HEADS
from agent_hub.pulls import core_repos, derive, leftovers, result_rows
from agent_hub.pulls import metrics as pull_metrics
from agent_hub.pulls.github_app import RECONCILE_SECONDS, GitHubApp, GitHubAppError, KeptAnswers, RestAnswer
from agent_hub.pulls.sync import TICK, end_apart, ended_runs, lock_head, new_id
from agent_hub.pulls.told import TOLD, again
from agent_hub.records import store as record_store
from agent_hub.release import text as release_text

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.automerge")
PAGE = 100
MAX_AGE_S = 600
"""Kept facts older than this are not decided on (module docstring, "Decided on"): GitHub's merge commit and the
workflow runs, which the reader does not follow, may have changed since."""
HUB_STATUS = checks.HUB_STATUS
"""The commit status the hub's pull request orchestration writes with its explanation (`agent_hub.prflow.plan.CONTEXT`,
ADR-1661 step 5): like the verdicts on A38 it is no check of the head, so neither `checks` nor `red_checks` reads it."""
REBUILD_S = 300
"""A kept build older than this is read again (module docstring, "Due"; mostly answered `304`), well before
`MAX_AGE_S`, so a link whose pull request does not change keeps fresh facts."""
PER_PASS = 24
"""The pull requests the reader builds facts of after its own reads in one pass at most (`build_due`); `PASS_S` bounds
the time of the call as well. How many builds a call makes follows from the time of a build: it starts new builds
for `PASS_S`, so with `CONCURRENT` at once and builds of 20 seconds (the replay of 2026-12-24) eight, with one at a
time (`at_once`) two. The changes come first in any case (`_RANK`), and a rebuild of a head that did not move reads
none of the code-bearing answers `SETTLED` keeps again; it still reads the comparisons with a base branch of H-54
(`coordinator.basemerge`) and GitHub's own file list where the comparison of the files does not serve
(`AppRead._pull_files`)."""
CONCURRENT = 4
"""The builds of one pass that read at once (`build_due`, `at_once`), each its reads one after another: at most this
many requests of the builds are in flight at a time. While the reader's guard is slow (fewer than `SLOW_BELOW` points
remain, `agent_hub.pulls.github_app.RateGuard`), and with a client that sends synchronously (`concurrent_reads`), one
build reads at a time; while slow only changes are built, but for one renewal every `SLOW_RENEW_S`."""
FILE_PAGES = 30
MAX_FILES = 3000
"""GitHub lists at most this many files of a pull request: a list that long may be cut (`protected`)."""
CHECK_PAGES = 10
"""At most this many pages of a commit's check runs (`merge.CHECKS_SHOWN` 1,000); more is a cut list."""
NAME_LENGTH = 1024
WORKFLOW_PAGES = 10
MAX_APPROVALS = 100
DEFAULT_BASES = ("develop",)
MIGRATIONS = "agent/migrations"
CLASSES_PATH = ".github/auto-merge.json"
PROTECTED_KEY = "protected_paths"
WORKFLOWS = "changes_workflows"
"""The fact whether the head changes a file below `WORKFLOWS_DIR` against its base (`changes_workflows`): from the file
list the build reads anyway (`changed_files`, the old path of a rename and a removed file included), null (not known)
for a list that may be cut or does not read. The merge executor reads it of exactly the pinned head right before a
write, so the writer asks GitHub for the permission `workflows` for true and not known
(`agent_hub.merging.policy.Pinned.workflows`, ADR-1759 section 3)."""
WORKFLOWS_DIR = ".github/workflows/"
RULE_MODULES = ("gate", "guard", "guard_config", "migrations", "policy", "text")
"""The rule modules that read through the backbone (`agent_hub.automerge.rules.__init__`, the interface)."""
MERGE_GATE: Mapping[str, str] = MappingProxyType({})
"""The repositories (full name, lower case) whose merges need agent CI's merge gate on the hub (spec 16 section 18.1
step 7), each with the account whose statuses the gate counts (`<slug>[bot]` of the app that posts agent CI's
statuses), declared by a reviewed change of this module (WP-29a, RG-04; the hub's own setting of MQ-15, which WP-20
moves to the hub's CI settings). The build runs the gate for exactly these (`_gate_holds`), so their kept facts carry
`checks` `failure` while the gate holds the head, and the hub's merge executor, which assesses the kept facts
(`agent_hub.mergepolicy.engine`), refuses such a head; until WP-29a a device's own `merge_gate` of `ci/area.json` gated
its merge call instead, which no device makes any more. Empty: no repository is gated, as a device without `merge_gate`
answered."""
NAMED_LIGHT = frozenset(entry.key for entry in core_repos.load() if entry.when_reached)
"""The repositories (full name, lower case) that must require a light check: the core repositories that wait for the
App (ADR-2869), whose checks this repository's documents cannot promise. A head of one whose trusted
`.github/pr-guard.json` is missing or requires no light workflow has `checks` `failure` (`_gate_holds`), so "no checks"
never counts as green."""
SHA_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
BLOBS = "/git/blobs/"
"""The part of a REST path that names a git blob: read without keeping its answer (`AppRead.get`)."""


class Moved(Exception):
    """What the facts were judged on moved while they were read (`_still`): no facts, the next build reads the new."""


class Unbuilt(Exception):
    """The facts cannot be built at all: `code` names why (`config_invalid`, `pull_invalid`)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------------------------- the read


LIGHT_UNREAD = "light_unread"
"""The kept fact, only ever `True`, of a build that could not read whether the light checks of the head ran: the checks
of the head or the merge commit, or the workflow runs while the lifecycle requires workflows. `light_missing` is false
then as well, so the start of the light checks (`agent_hub.prflow.start`) tells unknown from not missing by this fact.
No part of auto-merge's facts key or decision (`facts_of`)."""
MIGRATIONS_UNREAD = "migrations_unread"
"""The kept fact, only ever `True`, of a build whose `migrations` is `failure` because the checks of the head or the
migration series of the base did not read, not because a migration failed: the status of a resting task
(`agent_hub.attention.pulls`) tells the two apart by it. No part of auto-merge's facts key or decision (`facts_of`)."""
MIGRATIONS_SHOWN = "migrations_shown"
"""The kept fact with what a page shows for the migrations of the head (`_migrations_shown`), absent while nothing is
judged. The build works it out, a read only passes it on (`agent_hub.pulls.read`, KONZEPT E-101), and facts of a build
from before this field show nothing. No part of auto-merge's facts key or decision (`facts_of`)."""
CHANGES_BY = "changes_by"
"""The kept fact with GitHub's IDs of the reviews that request changes now, absent while none does: the coordinator
orders each request once (`agent_hub.coordinator.finish`). No part of auto-merge's facts key or decision
(`facts_of`)."""
CHANGES_UNREAD = "changes_unread"
"""The kept fact, only ever `True`, of a build whose `changes_requested` is true because the reviews did not read, not
because someone requests changes. No part of auto-merge's facts key or decision (`facts_of`)."""
MERGEABLE_UNREAD = "mergeable_unread"
"""The kept fact, only ever `True`, of a build whose `mergeable` is false because GitHub had not computed yet whether it
can merge the open pull request, which is no draft (`uncomputed`), also after the waits of `MERGEABLE_WAITS`. No merge
is decided on such facts, neither that the head may be merged nor that it may not (`decidable`), and the pull request is
built once more (`_unread`; ADR-3487). The governed release pull request keeps GitHub's own words instead
(`GITHUB_MERGE`)."""
MEMO_S = 30
"""How long `AppRead` gives an answer again without asking GitHub, in seconds of the reader's clock (module docstring,
"Read"), an answer about a commit or a pull request only within its build (`one_build`): far shorter than any rebuild
(`REBUILD_S`) and than the age of facts the decision takes (`MAX_AGE_S`), long enough for the builds of one pass."""


def _query(params: Params | None) -> tuple[tuple[str, str], ...]:
    """The query of a read as part of the memo's key (`AppRead.memo`)."""
    return tuple(sorted((name, str(value)) for name, value in (params or {}).items()))


SETTLED_MAX = 4096
SETTLED_MAX_BYTES = 16 * 1024 * 1024
"""The answers and the characters of their compact JSON `SETTLED` keeps at most, the least recently used dropped first
(`KeptAnswers`); the memory of the parsed answers is a few times the characters (hint of Review 2 of #2617)."""
_SETTLED_RE = re.compile(
    r"/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/"
    r"(?:(?:git/)?commits/[0-9a-f]{40}|compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40})"
)
"""The code-bearing answers fixed by the SHAs in their path (`SETTLED`): one commit, also as a git object
(`/git/commits/`, `basestate`), or a comparison of two commits."""
_TREE_RE = re.compile(r"/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/git/trees/[0-9a-f]{40}")
"""A git tree by its own SHA: names, modes and SHAs, no content."""

_COMMON_RE = re.compile(
    r"/repos/[^/]+/[^/]+(?:/(?:rules/branches|contents|git/trees|compare|collaborators)/.+|/contents"
    r"|/commits/[0-9a-f]{40})?"
)
"""The answers the builds of one pass share (`AppRead.memo`): the repository, the rules and files of a branch, the
permission of a person, and what a SHA in the path fixes. Any other answer, one of a new path among them, belongs to one
build."""

_ANNOTATIONS_RE = re.compile(r"/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/check-runs/[0-9]+/annotations")
"""The annotations of a check run, which the rules ask only of one that ended (`coordinator.checks`); an empty list is
not kept, since the annotations may follow the end."""

_JOBS_RE = re.compile(r"/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/actions/runs/[0-9]+/attempts/[0-9]+/jobs")
"""The jobs of one attempt of a workflow run. `_jobs_of` asks its one page only of a skipped run and keeps no answer
that proves nothing: a check run added to the suite later is none of the jobs kept, so it stays a check."""


def _fixed(path: str, query: tuple[tuple[str, str], ...]) -> bool:
    """Whether the SHAs of a read fix its answer (`SETTLED`): a commit, a comparison of two commits, a git tree, a file
    or directory at a commit's SHA, the annotations of a check run that ended, or the jobs of a skipped run as
    `_jobs_of` asks them (`_JOBS_RE`). Before, only the first two were kept:
    a file at a commit was asked again by every build, for free (`304`) but with a request each (4,208 of them in 24
    minutes on 2026-12-26, with those of branches, which `standing` keeps)."""
    if _CONTENTS_RE.fullmatch(path) is not None:
        return len(query) == 1 and query[0][0] == "ref" and _SHA_IN.fullmatch(query[0][1]) is not None
    if _JOBS_RE.fullmatch(path) is not None:
        return query == _query({"per_page": PAGE})
    return any(form.fullmatch(path) is not None for form in (_SETTLED_RE, _TREE_RE, _ANNOTATIONS_RE))


SETTLED = KeptAnswers()
"""The code-bearing answers fixed by their own SHAs that the builds read again and again for a head that did not move -
its commit and the comparisons of two commits (H-35, H-37, H-38, H-41, H-48, H-51) -, kept across the passes of
the process without any patch (`_bare`), so no code stays beyond its caller (E-67) and a rebuild of facts that
merely aged reads none of them again. Each of them is a counted read of the REST budget, also when nothing changed
(`github_app.carries_code`: no ETag). The comparisons of a conflicting head with its base branch (H-54,
`coordinator.basemerge`) name the branch, not a SHA, so no answer of them is kept and every such build reads them.
GitHub's own list of the files of a pull request (H-16, H-33, H-46) is never kept here: GitHub lists them at
whatever head it holds when asked, which no path names, and three reviews of #2617 found three ways a kept list of
one head served another (a push during the build, a push away and back within it, a file named after the head's SHA).
Kept instead is what the comparison of the base's and the head's SHA says of the files (`AppRead._pull_files`), an
answer those two SHAs fix, as paths, states, SHAs and counts alone. The first slot of an entry is the time it was kept
(ISO); a reader of another thread takes `_SETTLED_LOCK`."""
_SETTLED_LOCK = threading.Lock()


def _bare(path: str, value: Any) -> Any:
    """What `SETTLED` keeps of a commit or a comparison: only what the rules read of it, never a `patch` (E-67). Of a
    comparison the relation, the counts, the merge base, the SHAs of its commits and its files (`_bare_files`), of a
    commit its SHA, its parents and its committer's time, of one read as a git object its SHA, its parents, its author's
    address and what GitHub says of its signature (`basestate`). Before, only the patches were left out: the texts,
    accounts and signatures of up to 250 commits stayed in every kept comparison, so the 16 MiB of `SETTLED` held only a
    few dozen of them and most were dropped before the next build asked again. Any other answer stays as it is."""
    if _SETTLED_RE.fullmatch(path) is None or not isinstance(value, dict):
        return value
    if "/git/commits/" in path:
        return basestate.bare_commit(value)
    if "/compare/" not in path:
        committer = _obj(_obj(value.get("commit")).get("committer"))
        parents = value.get("parents")
        return {
            "sha": value.get("sha"),
            "commit": {"committer": {"date": committer.get("date")}},
            "parents": [{"sha": _obj(item).get("sha")} for item in parents] if isinstance(parents, list) else [],
        }
    found = {name: value[name] for name in ("status", "ahead_by", "behind_by", "total_commits") if name in value}
    if "merge_base_commit" in value:
        found["merge_base_commit"] = {"sha": _obj(value["merge_base_commit"]).get("sha")}
    if isinstance(value.get("commits"), list):
        found["commits"] = [{"sha": _obj(item).get("sha")} for item in value["commits"]]
    if "files" in value:
        found["files"] = _bare_files(value["files"])
    return found


_PULL_FILES_RE = re.compile(r"(/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/pulls/([0-9]+)/files")
COMPARE_FILES = 300
"""The files GitHub names in a comparison at most, all on its first page. A page of this many entries or more may be
cut and never stands in for a list (`_file_facts`, `_files_moved`), whatever it holds: a pull request with this many
counted files or more asks no comparison for its files, and one with fewer whose comparison has this many entries or
more (a type change is two entries and one file) falls back after it; both are listed page by page
(`AppRead._pull_files`), as elsewhere in the repository (Review 1 of #4289)."""
_CONTENTS_RE = re.compile(r"(/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+)/contents/(.+)")
LISTING_MAX = 1000
"""GitHub's contents API lists at most this many entries of a directory: a listing this long may be cut."""
FILE_FACTS = ("filename", "previous_filename", "status", "sha", "additions", "deletions", "changes")
"""What is kept of a changed file, beside whether it changes only `-- requires:` lines (`_file_facts`)."""


def _bare_files(files: object) -> Any:
    """The files of a comparison without any code: `FILE_FACTS`, and whether a patch that was there changes only
    `-- requires:` lines (`migrations.REQUIREMENTS_ONLY`), read while it is; None for a list out of form."""
    if not isinstance(files, list):
        return None
    kept = migrations.REQUIREMENTS_ONLY
    return [
        {name: item[name] for name in FILE_FACTS if name in item}
        | {kept: item.get(kept) is True or migrations.requirements_only(item)}
        if isinstance(item, dict)
        else None
        for item in files
    ]


def _file_facts(files: object, pull: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The files of a comparison without any code (`_bare_files`); None unless they are the files of `pull` by GitHub's
    own figures of the same head: as many files, added and deleted lines; None for a page of `COMPARE_FILES` or more
    entries, which may be cut, and for a list out of form (`_formed_files`), with a name that is no path (`_is_path`) or
    with a figure that is no count (`_is_count`; a file without one adds none). It is the one judgement of whether a
    comparison names all files of the pull request: where it says None the paginated list is read (`_compared`), and no
    skipped run of a deleted workflow is left out over it (`_changed_at`)."""
    if not isinstance(files, list) or len(files) >= COMPARE_FILES or not _formed_files(files):
        return None
    names = ("additions", "deletions")
    lines = [[item.get(name, 0) for item in files] for name in names]
    figures = [pull.get(name) for name in ("changed_files", *names)]
    if not all(map(_is_path, paths_of(files) or ())) or not all(map(_is_count, [*figures, *lines[0], *lines[1]])):
        return None
    if [_file_count(files), *map(sum, lines)] != figures:
        return None
    return cast(list[dict[str, Any]], _bare_files(files))


def _shas(answer: Mapping[str, Any]) -> set[str] | None:
    """The commits a comparison names (those of its head that are not of its base), None unless it names all."""
    commits = answer.get("commits")
    if not isinstance(commits, list) or answer.get("total_commits") != len(commits):
        return None
    found = [_obj(item).get("sha") for item in commits]
    return {sha for sha in found if isinstance(sha, str)} if all(isinstance(sha, str) for sha in found) else None


def _rebased(old: Mapping[str, Any], moved: Mapping[str, Any]) -> dict[str, Any] | None:
    """The comparison of the new base with a head, from the kept one of the old base with the same head (`old`) and the
    one of the old base with the new base (`moved`); None where the two do not prove it.

    The proof: the new base descends from the old one (`ahead`, `behind_by` 0) and both comparisons name all of their
    commits. The commits of the new base are then those of the old base and the ones `moved` names. When none of these
    is a commit of the head, the head and the new base share exactly the commits the head and the old base shared, so
    their merge base, the files since it and the head's own commits are the same; only the base has more commits of its
    own. So a push to a base costs one comparison for all of its open pull requests, not one each."""
    own, news = _shas(old), _shas(moved)
    behind, ahead = old.get("behind_by"), old.get("ahead_by")
    if own is None or not news or moved.get("status") != "ahead" or moved.get("behind_by") != 0:
        return None
    if own & news or type(behind) is not int or type(ahead) is not int or ahead != len(own):
        return None
    return {**old, "behind_by": behind + len(news), "status": "diverged" if ahead else "behind"}


TIPS: contextvars.ContextVar[standing.Tips] = contextvars.ContextVar("hubfacts_tips", default=MappingProxyType({}))
"""The proven tips of the branches of the repository whose facts this context builds (`standing.tips`); none: every
file of a branch is read from GitHub."""
HELD: contextvars.ContextVar[heldchecks.Head | mirrored.Mirrored | None] = contextvars.ContextVar(
    "hubfacts_held", default=None
)
"""The pull request whose facts this context builds as GitHub's deliveries hold it (`mirrored`), or the checks of a
draft alone (`heldchecks`) where they do not prove the rest; None: every list is read from GitHub."""


FAULTS: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("hubfacts_faults", default=None)
"""The failures other than `not_found` the reads of the build in this context met, None outside one: a rule may turn one
into a failing value, so such facts are built again (`_remember`)."""
DISAGREED = "disagreed"
"""The fault of a build two of whose reads of the same thing disagree (`_disagreed`): GitHub's list of the head's
statuses and its combined status, or the hub's mirror in its place, name another newest aggregate (`_aggregate`). Such a
build judged no one consistent state: what it read counts no better than the worst of the two, it is never remembered
(`_remember` takes no build with a fault), and it is built once more like after a failure that passes (`PASSING`)."""
UNREAD = "aggregate_unread"
"""The fault of a build whose aggregate did not read (`_aggregate`): the controller's account did not load, the base's
definition or GitHub's list of the head's statuses did not read, or that list was not in GitHub's order. The head is
held as unread, which says nothing about it and passes with its cause, so the build is not remembered and is built once
more like after a failure that passes (`PASSING`); before, it was remembered and renewed for up to an hour after the
cause was gone (task of Review 2 of #3884)."""
UNPROVEN = "definition_unproven"
"""The failure of a read of one of `SETTLING` at a commit GitHub answered `404` for once, too early to be taken for a
missing file (`AppRead._defines`)."""
UNFIT = "comparison_unfit"
"""The fault of a build that asked which workflows the pull request changes itself and got a comparison that does not
read, a `404` among them, or does not fit the pull request (`_changed_at`): it may be of before GitHub knew the commit
or counted the files. So it is with a list of jobs that does not prove each check run of a skipped run to be one of them
(`_jobs_alone`). The head is held, the answer is not kept, and the build is not remembered, so GitHub is asked again
(`PASSING`) and not only once the facts were renewed for an hour (`unchanged.WHOLE_S`)."""
DOUBTED = "checks_doubted"
"""The fault of a build that tells the task of a check it could not decide on as unread, although the time of that doubt
runs (`Doubt`): such a build is not remembered, so the facts are not renewed past the end of that time without a build
(`unchanged.WHOLE_S`). It brings no build forward (`PASSING`)."""
PASSING = frozenset({"timeout", "unreachable", "unavailable", DISAGREED, UNREAD, UNPROVEN, UNFIT})
"""The failures of a read that say nothing about the pull request and pass by themselves. Facts built over one may carry
a failing value nobody can change (`checks` `failure`, no merge method), so they are built once more at the waits of
`agent_hub.pulls.told.AGAIN_S` (`_build_one`) instead of standing until they aged: 0, 4, 15 and 60 seconds, then no
more until an event or the ordinary rebuild, so a lasting cause makes no loop of builds."""


DEFINITION_SETTLES_S = 30
"""How long a first `404` of one of `SETTLING` at a commit is no missing file yet (`AppRead._defines`), and how long an
answer that proves nothing about a skipped run is none the task is told of (`AppRead.lasted`). GitHub's lag
after a push is a matter of seconds, and the last wait of `told.AGAIN_S` ends after it, so the build that asks again
comes by itself, without an event."""
UNREAD_LASTS_S = 600
"""How long a check a build could not decide on is told as unread (`Doubt`): two ordinary rebuilds (`REBUILD_S`), so
one failed read, or one outage of GitHub of a few minutes, tells nobody of a red check. The first build after it is due
within `REBUILD_UNMERGEABLE_S`."""
SETTLING = frozenset({gate.PATH, guard_config.CONFIG_PATH, WORKFLOWS_DIR.rstrip("/")})
"""What the builds read at the tip of a branch that was just pushed: the definition of the checks (`_definition_file`),
and for the skipped runs of deleted workflows the trusted configuration and the listing of the workflows
(`_left_out`)."""


def _fault(word: str) -> None:
    """Note the fault `word` for the build in this context (`FAULTS`); outside one nothing is noted."""
    faults = FAULTS.get()
    if faults is not None:
        faults.append(word)


def _disagreed() -> None:
    """Note `DISAGREED` for the build in this context (`FAULTS`); outside one nothing is noted."""
    _fault(DISAGREED)


BUILD: contextvars.ContextVar[int] = contextvars.ContextVar("hubfacts_build", default=0)
"""The number of the build that runs in this context (`one_build`), 0 outside one."""
_BUILDS = itertools.count(1)


@contextlib.contextmanager
def one_build() -> Iterator[None]:
    """The reads of one build, of its `warm` and of what follows it: an answer about a commit or a pull request
    (every path but `_COMMON_RE`) is given again only in here. The build begins after the deliveries that made it due,
    so it never meets an answer from before them (ADR-2939). Whoever builds more than one pull request with one
    `AppRead` runs each in its own."""
    token = BUILD.set(next(_BUILDS))
    try:
        yield
    finally:
        BUILD.reset(token)


Key = tuple[str, str, tuple[tuple[str, str], ...], int]
"""The key of a kept answer (`_key`)."""


def _key(kind: str, path: str, query: tuple[tuple[str, str], ...] = ()) -> Key:
    """The key of a read in `AppRead.memo`: `one` answer or a whole `list`, path, query, and the build it belongs to, 0
    for an answer the builds share (`_COMMON_RE`)."""
    return (kind, path, query, 0 if _COMMON_RE.fullmatch(path) is not None else BUILD.get())


async def _heard(answer: Awaitable[Any]) -> Any:
    """`answer`, its failure noted in `FAULTS`."""
    try:
        return await answer
    except GitHubAppError as error:
        faults = FAULTS.get()
        if faults is not None and error.code != "not_found":
            faults.append(error.code)
        raise


@dataclass(eq=False)
class Ground:
    """What one answer rests on. It belongs to the read that gave the answer and goes with it into `AppRead.memo`, so
    whoever gets the answer notes this and never what a later read of the same address found (Review 2 of #3676)."""

    asked: datetime
    """When the answer was asked, or an older answer it follows from (`AppRead._missing`)."""
    begun: int
    """The number of the changes said until then (`standing.Standing.begin`)."""

    def follows(self, other: Ground) -> None:
        """The answer follows from another one as well, so it is no newer than that one."""
        self.asked, self.begun = min(self.asked, other.asked), min(self.begun, other.begun)


GROUND: contextvars.ContextVar[Ground | None] = contextvars.ContextVar("hubfacts_ground", default=None)
"""What the answer of the read that runs in this context rests on (`AppRead._fly`); None outside one."""


def _outdated(key: Key, ground: Ground) -> bool:
    """Whether a delivery said a change of a repository or of a rule since the answer of `key` about one was asked: the
    builds of the pass after it read what holds now, never the kept answer (Review 2 of #3700)."""
    return standing.REPOSITORY_RE.fullmatch(key[1]) is not None and ground.begun != standing.STANDING.begin()


class Cut(list[Any]):
    """The entries of a list under a key (check runs, workflow runs) that GitHub does not prove to be all: a page named
    more in `total_count` than the pages gave, or none (`_all_given`). It is judged like any other list, but what the
    list does not name may still exist, so no skipped run of a deleted workflow is left out over it (`_left_out`). A
    list the hub's own rows answer (`HELD`) is given only where these are proven whole, so it is never one."""


def _all_given(found: list[Any], totals: list[object]) -> bool:
    """Whether the entries of all pages are as many as the highest `total_count` a page named, each counted once by
    GitHub's ID: an entry that arrives between two pages moves an older one onto the next page, which then names it
    twice and hides that the new one is missing. An entry whose ID is none of GitHub's (`_github_id`) counts as none."""
    counts = [total for total in totals if _is_count(total)]
    idents = {_github_id(_obj(item).get("id")) for item in found} - {None}
    return len(counts) == len(totals) and len(idents) >= max(counts)


@dataclass(frozen=True, eq=False)
class Flight:
    """A read on its way, with what its answer will rest on."""

    ground: Ground
    task: asyncio.Future[Any]


class AppRead:
    """`rules.read.GitHubRead` over the reader's App client (module docstring, "Read"). One instance serves the builds
    of one pass (`build_due`) and gives an answer it already read in the last `MEMO_S` again without a request
    (`memo`): the rules of one build read the same pull request, its files and the checks of its head several times,
    and the builds of one repository read the same repository, branch rules and files of the base (incident of
    2026-12-22: each build was 30 to 40 sequential reads, about two builds a minute). What a delivery changes, the
    checks of a commit and the lists of a pull request, is given again only within one build (`one_build`). A
    `not_found` is kept like an answer; every other failure, a hold of the budget among them, is not, and neither is a
    git blob (E-67). `fresh` always asks GitHub: the build's last read of the pull request, which finds a head that
    moved during the build.
    `clock` is the reader's own (`context.clock`, the time of its pass and of the facts it keeps)."""

    def __init__(
        self,
        app: GitHubApp,
        clock: Callable[[], datetime],
        *,
        settled: KeptAnswers | None = None,
        stands: standing.Standing | None = None,
    ) -> None:
        self.app = app
        self.stands = stands
        """The answers about the repository and its branches the builds share (`standing.STANDING`, which `build_due`
        and `build_told` hand over); None: none, every read as before."""
        self.clock = clock
        self.memo: dict[Key, tuple[datetime, Any, Ground]] = {}
        """The kept answers by their key (`_key`), with the time they were asked and what they rest on."""
        self.asked = 0
        """The requests sent to the App client (a page is one), for the measurement of a pass."""
        self.settled_cache = settled
        """The settled answers this read keeps and gives across passes (`SETTLED`, which `build_due` hands over); None:
        none, every read as before."""
        self.settled = 0
        """The code-bearing answers given from `SETTLED` instead of a counted request, for the measurement of a pass."""
        self.stood = 0
        """The answers given from the ones the builds share (`standing`), for the measurement of a pass."""
        self.held = 0
        """The lists of a draft's checks given from the hub's own rows (`HELD`), for the measurement of a pass."""
        self.flying: dict[Key, Flight] = {}
        """The reads in flight by the key of `memo`: a build that asks the same while another's read is on its way
        waits for that answer instead of sending its own (hint of Review 2 of #2576). A read leaves when it ended, not
        when the caller that began it was cancelled."""
        self.waited: set[str] = set()
        """The pull requests whose merge state was waited for (`computed`): once for each read, never twice."""

    async def _settled(self, kind: str, path: str, query: tuple[tuple[str, str], ...], ask: Callable[[], Any]) -> Any:
        """`ask`'s answer through `SETTLED` where its own SHAs fix it (`_fixed`): the kept answer without a request,
        else `ask`'s, kept there as `_bare` leaves it; any other read is `ask`'s. A commit whose signature GitHub could
        not check yet is not kept (`basestate.unsettled`): its SHA does not fix that word."""
        cache = self.settled_cache
        if cache is None or not _fixed(path, query):
            return await ask()
        key = (f"{kind}:{path}", query)
        now = self.clock()
        with _SETTLED_LOCK:
            kept = cache.get(key)
            if kept is not None:
                cache.move_to_end(key)
        if kept is not None:
            self.settled += 1
            answer = copy.deepcopy(kept[1])
            return answer if kind == "list" else RestAnswer(answer, kept[2], cached=True)
        answer = await ask()
        data = answer if kind == "list" else answer.data
        link = "" if kind == "list" else answer.link
        if data != [] and not ("/git/commits/" in path and basestate.unsettled(data)):
            self._settle(kind, path, query, _bare(path, data), link=link, now=now)
        return answer

    def _settle(
        self, kind: str, path: str, query: tuple[tuple[str, str], ...], bare: Any, *, link: str, now: datetime
    ) -> None:
        """Keep `bare` in `SETTLED` as the answer of a read (`_settled`)."""
        cache = self.settled_cache
        if cache is None:
            return
        size = len(json.dumps(bare, separators=(",", ":"), default=str))
        with _SETTLED_LOCK:
            cache.keep((f"{kind}:{path}", query), (now.isoformat(), bare, link), size, SETTLED_MAX, SETTLED_MAX_BYTES)

    async def _stands(self, kind: str, path: str, query: tuple[tuple[str, str], ...], ask: Callable[[], Any]) -> Any:
        """`ask`'s answer through the answers the builds share (`standing`): the repository, the rules of a branch, and
        a file or directory of a branch whose tip the build knows (`TIPS`); any other read is `ask`'s. A file GitHub
        does not find is kept like one it finds."""
        ground = None if self.stands is None else self.stands.ground(path, query, TIPS.get(), self.clock())
        if self.stands is None or ground is None:
            return await ask()
        key = (f"{kind}:{path}", query)
        now, begun = self.clock(), self.stands.begin()
        kept = self.stands.get(key, ground, now)
        if kept is not None:
            self.stood += 1
            if kept[0] is None:
                raise GitHubAppError("not_found", 404)
            answer = copy.deepcopy(kept[0])
            return answer if kind == "list" else RestAnswer(answer, kept[1], cached=True)
        try:
            answer = await ask()
        except GitHubAppError as error:
            if error.code == "not_found" and ground:
                # as old as the listing of its directory where that says so (`_missing`)
                own, rests = GROUND.get(), Ground(now, begun)
                if own is not None:
                    rests.follows(own)
                self.stands.keep(key, ground, (None, ""), asked=rests.asked, begun=rests.begun)
            raise
        found = (answer, "") if kind == "list" else (answer.data, answer.link)
        if found[0] is not None:
            self.stands.keep(key, ground, found, asked=now, begun=begun)
        return answer

    async def _file(self, path: str, query: tuple[tuple[str, str], ...], ask: Callable[[], Any]) -> Any:
        """`ask`'s answer of a file or directory at a ref (`/contents/`), without asking again for one GitHub did not
        find: a `404` has no ETag, so every rebuild paid for each file a repository does not have. What was missing is
        kept in `SETTLED`. At a commit's SHA it stays missing for good, kept only once GitHub gave that commit after
        the `404`, so no failure of the access is taken for a missing file. At a branch the listing of its directory
        says whether it is still missing (`_missing`), a conditional request that is free while the directory stays the
        same; a listing that names it, or may be cut, asks for the file as before. One of `SETTLING` at a SHA is
        missing only once GitHub said so twice (`_defines`)."""
        cache, match, ref = self.settled_cache, _CONTENTS_RE.fullmatch(path), dict(query).get("ref")
        if cache is None or match is None or ref is None or len(query) != 1:
            return await ask()
        key, fixed = (f"missing:{path}", query), _SHA_IN.fullmatch(ref) is not None
        if fixed and match.group(2) in SETTLING:
            return await self._defines(key, f"{match.group(1)}/commits/{ref}", ask)
        with _SETTLED_LOCK:
            known = key in cache
            cache.move_to_end(key)
        if known and (fixed or await self._missing(path, ref)):
            self.settled += 1
            raise GitHubAppError("not_found", 404)
        try:
            return await ask()
        except GitHubAppError as error:
            if error.code != "not_found":
                raise
            if fixed and not await self._commit(f"{match.group(1)}/commits/{ref}"):
                raise
            with _SETTLED_LOCK:
                cache.keep(key, (self.clock().isoformat(), None, ""), 1, SETTLED_MAX, SETTLED_MAX_BYTES)
            raise

    async def _defines(self, key: tuple[str, Any], commit: str, ask: Callable[[], Any]) -> Any:
        """`ask`'s answer of one of `SETTLING` at a commit's SHA (`_file`, #4601). It is read at the tip of a branch
        right after a push (`_tip`), when a part of GitHub may still answer `404` for a file that is there. As a
        missing file that answer would, until the tip moves, hold every head of the base as judged under another
        definition or over a listing that never reads, or let one judged under no definition or configuration at all
        pass. So a first `404` proves nothing: it is `UNPROVEN`, kept with its time once GitHub gave the commit, and
        answered without a request for `DEFINITION_SETTLES_S`; then GitHub is asked once more, and a second `404` is
        final as for any other file. The build meanwhile holds the head as unread and is built again soon (`PASSING`).
        A repository that really has no such file so costs two requests of it and one of the commit for each tip, never
        one for each build."""
        cache = cast(KeptAnswers, self.settled_cache)
        with _SETTLED_LOCK:
            kept = cache.get(key)
            cache.move_to_end(key)
        if kept is not None:
            if kept[1] is None:  # said twice
                self.settled += 1
                raise GitHubAppError("not_found", 404)
            if self.clock() < datetime.fromisoformat(kept[1]) + timedelta(seconds=DEFINITION_SETTLES_S):
                self.settled += 1
                raise GitHubAppError(UNPROVEN, 404)
        try:
            answer = await ask()
        except GitHubAppError as error:
            if error.code != "not_found":
                raise
            if kept is None and not await self._commit(commit):
                raise GitHubAppError(UNPROVEN, 404) from None
            now = self.clock().isoformat()
            with _SETTLED_LOCK:
                since = now if kept is None else None
                cache.keep(key, (now, since, ""), 1, SETTLED_MAX, SETTLED_MAX_BYTES)
            if kept is None:
                raise GitHubAppError(UNPROVEN, 404) from None
            raise
        with _SETTLED_LOCK:
            cache.drop(key)  # GitHub gives the file now
        return answer

    async def _missing(self, path: str, ref: str) -> bool:
        """Whether the listing of its directory at the branch says that `path` does not exist (`_file`). What the answer
        of `path` rests on follows from that listing (`_kept`)."""
        directory, _, name = path.rpartition("/")
        try:
            listing = (await self._rest(directory, {"ref": ref})).data
        except GitHubAppError as error:
            _swallow(error)
            return error.code == "not_found"
        if not isinstance(listing, list) or len(listing) >= LISTING_MAX:
            return False
        names = [_obj(entry).get("name") for entry in listing]
        return all(isinstance(found, str) for found in names) and name not in names

    async def _commit(self, path: str) -> bool:
        """Whether GitHub gives the commit now, asked whatever was read before; its answer is kept (`SETTLED`)."""
        self.unsettle(path)
        try:
            await self._settled("one", path, (), lambda: self._ask(path))
        except GitHubAppError as error:
            _swallow(error)
            return False
        return True

    def unsettle(self, path: str, query: tuple[tuple[str, str], ...] = ()) -> None:
        """Forget what `SETTLED` keeps of `path`, so the next build asks GitHub; `memo` keeps it for `MEMO_S`."""
        with _SETTLED_LOCK:
            if self.settled_cache is not None:
                self.settled_cache.drop((f"one:{path}", query))

    def lasted(self, path: str, query: tuple[tuple[str, str], ...] = ()) -> bool:
        """Whether GitHub's answer of `path`, which proves nothing, has settled (`_standing`): a build met such an
        answer `DEFINITION_SETTLES_S` ago or earlier, as with the second `404` of `_defines` (`_first`)."""
        first = self._first((f"unfit:{path}", query))
        return first is None or self.clock() >= first + timedelta(seconds=DEFINITION_SETTLES_S)

    def _first(self, key: tuple[str, tuple[tuple[str, str], ...]]) -> datetime | None:
        """When a build first met `key`, now for the first time; None for a read that keeps nothing. The time is kept in
        `SETTLED`; without it, as after a restart of the process, it begins again."""
        cache, now = self.settled_cache, self.clock()
        if cache is None:
            return None
        with _SETTLED_LOCK:
            first = cache.get(key)
            if first is None:
                cache.keep(key, (now.isoformat(), None, ""), 1, SETTLED_MAX, SETTLED_MAX_BYTES)
                return now
            cache.move_to_end(key)
        return datetime.fromisoformat(first[0])

    def doubted(self, head: str) -> bool:
        """Whether a build first told a check of `head` as unread `UNREAD_LASTS_S` ago or earlier (`Doubt`); never for a
        read that keeps no time."""
        first = self._first((f"doubt:{head}", ()))
        return first is not None and self.clock() >= first + timedelta(seconds=UNREAD_LASTS_S)

    def decided(self, head: str) -> None:
        """Forget the time of `doubted`: a build decided on every check of `head`."""
        with _SETTLED_LOCK:
            if self.settled_cache is not None:
                self.settled_cache.drop((f"doubt:{head}", ()))

    def _held(self, path: str, query: tuple[tuple[str, str], ...]) -> Any:
        """The hub's own answer of a read of the pull request this context builds (`HELD`), None for any other read;
        only while GitHub's answer of the pull request, which the build read before, names the same head and says the
        same of its draft."""
        held = HELD.get()
        if held is None:
            return None
        pull = _obj(self.known(f"/repos/{held.repo}/pulls/{held.number}"))
        draft = held.draft if isinstance(held, mirrored.Mirrored) else True
        if pull.get("draft") is not draft or _obj(pull.get("head")).get("sha") != held.sha:
            return None
        if isinstance(held, mirrored.Mirrored):
            found = held.answer(path, query, pull.get("merge_commit_sha"))
            used = USED.get()
            if used is not None and found is not None and path.endswith("/actions/runs"):
                used.runs_mirrored |= ("head_sha", held.sha) in query
        else:
            found = held.answer(path, query)
        self.held += found is not None
        return found

    async def _pushed(self, path: str, query: tuple[tuple[str, str], ...], ask: Callable[[], Any]) -> Any:
        """`ask`'s answer of the repository's activity, asked once per head: the push that set the branch to the head
        is a fact of the past. The deliveries say whether the head was set anew since (`Mirrored.since`), so one that
        left the branch and came back is asked again; without them, and until GitHub names the push, every build
        asks. Only the entries of the head are kept."""
        cache, held = self.settled_cache, HELD.get()
        if cache is None or not isinstance(held, mirrored.Mirrored) or not held.since or not path.endswith("/activity"):
            return await ask()
        key = (f"pushed:{path}:{held.sha}:{held.since}", query)
        with _SETTLED_LOCK:
            kept = cache.get(key)
            cache.move_to_end(key)
        if kept is not None:
            self.settled += 1
            return RestAnswer(copy.deepcopy(kept[1]), "", cached=True)
        answer = await ask()
        found = [
            {"after": held.sha, "timestamp": item.get("timestamp")}
            for item in (answer.data if isinstance(answer.data, list) else [])
            if _obj(item).get("after") == held.sha
        ]
        if found:
            size = len(json.dumps(found))
            with _SETTLED_LOCK:
                cache.keep(key, (self.clock().isoformat(), found, ""), size, SETTLED_MAX, SETTLED_MAX_BYTES)
        return answer

    def _pair(self, path: str, max_pages: int) -> tuple[str, dict[str, Any]] | None:
        """The comparison of the base's and the head's SHA of the pull request whose file list `path` names, with the
        build's newest answer of that pull request; None for another path, a fork, more files than the asked pages hold
        and a pull request not read yet. A pull request of `COMPARE_FILES` counted files or more asks no comparison for
        its files: its page would have that many entries or more and could not be used (`_file_facts`)."""
        match = _PULL_FILES_RE.fullmatch(path)
        if match is None:
            return None
        pull = _obj(self.known(path.removesuffix("/files")))
        base, head, count = _obj(pull.get("base")), _obj(pull.get("head")), pull.get("changed_files")
        own = _obj(base.get("repo")).get("full_name")
        compare = f"{match.group(1)}/compare/{base.get('sha')}...{head.get('sha')}"
        if own is None or own != _obj(head.get("repo")).get("full_name") or _SETTLED_RE.fullmatch(compare) is None:
            return None
        return (compare, pull) if type(count) is int and count < COMPARE_FILES and count <= max_pages * PAGE else None

    async def _pull_files(self, path: str, max_pages: int, ask: Callable[[], Any]) -> Any:
        """The files of a pull request (`GET /pulls/{n}/files`) as the comparison of its base's and its head's SHA names
        them, read once per pair and then given from `SETTLED` without a request. `ask`'s list, as before, where there
        is no such pair (`_pair`: a fork, `COMPARE_FILES` counted files or more), where GitHub's figures of the pull
        request differ or the comparison has `COMPARE_FILES` entries or more, also for fewer counted files
        (`_file_facts`), and where the comparison does not read. A pair that did not fit is kept as such, so it costs no
        second comparison. The same comparison asked only for its merge base (`declared.merge_base`) takes no file."""
        cache, pair = self.settled_cache, self._pair(path, max_pages)
        if cache is None or pair is None:
            return await ask()
        compare, pull = pair
        key = (f"files:{compare}", ())
        with _SETTLED_LOCK:
            kept = cache.get(key)
            if kept is not None:
                cache.move_to_end(key)
        if kept is None:
            try:
                found = await self._compared(compare, pull)
            except GitHubAppError as error:
                _swallow(error)
                return await ask()
            size = len(json.dumps(found, separators=(",", ":")))
            with _SETTLED_LOCK:
                cache.keep(key, (self.clock().isoformat(), found, ""), size, SETTLED_MAX, SETTLED_MAX_BYTES)
        else:
            found = kept[1]
            self.settled += found is not None
        return await ask() if found is None else copy.deepcopy(found)

    async def _compared(self, compare: str, pull: Mapping[str, Any]) -> list[dict[str, Any]] | None:
        """The files the comparison names (`_file_facts`), None where it does not fit the pull request, GitHub knows no
        such pair or its answer is out of form; any other failure is raised. Where only the base moved since the last
        comparison of the same head, the kept one answers (`_moved_base`)."""
        repo, _, pair = compare.partition("/compare/")
        base, _, head = pair.partition("...")
        try:
            await self._moved_base(repo, base, head)
            answer = await self._settled("one", compare, (), lambda: self._ask(compare))
        except GitHubAppError as error:
            if error.code in ("not_found", "invalid_answer"):
                return None
            raise
        found = _file_facts(_obj(answer.data).get("files"), pull)
        cache = self.settled_cache
        if found is not None and cache is not None:
            with _SETTLED_LOCK:
                newest = (self.clock().isoformat(), base, "")
                cache.keep((f"base:{repo}/{head}", ()), newest, len(base), SETTLED_MAX, SETTLED_MAX_BYTES)
        return found

    async def _moved_base(self, repo: str, base: str, head: str) -> None:
        """Keep the comparison of `base` with `head` from the one of the base before it, where the two bases prove it
        (`_rebased`): their comparison is one request for every open pull request of the base. Nothing is kept
        otherwise, and the pair itself is asked."""
        path = f"{repo}/compare/{base}...{head}"
        cache = self.settled_cache
        if cache is None:
            return
        with _SETTLED_LOCK:
            before = cache.get((f"base:{repo}/{head}", ()))
            old = None if before is None else cache.get((f"one:{repo}/compare/{before[1]}...{head}", ()))
            known = (f"one:{path}", ()) in cache
        if before is None or old is None or known or before[1] == base or _shas(_obj(old[1])) is None:
            return
        between = f"{repo}/compare/{before[1]}...{base}"
        try:
            moved = _obj((await self._rest(between)).data)
        except GitHubAppError as error:
            _swallow(error)
            return
        found = _rebased(_obj(old[1]), moved)
        if found is not None:
            self._settle("one", path, (), copy.deepcopy(found), link="", now=self.clock())

    async def _rest(self, path: str, params: Params | None = None, *, keep: bool = True) -> Any:
        """GitHub's answer of `path` and `params`, or the one read in the last `MEMO_S` (module docstring, "Read");
        a copy, so no caller sees another's changes. An answer read without `keep` (a git blob) is never kept here
        either: no file content outlives its caller (E-67)."""
        if not keep:
            return await self._ask(path, params, keep=False)
        query = _query(params)
        held = self._held(path, query)
        if held is not None:
            return RestAnswer(held, "", cached=True)

        async def filed() -> Any:
            return await self._file(
                path, query, lambda: self._settled("one", path, query, lambda: self._ask(path, params))
            )

        return await self._kept(
            _key("one", path, query),
            lambda: self._pushed(path, query, lambda: self._stands("one", path, query, filed)),
        )

    async def _ask(self, path: str, params: Params | None = None, *, keep: bool = True) -> Any:
        """One request to the App client, counted in `asked`."""
        self.asked += 1
        return await self.app.rest(path, params, keep=keep)

    async def _kept(self, key: Key, ask: Callable[[], Any]) -> Any:
        """`_shared`'s answer, a copy, noted with what it rests on for the build that uses it (`USED`) and for the read
        that needs it for its own answer (`GROUND`)."""
        found, ground = await self._shared(key, ask)
        failed = isinstance(found, GitHubAppError)
        used, own = USED.get(), GROUND.get()
        if used is not None:
            used.note(key, ground.asked, None if failed else found if key[0] == "list" else found.data)
        if own is not None:
            own.follows(ground)
        if failed:
            raise found
        return copy.deepcopy(found)

    async def _shared(self, key: Key, ask: Callable[[], Any]) -> tuple[Any, Ground]:
        """The answer kept under `key` while younger than `MEMO_S`, else the answer of the same read in flight, else
        `ask`'s, each with what that very answer rests on; a failure is given like an answer. An answer about the
        repository or its rules asked before a change of one was said is asked again (`_outdated`)."""
        now = self.clock()
        kept = self.memo.get(key)
        if kept is not None and now - kept[0] < timedelta(seconds=MEMO_S) and not _outdated(key, kept[2]):
            return kept[1], kept[2]
        flight = self.flying.get(key)
        if flight is None or _outdated(key, flight.ground):
            ground = Ground(now, standing.STANDING.begin())
            flight = self.flying[key] = Flight(ground, asyncio.ensure_future(self._fly(key, ask, now, ground)))
        try:
            # shielded: a caller that is cancelled, the first one too, does not cancel the read the others wait for
            return await asyncio.shield(flight.task), flight.ground
        except GitHubAppError as error:
            return error, flight.ground

    async def _fly(self, key: Key, ask: Callable[[], Any], now: datetime, ground: Ground) -> Any:
        """`ask`'s answer, kept with the time it was asked (a `not_found` likewise, any other failure never). It runs
        in a task of its own, so the read stays the one in flight until it ended, whoever still waits for it. When a
        newer read took its place (`_outdated`), its answer goes to those who waited for it alone."""
        GROUND.set(ground)
        found: Any = None
        try:
            found = await ask()
        except GitHubAppError as error:
            found = error if error.code == "not_found" else None
            raise
        finally:
            flight = self.flying.get(key)
            if flight is not None and flight.ground is ground:
                del self.flying[key]
                if found is not None:
                    self.memo[key] = (now, found, ground)
        return found

    async def get(self, path: str, params: Params | None = None) -> Any:
        """One answer; a git blob (`/git/blobs/`, the baselines the visual carry of ADR-1525 reads) is read with
        `keep` false, so no file content stays beyond its caller (E-67); every other answer that carries code is kept
        by no client's ETag cache either (`github_app.carries_code`), only for this pass."""
        _note(Ask("one", path, _asked(params)))
        return (await _heard(self._rest(path, params, keep=BLOBS not in path))).data

    async def merge_settings(self, repo: str) -> Any:
        """GitHub's GraphQL answer of the repository's merge settings (`rules.methods.SETTINGS_QUERY`), None when it
        names no repository. It stands as long as the REST answer of the repository does (`standing`), so the builds of
        a repository share one request."""
        path = f"/repos/{repo}"
        owner, _, name = repo.partition("/")

        async def ask() -> Any:
            self.asked += 1
            answer = await self.app.graphql(methods.SETTINGS_QUERY, {"owner": owner, "name": name})
            return RestAnswer(answer.data.get("repository"))

        kept = self._kept(_key("settings", path), lambda: self._stands("settings", path, (), ask))
        return (await _heard(kept)).data

    async def again(self, path: str) -> Any:
        """One answer asked of GitHub now and kept as the newest one (`warm`: GitHub had not computed all of it)."""
        now = self.clock()
        ground = Ground(now, standing.STANDING.begin())
        answer = await self._ask(path)
        self.memo[_key("one", path)] = (now, answer, ground)
        return copy.deepcopy(answer.data)

    def known(self, path: str) -> Any:
        """The kept answer of `path` whatever its age, None without one: never a request."""
        kept = self.memo.get(_key("one", path))
        return None if kept is None or isinstance(kept[1], GitHubAppError) else copy.deepcopy(kept[1].data)

    def asked_at(self, path: str) -> datetime | None:
        """When the kept answer of `path` was asked, None without one."""
        kept = self.memo.get(_key("one", path))
        return None if kept is None else kept[0]

    def for_good(self, path: str) -> bool:
        """Whether an answer of `path` is kept in `SETTLED`."""
        with _SETTLED_LOCK:
            return self.settled_cache is not None and any(
                key[0] in (f"one:{path}", f"list:{path}") for key in self.settled_cache
            )

    async def fresh(self, path: str, params: Params | None = None, *, whole: bool = False) -> Any:
        """One answer asked of GitHub whatever was read before (the build's check for a moved head). Whether the head of
        the pull request this context builds moved, the deliveries say (`Mirrored.still`): then the build's own answer
        stands without a request. Not with `whole`: the deliveries prove that the pull request is open at the same head,
        not its text, its files or the SHA of its base, which an edit or a push to the base changes before the mirror
        projects it; a build that judged these always asks GitHub (`_last_read`)."""
        held = HELD.get()
        if not whole and isinstance(held, mirrored.Mirrored) and path == f"/repos/{held.repo}/pulls/{held.number}":
            known = self.known(path)
            if known is not None and held.still():
                self.held += 1
                return known
        return (await _heard(self._ask(path, params, keep=BLOBS not in path))).data

    async def items(
        self, path: str, *, key: str | None = None, params: Params | None = None, max_pages: int = 10
    ) -> list[Any]:
        """Every item of a paged list. The list is kept as one answer with the time of its first page, never page by
        page: pages kept apart would run out apart, and a fresh page 1 beside an older page 2 of a list GitHub gives
        newest first (statuses, workflow runs) loses the item that moved between them (Review 1 of #2076)."""
        _note(Ask("list", path, _asked(params), key, max_pages))
        held = self._held(path, _query(params))
        if held is not None:
            return cast(list[Any], held)
        query = (*_query(params), ("key", str(key)), ("max_pages", str(max_pages)))

        async def ask() -> Any:
            return await self._stands("list", path, query, lambda: self._pages(path, key, params, max_pages))

        return cast(
            list[Any],
            await _heard(self._kept(_key("list", path, query), lambda: self._pull_files(path, max_pages, ask))),
        )

    async def _pages(self, path: str, key: str | None, params: Params | None, max_pages: int) -> list[Any]:
        found: list[Any] = []
        totals: list[object] = []
        for number in range(1, max_pages + 1):
            answer = await self._ask(path, {**(params or {}), "per_page": PAGE, "page": number})
            page = answer.data.get(key) if key is not None and isinstance(answer.data, dict) else answer.data
            if not isinstance(page, list):
                raise GitHubAppError("invalid_answer")
            found.extend(page)
            totals.append(_obj(answer.data).get("total_count"))
            if not answer.has_next:
                return found if key is None or _all_given(found, totals) else Cut(found)
        raise GitHubAppError("invalid_answer")

    async def file(self, repo: str, path: str, ref: str) -> str | None:
        try:
            data = await self.get(f"/repos/{repo}/contents/{path}", {"ref": ref})
        except GitHubAppError as error:
            if error.code == "not_found":
                return None
            raise
        content = data.get("content") if isinstance(data, dict) else None
        if not isinstance(content, str):
            raise GitHubAppError("invalid_answer")
        try:
            return base64.b64decode(content).decode("utf-8")
        except (binascii.Error, ValueError):
            raise GitHubAppError("invalid_answer") from None


class Doubt:
    """The time bound of `checks.UNREAD` for one head. A build may hold back a failure because something it could not
    read might still show that it is none: a failed check may be of an ignored workflow, a skipped one of a workflow the
    base deleted. The task then hears once that the checks did not read, and a failure that stays in doubt for ever
    would never be told. So for `UNREAD_LASTS_S` after the first such build the task is told of it as unread; after that
    every doubt counts as a failure (`over`), which was the whole judgement before a build named its doubts. This holds
    whatever the reason of the doubt is, also one no rule here knows. It is for the notice alone: `checks` is `failure`
    with and without it.
    The time is that of the head, not of its merge commit: a base that moves gives the head a new one each time, and
    with it the time would begin again and again. It ends with the first build that decides on every check (`settle`).
    `of` names what is doubted where it is not the build that judges (`ignores`)."""

    def __init__(self, read: Any, repo: str, head: str, of: str = "checks") -> None:
        self.read = read
        self.head = f"{repo.lower()}@{head.lower()}:{of}"
        self.asked = False

    def over(self) -> bool:
        """Whether the time has passed; asked only for a failure this build would otherwise hold back. A read of another
        form, a test's, keeps no time, so its doubt never ends."""
        self.asked = True
        doubted = getattr(self.read, "doubted", None)
        if doubted is not None and doubted(self.head):
            return True
        _fault(DOUBTED)
        return False

    def settle(self, facts: Mapping[str, Any]) -> None:
        """Forget the time where the build held nothing back and its `facts` name nothing unread. A build that read too
        little to doubt anything decides nothing, so the time goes on over it."""
        decided = getattr(self.read, "decided", None)
        if decided is not None and not self.asked and facts.get(checks.UNREAD) is not True:
            decided(self.head)


# ---------------------------------------------------------------------------------------------- read beside each other


@dataclass(frozen=True)
class Ask:
    """One read of a build as `AppRead` got it: `get` (`one`) or `items` (`list`)."""

    kind: str
    path: str
    params: tuple[tuple[str, Any], ...] = ()
    key: str | None = None
    max_pages: int = 0
    alone: bool = field(default=False, compare=False)
    """Every time the build asked it, only what stands at its own head was the reason (`_only_here`)."""


ASKS: contextvars.ContextVar[dict[Ask, None] | None] = contextvars.ContextVar("hubfacts_asks", default=None)
"""The reads of the build that runs in this context, in their order; None outside one."""
ALONE: contextvars.ContextVar[bool] = contextvars.ContextVar("hubfacts_alone", default=False)
"""Whether only what stands at the head of this build is the reason of its reads in this context (`_only_here`)."""


@contextlib.contextmanager
def _only_here(alone: bool) -> Iterator[None]:
    """The reads within are asked, where `alone`, only because a check run of this very head is skipped: they say
    nothing of what the build of another head will ask, so they are not learned (`learn`)."""
    token = ALONE.set(alone)
    try:
        yield
    finally:
        ALONE.reset(token)


def _changes_said() -> int:
    """The number of the changes of repositories and rules the deliveries said so far (`Used.begun`)."""
    return standing.STANDING.begin()


@dataclass
class Used:
    """What a later due time or a Ready must know of the shared answers one build used (`_seen`, `_drafted`): a build of
    the same pass may have asked for them up to `MEMO_S` before it."""

    branches: dict[str, datetime] = field(default_factory=dict)
    """When the oldest used answer about a file of each branch was asked."""
    answers: set[tuple[standing.Key, str]] = field(default_factory=set)
    """Each used answer about the repository and its rules, hashed as `standing.Stood` holds the ones that stand; the
    empty hash for one that failed."""
    people: bool = False
    """The build asked what someone may do in the repository, an approver or the poster of a visual review, whatever the
    answer was: no delivery names a change of it."""
    begun: int = field(default_factory=_changes_said)
    """The number of the changes said when the build began (`changed`)."""
    runs_mirrored: bool = False
    """The mirror gave the build the list of the head's workflow runs (`AppRead._held`); False when GitHub did, also
    where the ledger proves the list but the mirror lacks a time or a file of one run (`_proven_at`)."""

    def changed(self) -> bool:
        """Whether a delivery said a change of a repository or of a rule since the build began. The build may hold an
        answer of before it: it waited for that read already, or it read it earlier (Review 2 of #3748)."""
        return _changes_said() != self.begun

    def note(self, key: Key, asked: datetime, data: Any) -> None:
        """The build used the answer `data` (None: it failed or was empty) of the read `key`, asked at `asked`."""
        path, ref = key[1], dict(key[2]).get("ref")
        if "/collaborators/" in path:
            self.people = True
        elif standing.REPOSITORY_RE.fullmatch(path) is not None:
            self.answers.add(((f"{key[0]}:{path}", key[2]), "" if data is None else standing.hashed(data)))
        elif ref is not None and standing.CONTENTS_RE.fullmatch(path) is not None:
            self.branches[ref] = min(asked, self.branches.get(ref, asked))

    def settled(self, repo: str, tips: Mapping[str, str], asked_at: datetime) -> bool:
        """Whether each of the branches had its tip long enough at the first of these reads (`standing.settled`)."""
        return all(
            standing.STANDING.settled(repo, name, tip, min(asked_at, self.branches.get(name, asked_at)))
            for name, tip in tips.items()
        )

    def current(self, stood: standing.Stood) -> bool:
        """Whether the answers about the repository and its rules the build used are the ones of `stood`, which a later
        due time or a Ready compares with. One that expired or that another build replaced is not, whether or not a
        delivery said the change (Review 2 of #3676)."""
        return self.answers <= stood


USED: contextvars.ContextVar[Used | None] = contextvars.ContextVar("hubfacts_used", default=None)
"""The shared answers of the build that runs in this context; None outside one."""
SHAPES_MAX = 256
"""The most repositories `SHAPES` keeps (`tests/platform/fixed_limits.json`): far above the core repositories."""
SHAPES: dict[str, tuple[Ask, ...]] = {}
"""The reads of the newest build of each repository, with the number, head, merge commit and head branch of its pull
request as placeholders: what the next build of the repository will ask, so it can be asked at once (`warm`). Paths and
parameters only, no answer; nothing is lost with it but the time of one build."""
_SHA_IN = re.compile(r"[0-9a-f]{40}")
_HOLES = ("{number}", "{head}", "{merge}", "{branch}")
MERGEABLE_WAITS = (1.0, 1.0, 1.0)
"""The waits before `computed` asks again whether GitHub can merge: it computes that on demand after every push to the
base and answers null meanwhile, and a build of that answer would say "not mergeable"."""


def uncomputed(pull: Mapping[str, Any]) -> bool:
    """GitHub has not computed yet whether it can merge the open pull request."""
    return pull.get("state") == "open" and (pull.get("mergeable") is None or pull.get("mergeable_state") == "unknown")


async def computed(read: Any, path: str, pull: dict[str, Any]) -> dict[str, Any]:
    """`pull`, GitHub's answer of `path`, asked again after each of `MERGEABLE_WAITS` while GitHub computes whether it
    can merge: at most once per `read` for each pull request. A read that cannot ask again (a test's) keeps `pull`."""
    waited: set[str] | None = getattr(read, "waited", None)
    if waited is None or path in waited:
        return pull
    for wait in MERGEABLE_WAITS:
        if not uncomputed(pull):
            break
        waited.add(path)
        await asyncio.sleep(wait)
        try:
            pull = _obj(await _heard(read.again(path)))
        except GitHubAppError as error:  # the answer before stays, not computed
            _swallow(error)
    return pull


def _asked(params: Params | None) -> tuple[tuple[str, Any], ...]:
    return tuple(sorted((params or {}).items()))


def _note(ask: Ask) -> None:
    """Note the read for the build in this context (`ASKS`); one reason beside its own head makes it no `alone` one."""
    asks, alone = ASKS.get(), ALONE.get()
    if asks is None:
        return
    if not alone:
        asks.pop(ask, None)  # a key that is there already would stay as it was noted
    asks[replace(ask, alone=alone)] = None


def _filled(ask: Ask, values: Mapping[str, str]) -> Ask:
    """`ask` with every key of `values` replaced by its value, in the path and in the text parameters."""

    def fill(text: str) -> str:
        for old, new in values.items():
            text = text.replace(old, new)
        return text

    params = tuple((name, fill(value) if isinstance(value, str) else value) for name, value in ask.params)
    return replace(ask, path=fill(ask.path), params=params)


def _pull_values(pull: Mapping[str, Any]) -> dict[str, str]:
    """The placeholders of `SHAPES` and what they stand for in `pull`; one GitHub does not name is left out."""
    head = _obj(pull.get("head"))
    found = zip(_HOLES[1:], (head.get("sha"), pull.get("merge_commit_sha"), head.get("ref")), strict=True)
    return {hole: value for hole, value in found if isinstance(value, str) and value}


def _ahead(ask: Ask) -> bool:
    """Whether `ask` is one page after the first of a list read page by page (`_newest_own`): such a page is asked only
    once the page before it was answered, never beside it (`warm`), since a page answered before the one above it can
    lose an item a newer entry pushed over the border without breaking the order of the IDs (merge blocker of Review 2
    of #3884). The first page may be asked ahead: it is always answered before the second is asked."""
    return ask.kind == "one" and str(dict(ask.params).get("page", "1")) != "1"


def learn(repo: str, number: int, pull: Mapping[str, Any], asks: Iterable[Ask]) -> None:
    """Keep the reads of a build as the shape of the repository's next one (`SHAPES`); a read that names any other
    commit, a git blob or the jobs of a skipped run (`_jobs_of`) belongs to that pull request alone and is left out, and
    so is one asked only because a check run of its head is skipped (`_only_here`) and a page after the first of a list
    read page by page (`_ahead`)."""
    base = f"/repos/{repo}"
    own = f"{base}/pulls/{number}"
    values = _pull_values(pull)
    # the head before the branch: a branch may be named like a part of any path, so only its own forms are replaced
    holes = {values[hole]: hole for hole in ("{head}", "{merge}") if hole in values}
    branch = values.get("{branch}")
    kept: list[Ask] = []
    for ask in asks:
        shape = _filled(ask, holes)
        for path in (own, f"{base}/issues/{number}"):
            if shape.path == path or shape.path.startswith(path + "/"):
                shape = replace(shape, path=path.removesuffix(str(number)) + "{number}" + shape.path[len(path) :])
        if branch is not None:
            params = tuple(
                (name, "refs/heads/{branch}" if value == f"refs/heads/{branch}" else value)
                for name, value in shape.params
            )
            shape = replace(shape, params=params)
        named = " ".join([shape.path, *(str(value) for _name, value in shape.params)])
        if shape.alone or (shape.kind == "one" and _JOBS_RE.fullmatch(shape.path) is not None):
            continue
        if BLOBS not in shape.path and _SHA_IN.search(named) is None and not _ahead(shape):
            kept.append(shape)
    if repo not in SHAPES and len(SHAPES) >= SHAPES_MAX:
        SHAPES.clear()
    SHAPES[repo] = tuple(kept)


async def warm(read: AppRead, repo: str, number: int) -> None:
    """Ask beside each other what the build of the pull request will ask one after the other (`SHAPES`), so the build
    finds the answers in `read.memo`: about thirty reads in the time of a few (ADR-2939). It decides nothing: a read
    that fails here is asked again by the build, which says what the failure means, and a read missing here is only
    slower."""
    path = f"/repos/{repo}/pulls/{number}"
    try:
        pull = await computed(read, path, _obj(await read.get(path)))
    except GitHubAppError:
        return
    values = {**_pull_values(pull), "{number}": str(number)}
    asks = [_filled(ask, values) for ask in SHAPES.get(repo, ())]

    async def one(ask: Ask) -> None:
        if any(hole in f"{ask.path} {ask.params}" for hole in _HOLES):
            return  # GitHub named no merge commit
        with contextlib.suppress(GitHubAppError):
            if ask.kind == "list":
                await read.items(ask.path, key=ask.key, params=dict(ask.params) or None, max_pages=ask.max_pages)
            else:
                await read.get(ask.path, dict(ask.params) or None)

    await asyncio.gather(*(one(ask) for ask in dict.fromkeys(asks)))


# ---------------------------------------------------------------------------------------------- the build


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _swallow(error: GitHubAppError) -> None:
    """A failure that becomes a failing value; one of `rules.read.HOLDING` is raised instead (module docstring)."""
    if is_holding(error):
        raise error


@dataclass(frozen=True)
class Checked:
    """What a link's named checks need of a build (module docstring, "Kept"): whether the check runs and statuses of
    the head and of GitHub's merge commit read, and the merge commit's SHA with its runs and statuses (None when the
    head is its own merge commit or the merge commit's did not read), kept once as `hub.core_check` rows of that SHA
    (E-67) - the head's own are the reader's rows. `tips` are the branches with their commits at which skipped runs of
    deleted workflows were left out (`_left_out`), for the last read of the same build (`_still`), never kept."""

    read: bool
    merge: tuple[str, list[dict[str, Any]], list[dict[str, Any]]] | None = None
    tips: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Built:
    """The facts of one head (module docstring, "Build")."""

    head_sha: str
    base_ref: str
    facts: dict[str, Any]
    checked: Checked


def _rules() -> Any:
    """The rule modules other pieces of ADR-1316 P5 build (`agent_hub.automerge.rules.__init__`), imported when a build
    runs."""
    return {name: importlib.import_module(f"agent_hub.automerge.rules.{name}") for name in RULE_MODULES}


async def changed_files(read: Any, repo: str, number: int, changed: object) -> list[dict[str, Any]] | None:
    """GitHub's list of the files the pull request changes, each entry as an object; None when the list may be cut or
    does not read (`automerge.changed_paths`, `_paths`)."""
    try:
        files = await read.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
    except GitHubAppError as error:
        _swallow(error)
        return None
    # a type change is one file of `changed_files` (`_file_count`), so its second entry never hides a missing file
    if type(changed) is not int or changed < 0 or len(files) >= MAX_FILES or _file_count(files) < changed:
        return None
    return [_obj(raw) for raw in files]


def paths_of(files: list[dict[str, Any]] | None) -> list[str] | None:
    """Every path of `changed_files` and the old path of a rename; None for a list that may be cut or does not read."""
    if files is None:
        return None
    found: list[str] = []
    for item in files:
        found += [name for name in (item.get("filename"), item.get("previous_filename")) if isinstance(name, str)]
    return found


def changes_workflows(changed: list[str] | None) -> bool | None:
    """The fact `WORKFLOWS` of `paths_of`: whether a path - also the old one of a rename - lies below `WORKFLOWS_DIR`;
    None (not known) for a list that may be cut or does not read."""
    return None if changed is None else any(path.startswith(WORKFLOWS_DIR) for path in changed)


def rules_files(files: list[dict[str, Any]] | None) -> str | None:
    """The fact `rules_files` of `changed_files` (`rules.paths.rules_files`, ADR-4767), with both paths of a rename.
    None also for an entry without its name or a rename without its old one, so nothing GitHub left out passes as
    clean."""
    for item in files or ():
        named = [item.get("filename"), *([item.get("previous_filename")] if item.get("status") == "renamed" else [])]
        if not all(isinstance(name, str) and name for name in named):
            return None
    return paths.rules_files(paths_of(files))


def _word(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 32 or not all(c.islower() or c == "_" for c in value):
        raise GitHubAppError("invalid_answer")
    return value


def _name(value: object, absent: str) -> str:
    """A check's name as `hub.core_check.name` keeps it: at most `NAME_LENGTH` bytes of UTF-8, `absent` for none."""
    text = str(value).encode()[:NAME_LENGTH].decode(errors="ignore").replace("\x00", "")
    return text or absent


_github_id = checks.github_id
"""The one judgement of GitHub's ID of a check run, check suite, workflow run or status."""


def _is_count(value: object) -> TypeGuard[int]:
    """Whether a value is a number of entries, files or lines as GitHub counts them: whole and not negative."""
    return type(value) is int and value >= 0


_NO_PATH_RE = re.compile(r"[\\\x00-\x1f\x7f-\x9f]")


def _is_path(value: object) -> TypeGuard[str]:
    """Whether a value is a path in the one form GitHub names a file by: a text relative to the root of the repository,
    without an empty, `.` or `..` part, a backslash or a control character. Paths are compared as they are written, so
    a second way to write one would hide it (`_left_out`)."""
    if not isinstance(value, str) or _NO_PATH_RE.search(value) is not None:
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


_WORKFLOW_FILE_RE = re.compile(r"\.github/workflows/[ !-$&-.0-?A-~]+\.(?:yml|yaml)")
"""The path of a workflow file, also one with a space in its name, which `guard_config.WORKFLOW_PATH_RE` refuses in the
configuration: printable ASCII without a further `/`. A `%` may be a second way to write another character and an `@`
sets a ref apart from a path, either of which would make a file of the listing look deleted, so such a path stays out
(`_left_out`)."""


ODD_SUITE = checks.ODD_SUITE


def _suite_of(run: Mapping[str, Any]) -> int | None:
    """The check suite of a check run in GitHub's form: its ID, None only where GitHub names none (no suite, or one
    without an ID), and `ODD_SUITE` for anything else. None opens the exception for the cancellers' skipped job
    (`checks.documented_skip`), so what is there and does not read never counts as absent."""
    suite = run.get("check_suite")
    if suite is None or (isinstance(suite, dict) and suite.get("id") is None):
        return None
    return _github_id(_obj(suite).get("id")) or ODD_SUITE


def _runs_in(found: Iterable[Any]) -> list[dict[str, Any]]:
    """The check runs of a list in GitHub's form as `check_lists` names them; `GitHubAppError` for one out of form."""
    runs: list[dict[str, Any]] = []
    for raw in found:
        run = _obj(raw) if isinstance(raw, dict) else None
        if run is None:
            raise GitHubAppError("invalid_answer")
        runs.append(
            {
                "name": _name(run.get("name"), "check"),
                "status": _word(run.get("status")),
                "conclusion": None if run.get("conclusion") is None else _word(run.get("conclusion")),
                "suite": _suite_of(run),
                "id": _github_id(run.get("id")),
                **checks.marked(run),
                **checks.foreign(run),
            }
        )
    return runs


def _statuses_in(combined: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The statuses of a combined status in GitHub's form, as `_runs_in`."""
    found = combined.get("statuses")
    if not isinstance(found, list):
        raise GitHubAppError("invalid_answer")
    statuses = []
    for raw in found:
        if not isinstance(raw, dict):
            raise GitHubAppError("invalid_answer")
        statuses.append(
            {
                "context": _name(raw.get("context"), "default"),
                "state": _word(raw.get("state")),
                "id": _github_id(raw.get("id")),
            }
        )
    return statuses


def _rows_beside(path: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The check runs and statuses the hub's own rows name for the commit at `path` where it is the head and a delivery
    of its checks was lost (`mirrored.Mirrored.beside`), none otherwise. `check_lists` adds them to GitHub's: these
    show what was lost, and no row that holds the head is lost to them, since every rule judges both alike."""
    held = HELD.get()
    if not isinstance(held, mirrored.Mirrored):
        return [], []
    runs, combined = held.beside(f"{path}/check-runs", ()), held.beside(f"{path}/status", _query({"per_page": PAGE}))
    return _runs_in(runs or []), [] if combined is None else _statuses_in(combined)


def _still_known(repo: str, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Of the check `runs` of a commit whose statuses did not read, those the statuses cannot change: every one but the
    App's own ones `_counting` may leave aside for a newer green status and `_platform_lists` for the aggregate. No
    list: only a failure among them says something (`_part_red`)."""
    platform = platform_light.platform_runs(repo)
    return [
        run
        for run in checks.judged(runs)
        if not (run.get(checks.OWN) and (run["name"] == MIGRATIONS or (platform and _reported(run["name"]))))
    ]


async def check_lists(
    read: Any, repo: str, sha: str, cut: set[str] | None = None, *, known: list[dict[str, Any]] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The check runs (with their check suite) and statuses of a commit as `merge.checks_of(suites=True)` reads them,
    with the hub's own rows beside them after a loss (`_rows_beside`); None when they read only in part or not at all
    (`automerge._lists`). Of the check runs a CI controller of the platform reports the newest of each name alone
    (`_newest_reported`). A cut list of check runs (`Cut`) is noted in `cut` where the caller asks for it. `known` gets
    the check runs that read while the statuses did not (`_still_known`), for the notice to the task alone: the lists
    are None all the same."""
    path = f"/repos/{repo}/commits/{sha}"
    runs: list[dict[str, Any]] = []
    try:
        found = await read.items(f"{path}/check-runs", key="check_runs", max_pages=CHECK_PAGES)
        if cut is not None and isinstance(found, Cut):
            cut.add(f"checks of {sha}")
        runs = _runs_in(found)
        combined = _obj(await read.get(f"{path}/status", {"per_page": PAGE}))
        statuses = _statuses_in(combined)
        own = _rows_beside(path)
    except GitHubAppError as error:
        _swallow(error)
        if known is not None:
            known += _still_known(repo, runs)
        return None
    total = combined.get("total_count")
    unseen = isinstance(total, int) and not isinstance(total, bool) and total > len(statuses)
    if len(runs) > CHECK_PAGES * PAGE or len(statuses) > CHECK_PAGES * PAGE or unseen:
        if known is not None:
            known += _still_known(repo, runs)
        return None
    runs = [*runs, *(run for run in own[0] if run not in runs)]
    if platform_light.platform_runs(repo):
        runs = await _newest_reported(read, repo, sha, runs)
    statuses = [*statuses, *(status for status in own[1] if status not in statuses)]
    return await _counting(read, repo, sha, runs, statuses), statuses


def _reported(name: object) -> bool:
    """Whether a CI controller of the platform reports a check under `name`: `agent/<check>` or the aggregate."""
    return ci_checks.reports(name) and name != "agent/approval"


async def _newest_reported(read: Any, repo: str, sha: str, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`runs` with the newest check run by GitHub's ID alone of each `agent/<check>` the platform's App wrote. The
    controller creates the check run of a new phase first and then ends the one before as `cancelled` (ADR-4550). When
    GitHub takes that end late, after the newer one completed, the older one ended last, and GitHub's list of the latest
    runs goes by the time of the end. So where the newest one listed is `cancelled`, GitHub's full list of that name
    says whether a newer one stands (`_own_runs`, one request for such a name, none for another). A list that does not
    read leaves the `cancelled` one, which passes no head, and notes `UNREAD`. A run without an ID stays beside the
    newest one (`checks.undisplaced`). The aggregate is judged by itself (`_aggregate`)."""
    named: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        name = run["name"]
        if run.get(checks.OWN) and name != platform_light.STATUS and _reported(name):
            named.setdefault(name, []).append(run)
    if not named:
        return runs
    kept = [run for run in runs if not (run.get(checks.OWN) and run["name"] in named)]
    for name, found in named.items():
        counted = checks.undisplaced(found)
        if all(run["conclusion"] != "cancelled" for run in counted):
            kept += counted
            continue
        try:
            own = await _own_runs(read, repo, sha, name)
            listed = [] if own is None else _runs_in(own.values())
        except GitHubAppError as error:
            _swallow(error)
            own, listed = None, []
        if own is None:
            _fault(UNREAD)
        kept += checks.undisplaced([*counted, *listed])
    return kept


async def _counting(
    read: Any, repo: str, sha: str, runs: list[dict[str, Any]], statuses: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """`runs` without the App's own ones of its CI controllers that no longer say anything about the head, so every
    judgement of these lists leaves the same ones aside: one that ended `neutral`, the word for a check the definition
    no longer names or a run a controller left behind (`agent_hub.cicontrol.checkruns`), and one a clearly newer
    `success` of the App under the same name outlived (`_outlived`). Only a run that did not pass and has a green status
    beside it costs requests. A run of another App, and the aggregate, which is judged by itself, stay."""
    platform = platform_light.platform_runs(repo)
    green = {status["context"] for status in statuses if status["state"] == "success"}
    found = []
    for run in runs:
        name = run["name"]
        judged = name == MIGRATIONS or (platform and name != platform_light.STATUS and _reported(name))
        if run.get(checks.OWN) and judged:
            if run["conclusion"] == "neutral":
                continue
            if run["conclusion"] != "success" and name in green and await _outlived(read, repo, sha, run):
                continue
        found.append(run)
    return found


async def workflow_runs(read: Any, repo: str, sha: str, number: int) -> list[dict[str, Any]]:
    """The workflow runs of a commit; a run linked only to other pull requests is left out (`automerge._workflow_runs`).
    `GitHubAppError` when the list does not read."""
    return (await _commit_runs(read, repo, sha, number))[0]


async def _commit_runs(
    read: Any, repo: str, sha: str, number: int, cut: set[str] | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The workflow runs of a commit: those `workflow_runs` gives, and those GitHub links only to other pull requests,
    such as one stacked on this one's branch. The check runs of both stand at the commit (`_ignored_suites`). A cut
    list (`Cut`) is noted in `cut` where the caller asks for it."""
    found = await read.items(
        f"/repos/{repo}/actions/runs", key="workflow_runs", params={"head_sha": sha}, max_pages=WORKFLOW_PAGES
    )
    if cut is not None and isinstance(found, Cut):
        cut.add(f"runs of {sha}")
    own: list[dict[str, Any]] = []
    others: list[dict[str, Any]] = []
    for raw in found:
        item = _obj(raw)
        links = item.get("pull_requests")
        other = isinstance(links, list) and links and not any(_obj(link).get("number") == number for link in links)
        ident = _github_id(item.get("id"))
        (others if other else own).append(
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "conclusion": item.get("conclusion"),
                "order": (checks.time_of(item.get("created_at")), ident or 0),
                "suite": _github_id(item.get("check_suite_id")),
                "id": ident,
                "attempt": item.get("run_attempt"),  # which attempt `status` and `conclusion` are of (`heavyrows`)
            }
        )
    return own, others


def _labels(pull: Mapping[str, Any]) -> frozenset[str]:
    found = pull.get("labels")
    if not isinstance(found, list):
        return frozenset()
    return frozenset(name for name in (_obj(label).get("name") for label in found) if isinstance(name, str))


def _without_hub_status(
    lists: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]] | None:
    """The lists without the hub's own statuses (`checks.HUB_STATUSES`: `HUB_STATUS` and the entry of the light checks),
    which are no checks of the head (their docstrings), and without its displays (`checks.DISPLAY`, ADR-3794)."""
    if lists is None:
        return None
    return checks.judged(lists[0]), [status for status in lists[1] if status.get("context") not in checks.HUB_STATUSES]


def _mergeable(
    pull: Mapping[str, Any],
    lists: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None,
    heavy: frozenset[str] = frozenset(),
) -> bool:
    """GitHub merges the head: `clean`, or `unstable` through nothing but the hub's own statuses and displays, which are
    no checks (ADR-2915, ADR-3794), and the statuses and the App's own check runs of the `heavy` checks, which never run
    (`_heavy`); `lists` are the head's check runs and statuses, None unread."""
    if pull.get("mergeable") is not True:
        return False
    state = pull.get("mergeable_state")
    if state != "unstable" or lists is None:
        return bool(state == "clean")
    return checks.only_hub_statuses_open(*lists, heavy)


def _required(
    workflows: tuple[str, ...],
    names: tuple[str, ...],
    runs: list[dict[str, Any]] | None,
    check_runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
) -> tuple[str, str | None]:
    """The state of what the lifecycle requires, and that of its `workflows` alone (None: it requires none); `failure`
    for `runs` None, the workflow runs that did not read."""
    if not workflows:
        return "success", None
    if runs is None:
        return "failure", "failure"
    state = checks.workflows_state(workflows, runs)
    return checks.worst((state, checks.required_state(names, check_runs, statuses))), state


def _ignored_suites(
    ignored_names: set[str], runs: list[dict[str, Any]] | None, others: list[dict[str, Any]]
) -> frozenset[int] | None:
    """The check suites of the workflows the lifecycle ignores; None when the workflow runs did not read. `others`, the
    runs GitHub links only to other pull requests, count here: their check runs stand at the commit like every other,
    so a canceller's skipped run of a stacked pull request held the head as `failure` (DFXswiss/front-api#173)."""
    if not ignored_names:
        return frozenset()
    if runs is None:
        return None
    return frozenset(
        run["suite"] for run in (*runs, *others) if run["path"] in ignored_names and run["suite"] is not None
    )


OPEN, NEVER = "open", "never"
"""What a read that names nothing says of the skipped runs of a head (`_place`): a later build can still get an answer,
or this answer is the last one at this head and base and proves of none of them that the base deleted its workflow."""
Said = frozenset[str] | str
"""One answer about the skipped runs (`_place`): the paths of the workflows it proves to count, `OPEN` or `NEVER`."""


def _place(gone: Mapping[int, frozenset[str]], said: Collection[Said]) -> tuple[frozenset[int], frozenset[int]]:
    """The one decision on a skipped run that may be of a workflow the base deleted: of the check suites `gone`, each
    with the workflow files of its runs, those that are left out, and those of which a read that can still succeed is
    missing (`LeftOut.unsure`). Every other one is a failure of the head. Only the first are no check; the others hold
    the merge alike, and the task is told of them as unread or as a failure. So nothing may stay unread that no later
    build decides, and an answer that decides does so at once, also beside a read that is missing.

    =========================================================  =====================  ================================
    Cause                                                      Can a later read       Result
                                                               still decide it
    =========================================================  =====================  ================================
    Every answer read and none names the workflow              no                     left out
    The comparison names the workflow: added, changed,         no                     failure
    renamed (either name) or deleted by the pull request
    The base or the default branch still has the workflow      no                     failure
    The trusted configuration names the workflow               no                     failure
    Listing of the workflows, or trusted configuration: 5xx,   yes                    unread
    no answer, or a first `404` (`UNPROVEN`)
    Listing: a settled `404`, empty, `LISTING_MAX` entries     no, the commit fixes   failure
    or more, out of form; configuration refused                it
    Tip of the base or of the default branch unread            yes                    unread
    Comparison or jobs: 5xx or no answer                       yes                    unread
    Any of the four: another 4xx, or no answer in GitHub's     yes, until it settled  unread, then failure
    form, one over the size limit among them                   (`AppRead.lasted`)
    Comparison or jobs: `404`, not the files or jobs GitHub    yes, until it settled  unread, then failure
    counts, out of form
    Pull request or comparison with `COMPARE_FILES` files or   no                     failure
    more
    A workflow run without a suite, an ID or an attempt, or    no                     failure
    with one of them out of form
    A check run without a suite or an ID, with one of them     no                     failure
    out of form, or of another app and without a workflow
    run of its suite
    A suite without a workflow run in whole lists              no                     failure
    List of check runs or workflow runs cut, workflow runs     yes                    unread
    unread, checks or statuses of one commit unread or cut
    Jobs: a full page that is not whole, or another job than   no                     failure
    the check run
    =========================================================  =====================  ================================

    Every `unread` of this table ends with `Doubt`: a read that may still succeed but never does, such as a commit with
    more statuses than one page or more workflow runs than the build asks for, is a failure as well from then on.
    A skipped run of a required check fails whatever its workflow is, and while the workflow runs did not read and the
    lifecycle ignores workflows, one that may be of any of them is unread until then whatever else is known
    (`checks.counting`). An answer that proves nothing is asked again by every build, also once it settled (`UNFIT`),
    and a proof then still leaves the run out."""
    named = frozenset[str]().union(*(one for one in said if not isinstance(one, str)))
    rest = frozenset(suite for suite, paths in gone.items() if NEVER not in said and paths.isdisjoint(named))
    return (frozenset(), rest) if OPEN in said else (rest, frozenset())


async def _base_workflows(read: Any, repo: str, tip: str) -> Said:
    """The paths of the workflow files the base has at `tip`, the commit its branch points to. `OPEN` for a listing that
    does not read (`_unread_at`), a first `404` among them (`AppRead._defines`); `NEVER` for one the commit fixes and that
    proves no file deleted: a `404` GitHub said twice (it does not tell a base without workflows from a failure of the
    access), one that is empty, may be cut (`LISTING_MAX`) or is out of form: each entry names one file of its own by
    its bare name, in form (`_is_path`), and by the path of exactly that name, as GitHub does, since any other name
    could make a workflow the base has look deleted.
    Read at the SHA, never by the base's name, as `_definition_file` says; kept in `SETTLED`, so all pull requests of
    the base share one request per commit of it."""
    path, query = f"/repos/{repo}/contents/{WORKFLOWS_DIR.rstrip('/')}", {"ref": tip}
    try:
        listing = await read.get(path, query)
    except GitHubAppError as error:
        _swallow(error)
        return NEVER if error.code == "not_found" else _unread_at(read, error, path, _query(query))
    if not isinstance(listing, list) or not 0 < len(listing) < LISTING_MAX:
        return NEVER
    found: set[str] = set()
    for entry in map(_obj, listing):
        name, file = entry.get("name"), entry.get("path")
        if not _is_path(name) or "/" in name or file != f"{WORKFLOWS_DIR}{name}" or file in found:
            return NEVER
        found.add(file)
    return frozenset(found)


async def _changed_at(read: Any, repo: str, tip: str, head: str, pull: Mapping[str, Any]) -> Said:
    """Every path the pull request changes against the base at `tip`, the old one of a rename too, from the comparison
    of the two commits, which GitHub makes from their merge base. An answer proves nothing unless it names all files
    of `pull` in form by the judgement of the build's own list (`_file_facts`): at GitHub's `base.sha` both read the
    very same answer, and one that lacks the workflow the pull request adds would make it look deleted.
    GitHub's list of the pull request names no commit of the base, so a base that moved can give it another merge base
    with the same figures. Kept in `SETTLED`: one request for each head and commit of the base. An answer that proves
    nothing is not kept and notes `UNFIT`, so each later build asks once more; it is `OPEN` until it settled
    (`_standing`), and `NEVER` at once with a full page (`COMPARE_FILES`), as of a pull request with that many files."""
    path = f"/repos/{repo}/compare/{tip}...{head}"
    files: Any = None
    try:
        files = _obj(await read.get(path)).get("files")
    except GitHubAppError as error:
        _swallow(error)
        if error.code in PASSING:
            _unfit(read, path)
            return OPEN
    found = _file_facts(files, pull)
    if found is not None:
        return frozenset(paths_of(found) or ())
    _unfit(read, path)
    return NEVER if isinstance(files, list) and len(files) >= COMPARE_FILES else _standing(read, path)


def _unfit(read: Any, path: str, query: tuple[tuple[str, str], ...] = ()) -> None:
    """The answer of `path` proves nothing: note `UNFIT` and let the next build ask GitHub again."""
    _fault(UNFIT)
    unsettle = getattr(read, "unsettle", None)  # a read of another form, a test's, keeps no answer
    if unsettle is not None:
        unsettle(path, query)


def _standing(read: Any, path: str, query: tuple[tuple[str, str], ...] = ()) -> str:
    """What GitHub's answer of `path` that proves nothing says: `OPEN` while GitHub may lag behind a push, `NEVER` once
    it lasted (`AppRead.lasted`). A read of another form, a test's, keeps no time, so its answer has."""
    lasted = getattr(read, "lasted", None)
    return NEVER if lasted is None or lasted(path, query) else OPEN


def _unread_at(read: Any, error: GitHubAppError, path: str, query: tuple[tuple[str, str], ...]) -> str:
    """What the failed read of the file or directory `path` at a commit says of the skipped runs (`_place`): `OPEN` for
    a failure that passes by itself (`PASSING`). Any other one - a refusal, a file that is no text, an answer over the
    size limit - may be what GitHub says of this commit every time, so it counts like an answer that proves nothing
    (`_unfit`, `_standing`)."""
    if error.code in PASSING:
        return OPEN
    _unfit(read, path, query)
    return _standing(read, path, query)


async def _configured_at(
    read: Any, repo: str, trusted: Callable[[str], Awaitable[Mapping[str, Any]]], tip: str
) -> Said:
    """`_configured` of the trusted configuration at the commit `tip`; `_unread_at` where it does not read, `NEVER`
    where that file is refused."""
    try:
        return _configured(await trusted(tip))
    except GitHubAppError as error:
        _swallow(error)
        return _unread_at(read, error, f"/repos/{repo}/contents/{guard_config.CONFIG_PATH}", _query({"ref": tip}))
    except ValueError:
        return NEVER


def _configured(config: Mapping[str, Any]) -> frozenset[str]:
    """Every workflow the trusted lifecycle names as one that counts: required, required under a condition - whether or
    not it holds for this pull request -, light, or with required checks. It names no heavy one (ADR-4554)."""
    lifecycle = _obj(config.get("lifecycle"))
    return frozenset(
        {
            *lifecycle.get("required_workflows", []),
            *(condition["workflow"] for condition in lifecycle.get("conditional_workflows", [])),
            *lifecycle.get("light_workflows", []),
            *lifecycle.get("required_checks", {}),
        }
    )


def _skips(check_runs: list[dict[str, Any]]) -> bool:
    """Whether a listed check run with a suite in form is skipped: it may be one of a workflow the base deleted
    (`_left_out`), so the workflow runs are read whatever the lifecycle names."""
    return any(checks.skipped(run) and run["suite"] not in (None, ODD_SUITE) for run in check_runs)


async def _left_out(
    read: Any,
    repo: str,
    head: str,
    *,
    pull: Mapping[str, Any],
    base_ref: str,
    default: str,
    tip: str | None,
    config: Mapping[str, Any],
    trusted: Callable[[str], Awaitable[Mapping[str, Any]]],
    ignored: frozenset[int],
    runs: list[dict[str, Any]],
    check_runs: list[dict[str, Any]],
) -> LeftOut:
    """The check suites of the skipped runs of workflows the base deleted (module docstring, "Skipped runs of deleted
    workflows"), with the branches and their commits this was judged at, which the last read of the build must find
    again (`_still`); both empty without one. Beside them those of which a read that can still succeed is missing
    (`LeftOut.unsure`); `_place` says which these are. `runs` are all workflow runs of the head and the merge commit,
    `check_runs` their check runs, none of these lists cut; `pull` is GitHub's answer of the pull request, whose figures
    prove its files (`_changed_at`), `ignored` are the suites left out already, `config` the trusted configuration the
    build read by the name of the `default` branch, `trusted` reads it at a commit, `tip` is the base's tip where the
    build read it (`_at_tip`). Where the default branch is not the base, it must not have the workflow either.
    Each answer is asked only while a suite may still be left out or is undecided, so without a candidate nothing is
    asked, and the jobs of the runs (`_jobs_alone`) only once all else holds."""
    gone = _may_be_deleted(config, runs, check_runs, ignored=ignored)
    gone = {suite: paths for suite, paths in gone.items() if paths}
    tips: dict[str, str | None] = {base_ref: tip} if tip else {}

    async def at(branch: str, ask: Callable[[str], Awaitable[Said]]) -> Said:
        """`ask`'s answer at the tip of `branch`, which the build reads once."""
        if branch not in tips:
            tips[branch] = await _tip(read, repo, branch)
        found = tips[branch]
        return OPEN if found is None else await ask(found)

    listed = partial(_base_workflows, read, repo)
    asks: list[tuple[str, Callable[[str], Awaitable[Said]]]] = [
        (base_ref, listed),
        (base_ref, lambda sha: _changed_at(read, repo, sha, head, pull)),
        (default, partial(_configured_at, read, repo, trusted)),
        *([] if default == base_ref else [(default, listed)]),  # what the default branch still has is not deleted
    ]
    said = [_known(pull, runs)]
    for branch, ask in asks:
        if any(_place(gone, said)):
            said.append(await at(branch, ask))
    alone, unsure = _place(gone, said)
    proven = frozenset[int]()
    for suite in (suite for suite in gone if suite in alone):
        jobs = _place({suite: gone[suite]}, [await _jobs_alone(read, repo, suite, runs, check_runs)])
        proven, unsure = proven | jobs[0], unsure | jobs[1]
    return LeftOut(ignored, proven, {name: sha for name, sha in tips.items() if sha} if proven else {}, unsure)


def _known(pull: Mapping[str, Any], runs: list[dict[str, Any]]) -> Said:
    """What is known of every skipped run without a further read (`_place`): `NEVER` where the pull request has too
    many files for the one page of a comparison (`COMPARE_FILES`), or one of its workflow `runs` names no suite in form
    and so may be one of any suite."""
    count = pull.get("changed_files")
    full = type(count) is int and count >= COMPARE_FILES
    return NEVER if full or any(run["suite"] is None for run in runs) else frozenset()


def _may_be_deleted(
    config: Mapping[str, Any],
    runs: list[dict[str, Any]],
    check_runs: list[dict[str, Any]],
    *,
    ignored: frozenset[int],
) -> dict[int, frozenset[str]]:
    """The check suites of `check_runs` that may be of a skipped run of a workflow the base deleted, by what is known
    without a further read, each with the workflow files of its `runs`, none for a suite without a run here: every check
    run of the suite is skipped, and each of its runs is skipped and of a workflow file the trusted `config` does not
    name; without a run here none of its check runs is of another app than GitHub Actions (`checks.FOREIGN`), whose
    suite has no workflow run in any list. Each check run has an ID, and each run an ID and an attempt, all in GitHub's
    form: without them no list of jobs can prove the one to be a job of the other (`_jobs_of`), whatever a later build
    reads. Every other one is a check (`_place`)."""
    configured = _configured(config)

    def may_go(run: Mapping[str, Any]) -> bool:
        path = run["path"]
        named = _is_path(path) and _WORKFLOW_FILE_RE.fullmatch(path) is not None
        jobs = run["id"] is not None and _github_id(run["attempt"]) is not None
        return named and jobs and path not in configured and checks.skipped(run)

    held = {None, ODD_SUITE, *ignored, *(run["suite"] for run in runs if not may_go(run))}
    held |= {run["suite"] for run in check_runs if not checks.skipped(run) or run["id"] is None}
    held |= {run["suite"] for run in check_runs if run.get(checks.FOREIGN)} - {run["suite"] for run in runs}
    left = dict.fromkeys(run["suite"] for run in check_runs if run["suite"] not in held)
    return {suite: frozenset(run["path"] for run in runs if run["suite"] == suite) for suite in left}


async def _jobs_alone(
    read: Any, repo: str, suite: int, runs: list[dict[str, Any]], check_runs: list[dict[str, Any]]
) -> Said:
    """Whether each of the `check_runs` of `suite` is proven to be a job of one of its workflow `runs` (`_jobs_of`): a
    workflow can write a check run with its token, and GitHub adds it to any suite of GitHub Actions on the commit
    (ADR-2111). The jobs of every run of the suite must read, so the list of one never hides what another's did not say.
    The answer names no path where that is proven, and is `OPEN` where a list can still prove it and none of the others
    says that it holds something else (`NEVER`).
    An answer that does not prove it is not kept and notes `UNFIT`, so each later build asks once more. The lists may
    name a run twice, so each attempt is asked once by its address: a failed read is kept nowhere."""
    own = {_jobs_path(repo, run): run for run in runs if run["suite"] == suite}
    answers = [await _jobs_of(read, repo, run) for run in own.values()]
    listed = [jobs for jobs in answers if not isinstance(jobs, str)]
    named = {run["id"] for run in check_runs if run["suite"] == suite}
    if len(listed) == len(answers) and named <= set[int]().union(*listed):
        return frozenset()
    for path in own:
        _unfit(read, path, _query({"per_page": PAGE}))
    return OPEN if OPEN in answers and NEVER not in answers else NEVER


def _jobs_path(repo: str, run: Mapping[str, Any]) -> str:
    """The address of GitHub's list of the jobs of the attempt `run` names, both in form (`_may_be_deleted`)."""
    return f"/repos/{repo}/actions/runs/{run['id']}/attempts/{run['attempt']}/jobs"


async def _jobs_of(read: Any, repo: str, run: Mapping[str, Any]) -> set[int] | str:
    """GitHub's IDs of the jobs of the skipped workflow run `run`, each the ID of its check run. `OPEN` where the list
    does not read for a reason that passes (`PASSING`), and until that answer settled (`_standing`) where GitHub does
    not find or refuses it, it is no list, is not whole by GitHub's `total_count` (`_all_given`) or has an entry without
    an ID, an address or an end. `NEVER` where it names one that is no skipped job of exactly this attempt, and where a
    full page is not whole (one page is read, and no canceller has more jobs).
    GitHub lists a check run a workflow wrote with its token there as well, as a job of the run whose suite it was added
    to. Only the address GitHub gives it (`html_url`) tells the two apart: a job's names the workflow run and the job,
    a written one's only the check run (`/runs/{id}`), whatever `details_url` its writer set; `html_url` is no
    parameter of the API that writes one. Measured at 00b6a912 of DFXswiss/agent (ADR-695, addendum of 2026-12-31)."""
    path, query = _jobs_path(repo, run), {"per_page": PAGE}
    answer: dict[str, Any] = {}
    try:
        answer = _obj(await read.get(path, query))
    except GitHubAppError as error:
        _swallow(error)
        if error.code in PASSING:
            return OPEN
    jobs = answer.get("jobs")
    listed: list[Any] = jobs if isinstance(jobs, list) else []
    whole = isinstance(jobs, list) and _all_given(listed, [answer.get("total_count")])
    if not whole:
        return NEVER if len(listed) >= PAGE else _standing(read, path, _query(query))
    found: set[int] = set()
    for job in map(_obj, listed):
        ident, shown = _github_id(job.get("id")), job.get("html_url")
        if ident is None or not isinstance(shown, str) or job.get("status") != "completed":
            return _standing(read, path, _query(query))
        address = f"https://github.com/{repo}/actions/runs/{run['id']}/job/{ident}"
        named = _github_id(job.get("run_id")), _github_id(job.get("run_attempt")), shown.lower()
        if named != (run["id"], run["attempt"], address.lower()) or job.get("conclusion") != "skipped":
            return NEVER
        found.add(ident)
    return found


@dataclass(frozen=True)
class LeftOut:
    """The check suites of a head that are no check of it (`_suites_left_out`): `named` those of the workflows the
    lifecycle ignores, None where the workflow runs did not read; `deleted` those of the skipped runs of workflows the
    base deleted, judged at `tips` (`_left_out`); `unsure` those of skipped runs of which a later read can still say
    that the base deleted their workflow (`_place`): they stay checks of the head and are told as unread
    (`checks.doubted`)."""

    named: frozenset[int] | None = frozenset()
    deleted: frozenset[int] = frozenset()
    tips: Mapping[str, str] = field(default_factory=dict)
    unsure: frozenset[int] = frozenset()

    @property
    def ignored(self) -> frozenset[int] | None:
        """Both together; None where the workflow runs did not read."""
        return None if self.named is None else self.named | self.deleted


async def _suites_left_out(
    read: Any, rules: Mapping[str, Any], repo: str, head: str, *, ignored_names: set[str],
    runs: list[dict[str, Any]] | None, others: list[dict[str, Any]], check_runs: list[dict[str, Any]], cut: set[str],
    pull: Mapping[str, Any], base_ref: str, default: str, tip: str | None, config: Mapping[str, Any],
    known: list[dict[str, Any]],
) -> LeftOut:  # fmt: skip
    """The suites the checks of the head leave out (`LeftOut`): those of the workflows the lifecycle ignores
    (`_ignored_suites`) and, only where the workflow runs read and no list was cut (`cut`), those of the skipped runs of
    workflows the base deleted (`_left_out`). Else this build asks nothing more for these, and a later one can read the
    lists (`OPEN`); `known` are all workflow runs of the head that read then, those of other pull requests too."""
    named = _ignored_suites(ignored_names, runs, others)
    if runs is None or cut:  # a cut list may lack a failed run of the suite
        listed = known if runs is None else [*runs, *others]
        gone = _may_be_deleted(config, listed, check_runs, ignored=named or frozenset())
        return LeftOut(named, unsure=_place(gone, [_known(pull, listed), OPEN])[1])
    with _only_here(True):
        return await _left_out(
            read, repo, head, pull=pull, base_ref=base_ref, default=default, tip=tip, config=config,
            trusted=partial(rules["guard_config"].trusted, read, repo), ignored=named or frozenset(),
            runs=[*runs, *others],
            check_runs=check_runs,
        )  # fmt: skip


def _stands_in(
    notice: database_notice.Judged,
    workflows: tuple[str, ...],
    runs: list[dict[str, Any]] | None,
    config: Mapping[str, Any],
) -> bool:
    """Whether the hub's judgement of a control check stands in for the run of its workflow (module docstring,
    "Control checks judged by the hub"): the lifecycle requires the workflow and names exactly the one check the
    judgement implements (`database_notice.stands_for`), its runs read and none of them is one of it. A run of it that
    exists, or another or renamed job of it, decides as before."""
    if runs is None or notice.check.path not in workflows or not database_notice.stands_for(config, notice.check):
        return False
    return all(run["path"] != notice.check.path for run in runs)


def _lifecycle_judged(
    notice: database_notice.Judged | None,
    lifecycle: tuple[tuple[str, ...], tuple[str, ...]],
    runs: list[dict[str, Any]] | None,
    *,
    config: Mapping[str, Any],
    base_ref: str,
    pull: Mapping[str, Any],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The required workflows and checks of the lifecycle (`lifecycle`), without the workflow of a control check the
    hub judged while its judgement stands in for the missing run (`_stands_in`), passed or failed."""
    if notice is None or not _stands_in(notice, lifecycle[0], runs, config):
        return lifecycle
    return checks.required_lifecycle(database_notice.lifted(config, notice.check.path), base_ref, _labels(pull))


@dataclass(frozen=True)
class Aggregate:
    """What counts of the aggregate status of the light checks of a head whose light checks the platform runs (module
    docstring, "Light checks the platform runs"): the state of the CI controller's newest status of that context under
    the base's current definition, None for none that counts, with the reason of one that stands there but does not
    count (`check_details.HUB_REASONS`), None where nothing stands there; `ident` is GitHub's ID of the counted one.
    `shown`: where two reads disagree (`DISAGREED`), the failed entry of that context one of them named, which stays
    among the statuses, so the head is never better off than the worst of them; None where none of them failed. The
    controller reports the aggregate as a status, as a check run of its App, or as both (`_aggregate`): `at` is when
    the counted one was posted, `runs` are the IDs of its check runs of that name, which the aggregate stands for."""

    state: str | None
    reason: str | None = None
    ident: int | None = None
    shown: dict[str, Any] | None = None
    at: datetime | None = None
    runs: frozenset[int] = frozenset()

    def others(self, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The head's check runs without those the aggregate was judged from (`runs`); a run of that name of another
        App stays a check of the head like any other."""
        return [run for run in runs if run["name"] != platform_light.STATUS or run.get("id") not in self.runs]

    def statuses(self, combined: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The head's combined statuses with the aggregate the controller posted in place of whatever GitHub shows for
        that context, without it where none counts but for the failed entry of two reads that disagree (`shown`)."""
        kept = [status for status in combined if status["context"] != platform_light.STATUS]
        if self.state is None:
            return kept if self.shown is None else [*kept, self.shown]
        return [*kept, {"context": platform_light.STATUS, "state": self.state, "id": self.ident}]


async def _tip(read: Any, repo: str, base_ref: str) -> str | None:
    """The commit the base branch points to now (`GET …/git/ref/heads/{base}`), None where GitHub names none or it does
    not read. The CI controller stamps the aggregate with the definition at this tip (`agent_runner.ci.controller`,
    by the base's name). GitHub's `base.sha` of a pull request is not it: that one stays where the base stood at the
    last change of the pull request, so after a change of the definition the hub judged by the old one and held every
    open head for ever (#4579). Always asked of GitHub (`AppRead.fresh`; a read of another form, a test's, answers with
    `get`): an answer another build of the pass read may be of before a push."""
    path = f"/repos/{repo}/git/ref/heads/{quote(base_ref, safe='/')}"
    try:
        found = _obj(await getattr(read, "fresh", read.get)(path))
    except GitHubAppError as error:
        _swallow(error)
        return None
    sha = _obj(found.get("object")).get("sha")
    return sha if isinstance(sha, str) and _SHA_IN.fullmatch(sha) is not None else None


async def _definition_file(read: Any, repo: str, sha: object) -> bytes | None:
    """The base's `.agent/ci.json` at the commit `sha`, empty where the base has none, None where `sha` is no
    SHA or the file does not read.
    Read at that SHA, never by the base's name: an answer about a branch's files is shared by the builds of a pass for
    up to `MEMO_S`, so after a push to the base a build could judge the previous definition (finding 2 of Review 2 of
    #3884). A file at a SHA never changes, so the read is kept in `SETTLED` and costs one request per base SHA. A file
    GitHub does not find there counts as none only once it said so twice (`AppRead._defines`); before, it does not
    read."""
    if not isinstance(sha, str) or _SHA_IN.fullmatch(sha) is None:
        return None
    try:
        text = await read.file(repo, gate.PATH, sha)
    except GitHubAppError as error:
        _swallow(error)
        return None
    return (text or "").encode("utf-8")


async def _definition(read: Any, repo: str, sha: object) -> str | None:
    """The digest of the base's `.agent/ci.json` (`gate.version_of`, as the controller stamps it) at the commit `sha`,
    the tip of the base branch (`_tip`), None where it does not read (`_definition_file`)."""
    raw = await _definition_file(read, repo, sha)
    return None if raw is None else gate.version_of(raw)


async def _heavy(
    read: Any,
    repo: str,
    tip: str | None,
    pull: Mapping[str, Any],
    lists: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None,
) -> frozenset[str]:
    """The contexts of the heavy checks of the base, where the platform runs the repository's light checks: none of
    them runs in the CI (ADR-4552), so a status or a check run of the App left there, green, red, pending or stopped, is
    no check of the head. They are those the definition at `tip` names heavy, the tip of the base branch (`_tip`): at
    GitHub's `base.sha`, which does not follow the branch, a check the base names `heavy` only since then would hold
    every open head for ever by its leftover (#4601). A check the base has removed since then would do the same, since
    no controller reports it any more: so where a status or an own check run of the head (`lists`) that did not pass
    stands on a name the tip does not define, the checks the definition at `base.sha` of `pull` names heavy count as
    such too. A check the tip defines is only what the tip says: a light one always counts. Empty where the tip or its
    definition does not read or defines no check: then every one counts."""
    if not platform_light.platform_runs(repo):
        return frozenset()
    raw = await _definition_file(read, repo, tip)
    defined, heavy, _version = gate.required_checks_of(raw)
    recorded = _obj(pull.get("base")).get("sha")
    runs, statuses = lists or ([], [])
    left = {status["context"] for status in statuses if status["state"] != "success"}
    # `conclusion` is None until a run ends
    left |= {run["name"] for run in runs if run.get(checks.OWN) and run["conclusion"] not in checks.GOOD_CONCLUSIONS}
    if not defined or recorded == tip or left <= defined | checks.HUB_STATUSES | {platform_light.STATUS}:
        return heavy
    former = gate.required_checks_of(await _definition_file(read, repo, recorded))[1]
    return heavy | (former - defined)


async def _at_tip(read: Any, repo: str, base_ref: str) -> tuple[str | None, str | None]:
    """The tip of the base branch (`_tip`) and the digest of the definition of the checks at exactly it
    (`_definition`), each None where it does not read; nothing is read for a repository whose light checks the platform
    does not run."""
    if not platform_light.platform_runs(repo):
        return None, None
    tip = await _tip(read, repo, base_ref)
    return tip, await _definition(read, repo, tip)


Newest = tuple[dict[str, Any] | None, dict[str, Any] | None]
"""The newest status of the aggregate's context of any account and the newest of the controller (`_newest_own`)."""


async def _newest_own(read: Any, repo: str, head: str, login: str, name: str = platform_light.STATUS) -> Newest | None:
    """The newest status of the context `name` (the aggregate's, or that of another check for `_outlived`)
    of any account and the newest one of `login`, from GitHub's list of the head's statuses
    (`GET …/commits/{sha}/statuses`), read page by page and only until the latter is found: a head
    with more statuses than `CHECK_PAGES` pages hold is not held for that while the controller's newest one stands on
    an early page (finding 4 of Review 2 of #3884). GitHub returns the list "in reverse chronological order. The first
    status in the list will be the latest one" (REST API, "List commit statuses for a reference"), and its IDs grow
    with each new status; this is checked, not assumed: every ID must be below the one before it, also across pages,
    so the first status of `login` found is its newest. The check alone does not prove that no status is left out: it
    holds only because each page is asked after the one before it was answered. Then a status posted between two pages
    pushes the items down and shows one of them twice, which is no descending order. A page answered before the one
    above it would instead lose the item that a later status pushed over the border, with the IDs still descending, so
    no page after the first is ever asked ahead (`learn` keeps none for `warm`, `_ahead`), and no other answer of these
    pages outlives its build (`_COMMON_RE`, `_fixed`, `heldchecks.Head.answer` take none; `AppRead.again` asks only
    the pull request; a conditional request gives GitHub's current page). An entry of the context whose creator does
    not read (`gate.status_of` names none: no `creator`, no login, or one that is no text; or a text no GitHub account
    can have, `reviews.LOGIN_RE`: empty, only whitespace, with a space, another sign or letter, or longer than 39
    characters) above the first one of `login` is unproven: it may be the controller's own newer failure, so the older
    status below it never counts and the answer is None, never that older one (merge blocker of Review 2 of #3884, the
    forms of a login of Review 2 of #4212). An entry readably of another account is passed over as before and never
    counts. None where the order does not hold, such an unidentified entry stands
    above the status of `login`, or that status is not found within `CHECK_PAGES` full pages; `(newest, None)` where
    the list ends without one."""
    path = f"/repos/{repo}/commits/{head}/statuses"
    newest: dict[str, Any] | None = None
    below: int | None = None
    for number in range(1, CHECK_PAGES + 1):
        page = await read.get(path, {"per_page": PAGE, "page": number})
        if not isinstance(page, list):
            raise GitHubAppError("invalid_answer")
        for item in map(_obj, page):
            ident = _github_id(item.get("id"))
            if ident is None or (below is not None and ident >= below):
                return None  # not newest first: nothing of the order is proven
            below = ident
            status = gate.status_of(item)
            if status.context != name:
                continue
            creator = status.creator
            if not isinstance(creator, str) or reviews.LOGIN_RE.fullmatch(creator) is None:
                return None  # whose it is does not read: an older status of `login` below it proves nothing
            newest = item if newest is None else newest
            if creator == login:
                return newest, item
        if len(page) < PAGE:
            return newest, None
    return None


def _agrees(newest: Mapping[str, Any] | None, shown: Mapping[str, Any] | None) -> bool:
    """Whether the newest status of the aggregate's context in GitHub's list (`_newest_own`) is the one the head's
    combined status shows for it (`check_lists`: GitHub's answer, or the hub's mirror in its place), by GitHub's ID and
    state, or neither names one. GitHub never changes a status, so the same newest one means the list and the
    combined status, and with it the mirror whose digest a remembered build stands on (`_stamped`), show the same
    statuses of that context."""
    if newest is None or shown is None:
        return newest is None and shown is None
    ident = _github_id(newest.get("id"))
    return ident is not None and ident == shown.get("id") and _word(newest.get("state")) == shown.get("state")


def _failed_of(*found: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Of the entries of the aggregate's context that reads which disagree named, the first that did not pass or wait
    (`failure`, `error`) as a combined status names it; None where each passed or waits."""
    for item in found:
        if item is not None and _word(item.get("state")) not in ("success", "pending"):
            return {"context": platform_light.STATUS, "state": _word(item.get("state")), "id": item.get("id")}
    return None


APART_S = 60.0
"""How far the times of the controller's status and check run of the aggregate must lie apart for the newer one to
decide alone (`_deciding`): it posts both of one change within seconds, and either write may be the later one."""


async def _own_runs(
    read: Any, repo: str, head: str, name: str = platform_light.STATUS
) -> dict[int, dict[str, Any]] | None:
    """The check runs `name` (the aggregate's, that of another check for `_outlived`, or that of a check for
    `_newest_reported`) the platform's App wrote on the head, every one of them (`filter=all`), by GitHub's ID, from
    GitHub's list, which alone names the digest in `external_id`: the hub's mirror keeps none, and the query with a page
    keeps it from answering (`heldchecks.Head.answer`). None where an entry of that name has no ID or names no App, so
    its owner is unproven, or the list goes on beyond `CHECK_PAGES` pages."""
    path = f"/repos/{repo}/commits/{head}/check-runs"
    own: dict[int, dict[str, Any]] = {}
    for number in range(1, CHECK_PAGES + 1):
        query = {"check_name": name, "filter": "all", "per_page": PAGE, "page": number}
        found = _obj(await read.get(path, query)).get("check_runs")
        if not isinstance(found, list):
            raise GitHubAppError("invalid_answer")
        for item in map(_obj, found):
            if item.get("name") != name:
                continue
            ident, app = _github_id(item.get("id")), item.get("app")
            if ident is None or not isinstance(app, Mapping) or type(app.get("id")) is not int:
                return None
            if display.is_verdict(item):
                own[ident] = item
        if len(found) < PAGE:
            return own
    return None


def _runs_agree(own: Mapping[int, Mapping[str, Any]], listed: list[dict[str, Any]]) -> bool:
    """Whether the newest of the App's own runs of the aggregate's name among the head's check runs (`check_lists`,
    never empty here) stands in GitHub's full list of them (`_own_runs`) with the same result. Whether an unfinished one
    is queued or runs says nothing here: GitHub sends no delivery when a run starts, so the mirror may still show it
    queued. The full list may name a newer run: `check_lists` holds only the latest by the time of their end."""
    if any(run["id"] is None for run in listed):
        return False
    newest = max(listed, key=lambda run: int(run["id"]))
    found = own.get(newest["id"])
    if found is None:
        return False
    ended = found.get("status") == "completed"
    return bool(ended == (newest["status"] == "completed") and found.get("conclusion") == newest["conclusion"])


def _entry(aggregate: Aggregate) -> dict[str, Any] | None:
    """A counted aggregate as `_failed_of` takes it; None for one that does not count."""
    return None if aggregate.state is None else {"state": aggregate.state, "id": aggregate.ident}


def _rank(aggregate: Aggregate) -> int:
    """How far an aggregate is from passing: passed, waiting, of an earlier definition, failed."""
    if aggregate.state is None:
        return 2
    return {"success": 0, "pending": 1}.get(aggregate.state, 3)


def _deciding(status: Aggregate, run: Aggregate) -> Aggregate:
    """Which of the controller's status and check run of the aggregate counts where both stand on the head: the newer
    one where their times lie further apart than `APART_S`, as on a head whose repository changed its form of report;
    else, or where a time does not read, the one further from passing (`_rank`), so two reports of one change never
    make a green one of a red or unfinished one."""
    if status.at is not None and run.at is not None and abs((status.at - run.at).total_seconds()) > APART_S:
        return status if status.at > run.at else run
    return status if _rank(status) > _rank(run) else run


async def _outlived(read: Any, repo: str, head: str, run: Mapping[str, Any]) -> bool:
    """Whether the App's own check run `run`, which did not pass, was left behind: GitHub's lists name it as the App's
    newest one of its name, in the same state, and as the newest status of that context a `success` of the controller's
    account posted more than `APART_S` after it. A run that failed is compared by the time it ended. One that is
    unfinished or `cancelled` has no result, so what counts is when it began: a controller may end a run it replaced
    long after the newer report. Whatever does not read, or whose account or time is unknown, proves nothing."""
    login, name = platform_light.controller(), str(run["name"])
    if login is None:
        return False
    try:
        own = await _own_runs(read, repo, head, name)
        listed = await _newest_own(read, repo, head, login, name)
    except GitHubAppError as error:
        _swallow(error)
        return False
    if not own or listed is None:
        return False
    newest, (status, posted) = own[max(own)], listed
    if status is None or posted is not status or _word(status.get("state")) != "success":
        return False
    ended = newest.get("status") == "completed"
    said = newest.get("conclusion")
    same = _github_id(newest.get("id")) == run.get("id") and said == run["conclusion"]
    same = same and ended == (run["status"] == "completed")
    result = ended and said != "cancelled"
    since, at = _time(newest.get("completed_at" if result else "started_at")), _time(status.get("created_at"))
    return same and since is not None and at is not None and (at - since).total_seconds() > APART_S


async def _own_success(read: Any, repo: str, head: str, name: str, runs: list[dict[str, Any]]) -> bool:
    """Whether the App itself says `success` under `name`: its newest check run among `runs` does, and each one without
    an ID (`checks.undisplaced`), or, without a run, the newest status of that context is a `success` of the
    controller's account. What does not read proves nothing."""
    own = [run for run in runs if run["name"] == name and run.get(checks.OWN)]
    if own:
        return all(run["conclusion"] == "success" for run in checks.undisplaced(own))
    login = platform_light.controller()
    if login is None:
        return False
    try:
        listed = await _newest_own(read, repo, head, login, name)
    except GitHubAppError as error:
        _swallow(error)
        return False
    if listed is None or listed[1] is None:
        return False
    return listed[0] is listed[1] and _word(listed[1].get("state")) == "success"


async def _aggregate(
    read: Any,
    repo: str,
    head: str,
    definition: str | None,
    combined: list[dict[str, Any]],
    *,
    runs: Sequence[dict[str, Any]] = (),
) -> Aggregate:
    """The aggregate of the head (`Aggregate`) from whichever form the controller reported it in (ADR-871 section 10,
    the setting `reports`): its status (`_status_aggregate`), its check run, or the deciding one of both (`_deciding`).
    `runs` are the head's check runs (`check_lists`). Only a run the platform's own App wrote counts (`checks.OWN`,
    `display.is_verdict`), as only a status of its account does; one of another App is named `AGGREGATE_FOREIGN` where
    nothing else stands there. Where one of its own is listed, GitHub's full list of that name is read (`_own_runs`,
    one request more; none on a head with statuses only): its newest run by ID decides, by the digest in its
    `external_id` (`gate.app_run_of`), and one that has not completed, queued or running, is `pending`. A list that
    does not read counts none and notes `UNREAD`; one that does not name the listed run in the same state notes
    `DISAGREED` (`_runs_agree`). In both cases the runs stay among the checks of the head and a failed entry stays
    (`_failed_of`)."""
    status = await _status_aggregate(read, repo, head, definition, combined)
    named = [run for run in runs if run["name"] == platform_light.STATUS]
    listed = [run for run in named if run.get(checks.OWN)]
    if status.reason == check_details.AGGREGATE_UNREAD:
        return status
    if not listed:
        nothing = status.state is None and status.reason is None
        return replace(status, reason=check_details.AGGREGATE_FOREIGN) if named and nothing else status
    try:
        own = await _own_runs(read, repo, head)
    except GitHubAppError as error:
        _swallow(error)
        own = None
    if own is None:
        _fault(UNREAD)
        return Aggregate(None, check_details.AGGREGATE_UNREAD, shown=_failed_of(_entry(status)))
    newest = own[max(own)] if own else {}
    found = gate.app_run_of(newest)
    if not _runs_agree(own, listed):
        _disagreed()
        entry = {"state": found.state, "id": newest["id"]} if own else None
        return Aggregate(None, check_details.AGGREGATE_UNREAD, shown=_failed_of(_entry(status), entry))
    at = _time(newest.get("completed_at")) or _time(newest.get("started_at"))
    if gate.version_in(found.description) == definition:
        run = Aggregate(found.state, None, _github_id(newest["id"]), at=at)
    else:
        run = Aggregate(None, check_details.AGGREGATE_EARLIER, at=at)
    stands = status.state is not None or status.reason == check_details.AGGREGATE_EARLIER
    return replace(_deciding(status, run) if stands else run, runs=frozenset(own))


async def _status_aggregate(
    read: Any, repo: str, head: str, definition: str | None, combined: list[dict[str, Any]]
) -> Aggregate:
    """The aggregate by the statuses of the head alone, judged on one consistent state: the controller's account
    (`light.controller`), the digest of the base's `.agent/ci.json` at the tip of the base branch
    (`definition`, `_tip`, `_definition`; None: it did not read), and GitHub's list of the head's statuses newest first
    up to the controller's newest one (`_newest_own`; the hub's rows of a head keep no description, so the query keeps
    them from answering it, `heldchecks.Head.answer`, and a later due time renews the build while the mirror proves the
    head's statuses unchanged, `_stamped`). The list must agree with the head's combined status (`combined`, `_agrees`):
    where they name another newest status of the context - one of them older than the other - no state counts, the
    head is held as unread with the failed entry either named (`_failed_of`), and the build notes `DISAGREED`, so it is
    not remembered and is built again. Of the controller's newest status its state counts where its description
    carries the digest (`gate.version_in`); a status of any other account never counts, whatever its state. An unknown
    account, a status of the context above the controller's newest one whose creator does not read (`_newest_own`), or
    a definition or list that does not read, counts none, names why and notes `UNREAD`, so such a build is not
    remembered and is built again soon."""
    shown = next((status for status in combined if status["context"] == platform_light.STATUS), None)
    login = platform_light.controller()
    try:
        listed = None if login is None or definition is None else await _newest_own(read, repo, head, login)
    except GitHubAppError as error:
        _swallow(error)
        listed = None
    if listed is None:
        _fault(UNREAD)  # built again at the waits of `told.AGAIN_S`, never remembered
        return Aggregate(None, check_details.AGGREGATE_UNREAD)
    newest, own = listed
    if not _agrees(newest, shown):
        _disagreed()
        return Aggregate(None, check_details.AGGREGATE_UNREAD, shown=_failed_of(shown, newest, own))
    if own is None:
        return Aggregate(None, check_details.AGGREGATE_FOREIGN if shown is not None else None)
    status, at = gate.status_of(own), _time(own.get("created_at"))
    if gate.version_in(status.description) != definition:
        return Aggregate(None, check_details.AGGREGATE_EARLIER, at=at)
    return Aggregate(_word(status.state), None, _github_id(own.get("id")), at=at)


def _with_platform(
    facts: dict[str, Any], aggregate: Aggregate | None, notice: database_notice.Judged | None
) -> dict[str, Any]:
    """The facts with what the hub says of a repository whose light checks the platform runs or whose control check it
    judges (module docstring): the aggregate that does not count (`_aggregate_missing`; `aggregate` None where the lists
    did not read or the platform runs no light check of the repository) and a failed judgement (`_notice_failed`)."""
    if aggregate is not None and aggregate.state is None:
        _aggregate_missing(facts, aggregate.reason)
    if notice is not None and not notice.ok:
        _notice_failed(facts, notice)
    return facts


def _not_yet(state: object) -> object:
    """A state of the checks that would pass, held at `pending` while the aggregate of the light checks is missing."""
    return "pending" if state in ("success", "none") else state


async def _platform_lists(
    read: Any,
    repo: str,
    head: str,
    definition: str | None,
    lists: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None,
    *,
    heavy: frozenset[str],
) -> tuple[tuple[list[dict[str, Any]], list[dict[str, Any]]] | None, Aggregate | None]:
    """The head's `lists` with only the CI controller's own aggregate under the base's current definition among its
    statuses (`_aggregate`, `definition` its digest at the base's tip), without the check runs that aggregate was
    judged from (`Aggregate.others`) and without the statuses and the App's own check runs of the `heavy` checks
    (`_heavy`), and that aggregate, where the platform runs the repository's light checks; else unchanged and none
    (module docstring)."""
    if lists is None or not platform_light.platform_runs(repo):
        return lists, None
    aggregate = await _aggregate(read, repo, head, definition, lists[1], runs=lists[0])
    runs = checks.without_heavy_runs(aggregate.others(lists[0]), heavy)
    return (runs, checks.without_heavy(aggregate.statuses(lists[1]), heavy)), aggregate


def _aggregate_missing(facts: dict[str, Any], reason: str | None) -> None:
    """The facts of a head without an aggregate of its light checks that counts (`_aggregate`): no state of the checks
    passes and the light checks are missing (`light_missing`); named as not started where nothing stands there, else
    held with the `reason` (`check_details.HELD`)."""
    facts["checks"] = _not_yet(facts["checks"])
    facts["light_missing"] = True
    if reason is None:
        facts[check_details.KEY]["not_started"].append([platform_light.STATUS, False])
    else:
        check_details.hold(facts[check_details.KEY], platform_light.STATUS, reason)
    for key in ("triage", checks.LIGHT_ALONE):
        if isinstance(facts.get(key), dict):
            facts[key]["checks"] = _not_yet(facts[key]["checks"])


def _notice_failed(facts: dict[str, Any], notice: database_notice.Judged) -> None:
    """The facts of a head whose control check the hub judged and that did not pass: a failed check, as a red run of
    that name would be (`checks`, `red_checks`, `triage`, `checks.LIGHT_ALONE`), named with its reason under
    `check_details.HELD`. What the light checks alone say is kept beside it (`ignores.LIGHT_KEY`), so their start and
    state never follow from the judgement (`agent_hub.prflow.facts._light`). The triage keeps the runs it would start
    again and whether a check still runs (`rerun`, `going`), so no repair job goes out while other checks run."""
    details = facts[check_details.KEY]
    alone = facts.get(checks.LIGHT_ALONE)
    view = (
        {"red": alone.get("red"), "checks": alone.get("checks")}
        if isinstance(alone, dict)
        else {"red": facts.get("red_checks"), "checks": facts.get("checks")}
    )
    details.setdefault(ignores.LIGHT_KEY, view)
    check_details.hold(details, notice.check.name, database_notice.MISSING)
    checks.add_failure(facts)
    if isinstance(facts.get("triage"), dict):
        facts["triage"].update(checks="failure", red=True)
    if isinstance(alone, dict):
        alone.update(red=True, checks="failure")


@dataclass
class Known:
    """The workflow runs of the head that read while those of the merge commit did not (`_runs_of`), for the notice to
    the task alone: `own` those of the pull request, `others` those GitHub links only to other ones. Both say which
    workflow a check run is of (`every`); what proves a failure is asked of `own` alone (`failing`)."""

    own: list[dict[str, Any]] = field(default_factory=list)
    others: list[dict[str, Any]] = field(default_factory=list)

    @property
    def every(self) -> list[dict[str, Any]]:
        return [*self.own, *self.others]

    def failing(self, *, doubt: bool) -> list[dict[str, Any]]:
        """Those that may prove a failure: with `doubt` none without a job (`checks.without_job`), since one of the
        merge commit may have checked what it did not."""
        return [run for run in self.own if not (doubt and checks.without_job(run))]

    def settled(self, config: Mapping[str, Any]) -> frozenset[int]:
        """The check suites that are of no workflow the lifecycle of `config` ignores (`checks.counting`)."""
        names = _obj(config.get("lifecycle")).get("ignored_workflows", [])
        ignored = {run["suite"] for run in self.every if run["path"] in names}
        return frozenset(run["suite"] for run in self.every if run["suite"] is not None) - ignored


async def _runs_of(
    read: Any, repo: str, number: int, shas: tuple[str, ...], cut: set[str], *, alone: bool,
    known: Known,
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]] | None, list[dict[str, Any]]]:  # fmt: skip
    """The workflow runs of the head, the first of `shas`, those of all of them, and the runs of all of them GitHub
    links only to other pull requests (`_commit_runs`, which notes a cut list in `cut`); None, None and none when one
    does not read, and for no `shas`, a build that needs none of them. The rows of the heavy runs belong to the head
    alone, so a run of the merge commit owes no verdict on them. `alone`: only a skipped check run needs them
    (`_only_here`). `known` gets the runs of the head that read while those of the merge commit did not, for the notice
    to the task alone."""
    if not shas:
        return None, None, []
    listed: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    try:
        with _only_here(alone):
            for sha in shas:
                found = await _commit_runs(read, repo, sha, number, cut)
                listed.append(found)
    except GitHubAppError as error:
        _swallow(error)
        for own, others in listed:
            known.own, known.others = own, others
        return None, None, []
    return listed[0][0], [run for own, _ in listed for run in own], [run for _, others in listed for run in others]


def _part_red(
    lists: tuple[list[dict[str, Any]], list[dict[str, Any]]], config: Mapping[str, Any], base_ref: str,
    pull: Mapping[str, Any], *, verdicts: frozenset[str], owes: bool, doubt: bool,
) -> bool:  # fmt: skip
    """Whether the checks of one commit are red on their own, where those of the other one did not read and so nobody
    asked for the workflow runs: a check `red_checks` counts unless its workflow may be an ignored one
    (`checks.counting`), one that ended without `success` (`checks.workflow_red`: of a required check, and of any other
    one only where it can be of no workflow the lifecycle ignores, a skipped one only where no later build can prove it
    to be of a workflow the base deleted, `_place`), or the status of the rows of the heavy runs where no run's verdict
    on them is owed (`owes`; else that status only shows the verdict). Without `doubt` each of these counts that may be
    a failure (`Doubt`)."""
    runs, statuses = lists
    workflows, names = checks.required_lifecycle(config, base_ref, _labels(pull))
    ignored = None if _obj(config.get("lifecycle")).get("ignored_workflows") else frozenset[int]()
    unsure = _place(_may_be_deleted(config, [], runs, ignored=frozenset()), [_known(pull, []), OPEN])[1]
    ended = checks.workflow_red(
        workflows, names, None, runs, verdicts=verdicts, ignored=ignored, unsure=unsure if doubt else frozenset()
    )
    counted = checks.counting(runs, names, ignored=ignored) if doubt else runs
    return (
        ended[checks.WORKFLOW_RED]
        or checks.red_checks(counted, checks.without_rows(statuses), verdicts)
        or (not owes and checks.rows_of(statuses) == "failure")
    )


def _ended_red(
    both: tuple[list[dict[str, Any]], list[dict[str, Any]]], config: Mapping[str, Any],
    lifecycle: tuple[tuple[str, ...], tuple[str, ...]], runs: list[dict[str, Any]] | None, *, known: Known,
    left: LeftOut, verdicts: frozenset[str], doubt: bool,
) -> tuple[bool, dict[str, bool]]:  # fmt: skip
    """Whether a check of the lists `both` or a required workflow of `lifecycle` is red, and the fact
    `checks.WORKFLOW_RED`. `known` are the workflow runs of the head that read where `runs`, all of them, did not. With
    `doubt` only what is a failure whatever did not read (`checks.counting`, `LeftOut.unsure`), without it all that may
    be one (`Doubt`)."""
    workflows, names = lifecycle
    settled = known.settled(config)
    ended = checks.workflow_red(
        workflows, names, known.failing(doubt=doubt) if runs is None else runs, both[0], verdicts=verdicts,
        ignored=left.ignored, unsure=left.unsure if doubt else frozenset(), settled=settled,
    )  # fmt: skip
    counted = checks.counting(both[0], names, ignored=left.ignored, settled=settled) if doubt else both[0]
    return ended[checks.WORKFLOW_RED] or checks.red_checks(counted, both[1], verdicts), ended


def _undecided(
    both: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None, left: LeftOut, verdicts: frozenset[str]
) -> bool:
    """Whether nobody knows what a failed or skipped check run of the lists `both` belongs to: they or the workflow runs
    did not read, or a later read can still say that the base deleted its workflow (`_place`, `checks.doubted`)."""
    if both is None or left.ignored is None:
        return True
    return checks.doubted(both[0], verdicts=verdicts, ignored=left.ignored, unsure=left.unsure)


def _told_ends(
    both: tuple[list[dict[str, Any]], list[dict[str, Any]]] | None,
    parts: Sequence[tuple[list[dict[str, Any]], list[dict[str, Any]]] | None], config: Mapping[str, Any],
    lifecycle: tuple[tuple[str, ...], tuple[str, ...]], runs: list[dict[str, Any]] | None, *, base_ref: str,
    pull: Mapping[str, Any], known: Known, left: LeftOut, verdicts: frozenset[str], owes: bool, rows: str,
    unread: bool, doubt: Doubt,
) -> dict[str, bool]:  # fmt: skip
    """What the task is told of the ended checks: `checks.WORKFLOW_RED` where all lists (`both`) did read, and
    `checks.UNREAD` while something did not (`unread`, `_undecided`) and nothing that did is red, of what may be red
    only until its `doubt` is over. Without `both` the lists of the head or of the merge commit alone, or the check runs
    of one without its statuses, are judged (`parts`)."""

    def judged(*, doubting: bool) -> tuple[bool, dict[str, bool]]:
        if both is None:
            named: dict[str, Any] = {"verdicts": verdicts, "owes": owes, "doubt": doubting}
            return any(_part_red(one, config, base_ref, pull, **named) for one in parts if one is not None), {}
        red, ended = _ended_red(
            both, config, lifecycle, runs, known=known, left=left, verdicts=verdicts, doubt=doubting
        )
        return red or rows == "failure", ended

    # a failure found after this takes `checks.UNREAD` away again (`checks.add_failure`, `checks.add_proven`)
    red, ended = judged(doubting=True)
    if red or not (unread or _undecided(both, left, verdicts)):
        return ended
    may_be_red, all_ended = judged(doubting=False)
    return all_ended if may_be_red and doubt.over() else {**ended, checks.UNREAD: True}


async def _check_facts(
    read: Any, rules: Mapping[str, Any], repo: str, number: int, *, pull: Mapping[str, Any],
    config: Mapping[str, Any], head: str, base_ref: str, default: str, verdicts: frozenset[str], triage: bool = False,
    files: list[dict[str, Any]] | None, notice: database_notice.Judged | None = None, tip: str | None = None,
    definition: str | None = None, verified_rows: bool = False, doubt: Doubt,
) -> tuple[dict[str, Any], Checked]:  # fmt: skip
    """`checks`, `light_missing`, `mergeable` (`_mergeable`), `red_checks`, `migrations` (the hub's own judgement of
    the changed `files`, `rules.migrations.state`), what the lifecycle still waits for by name
    (`checks.LIFECYCLE_OPEN`, only when something is open), the checks that are left out (`_ignored_suites`,
    `_left_out`: `checks.IGNORED`, only when there are some, for the governed release alone) and what the link's named
    checks need (`Checked`:
    `automerge._check_facts`, `lifecycle_of`, `ignored_suites`), the hub's own `check_details` (the module of that
    name), and `LIGHT_UNREAD`, `MIGRATIONS_UNREAD` and `MERGEABLE_UNREAD` where they did not read; `checks.ROWS`, the
    state of the rows of the heavy runs, by the run that judged them where the head owes that (`heavyrows`,
    `verified_rows` the organization's setting), `checks.LIGHT_ALONE` while it is not green,
    `leftovers.KEY`, the heavy checks of the base, where there are any (`_heavy`),
    `checks.WORKFLOW_RED`, whether something really ended red, where the lists of checks read, and `checks.UNREAD`
    (`_told_ends`, with its `doubt`), and `checks.RUNNING` while a check has no result; with `triage`
    (module docstring, "Triage") also `triage`, the view of the red checks the coordinator and the planner decide on
    (`agent_hub.coordinator.checks.triage`), when the lists of the head and the merge commit read."""
    merge_sha = pull.get("merge_commit_sha")
    other = merge_sha if isinstance(merge_sha, str) and SHA_RE.fullmatch(merge_sha) else head
    # `cut`: the lists of check runs and workflow runs GitHub named more entries of than it gave (`Cut`); the other two:
    # the check runs of a commit and the workflow runs of the head that read while the rest of their list did not
    cut, known, known_runs = set[str](), list[dict[str, Any]](), Known()
    listed = await check_lists(read, repo, head, cut, known=known)
    heavy = await _heavy(read, repo, tip, pull, listed)
    own_lists = _without_hub_status(listed)
    head_lists, aggregate = await _platform_lists(read, repo, head, definition, own_lists, heavy=heavy)
    merged = ([], []) if other == head else await check_lists(read, repo, other, cut, known=known)
    merge_lists = _without_hub_status(merged)
    both = (
        None
        if head_lists is None or merge_lists is None
        else (head_lists[0] + merge_lists[0], head_lists[1] + merge_lists[1])
    )
    try:
        migrations: str | None = (
            None
            if head_lists is None
            else await rules["migrations"].state(
                read,
                repo,
                base_ref,
                checks.with_own_run(MIGRATIONS, *head_lists),
                files,
                proven=partial(_own_success, read, repo, head, MIGRATIONS, head_lists[0]),
            )
        )
    except GitHubAppError as error:
        _swallow(error)
        migrations = None
    checks_fact, light_missing, unread = "failure", False, both is None
    # without the lists nobody knows the verdict on the rows either
    owes = heavyrows.owes(repo, pull, asked=verified_rows)
    alone = checks.light_unseen() if owes else {}
    left = LeftOut()  # the suites that are no check of the head
    rows = heavyrows.UNJUDGED  # the state of the check of the rows of the heavy runs (`heavyrows`)
    required_workflows: str | None = None  # the state of the required workflows; None: the lifecycle requires none
    workflows: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    runs: list[dict[str, Any]] | None = None
    still_open: dict[str, Any] | None = None
    details: dict[str, Any] = {"not_started": [], "helpers": [], "time_limit": []}
    if both is not None:
        shas = (head,) if other == head else (head, other)
        workflows, names = checks.required_lifecycle(config, base_ref, _labels(pull))
        ignored_names = set(_obj(config.get("lifecycle")).get("ignored_workflows", []))
        named = bool(workflows or ignored_names or owes)
        own_runs, runs, others = await _runs_of(
            read, repo, number, shas if named or _skips(both[0]) else (), cut, alone=not named, known=known_runs
        )
        workflows, names = _lifecycle_judged(
            notice, (workflows, names), runs, config=config, base_ref=base_ref, pull=pull
        )
        judged = await heavyrows.state(
            read, repo, pull, head, asked=verified_rows, head_runs=head_lists[0] if head_lists else None,
            runs=own_runs,
        )  # fmt: skip
        rows = checks.rows_of(both[1]) if judged is None else judged
        if judged is not None:  # the run's own verdict decides; the status of that name only shows it
            both = both[0], checks.without_rows(both[1])
        still_open = checks.lifecycle_open(workflows, names, runs, runs=both[0], statuses=both[1])
        unread = bool(workflows) and runs is None
        light_missing = runs is not None and bool(checks.not_run(workflows, runs))
        required, required_workflows = _required(workflows, names, runs, *both)
        left = await _suites_left_out(
            read, rules, repo, head, ignored_names=ignored_names, runs=runs, others=others, check_runs=both[0],
            cut=cut, pull=pull, base_ref=base_ref, default=default, tip=tip, config=config, known=known_runs.every,
        )  # fmt: skip
        if left.ignored is not None:
            checks_fact = checks.checks_with(checks.ran_state(*both, verdicts | {MIGRATIONS}, left.ignored), required)
            checks_fact = checks.checks_with_rows(checks_fact, rows)
        alone = {
            **checks.light_alone(*both, verdicts, left.ignored, required, leave_out=verdicts | {MIGRATIONS}, rows=rows),
            **checks.running(workflows, runs, *both, verdicts=verdicts | {MIGRATIONS}, ignored=left.ignored),
        }
        details = check_details.with_workflows(
            {
                "not_started": [] if runs is None else check_details.not_started(config, workflows, runs, *both),
                "helpers": check_details.helpers(both[0], left.ignored or frozenset()),
                **await coordinator_checks.ended_outside(read, repo, both[0], verdicts),
            },
            own_runs,
            both[0],
        )

    facts: dict[str, Any] = {
        check_details.KEY: details,
        "checks": checks_fact,
        "light_missing": light_missing,
        "mergeable": _mergeable(pull, listed, heavy),
        "red_checks": both is None or rows == "failure" or checks.red_checks(*both, verdicts),
        checks.ROWS: rows,
        "migrations": migrations or "failure",
        **({MIGRATIONS_UNREAD: True} if migrations is None else {}),
        # a draft has no merge state a decision reads, and the governed release names GitHub's own words
        **(
            {MERGEABLE_UNREAD: True}
            if uncomputed(pull) and pull.get("draft") is not True and not _github_merge(repo, base_ref, pull)
            else {}
        ),
        # named for the release page (ADR-1821 section 12)
        **({} if still_open is None else {checks.LIFECYCLE_OPEN: still_open}),
        **alone,
        **_told_ends(
            both, (head_lists, merge_lists, (known, [])), config, (workflows, names), runs, base_ref=base_ref,
            pull=pull, known=known_runs, left=left, verdicts=verdicts, owes=owes, rows=rows, unread=unread, doubt=doubt,
        ),
        **(
            checks.ignored_checks(left.named, left.deleted, runs=both[0], statuses=both[1], verdicts=verdicts)
            if both is not None and _github_merge(repo, base_ref, pull)
            else {}
        ),
        **({LIGHT_UNREAD: True} if unread else {}),
        **({leftovers.KEY: sorted(heavy)} if heavy else {}),
    }  # fmt: skip
    if triage and head_lists is not None and merge_lists is not None:
        facts["triage"] = await coordinator_checks.triage(
            read, repo, head, head_runs=head_lists[0], merge_runs=merge_lists[0],
            statuses=checks.without_rows([*head_lists[1], *merge_lists[1]]),
            verdicts=verdicts, ran=verdicts | {MIGRATIONS},
            ignored=left.ignored, lifecycle=required_workflows, names=names,
        )  # fmt: skip
    return _with_platform(facts, None if both is None else aggregate, notice), Checked(
        both is not None,
        None if other == head or merge_lists is None else (other.lower(), merge_lists[0], merge_lists[1]),
        left.tips,
    )


def _changes_by(raws: Iterable[Any]) -> dict[str, Any]:
    """`CHANGES_BY`: the reviews behind `reviews.changes_requested`."""
    newest: dict[str, tuple[str, int]] = {}
    for raw in raws:
        review = reviews.review_of(raw)
        if review is not None and review[1] in reviews.DECISIVE:
            newest[review[0] or ""] = (review[1], int(raw["id"]))
    found = sorted(ident for state, ident in newest.values() if state == "CHANGES_REQUESTED")
    return {CHANGES_BY: found} if found else {}


async def _approvals(
    read: Any, repo: str, number: int, head: str, *, apps: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """`changes_requested` and `approvals` (`automerge._review_facts` without `criteria`): the approvers who may write
    the repository, at most `MAX_APPROVALS`. The merge account's own login is sealed for the hub, so no GitHub App
    (`[bot]`) counts as an approver but those of `apps`: of the governed release the platform's own, which writes the
    review a person's passkey approval ordered (ADR-1821 section 7). Unread: true and 0, with `CHANGES_UNREAD`.
    `CHANGES_BY` names who requests."""
    try:
        raws = list(await read.items(f"/repos/{repo}/pulls/{number}/reviews"))
        found = [reviews.review_of(raw) for raw in raws]
        kept = [review for review in found if review is not None]
        requested = reviews.changes_requested(kept)
        approving = reviews.approvals_of(kept, head)
        approvers = sorted(login for login in approving if not login.endswith("[bot]"))
        counted = len(apps & set(approving))
        for login in approvers[:MAX_APPROVALS]:
            try:
                permission = await read.get(f"/repos/{repo}/collaborators/{login}/permission")
            except GitHubAppError as error:
                _swallow(error)
                continue
            counted += reviews.writes(permission)
    except GitHubAppError as error:
        _swallow(error)
        return {"changes_requested": True, "approvals": 0, CHANGES_UNREAD: True}
    return {"changes_requested": requested, "approvals": min(counted, MAX_APPROVALS), **_changes_by(raws)}


def _ms(value: datetime) -> str:
    return format_time(value.astimezone(UTC))


def _time(value: object) -> datetime | None:
    try:
        found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


async def head_time(read: Any, repo: str, head: str, branch: object, now: datetime) -> str:
    """`head_at` (`automerge.head_time`): the newest of the head commit's committer time and the time GitHub's
    repository activity names for the push that set the branch to the head; the time of the read without one."""
    pushed: datetime | None = None
    if isinstance(branch, str) and branch:
        try:
            found = await read.get(f"/repos/{repo}/activity", {"ref": f"refs/heads/{branch}", "per_page": PAGE})
        except GitHubAppError as error:
            _swallow(error)
            found = []
        times = [
            _time(item.get("timestamp"))
            for item in (found if isinstance(found, list) else [])
            if isinstance(item, dict) and item.get("after") == head
        ]
        known = [stamp for stamp in times if stamp is not None]
        pushed = max(known) if known else None
    if pushed is None:
        return _ms(now)
    try:
        data = _obj(await read.get(f"/repos/{repo}/commits/{head}"))
        committed = _time(_obj(_obj(data.get("commit")).get("committer")).get("date"))
    except GitHubAppError as error:
        _swallow(error)
        committed = None
    return _ms(pushed if committed is None else max(pushed, committed))


async def _merge_settings(read: Any, repo: str) -> dict[str, bool]:
    """The repository's merge settings from GraphQL (`AppRead.merge_settings`); empty when they do not read, so the
    rules of the base alone decide, as before."""
    ask = getattr(read, "merge_settings", None)  # a test's read without GraphQL knows none
    if ask is None:
        return {}
    try:
        return methods.settings(await ask(repo))
    except GitHubAppError as error:
        _swallow(error)
        return {}
    except ValueError:
        return {}


async def _branch_rules(read: Any, repo: str, base_ref: str) -> Any:
    """The rules of the base; an empty list for a repository that can have none (`rules.methods.without_rules`)."""
    try:
        return await read.get(f"/repos/{repo}/rules/branches/{base_ref}", {"per_page": PAGE})
    except GitHubAppError as error:
        if methods.without_rules(error):
            return []
        raise


async def merge_methods(read: Any, repo: str, base_ref: str) -> list[str]:
    """`merge_methods` (`automerge.merge_methods`): the repository and the rules of the base (`rules.methods`); none
    when an answer does not read. The settings REST hides from the reader's token come from GraphQL
    (`_merge_settings`)."""
    try:
        repository = await read.get(f"/repos/{repo}")
        branch_rules = await _branch_rules(read, repo, base_ref)
        if methods.hidden(repository):
            repository = {**repository, **await _merge_settings(read, repo)}
        return methods.allowed(repository, branch_rules)
    except GitHubAppError as error:
        _swallow(error)
        return []
    except ValueError:
        return []


async def classes_of(read: Any, repo: str, default: str) -> dict[str, paths.ChangeClass]:
    """The classes of the trusted `.github/auto-merge.json` of the default branch (`automerge.classes_of`): none for a
    missing file or one out of form."""
    try:
        text = await read.file(repo, CLASSES_PATH, default)
        return {} if text is None else paths.parse_classes(text)
    except GitHubAppError as error:
        _swallow(error)
        return {}
    except ValueError:
        return {}


def _declared_name(repo: str, pull: Mapping[str, Any]) -> str | None:
    """The class the pull request's text declares (`declared.declaration`); None for none or one out of form."""
    found = declared.declaration(pull.get("body"), declared.layout_of(repo).name_re)
    return found.name if isinstance(found, declared.Declaration) else None


async def head_class(
    read: Any, repo: str, pull: Mapping[str, Any], head: str, default: str, *,
    files: list[dict[str, Any]] | None, migration_files: object, bodies: tuple[str | None, str | None],
) -> dict[str, Any]:  # fmt: skip
    """The facts `change_class` and `class_check` of the head (ADR-1276, correction of 2026-12-16): the class the paths
    alone decide (`tests`, `markdown`; `automerge.change_class`), else the class the pull request's text declares and
    the counted Review 1 and Review 2 comments of the head (`bodies`) confirm, with the hub's mechanical checks
    (`declared.check`: `bugfix`, `feature_off`), else `none`, with the reason of a declared class that does not hold.
    The hub judges no kind of change. While the switch `records_decide` is on (`review_columns.records`) no comment
    confirms anything: a declared class whose mechanical checks hold is kept as `none` with `class_unconfirmed` and
    owed (`review_columns.CLASS_OWED`), and only the counted review records of the head confirm it at the decision
    (`review_columns.confirmed_class`); off, the facts are those from before the switch."""
    classes = await classes_of(read, repo, default)
    found = paths.change_class(paths_of(files), classes)
    if found != paths.NO_CLASS:
        return {"change_class": found, "class_check": None}
    changed = None if files is None else declared.changed_of(files)
    records = review_columns.records()
    owed = _declared_name(repo, pull) if records else None
    # with the records the confirmation step passes here and is owed to the records (`review_columns`), never a comment
    confirmed = (owed, owed) if records else (declared.confirmation(bodies[0]), declared.confirmation(bodies[1]))
    name, reason = await declared.check(
        read, repo, pull, head, changed=changed, classes=classes, migration_files=migration_files, confirmed=confirmed
    )
    if records and owed is not None and reason is None and name == owed:
        return {"change_class": paths.NO_CLASS, "class_check": "class_unconfirmed", review_columns.CLASS_OWED: owed}
    return {"change_class": name, "class_check": reason}


def _listed(section: object, key: str, absent: tuple[str, ...]) -> tuple[str, ...]:
    value = section.get(key) if isinstance(section, dict) else None
    return absent if value is None else tuple(value)


def _head_release(pull: Mapping[str, Any], repo: str) -> bool:
    """`head_release` (`merge_release.release_facts` against the hub's `RELEASE_HEADS`): the head is a branch of the
    same repository named in them, without case; true when the head's repository does not read."""
    head = _obj(pull.get("head"))
    ref = head.get("ref")
    owner = head.get("repo", ...)
    name = owner.get("full_name") if isinstance(owner, dict) else None
    same: bool | None = None
    if owner is None:
        same = False
    elif isinstance(name, str):
        same = name.lower() == repo.lower()
    if not isinstance(ref, str) or not ref:
        return True
    named = ref.casefold() in {branch.casefold() for branch in RELEASE_HEADS}
    return named and same is not False


async def _gate_holds(
    rules: Mapping[str, Any], read: Any, repo: str, number: int, head: str, *, facts: dict[str, Any],
    judged: bool = False, proven: set[str], doubt: Doubt,
) -> None:  # fmt: skip
    """`checks` - and `checks` of the fact `triage` where the build wrote it - are `failure` where auto-merge's gate
    rules hold the head (`build`), also while a check of it runs: `checks.RUNNING` tells such a head from one nothing
    turns green. While the rows of the heavy runs are not green (`checks.LIGHT_ALONE`), the gate is red for them
    already, so that fact and `triage`, which both leave them out, follow the light-check rule alone. The light-check
    rule gets the workflow of the control check the hub judges (`database_notice.CHECK`) only where the merge rule
    selects it for the repository (`judged`, `mergerules.noticing`), so a rule of another form (a test's) is asked as
    before. `proven` holds what the guard's reading proved (`rules.policy.guard_of`) and gets what the light-check rule
    does; where checks did not read, both decide what the task is told (`checks.add_proven`) and nothing else. It also
    says which of the two rules did not read: where only such a one holds the head, the task is told as of checks that
    did not read (`checks.add_unread`). Once the `doubt` is over, both that and a light workflow without a job beside a
    list that did not read (`gate.LIGHT_IDLE`) are told as a failure."""
    login = MERGE_GATE.get(repo.lower())
    if login is None:
        # a repository the hub does not gate (`MERGE_GATE`): the gate holds nothing, as on a device without `merge_gate`
        passes = await rules["gate"].gate_passes(read, repo, number, head, proven=proven)
    else:
        # a gated repository: the merge executor assesses these facts, so a head the gate holds is never merged (WP-29a)
        passes = await rules["gate"].gate_passes(read, repo, number, head, gated=True, login=login, proven=proven)
    # the light-check rule holds the merge as `github.merge` would
    path: dict[str, str] = {"judged": database_notice.CHECK.path} if judged else {}
    light = await rules["gate"].light_passes(
        read, repo, number, head, named=repo.lower() in NAMED_LIGHT, proven=proven, **path
    )
    refused = not passes and checks.GATE_UNREAD not in proven, not light and checks.LIGHT_UNREAD not in proven
    if not (passes and light) and not any(refused):
        checks.add_unread(facts, doubt.over)
    idle = gate.LIGHT_IDLE in proven and facts.get(checks.UNREAD) is True
    checks.add_proven(facts, {*proven, gate.LIGHT_FAILED} if idle and doubt.over() else proven)
    doubt.settle(facts)  # no later rule of the build doubts a check
    alone = facts.get(checks.LIGHT_ALONE)
    if not (passes and light):
        facts["checks"] = "failure"
        if "triage" in facts and not (light and alone is not None):
            facts["triage"]["checks"] = "failure"
    if alone is not None and not light:
        alone["checks"] = "failure"


REVIEW2_MODEL_READ = "review2_model_read"
"""The kept fact of the Ready rule (WP-29b of ADR-1939): the approval policy loaded in the build, so the model Review 2
must name on the base was decided (`rules.guard._model`); False when it did not load and the guard's reader counted a
Review 2 of any model. Kept facts built before it lack the key, read as not decided. No part of auto-merge's facts key
or decision (`facts_of`)."""
READY_HOLD = "ready_hold"
"""The kept fact of the Ready rule (ADR-1905, ADR-1939): a person's draft hold as the Ready rule reads it
(`rules.draft_hold.ready_hold`: `{state, holder, else, ready, newest}`, read for a request with
`rules.draft_hold.hold_for`) - only a person's Ready ends a person's hold, a review comment never does, unlike
auto-merge's `draft_hold`, and the account a session acts as holds nothing. Kept facts built before it lack the key,
read as not read yet. No part of auto-merge's facts key or decision (`facts_of`)."""


SUMMARY_BOTH = "summary_both"
"""The kept fact of every path to Ready (ADR-702, amendment of 2026-12-26): the pull request text has each summary block
its repository requires, the English and the German one (`rules.text.wording`). False holds Ready alone
(`conditions.ready_wanted`, `agent_hub.operations.readying.refusal_of`); a merge never asks it, so it is no part of the
facts key (`facts_of`). Kept facts built before it lack it, which holds nothing."""
TEXT_VERSION = "summary-links"
"""The version of the text check (`rules.text`): a new one has the title and text of every open pull request judged
once more (`agent_hub.contexts.watch.text_mark`), so the task of one that breaks a new rule is told although nothing
of the pull request moved (ADR-702, amendment of 2026-12-26)."""
TEXT_CHECK = "text_check"
"""The kept fact of the version (`TEXT_VERSION`) the facts `wording` and `summary_both` were judged with: the pull
request watch takes them only from the current one (`agent_hub.contexts.watch_text`). No part of the facts key or a
decision (`UNKEYED`, `facts_of`)."""
TELL_VERSION = "unread-named"
"""The version of what a build says for the tell alone: beside `checks`, `guard` and `migrations` it names whether they
are `failure` only because something did not read (`rules.checks.UNREAD`, `rules.checks.GUARD_UNREAD`,
`MIGRATIONS_UNREAD`). A build of an earlier release said `failure` alone."""
TELL_CHECK = "tell_check"
"""The kept fact of the version (`TELL_VERSION`), written by every build. Facts without the current one are decided on
as ever, but none of the three reasons is told from them (`conditions.Facts.tell_judged`, `store._told`): the next build
of the head, due within `REBUILD_S` or `REBUILD_UNMERGEABLE_S` anyway, says which it is. So a deployment makes no build
due and tells no failed read as a red check. No part of the facts key or a decision (`UNKEYED`, `facts_of`)."""
EVIDENCE_VERSION = "heavy-checks-at-base-tip"
"""The version of the evidence a build judges itself where it judges the aggregate of the light checks the platform
runs or the database change notice (module docstring, "Light checks the platform runs", "The last read"): this one
holds an entry of the aggregate's context whose creator does not read, or reads as no login a GitHub account can have,
as unread (`_newest_own`), moves a build whose moved base may have changed the files the notice was judged on
(`_files_moved`), and judges a list of files out of form as cut (`_formed_files`: a renamed or copied file without its
old name or with its own, an old name on another state, an unknown state, a path named twice other than as a removal
and an entry that makes it anew). Facts of an
older version, or of a hub before the version, may say green where this one holds the head, so no decision takes them
(`fresh`) and they are due at once (`_UNNAMED`). A change of what that judgement accepts takes a new version: the forms
of a login and of a file entry of Review 2 of #4212 took `login-form-formed-files` after
`unidentified-creator-moved-files`, the states of a file of Review 2 of #4245 took `login-form-file-states`, and the
type change of Review 1 of #4264 (`TYPE_CHANGED`, `_file_count`: a list one file short behind the second entry of a type
change is now cut) took `login-form-type-changes`, together with the old name that is the file's own name of Review 2
of #4264 (`_formed`) and the removal with a rename or copy onto the same path of Review 1 of #4277 (`_remade`); the
comparison page of `COMPARE_FILES` or more entries, which proves no completeness whatever it holds, since such a page
may be cut, even between the two entries of a pair (Reviews 2 of #4277 and 1 of #4289), took `login-form-full-pages`;
the definition at the tip of the base branch in place of GitHub's `base.sha` of the pull request (#4579) took
`definition-at-base-tip`, and the names of the heavy checks at that tip as well (`_heavy`, #4599) took this one, so the
heads held under an old definition, and those that passed under one, are judged anew after the deployment."""
EVIDENCE_CHECK = "evidence_check"
"""The kept fact of the version (`EVIDENCE_VERSION`) of the evidence the build judged, written by every build that
judged the aggregate or the notice. Facts with another version are never fresh; facts without one are not fresh for a
repository that owes the mark (`evidence_owed`), as the build of a hub before the version or before the rule of the
notice. No part of the facts key or a decision (`UNKEYED`, `facts_of`)."""


BASE_TIP = "base_tip"
"""The kept fact of the tip of the base branch at which a build judged the aggregate of the light checks the platform
runs (`_tip_judged`, #4601), None where the definition did not read. In any other repository only the facts of a build
that left out a skipped run of a workflow the base deleted have it (`_left_out`): the commit whose tree, configuration
and comparison allowed that. The hub's merge executor writes no merge on facts of another tip than the one the hub knows
(`at_tip`). No part of the facts key or a decision (`UNKEYED`, `facts_of`)."""


def at_tip(facts: Mapping[str, Any], repo: str, tip: str | None) -> bool:
    """Whether the kept `facts` of a pull request of `repo` hold at `tip`, the head of its base the hub keeps
    (`hub.core_branch.head_sha`): they judged the aggregate of its light checks there, or left out a run of a workflow
    that commit does not have (`BASE_TIP`). A push whose delivery was lost or is late moves that head by the reader's
    next read (`agent_hub.pulls.store.write_branch`), and a merge of the hub itself moves the branch before either says
    so: whichever of the facts and the kept head is newer, they differ until both know the same commit. True where
    nothing is to compare: facts without a tip in a repository whose light checks the platform does not run, and a base
    the hub keeps no head of (it is not listed), whose facts only a delivered push, a merge of the hub and their age
    (`MAX_AGE_S`) end."""
    if tip is None or not (platform_light.platform_runs(repo) or BASE_TIP in facts):
        return True
    return facts.get(BASE_TIP) == tip


def evidence_owed(repo: str | None, facts: Mapping[str, Any] | None = None) -> bool:
    """Whether the kept `facts` of a pull request of `repo` (its full name, None where the caller does not name it) must
    carry the current `EVIDENCE_CHECK` to be fresh: every build of a repository whose light checks the platform runs
    judges the aggregate (`light.platform_runs`), and every build of a repository a rule of the notice selects judges
    the notice (`mergerules.NOTICE_OWED`, which the deciding statement adds to the facts as the rule is now, Review 2 of
    #4212), so facts without the mark are of a hub before it or of a build before the rule."""
    if repo is not None and platform_light.platform_runs(repo):
        return True
    return facts is not None and facts.get(mergerules.NOTICE_OWED) is True


def evidenced(facts: Mapping[str, Any], repo: str | None = None) -> bool:
    """Whether kept `facts` carry the evidence the current build would judge (`EVIDENCE_CHECK`): a mark of another
    version never does, whatever the repository, and no mark does not where the repository owes one
    (`evidence_owed`)."""
    if EVIDENCE_CHECK in facts:
        return bool(facts[EVIDENCE_CHECK] == EVIDENCE_VERSION)
    return not evidence_owed(repo, facts)


GITHUB_MERGE = "github_merge"
"""The kept fact of GitHub's own two answers on the merge, `{mergeable, state}`: `mergeable` true (no conflict), false
(a conflict) or None (not computed), and `state`, its word `mergeable_state` (`clean`, `unstable`, `blocked`, ...). Kept
only for the governed release pull request `staging` -> `main` (`_github_merge`), whose page and executor name the true
reason (ADR-1821 section 12, `release.merge_word`); the fact `mergeable` stays true for `clean` alone, as auto-merge
asks, and for an `unstable` the hub's own statuses alone cause (`checks.only_hub_statuses_open`). No part of
auto-merge's facts key or decision (`facts_of`)."""
FORK_APPROVAL = "fork_approval"
"""The fact a fork's head gets (module docstring, "Fork approval"); a head of the repository itself has none."""
REVIEWS_ON_HEAD = "reviews_on_head"
"""The flag of `FORK_APPROVAL` `build` adds after the guard's reading: no counted review comment is one the visual
baseline carry keeps from an earlier head (`rules.guard.Guarded.carried_review`)."""
CI_PREFIXES = (".github/workflows/", ".github/actions/")
"""The paths whose change runs other code in the repository's CI: a fork's head that changes one is never approved."""
CI_FILES = frozenset({guard_config.CONFIG_PATH})
"""The exact paths a fork's head may not change either: the guard's `.github/pr-guard.json`, whose change the guard
refuses without a maintainer's approval (`check_pr_guard_config_migration`), so it approves no run of such a head."""


def _ci_changed(path: str) -> bool:
    return path.startswith(CI_PREFIXES) or path in CI_FILES


def _enforced(config: Mapping[str, Any], base_ref: str, default: str) -> bool:
    """The guard enforces A38 on the base (`guard_config.evaluate_a38_scope`, a repository without the trusted file,
    `{}`, as the guard's missing file); false for a scope the configuration cannot decide."""
    try:
        return guard_config.evaluate_a38_scope(config or None, base_ref, default)[0] == "enforce"
    except ValueError:
        return False


def fork_approval(
    config: Mapping[str, Any], pull: Mapping[str, Any], changed: Sequence[str] | None, *, base_ref: str, default: str
) -> dict[str, bool]:
    """The fact `FORK_APPROVAL` of a fork's head (module docstring, "Fork approval"), every flag fail closed: the
    trusted configuration enables `workflow_approval`; the opener is listed in its `one_review_authors`; the guard's
    report waiver of a public repository holds (`public_ci_on_github` with an enabled lifecycle that requires workflows,
    and the repository is public); the head changes no workflow or action and not the guard's configuration
    (`CI_PREFIXES`, `CI_FILES`, the old path of a rename included; false when the file list may be cut or does not
    read); the guard enforces A38 on the base (`_enforced`). `build` adds the last flag, `REVIEWS_ON_HEAD`."""
    approval = config.get("workflow_approval")
    login = _obj(pull.get("user")).get("login")
    private = _obj(_obj(pull.get("base")).get("repo")).get("private")
    return {
        "workflow_approval": isinstance(approval, dict) and approval.get("enabled") is True,
        "one_review_author": isinstance(login, str) and guard_config.one_review_for(config, login),
        "public_ci": private is False and guard_config.public_ci_on_github(config),
        "ci_unchanged": changed is not None and not any(_ci_changed(path) for path in changed),
        "enforced": _enforced(config, base_ref, default),
    }


def _guarded_facts(guarded: Any, approval: Mapping[str, bool] | None = None) -> dict[str, Any]:
    """The facts of the guard's reading (`rules.guard.guarded`): `draft_hold`, `review2`, a person's hold as the Ready
    rule of ADR-1905 reads it from the same timeline (WP-29b, ADR-1939), and, only while the switch `records_decide` is
    on, the time of a person's hold that holds (`review_columns.HELD_AT`), which the Review 1 record of exactly the head
    releases at the decision (`review_columns.released`). `approval`: the fact `FORK_APPROVAL` of a fork's head, which
    gets its last flag here (`REVIEWS_ON_HEAD`): only the guard's reading knows it, and one that does not say it allows
    no approval."""
    found: dict[str, Any] = {
        "draft_hold": guarded.draft_hold,
        "review2": guarded.review2,
        READY_HOLD: dict(getattr(guarded, "ready_hold", None) or {"state": "unavailable"}),
    }
    if approval is not None:
        found[FORK_APPROVAL] = {**approval, REVIEWS_ON_HEAD: getattr(guarded, "carried_review", None) is False}
    held = getattr(guarded, "held_at", None)
    return found if held is None else {**found, review_columns.HELD_AT: held}


def _named(**flags: bool) -> dict[str, Any]:
    """The keywords of `flags` that are true, each named `True`: a flag that is off is not named at all, so a callee
    of another form (a test's) is asked exactly as before the flag existed."""
    return {name: True for name, on in flags.items() if on}


def _github_merge(repo: str, base_ref: str, pull: Mapping[str, Any]) -> dict[str, Any]:
    """The fact `GITHUB_MERGE` of the governed release pull request; nothing for every other one."""
    if not release_text.governs(repo, base_ref) or _obj(pull.get("head")).get("ref") != release_text.HEAD_BRANCH:
        return {}
    mergeable, state = pull.get("mergeable"), pull.get("mergeable_state")
    return {
        GITHUB_MERGE: {
            "mergeable": mergeable if isinstance(mergeable, bool) else None,
            "state": state if isinstance(state, str) else None,
        }
    }


def _without_change(pull: Mapping[str, Any]) -> dict[str, Any]:
    """The fact `holds.NO_CHANGE_YET` of a pull request that changes no file; nothing for every other one, nor while
    GitHub has not computed the merge state yet, when it counts 0 as well."""
    empty = pull.get("changed_files") == 0 and isinstance(pull.get("mergeable"), bool) and not uncomputed(pull)
    return {holds.NO_CHANGE_YET: True} if empty else {}


def _apps(facts: Mapping[str, Any]) -> frozenset[str]:
    """The Apps whose approval counts: the platform's App for its own release alone (ADR-1821 section 7), never for the
    `staging` of a fork."""
    return APP_LOGINS if GITHUB_MERGE in facts and not facts["fork"] else frozenset()


async def _pull_of(read: Any, path: str) -> dict[str, Any]:
    """GitHub's answer of the pull request a build begins with; the merge state of one that is no draft is waited for
    (`computed`), in the reader's builds and the event lane's alike (ADR-3487)."""
    pull = _obj(await read.get(path))
    return pull if pull.get("draft") is True else await computed(read, path, pull)


def _moved(pull: Mapping[str, Any], again: Mapping[str, Any], *, head: str, base_ref: str) -> bool:
    """Whether the last read of the pull request (`again`) shows another state than the build began with (module
    docstring, "The last read"): another head, text, base or number of changed files, each of which the facts judged
    (the control check the hub judges, `database_notice.judge`, reads the text and the files). An answer of the build's
    own read stands for the last one only where the deliveries prove the head and the build judged neither the notice
    nor the aggregate and left out no run of a deleted workflow (`_last_read`), and an edit delivered during that build
    is newer than the build's `source_read_at`, so the facts are due again (`_CHANGED`); GitHub's answer of a pull
    request is kept within one build alone (`MEMO_S`), so the next build reads the new state and a difference never
    repeats by itself."""
    return (
        _obj(again.get("head")).get("sha") != head
        or again.get("body") != pull.get("body")
        or _obj(again.get("base")).get("ref") != base_ref
        or again.get("changed_files") != pull.get("changed_files")
    )


JUDGED_FIGURES = ("additions", "deletions")
"""GitHub's figures of the files of a pull request that the last read of a judged build compares beside their number
(`_moved`): with the same head, a change of them means other files since the merge base, which the judgement read."""


def _judged_moved(pull: Mapping[str, Any], again: Mapping[str, Any]) -> bool:
    """Whether the last read of a build that judged the notice or the aggregate, or left out a run of a deleted
    workflow, shows other figures of the files than the build read (`JUDGED_FIGURES`)."""
    return any(again.get(name) != pull.get(name) for name in JUDGED_FIGURES)


async def _last_read(read: Any, path: str, *, whole: bool) -> dict[str, Any]:
    """The build's last read of the pull request: asked of GitHub (`AppRead.fresh`; a read of another form, a test's,
    answers with `get`). With `whole`, for a build that judged the text, the files, the base's definition or the runs
    of deleted workflows, always GitHub's answer: the deliveries prove that the pull request is open at the same head
    (`Mirrored.still`), not that its text, its base or the default branch stayed, so the build's first answer would
    come back although an edit removed the line of the notice (to-do 3 of Review 2 of #3884). Without it, as before: a
    build of any other repository asks nothing more."""
    fresh = getattr(read, "fresh", None)
    if fresh is None:
        return _obj(await read.get(path))
    return _obj(await (fresh(path, whole=True) if whole else fresh(path)))


async def _tip_judged(
    read: Any, repo: str, now: str | None, tip: str | None, definition: str | None
) -> tuple[bool, str | None]:
    """Whether the base branch of a build that judged the aggregate under `definition`, its digest at `tip`, moved
    during the build to a commit whose definition differs (finding 2 of Review 2 of #3884). `now` is the tip read again
    (`_tip`), since GitHub's `base.sha` of the pull request does not follow the branch (#4579). A base that moved with
    the same definition keeps the build: `develop` moves often, and a build that waited for a base standing still could
    wait for ever, while the aggregate judged under the same definition is the same at the new tip; the files of the
    pull request are compared by GitHub's figures of the same last read (`_moved`, `_judged_moved`). So a moving base
    costs one read of the definition at each new tip (kept in `SETTLED`) and rejects a build only when its definition
    changed: then the controller ends the head's checks (`new_definition`) and the next build reads the new one. A tip
    or a definition that does not read now proves nothing and rejects it as well. A definition that did not read at
    first held the head already and is not compared. With it the tip the judgement holds at, which the facts keep
    (`BASE_TIP`): the one read last, None where the definition did not read."""
    if definition is None:
        return False, None
    return now != tip and await _definition(read, repo, now) != definition, now


NOTICED_FILE = ("filename", "previous_filename", "status")
"""What the judgement of the notice reads of a changed file (`database_notice.evaluate`): its names and its state."""


MOVED_STATES = frozenset({"renamed", "copied"})
"""The states of a changed file GitHub documents with an old name (`previous_filename`, its diff entry): the file came
from another path, which the notice reads as well (`database_notice.triggers_database_change`)."""
PLACED_STATES = frozenset({"added", "removed", "modified", "changed", "unchanged"})
"""The other states GitHub documents for a changed file: GitHub names no old name for them."""


def _formed(item: object) -> bool:
    """Whether a changed file reads as GitHub names one (`NOTICED_FILE`, GitHub's diff entry): an object with a name
    that is text and not empty and a state GitHub documents; a renamed or copied file (`MOVED_STATES`) with its old name
    as such a text, any other (`PLACED_STATES`) without the key of an old name, which GitHub sends only where there is
    one and the hub keeps only where GitHub sent it (`_bare_files`). An entry out of form proves nothing of the files
    (Review 2 of #4212 and of #4245): a renamed file without its old name may hide a migration renamed away, an old
    name on any other state, an old name that is the file's own name (Review 2 of #4264: no rename or copy keeps its
    path) or an unknown state says what GitHub does not, so the build judges its list as cut (`_judged_files`), and a
    comparison that names one moves the build (`_files_moved`)."""
    if not isinstance(item, Mapping):
        return False
    name, state = item.get("filename"), item.get("status")
    if not isinstance(name, str) or not name or not isinstance(state, str):
        return False
    if state in MOVED_STATES:
        old = item.get("previous_filename")
        return isinstance(old, str) and bool(old) and old != name
    return state in PLACED_STATES and "previous_filename" not in item


TYPE_CHANGED: tuple[list[object], ...] = (["added", "removed"], ["removed", "added"])
"""The states of the two entries GitHub lists for one path whose type changed (a regular file to a symbolic link or
back): git splits the change into a removal and an addition of the same path, GitHub lists both and counts the path once
in `changed_files`. GitHub's documentation does not say so; its public API showed it on 2026-12-29 for
pingdotgg/t3code#7171 and yotamleo-org/Himmel#3867 (ADR-3826, third amendment, point 1). A removal with a rename or
copy onto the same path (`_remade`) is in form too, but its count is not observed."""


def _path_states(files: list[Any]) -> list[list[object]]:
    """The states of each path `files` names, in the order of its entries, whatever the form of the entries."""
    states: dict[str, list[object]] = {}
    for item in files:
        name = _obj(item).get("filename")
        if isinstance(name, str):
            states.setdefault(name, []).append(_obj(item).get("status"))
    return list(states.values())


def _remade(found: list[object]) -> bool:
    """Whether the states of one path are a removal and a rename or copy onto it (Review 1 of #4277): a type change
    combined with a rename, such as a symbolic link replaced by the content of a deleted file, which git lists as the
    removal of the path and the rename of the deleted file onto it."""
    moved = any(isinstance(state, str) and state in MOVED_STATES for state in found)
    return len(found) == 2 and "removed" in found and moved


def _file_count(files: list[Any]) -> int:
    """The number of files GitHub counts in `changed_files` for its list `files` at most: one per entry, the two entries
    of a type change (`TYPE_CHANGED`) as one, whatever the form of the other entries. How GitHub counts a removal and a
    rename or copy onto the same path (`_remade`) is not observed: such a pair counts as two here and as one in
    `_remade_count`, so neither answer makes a complete list look cut (`changed_files`)."""
    return len(files) - sum(1 for found in _path_states(files) if found in TYPE_CHANGED)


def _remade_count(files: list[Any]) -> int:
    """The number of paths of `files` with a removal and a rename or copy onto them (`_remade`), which GitHub may count
    as one file or as two (not observed): `_file_count` less this is the fewest files GitHub may count for the list."""
    return sum(1 for found in _path_states(files) if _remade(found))


def _formed_files(files: list[Any]) -> bool:
    """Whether every entry of a list of changed files is in form (`_formed`) and names its own path: GitHub lists each
    path once, but twice exactly for a removal and an entry that makes the path anew, `added` (a type change,
    `TYPE_CHANGED`), `renamed` or `copied` onto it (`_remade`); a list that names a path twice in any other way (the
    same state twice, three entries, a pair with another state) proves no file (Reviews 2 of #4245, 1 of #4264 and 1 of
    #4277). The entries are not judged against each other: both sides of a comparison are compared entry by entry,
    and the notice reads every name."""
    if not all(map(_formed, files)):
        return False
    return len({item["filename"] for item in files}) == _file_count(files) - _remade_count(files)


def _judged_files(files: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """The files the notice is judged on: GitHub's list, or None, as a list that did not read, where the list is out of
    form (`_formed_files`), so the judgement takes the worst case of a cut list (`database_notice.judge`) and the last
    read compares nothing (`_files_moved`): the build ends there as it ends for an unread list, never in a new build
    for the same answer."""
    return files if files is not None and _formed_files(files) else None


def _noticed(files: Iterable[object]) -> list[str]:
    """The changed files as the judgement of the notice reads them (`NOTICED_FILE`), in one order."""
    return sorted(json.dumps([_obj(item).get(name) for name in NOTICED_FILE]) for item in files)


async def _files_moved(
    read: Any, repo: str, files: list[dict[str, Any]] | None, pull: Mapping[str, Any], again: Mapping[str, Any]
) -> bool:
    """Whether the files of a build that judged the notice may differ at its last read (`again`) from the `files` it
    judged (merge blocker of Review 2 of #3884): GitHub lists the files since the merge base of the base and the head,
    so a base that moved during the build can bring another merge base, with an ordinary file swapped for a migration
    while the number of files, the added and deleted lines (`_moved`, `_judged_moved`) and the definition of the checks
    stay the same. A base that did not move, and a list that did not read (judged as cut, the worst case of the notice,
    `database_notice.judge`), need nothing more. Else the comparison of the new base's SHA with the head
    (`GET …/compare/{base}...{head}`, kept in `SETTLED` for the pair, so one request per new base and head) must name
    exactly the judged files, entry by entry; one that does not read, names another number of files than GitHub counts
    (`_file_count`: a type change is one file; a removal with a rename or copy onto the same path one or two,
    `_remade_count`) or as many entries as one page holds or more (`COMPARE_FILES`: such a page may be cut, whatever it
    holds, Review 1 of #4289) moves the build, and the next build judges the new list; a count of that many files moves
    it without a request, as its page could not be used. A list out of form (`_formed_files`) on either side moves it
    as well, also where both sides name the same one: it proves no file (Review 2 of #4212). The build hands only a
    list in form (`_judged_files`), so its own answer never moves it again and again.
    Only a build whose base the notice's rule selects asks this; any other repository asks nothing more."""
    moved = _obj(again.get("base")).get("sha")
    if files is None or moved == _obj(pull.get("base")).get("sha"):
        return False
    head, count = _obj(again.get("head")).get("sha"), again.get("changed_files")
    if not isinstance(moved, str) or SHA_RE.fullmatch(moved) is None or not isinstance(head, str):
        return True
    if type(count) is not int or count >= COMPARE_FILES:
        return True
    try:
        answer = _obj(await read.get(f"/repos/{repo}/compare/{moved}...{head}"))
    except GitHubAppError as error:
        _swallow(error)
        return True
    found = answer.get("files")
    # a list out of form on either side proves nothing, also where both sides name the same one (Review 2 of #4212);
    # GitHub counts the two entries of a type change as one file (`_file_count`, Review 1 of #4264), and a removal
    # with a rename or copy onto the same path as one or two, not observed (`_remade_count`, Review 1 of #4277)
    if (
        not isinstance(found, list)
        or len(found) >= COMPARE_FILES
        or not _formed_files(found)
        or not _formed_files(files)
        or not _file_count(found) - _remade_count(found) <= count <= _file_count(found)
    ):
        return True
    return _noticed(found) != _noticed(files)


async def build(
    read: Any,
    repo: str,
    number: int,
    *,
    protected: Sequence[str],
    now: datetime,
    triage: bool = False,
    fell_back: bool = False,
    classes: bool = False,
    noticing: Collection[str] = (),
    verified_rows: bool = False,
) -> Built:
    """The facts of the pull request's current head (module docstring, "Build"); `Moved` when the head moved during the
    read, `Unbuilt` when they cannot be built, `GitHubAppError` when the pull request does not read or the budget holds
    the reader (`rules.read.HOLDING`). `triage`: the pull request also gets the fact `triage` (module docstring,
    "Triage"; `_check_facts`), whose `checks` the gate rules hold like `checks`. `fell_back`: a task
    of the pull request fell back to the base's Review 2 model (ADR-1882 amendment of 2026-12-23,
    `agent_hub.agents.review2_fallback.for_pulls`), so `review2` counts a Review 2 of that model as well - the facts of
    the merge executor, auto-merge and the Ready rule alike. `classes`: the switch `finding_classes` is on, so the
    review facts read a v2 block's `merge_blockers` in place of `blocks_merge` (ADR-2294). `verified_rows`: the
    organization's setting asks the repository for the verified verdict on its rows (`mergerules.verified_rows`,
    ADR-3478)."""
    rules = _rules()
    pull = await _pull_of(read, f"/repos/{repo}/pulls/{number}")
    head = _obj(pull.get("head")).get("sha")
    base = _obj(pull.get("base"))
    base_ref, default = base.get("ref"), _obj(base.get("repo")).get("default_branch")
    if not isinstance(default, str) or not default:
        default = _obj(await read.get(f"/repos/{repo}")).get("default_branch")
    if not isinstance(head, str) or not SHA_RE.fullmatch(head) or not isinstance(base_ref, str) or not base_ref:
        raise Unbuilt("pull_invalid")
    if not isinstance(default, str) or not default:
        raise Unbuilt("pull_invalid")
    files = await changed_files(read, repo, number, pull.get("changed_files"))
    changed = paths_of(files)
    try:
        config = await rules["guard_config"].trusted(read, repo, default)
    except ValueError:
        raise Unbuilt("config_invalid") from None
    section = config.get("auto_merge")
    try:
        policy = rules["policy"].load()
        rule_bases: frozenset[str] | None = policy.release_rule_bases()
        model_read = True
    except ValueError:
        rule_bases, model_read = None, False
    head_repo = _obj(pull.get("head")).get("repo")
    head_name = _obj(head_repo).get("full_name") if head_repo is not None else None
    facts: dict[str, Any] = {
        "open": pull.get("state") == "open" and pull.get("merged") is not True,
        "draft": pull.get("draft") is True,
        "fork": not isinstance(head_name, str) or head_name.lower() != repo.lower(),
        "base_listed": base_ref in _listed(section, "bases", DEFAULT_BASES),
        "base_release": base_ref in RELEASE_BASES,
        "base_default": base_ref == default,
        "base_excluded": base_ref in _listed(config.get("a38"), "exclude", ()),
        "base_release_rule": rule_bases is None or base_ref in rule_bases,
        **_github_merge(repo, base_ref, pull),
        # the earlier pull requests its line `Merge order` names; whether one is open is read at the decision
        holds.AFTER_PULLS: holds.after_pulls(pull.get("body"), repo, number),
        TEXT_CHECK: TEXT_VERSION,  # what judges `wording` and `summary_both` below
        TELL_CHECK: TELL_VERSION,  # the build names what did not read (`store._told`)
        # the version of the evidence where the build judges the aggregate or the notice (`fresh`, `_UNNAMED`)
        **({EVIDENCE_CHECK: EVIDENCE_VERSION} if platform_light.platform_runs(repo) or noticing else {}),
        **_without_change(pull),
    }
    if facts["fork"]:  # ADR-1661 step 5: what the approval of a fork's held runs needs beyond auto-merge's facts
        facts[FORK_APPROVAL] = fork_approval(config, pull, changed, base_ref=base_ref, default=default)
    # the guard's reader counts a Review 2 of any model while the policy does not load (`rules.guard._model`): the
    # Ready rule then refuses `review_unreadable`, as develop's device rule did (WP-29b, Review 2 of #1939)
    facts[REVIEW2_MODEL_READ] = model_read
    # `proven`: what the rules of the gate prove beside lists that did not read, for the notice alone (`_gate_holds`)
    verdicts, proven, doubt = rules["policy"].own_verdicts(base_ref), set[str](), Doubt(read, repo, head)
    facts["guard"], guard_source = await rules["policy"].guard_of(read, repo, head, base_ref, proven=proven)
    # the definition of the aggregate at the tip of the base branch, as the controller stamps it: not at `base.sha`,
    # which does not follow the branch, and never by the base's name (ADR-3826)
    tip, definition = await _at_tip(read, repo, base_ref)
    judged_files = _judged_files(files)  # a list out of form is judged as cut (Reviews 2 of #4212 and #4245)
    found, checked = await _check_facts(
        read, rules, repo, number, pull=pull, config=config, head=head, base_ref=base_ref, default=default,
        verdicts=verdicts, triage=triage, files=files, tip=tip, definition=definition, verified_rows=verified_rows,
        doubt=doubt,
        # the control check the hub judges itself, from the text and the files of this very build (ADR-3826)
        notice=database_notice.judge(noticing, base_ref=base_ref, body=pull.get("body"), files=judged_files),
    )  # fmt: skip
    light_missing, red = found.pop("light_missing"), found.pop("red_checks")
    facts.update(found, **({checks.GUARD_UNREAD: True} if checks.GUARD_UNREAD in proven else {}))
    await _gate_holds(rules, read, repo, number, head, facts=facts, judged=bool(noticing), proven=proven, doubt=doubt)
    # only named for a fallback, `finding_classes`, `records_decide` or a known tip of the base, so a guard of another
    # form (a test's) is asked as before; the review rules bind as the base has them now, not at `base.sha` (#4601)
    guarded = await rules["guard"].guarded(
        read, repo, number, pull, head,
        **_named(fell_back=fell_back, classes=classes, records=review_columns.records()),
        **({} if tip is None else {"rules_at": tip}),
    )  # fmt: skip
    facts.update(_guarded_facts(guarded, facts.get(FORK_APPROVAL)), **review_columns.mark())
    facts.update(await _approvals(read, repo, number, head, apps=_apps(facts)))
    # ADR-1821 section 7: whether only the missing review holds a release
    facts.update(await release_hold.fact(read, repo, number, pull, head, base=base_ref, facts=facts, now=now))
    wording, facts[SUMMARY_BOTH] = await rules["text"].wording(read, repo, number, pull)
    facts["protected"] = changed is None or paths.matches(changed, (*protected, *_listed(section, PROTECTED_KEY, ())))
    facts["head_at"] = await head_time(read, repo, head, _obj(pull.get("head")).get("ref"), now)
    migration_files = await rules["migrations"].files(read, repo, base_ref, changed)
    facts.update(
        await head_class(
            read, repo, pull, head, default, files=files, migration_files=migration_files, bodies=guarded.bodies
        )
    )
    facts.update(
        {
            WORKFLOWS: changes_workflows(changed),  # the merge writer's token (ADR-1759 section 3)
            rulesrelease.RULES_FILES: rules_files(files),  # `rules_mixed` and `rules_release` (ADR-4767)
            # result rows alone need no review; kept only while it holds, so every other head's facts stay as they were
            **({result_rows.KEY: True} if result_rows.alone(files, repo) else {}),
            "head_release": _head_release(pull, repo),
            "review1": guarded.review1,
            "guard_source": guard_source,
            "migration_files": migration_files,
            "wording": wording,
            "merge_methods": await merge_methods(read, repo, base_ref),
            "light_missing": light_missing,
            "red_checks": red,
            **_migrations_shown({**facts, "migration_files": migration_files}),
        }
    )
    # asked of GitHub whatever the build read before: the head, the text or the base may have moved
    facts.update(
        await _still(
            read, repo, number, pull, head=head, base_ref=base_ref, noticing=noticing, tip=tip, definition=definition,
            files=judged_files, tips=checked.tips, default=default,
        )
    )  # fmt: skip
    return Built(head.lower(), base_ref, facts, checked)


def _migrations_shown(facts: Mapping[str, Any]) -> dict[str, str]:
    """`MIGRATIONS_SHOWN` as the merge takes the judgement (`agent_hub.automerge.rules.migrations`): `failed`, `pending`
    also while a head with a migration has no judgement, `passed` only for a head that changes a migration. Nothing for
    no declared series, no migration, or a judgement that did not read."""
    state = facts.get("migrations")
    if facts.get(MIGRATIONS_UNREAD):
        return {}
    shown = {"failure": "failed", "pending": "pending"}
    if facts.get("migration_files") is True:
        shown |= {"success": "passed", "missing": "pending"}
    return {MIGRATIONS_SHOWN: shown[state]} if state in shown else {}


async def _still(
    read: Any, repo: str, number: int, pull: Mapping[str, Any], *, head: str, base_ref: str,
    noticing: Collection[str], tip: str | None, definition: str | None, files: list[dict[str, Any]] | None = None,
    tips: Mapping[str, str], default: str,
) -> dict[str, Any]:  # fmt: skip
    """The last read of a build (module docstring, "The last read"): `Moved` where it shows another head, text, base or
    number of changed files than the build began with (`_moved`), and for a build that judged the notice (`noticing`)
    or the aggregate (`light.platform_runs`) or left out runs of deleted workflows (`tips`, `_left_out`) also other
    figures of the files (`_judged_moved`); such a build reads it at GitHub whatever the deliveries prove
    (`_last_read`). One that judged the aggregate is moved by a base whose definition changed (`_tip_judged`), and one
    that left out runs where one of the branches of `tips` stands at another commit now or does not read, or where the
    answer does not name the `default` branch whose configuration it judged them by: another one may require the
    workflow. The base's tip is read once for both. A build whose base the notice's rule selects is also moved where
    its base moved to a merge base with other files than it judged (`_files_moved`). The answer is the fact `BASE_TIP`,
    the tip of the base the aggregate was judged at, or, where the platform runs no light checks, the one the runs were
    left out at; no fact where neither was judged."""
    platform = platform_light.platform_runs(repo)
    judged = platform or bool(noticing) or bool(tips)
    again = await _last_read(read, f"/repos/{repo}/pulls/{number}", whole=judged)
    if _moved(pull, again, head=head, base_ref=base_ref) or (judged and _judged_moved(pull, again)):
        raise Moved
    if tips and _obj(_obj(again.get("base")).get("repo")).get("default_branch") != default:
        raise Moved
    aggregate = platform and definition is not None
    with _only_here(not aggregate):
        now = await _tip(read, repo, base_ref) if tips or aggregate else None
    moved, judged_at = await _tip_judged(read, repo, now, tip, definition) if platform else (False, tips.get(base_ref))
    if moved:
        raise Moved
    with _only_here(True):
        for branch, at in tips.items():
            if at != (now if branch == base_ref else await _tip(read, repo, branch)):
                raise Moved
    if base_ref in noticing and await _files_moved(read, repo, files, pull, again):
        raise Moved
    return {BASE_TIP: judged_at} if platform or tips else {}


# ---------------------------------------------------------------------------------------------- kept and due


def head_key(repo_id: UUID | str, number: int, head_sha: str) -> str:
    """The hub's opaque key of a head of a core repository (43 characters of unpadded base64url, the form of the
    device's keys): the repository's ID, the number and the head SHA hashed."""
    digest = hashlib.sha256(f"core-head:{repo_id}:{number}:{head_sha.lower()}".encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


UNKEYED = ("head_at", TEXT_CHECK, TELL_CHECK, EVIDENCE_CHECK, BASE_TIP, mergerules.NOTICE_OWED, basestate.KEY)
"""The facts the facts key leaves out: a time of the read differs on every read (`prnotice.UNKEYED`), the versions
of the text check, of the tell and of the judged evidence and the tip of the base say nothing of the pull request,
whether the repository owes the mark is the rule's, added as it reads (`mergerules.NOTICE_OWED`), and what the base
changed is the merge executor's alone (`basestate`): a base that moves orders no head again."""


def facts_key(head: str, facts: Mapping[str, Any]) -> str:
    """The key of the facts the hub decided on (the same facts of the same head, the same key; `UNKEYED` left out)."""
    kept = {name: value for name, value in facts.items() if name not in UNKEYED}
    text = json.dumps({"head": head, "facts": kept}, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()


_CANDIDATE = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.pr_involvement i ON i.id = ct.id"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " JOIN hub.task t ON t.id = l.task_id"
    " WHERE ct.repo_id = p.repo_id AND ct.number = p.number AND t.state <> 'closed' AND l.outcome IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_link_auto_merge s WHERE s.wg_id = l.wg_id AND s.epoch = l.epoch"
    " AND s.tag = l.tag AND s.setting = 'off'))"
)
"""A link of an open task names the pull request and is not set `off` (module docstring, "Due")."""
_COORDINATED = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task ct JOIN hub.task_mode tm ON tm.task_id = ct.task_id"
    " JOIN hub.task t ON t.id = ct.task_id WHERE ct.repo_id = p.repo_id AND ct.number = p.number"
    " AND (ct.role = 'created' OR ct.source = 'title') AND tm.mode = 'coordinator' AND tm.state = 'on'"
    " AND t.state <> 'closed')"
)
"""An open task with the working mode `coordinator` opened the pull request or names it in its title (ADR-1417, the
pull request of `agent_hub.coordinator.store.facts`): the coordinator decides on these facts too, whatever auto-merge's
setting of a link says; the facts merge nothing by themselves (module docstring, "Due")."""
_REQUESTED = (
    "EXISTS (SELECT 1 FROM hub.merge_request m WHERE m.org_id = r.org_id AND m.repo = r.full_name"
    " AND m.number = p.number AND m.state IN ('queued', 'running'))"
)
"""A live merge request of the hub's merge executor names the pull request (ADR-1660, `merge_request_live`): its
facts are built for the executor's assessment (ADR-1688), also for a release pull request no task link names."""
_RELEASE = (
    f"(r.full_name = '{release_text.REPO}' AND p.base = '{release_text.BRANCH}'"
    f" AND p.head = '{release_text.HEAD_BRANCH}' AND f.facts ->> 'fork' IS DISTINCT FROM 'true')"
)
"""The release pull request of the one-step release (ADR-1821, `agent_hub.release.facts`): the release automation opens
it and no task names it, and the approval of a person waits for these facts alone (`agent_hub.release.exception`), so
the hub builds and renews them by itself like those of a live merge request. GitHub keeps one open pull request per
pair of branches. One from a fork's branch of the same name counts only until its first build says `fork`: the hub
releases none of those, so it takes no further build and no place before the others."""
_MEASURED = (
    "EXISTS (SELECT 1 FROM hub.measuring_run mr WHERE mr.repo_id = p.repo_id AND mr.number = p.number"
    " AND mr.state = 'done')"
)
"""A finished measuring run wrote the pull request (ADR-2852): no task links it, no review is ordered for it and a
person merges it, but the hub starts its light checks on these facts (`agent_hub.prflow.measured`). Before, they were
never due, so no light check ever started (DFXswiss/wallet-api#398, 2026-12-30). By its number, whatever its head: the
light checks of a head somebody made with "Update branch" start on these facts as well (`agent_hub.prflow.unled`). Read
by the index `measuring_run_pull`."""
_RECORDED = review_columns.RECORDED
"""A review record of the pull request's current head exists (`review_columns.RECORDED`), only while the switch
`records_decide` is on (`due`; with it off nothing but the storage reads the records): the hub's pull request
orchestration assesses every open pull request of a listed coordinated repository (`agent_hub.prflow.store.candidates`)
on these facts, also one a person opened by a push of their own that no task link names (DFXswiss/agent#2501: both
review records kept, the assessment `pending` for more than twenty minutes because its facts were never due). The facts
merge nothing by themselves."""
_UNRECORDED = f" OR {_RECORDED}"
"""The condition of `_RECORDED` in `_DUE`, which `due` takes out while the switch `records_decide` is off."""
_CONFLICTED = (
    f"(p.mergeable = 'conflict' AND p.mergeable_current AND p.mergeable_head_sha = p.head_sha AND {_COORDINATED})"
)
"""GitHub reports a conflict for exactly the current head of a pull request the coordinator serves: its build also lists
the files both sides changed (`agent_hub.coordinator.basemerge`, ADR-1469)."""
_FINISHED = (
    "(p.review1_on_head AND p.review1_result = 'no_defect' AND p.review2_on_head AND p.review2_result = 'no_defect'"
    " AND p.ci <> 'failure')"
)
"""The pull request may be finished by the reader's own rows (no GitHub read): Review 1 and Review 2 of exactly its
current head report no defect, and no check of the head failed (`hub.core_pull`, written from GitHub's webhooks and the
reconciliation)."""
FINISHED = _FINISHED
"""`_FINISHED` for the hub's own decision of finished links (`agent_hub.automerge.hubdecide`), the same condition."""
_READIED = "(NOT p.draft AND coalesce((f.facts ->> 'draft') = 'true', false))"
"""A person or the platform took it out of draft after the build: the kept facts still say draft."""
_CHANGED = (
    "coalesce(f.repo_id IS NULL OR f.head_sha IS DISTINCT FROM p.head_sha OR f.source_read_at < p.changed_at, true)"
)
"""The kept facts are not those of the pull request as the reader holds it now - none, another head, or a change of
the pull request, its checks or its review comments since the build - rather than only older than `REBUILD_S`; the
`coalesce` makes a row without `source_read_at` changed, so the order never meets a NULL."""
_FAILED = "(f.failure IS NOT NULL AND f.source_read_at >= coalesce(p.changed_at, p.read_at))"
"""The last build failed and nothing changed since it read the pull request (its `source_read_at`, the reader's own
time, never the hub's clock): built again only as aged facts are, never first, and never measured as a late change
(`_take`, `waiting`). A failing build keeps the old head, so it would look changed for ever; before 2026-12-24 the rank
held only while the failure was younger than `REBUILD_S`, after which the failing build ranked as a change and was
logged late on every pass (Review 1 of #2576)."""
_UNMERGEABLE = (
    f"((p.draft AND NOT {_FINISHED}) OR (p.mergeable = 'conflict' AND p.mergeable_current) OR p.ci = 'failure')"
)
"""The pull request cannot be merged as it is by the reader's own rows: a draft without clean reviews, a conflict of
its current state, or a failed check."""
_MOVED = "(f.repo_id IS NULL OR f.head_sha IS DISTINCT FROM p.head_sha)"
"""The pull request has no kept facts of its current head at all, so nothing can be decided on it."""
_REVIEW1 = "(p.review1_on_head AND p.review1_result = 'no_defect')"
"""A clean Review 1 of exactly the current head, whatever its checks say."""
_REVIEWED = f"({_REVIEW1} AND p.ci <> 'failure')"
"""A clean Review 1 of exactly the current head and no failed check: what may be merged where Review 2 follows the
merge, and what waits for its Review 2 elsewhere."""
_REDDENED = f"({_REVIEW1} AND p.ci = 'failure' AND (f.facts ->> 'checks') IS DISTINCT FROM 'failure')"
"""A check of a reviewed head failed and the kept facts do not say so yet: until they do, a decision still finds them
without a failed check. Once they say it, a further event of the head waits for the reader like any change."""
_RANK = (
    f"(CASE WHEN {_FAILED} THEN 6 WHEN ({_REQUESTED} OR {_RELEASE}) THEN 0"
    f" WHEN ({_FINISHED} OR {_READIED}) AND {_CHANGED} THEN 1"
    f" WHEN {_MOVED} THEN 2 WHEN {_REVIEWED} AND {_CHANGED} THEN 2.5"
    f" WHEN {_CHANGED} THEN 3 WHEN {_FINISHED} THEN 4 WHEN {_UNMERGEABLE} THEN 6 ELSE 5 END)"
)
"""The order of the builds (module docstring, "Due"): 0 a live merge request and the release pull request (`_RELEASE`),
also when its facts merely aged; 1 a pull request that may be finished
(`_FINISHED`) or was taken out of draft (`_READIED`) whose kept facts are not current; 2 a head without facts - no build
yet or a moved head (`_MOVED`); 2.5 any other change of a head with a clean Review 1 (`_REVIEWED`, ADR-2939); 3 any
other change of the row, its checks or its review comments since the build
(`_CHANGED`): a push to the base changes every open pull request at once, and a new head never waits behind those; 4 one
that may be finished whose facts merely aged; 5 facts that merely aged; 6 the aged facts of a pull request that cannot
be merged anyway (`_UNMERGEABLE`) and a build that failed since the last change (`_FAILED`). Every change comes before
every rebuild of facts that merely aged (incident of 2026-12-24: with the finished ones' rebuilds before the other
changes, the five-minute rebuilds of the finished pull requests filled every pass and the heads that changed waited
behind them for an hour or had no facts at all - backend#7173 and #7174, front-api#108 and #109, agent#2550, #2561,
#2567, #2569). Ranks up to `URGENT_RANK` are the changes: they are built first in every pass of the reader, before its
queued reads (`build_due` with `urgent`). On a renewal's turn a build goes by `_RENEWAL_RANK` instead."""
RENEW_S = 420
"""The facts of a reviewed pull request older than this take turns with the changes of others (`_RENEWABLE`): three
minutes before they are too old to decide on (`MAX_AGE_S`). They are due since `REBUILD_S`; until then a quiet time
builds them anyway, and the changes keep every build. One that cannot be merged as it is and did not change
(`_UNMERGEABLE`: a failed check, a conflict, a draft without two clean reviews) is due, and so renewed, only after
`REBUILD_UNMERGEABLE_S`: two minutes before."""
_CLEAN = (
    "(p.review1_on_head AND p.review1_result = 'no_defect' AND ((p.review2_on_head AND p.review2_result = 'no_defect')"
    " OR (%(self_merge)s AND " + mergerules.NAMED + ")))"
)
"""The reviews a merge of the current head needs are clean: both, or Review 1 alone where the setting of the repository
and the base names it or an admin released the pull request or its task (`mergerules.NAMED`)."""
_AWAITED = (
    f"({_REQUESTED} OR {_RELEASE} OR ({_CLEAN} AND p.ci <> 'failure'"
    " AND NOT coalesce(p.mergeable = 'conflict' AND p.mergeable_current, false)))"
)
"""A merge or a Ready may wait for these facts, by the hub's own rows: a live merge request, the release pull request
(`_RELEASE`), or clean reviews (`_CLEAN`) without a failed check or a conflict, also while the checks still run. The few
pull requests `build_told` still builds while the budget is scarce."""
_OWED = (
    "("
    + (
        "lower(r.full_name) IN (" + ", ".join(f"'{name}'" for name in sorted(platform_light.PLATFORM)) + ")"
        if platform_light.PLATFORM
        else "false"
    )
    + " OR "
    + mergerules.NOTICED
    + ")"
)
"""The repository `r` owes the mark of the judged evidence (`evidence_owed`): one of the constant names of
`light.PLATFORM`, in lower case as `platform_runs` compares them, or one a rule of the notice selects now
(`mergerules.NOTICED`, read once per statement; Review 2 of #4212). Asked only of kept facts without a mark
(`_UNMARKED`), so the facts of every other repository stay as they are."""
_UNMARKED = (
    f"(f.facts IS NOT NULL AND CASE WHEN jsonb_exists(f.facts, '{EVIDENCE_CHECK}')"
    f" THEN (f.facts ->> '{EVIDENCE_CHECK}') IS DISTINCT FROM '{EVIDENCE_VERSION}' ELSE {_OWED} END)"
)
"""The kept facts carry another version of the judged evidence, or none where the repository owes it (`evidenced`)."""
_UNNAMED = f"coalesce(NOT jsonb_exists(f.facts, '{checks.ROWS}') OR {_UNMARKED}, false)"
"""The kept facts are of a build that did not name the state of the rows of the heavy runs by the current judgement
(`checks.ROWS`, whose name carries its version), or of one whose judged evidence is not of the current version
(`_UNMARKED`, `EVIDENCE_CHECK`): no decision takes them (`fresh`), so they are due at once, as aged ones and ranked like
them - after a deployment that changes the version, the facts a hub before it kept are rebuilt in the first passes
instead of standing until `REBUILD_S`."""
_RENEWABLE = f"({_CLEAN} AND (f.built_at < %(renew)s OR {_UNNAMED}))"
"""A pull request whose reviews of its current head are clean and whose facts expire soon or did (`RENEW_S`) or say
nothing of its rows (`_UNNAMED`): both, or
Review 1 alone where the setting of the repository and the base names it, whoever's pull request it is, or a release
does (`mergerules.NAMED`; `_params`: only while the hub merges by itself). Whatever its checks say and
whether it changed since, so its decision always names what holds it."""
BOUND_S = 900
"""The oldest the kept facts of any open pull request whose facts are built may become in the background, a draft and
one that cannot be merged included (ADR-2939, "Every open pull request within 900 seconds"): the page of its merge
conditions shows them. `MAX_AGE_S` stays the bound of every decision. 80 open pull requests need at least 80 / 900 s =
5.3 builds a minute for it. The job `pulls.ready` builds them already from `OVERDUE_S` on, so it makes up to 80 / 600 s
= 8 a minute, at 11.5 counted requests a build (measured on 2026-12-27) at most about 5,500 an hour, 35 % of the two
`core` budgets of 7,850 each, and none of them while less than half of a budget is left (`ready.RESERVE`). Below that
the reader's turns alone build them, and while the guard is `slow` or holds hardly any: the bound may break then, and
`look` reports it."""
OVERDUE_S = 600
"""The kept facts of an open pull request older than this are overdue (`_OVERDUE`): 300 seconds before `BOUND_S`, two
minutes after the aged facts of one that cannot be merged are due (`REBUILD_UNMERGEABLE_S`)."""
_OVERDUE = "(f.built_at < %(overdue)s)"
"""The last build is older than `OVERDUE_S`, whatever the pull request is and whether it changed since."""
_OVERDUE_RANK = 2.7
_RENEWAL_RANK = _RANK.replace(
    f"WHEN {_FAILED} THEN 6", f"WHEN {_FAILED} AND {_OVERDUE} THEN {_OVERDUE_RANK} WHEN {_FAILED} THEN 6", 1
).replace(
    f" WHEN {_CHANGED} THEN 3",
    f" WHEN {_RENEWABLE} THEN 2.5 WHEN {_OVERDUE} THEN {_OVERDUE_RANK} WHEN {_CHANGED} THEN 3",
    1,
)
"""`_RANK` with the renewals (`_RENEWABLE`) right before the mere changes (rank 3), and between the two the overdue
facts of every other pull request (`_OVERDUE`), the oldest first, for a build on a renewal's turn
(`_RENEW_TURN`). Under `_RANK` alone they wait until no change is left: on 2026-12-26 every push to a base changed all
of its open pull requests, about 88 changed ones waited while at most 20 were built in five minutes, and the facts of 9
of 12 finished pull requests were up to 70 minutes old, so every decision on them was `unknown` for want of facts. With
the renewals always first the incident of 2026-12-24 (`_RANK`) would come back, so both take turns.
Rank 6 of `_RANK` had no turn at all: on 2026-12-30 the kept facts of 51 of 80 open pull requests, 58 of them drafts,
were older than ten minutes, and the page of their merge conditions showed almost nothing. An overdue one never comes
before a finished or reviewed one, on either turn."""
READY_RANK = 2.5
"""The ranks the job `pulls.ready` builds (`build_told`): what a merge waits for, never a mere change."""
_TOLD = "(p.repo_id, p.number) IN (SELECT * FROM unnest(%(told_repos)s::uuid[], %(told_numbers)s::int[]))"
_ASKED = "(p.repo_id, p.number) IN (SELECT * FROM unnest(%(asked_repos)s::uuid[], %(asked_numbers)s::int[]))"
"""The last build left the facts missing (`agent_hub.pulls.told`, `asked`): due although nothing changed since, also
right after one that failed."""
_TOLD_RANK = _RANK.replace(
    f"(CASE WHEN {_FAILED}",
    f"(CASE WHEN {_ASKED} AND ({_REQUESTED} OR {_RELEASE} OR {_FINISHED} OR {_REVIEW1} OR {_READIED} OR {_MOVED})"
    f" THEN 0.5 WHEN {_FAILED}",
    1,
).replace(
    f" WHEN ({_FINISHED}",
    f" WHEN {_TOLD} AND {_CHANGED} AND ({_REVIEWED} OR {_REDDENED} OR {_READIED} OR {_MOVED})"
    f" THEN 0.5 WHEN ({_FINISHED}",
    1,
)
"""`_RANK` with the pull requests an event just named (`agent_hub.pulls.told`) right after the live merge requests, as
far as a merge may wait for them: after a push to a base every pull request of it changed, and the one whose last check
just passed never waits behind those, nor the reviewed one a check of which just failed (`_REDDENED`), so its decision
names the failed check at once; beside them the ones to build once more (`_ASKED`), a reviewed one with a failed check
included whatever its facts say: the build that asks may have failed, or kept `failure` for a read that failed."""
_TOLD_RENEWAL_RANK = _TOLD_RANK.replace(
    f" WHEN {_CHANGED} THEN 3", f" WHEN {_RENEWABLE} THEN {READY_RANK} WHEN {_CHANGED} THEN 3", 1
)
"""`_TOLD_RANK` with the reviewed pull requests whose facts expire soon (`_RENEWABLE`), after everything else the job
builds: no event renews them, and without fresh facts neither a Ready nor a merge is decided."""
_FIRST = f"({_RANK} <= 2)"
"""The build comes first on either turn (`Due.first`): a live merge request, the release pull request, a finished or
readied change, a head without facts."""
URGENT_RANK = 3
URGENT_PER_PASS = 24
"""The most builds of a change (ranks up to `URGENT_RANK`) at the start of each reader pass (`agent_hub.pulls.reader`):
more than the changes of a pass, so none waits for the next (module docstring, "Due")."""
REBUILD_UNMERGEABLE_S = 480
"""A kept build of a pull request that cannot be merged as it is (`_UNMERGEABLE`: a draft without clean reviews, a
conflict, a failed check) older than this is read again, in place of `REBUILD_S`: its merge commit and workflow runs
decide no merge, and its facts stay fresh for its decision (`MAX_AGE_S`) with one rebuild in eight minutes instead of
one in five - fewer counted reads of the budget a central executor's background lane waits for (2026-12-24)."""
_STALE = f"(CASE WHEN {_UNMERGEABLE} THEN %(stale_unmergeable)s ELSE %(stale)s END)"
"""The time before which a kept build is aged (`REBUILD_S`, `REBUILD_UNMERGEABLE_S`)."""
_AGED = f"(f.built_at < {_STALE} OR {_UNNAMED})"
FAILED_RETRY_S = 60
"""A build that failed after the reader's newest change of the pull request is not due again for this long
(`_RETRYING`): before, it was due at once again - its failure keeps the old head, so it looks changed - and the second
call of the same pass read it a second time."""
_RETRYING = f"({_FAILED} AND f.built_at >= %(retry)s)"
"""The last build failed less than `FAILED_RETRY_S` ago and nothing changed since (`_FAILED`): not due
(`_DUE_BODY`)."""
_NAMED = f"{_RELEASE} OR {_CANDIDATE} OR {_COORDINATED} OR {_REQUESTED} OR {_MEASURED}"
"""Something other than a review record makes the facts of the pull request due (module docstring, "Due")."""
BUILT_FOR = f"({_NAMED} OR (%(records)s AND {_RECORDED}))"
"""Whether the hub builds facts of the open pull request `p` of a core repository at all, as `_DUE_SET` asks it, with
its kept facts `f` and its repository `r`; `records` is the switch `records_decide` (`review_columns.records`). The
guard of open pull requests waits only for facts that come (`agent_hub.openpulls.jobs`)."""
_DUE_SET = (
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND r.read_error IS NULL"
    f" AND ({_NAMED} OR {_RECORDED})"
    " AND (f.repo_id IS NULL OR f.head_sha IS DISTINCT FROM p.head_sha"
    f" OR f.source_read_at < p.changed_at OR {_AGED})"
)
"""The pull requests whose facts are due or wait for the retry of a failed build (module docstring, "Due"), the body of
`_WAITING` as well (`_FAILING_SET`)."""
_FAILING_SET = _DUE_SET.replace(
    " OR f.source_read_at < p.changed_at OR", " OR f.source_read_at < p.changed_at OR f.failure IS NOT NULL OR", 1
)
"""`_DUE_SET` with every pull request whose last build failed, the body `_WAITING` reads: a failing rebuild of a head
that did not move keeps that head (`keep`), so it is due only once its facts aged, and before, the gauge
`agent_hub_pull_facts_failing` counted it only from then on (Review 2 of #2617)."""
_DUE_BODY = _DUE_SET + f" AND NOT coalesce({_RETRYING}, false)"
"""The due pull requests (module docstring, "Due"): `_DUE_SET` without the failed builds that wait for their retry."""
_DUE_ASKED = _DUE_BODY.replace(" AND (f.repo_id IS NULL", f" AND ({_ASKED} OR f.repo_id IS NULL", 1).replace(
    " AND NOT coalesce(", f" AND ({_ASKED} OR NOT coalesce(", 1
) + ")"  # fmt: skip
"""`_DUE_BODY` with the pull requests to build once more (`_ASKED`), whatever their last build says (`due`, `told`)."""
_LAGGING = f"({_CHANGED} AND NOT coalesce({_FAILED}, false))"
"""The kept facts are older than the pull request's newest change and no build failed since (`Due.changed`): the
builds whose lag after the change is measured (`_take`, `waiting`)."""
_TRIGGER = (
    f"(CASE WHEN {_FAILED} THEN '{buildhours.RETRY}' WHEN {_MOVED} THEN '{buildhours.MOVED}'"
    f" WHEN {_CHANGED} THEN '{buildhours.CHANGED}' WHEN {_AGED} AND {_RENEWABLE}"
    f" THEN '{buildhours.RENEWAL}' WHEN {_AGED} THEN '{buildhours.AGED}' ELSE '{buildhours.ASKED}' END)"
)
"""Why the pull request is due (`Due.trigger`), for the count of the builds (`buildhours`) and the coordinator's step
after a repeated one (`REPEATS`); it decides nothing about the build."""
_DUE = (
    f"SELECT p.repo_id, p.number, r.full_name, GREATEST(p.read_at, p.changed_at), {_COORDINATED},"
    f" COALESCE(p.changed_at, p.read_at), {_LAGGING}, f.repo_id IS NULL,"
    f" {_FIRST}, {_TRIGGER}"
    + _DUE_BODY
    # by `_RANK`: every change before every rebuild of facts that merely aged (incidents of 2026-12-22 and 2026-12-24)
    + f" ORDER BY {_RANK}, f.built_at ASC NULLS FIRST, p.repo_id, p.number LIMIT %(limit)s"
)
_DUE_CONFLICTED = _DUE.replace(" FROM hub.core_pull p", f", coalesce({_CONFLICTED}, false) FROM hub.core_pull p", 1)
"""`_DUE` with whether GitHub reports a conflict for a coordinator's head (`_CONFLICTED`), only while the switch
`coordinator_base_merge` is on (ADR-1469); off, `_DUE` runs as before."""
_IN_REPOS = " AND p.repo_id = ANY(%(repos)s::uuid[]) ORDER BY"
"""Only the pull requests of the given repositories (`due(repos=...)`): the reader's repositories in its organization's
scope (ADR-1778), so a due pull request outside it takes no place of the pass and is neither built nor kept."""
_SKIP = (
    " AND (p.repo_id, p.number) NOT IN (SELECT * FROM unnest(%(skip_repos)s::uuid[], %(skip_numbers)s::int[])) ORDER BY"
)
"""Not the pull requests a build of this pass already took (`due(skip=...)`, `build_due`)."""
LATE_S = 120
"""The facts of an open head are late when their head changed more than this long ago and no build since read it
(`waiting`): the reader logs an error and the gauge `agent_hub_pull_facts_wait_seconds` shows it."""
LATE_SHOWN = 5
"""The late heads the error names, the oldest change first."""
WAITING_EVERY_S = 30
"""How often the reader measures what waits (`waiting`), at most: not on every pass of a second."""
WAITING_ROWS = 2000
"""The most rows `waiting` reads in one statement: far above the open pull requests of the core repositories."""
_WAITING = (
    "SELECT p.repo_id, p.number, r.full_name, COALESCE(p.changed_at, p.read_at), f.repo_id IS NULL,"
    f" coalesce({_FAILED}, false), {_LAGGING}, f.built_at"
    + _FAILING_SET
    + f" AND ({_LAGGING} OR coalesce({_FAILED}, false) OR f.built_at < %(bound)s)"
    + " AND p.repo_id = ANY(%(repos)s::uuid[])"
    " ORDER BY 4 ASC, 3, 2 LIMIT %(limit)s"
)
"""The due changes of the given repositories (`_LAGGING`), the failed builds of them that nothing changed since
(`_FAILED`) and the aged facts near `BOUND_S` (`AGED_WAIT_S`), the oldest change first, with whether a pull request was
never built, whether it changed and when it was built last (`waiting`)."""
AGED_WAIT_S = BOUND_S - LATE_S
"""Facts nothing changed since count as waiting from this age on (`waiting`), so they are late (`LATE_S`) exactly when
they are older than `BOUND_S`, and one gauge, one error and one alert report both bounds."""
_SEEN: dict[tuple[UUID, int], datetime] = {}
"""When this process first found each due pull request without any build (`waiting`): its wait is counted from the
later of its change and that time, not from a change before it became due - a new task link, a merge request, a review
record or a repository readable again makes a pull request due whose last change may be hours old (Reviews 1 and 2 of
#2576). After a start of the process the wait of such a pull request counts from the start."""
_DUE_SEEN: dict[tuple[UUID, int], datetime] = {}
"""Per due pull request with facts that are older than its change (`_LAGGING`), the last measurement that did not find
it so (`waiting`), or the time it was found where there was none: a pull request with old facts that became due only
now - a new task link, a review record, a repository readable again - waits since then, not since its old change
(Review 2 of #2617). A change after that measurement counts from the change itself."""
_AGED_SEEN: dict[tuple[UUID, int], datetime] = {}
"""Per due pull request whose facts are older than `AGED_WAIT_S`, the last measurement that did not find it so
(`waiting`), or the time it was found where there was none: it became due later than that, so its age before that - the
repository could not be read, or no task named the pull request - is no wait of the reader."""
_REPO_MEASURED: dict[UUID, datetime] = {}
"""When `waiting` last measured each repository; one the last measurement left out has none."""


@dataclass(frozen=True)
class Due:
    """A pull request whose facts are due (`due`); `source_read_at` the reader's newest time of its row: of the last
    write of the row or of the last change of its checks or review comments (`hub.core_pull.changed_at`);
    `coordinated` the pull request of a task in the working mode `coordinator` (`_COORDINATED`), whose build also reads
    the triage of its red checks (`build`, ADR-1467); `conflicted` whether its build also lists the files both sides
    changed (`_CONFLICTED`, ADR-1469); `changed_at` the reader's time of its newest change, `changed` whether the
    kept facts are older than it and no build failed since (`_LAGGING`) rather than only aged, and `unbuilt` whether it
    has no build at all, for the lag (`_take`); `first` whether it comes first on either turn (`_FIRST`);
    `trigger` why it is due, in the words of `buildhours`, for the count of the builds and to know a repeated one
    (`REPEATS`)."""

    repo_id: UUID
    number: int
    full_name: str
    source_read_at: datetime
    coordinated: bool = False
    conflicted: bool = False
    changed_at: datetime | None = None
    changed: bool = False
    unbuilt: bool = False
    first: bool = False
    trigger: str = buildhours.CHANGED


def _why(trigger: str, *, renew: bool, asked: bool) -> str:
    """`_TRIGGER` as the job took the pull request: a renewal only on a renewal's turn, and a failed build that is asked
    for once more is no retry of its own."""
    if trigger == buildhours.RENEWAL and not renew:
        return buildhours.AGED
    return buildhours.ASKED if trigger == buildhours.RETRY and asked else trigger


def _params(now: datetime) -> dict[str, Any]:
    """The times of `_STALE`, `_RETRYING`, `_RENEWABLE`, `_OVERDUE` and `_WAITING`, and whether the hub
    merges by itself, without which no Review 2 follows a merge (`selfmerge.on`)."""
    return {
        "self_merge": selfmerge.on(),
        "stale": now - timedelta(seconds=REBUILD_S),
        "stale_unmergeable": now - timedelta(seconds=REBUILD_UNMERGEABLE_S),
        "retry": now - timedelta(seconds=FAILED_RETRY_S),
        "renew": now - timedelta(seconds=RENEW_S),
        "overdue": now - timedelta(seconds=OVERDUE_S),
        "bound": now - timedelta(seconds=AGED_WAIT_S),
    }


def due(
    connection: Connection,
    now: datetime,
    limit: int = PER_PASS,
    *,
    prepared: bool = False,
    repos: Collection[UUID] | None = None,
    urgent: bool = False,
    skip: Collection[tuple[UUID, int]] = (),
    renew: bool = False,
    told: Collection[tuple[UUID, int]] | None = None,
    asked: Collection[tuple[UUID, int]] = (),
    awaited: bool = False,
    overdue: bool = False,
) -> list[Due]:
    """The pull requests whose facts are due, by `_RANK` and then the least recently built first (module docstring,
    "Due"); `prepared` (the switch `coordinator_base_merge` on) also asks whether each is `conflicted`, else none is;
    `repos` limits them to those repositories in the statement itself (`_IN_REPOS`), so the limit counts only them;
    `urgent` only those of ranks up to `URGENT_RANK` (the changes); `skip` leaves out the pull requests a build of the
    pass already took (`_SKIP`); `renew` goes by `_RENEWAL_RANK`, also for `urgent`; a review record of the head makes
    one due only while the switch `records_decide` is on (`_RECORDED`, `review_columns.records`); `told` (also an empty
    one) asks only for what a merge waits for (`READY_RANK`), those pull requests first (`_TOLD_RANK`, with `renew`
    `_TOLD_RENEWAL_RANK`), and with it `asked` makes these due whatever their last build says (`_DUE_ASKED`), and
    `awaited` leaves only the ones of `_AWAITED`; `overdue` (without `told`) leaves only those whose facts are older
    than `OVERDUE_S`."""
    statement = _DUE_CONFLICTED if prepared else _DUE
    if not review_columns.records():
        statement = statement.replace(_UNRECORDED, "", 1)
    params: dict[str, Any] = {**_params(now), "limit": limit}
    rank = _RENEWAL_RANK if renew else _RANK
    if renew and told is None:
        statement = statement.replace(f" ORDER BY {_RANK}", f" ORDER BY {_RENEWAL_RANK}", 1)
    if told is not None:
        body = _DUE_BODY if review_columns.records() else _DUE_BODY.replace(_UNRECORDED, "", 1)
        wide = _DUE_ASKED if review_columns.records() else _DUE_ASKED.replace(_UNRECORDED, "", 1)
        statement = statement.replace(body, wide, 1)
        params["asked_repos"] = [key[0] for key in asked]
        params["asked_numbers"] = [key[1] for key in asked]
        waited = _TOLD_RENEWAL_RANK if renew else _TOLD_RANK
        only = f" AND {_AWAITED}" if awaited else ""
        statement = statement.replace(f" ORDER BY {_RANK}", f"{only} AND {waited} <= {READY_RANK} ORDER BY {waited}", 1)
        params["told_repos"] = [key[0] for key in told]
        params["told_numbers"] = [key[1] for key in told]
    elif urgent:
        statement = statement.replace(" ORDER BY", f" AND {rank} <= {URGENT_RANK} ORDER BY", 1)
    if overdue:
        statement = statement.replace(" ORDER BY", f" AND {_OVERDUE} ORDER BY", 1)
    if repos is not None:
        statement = statement.replace(" ORDER BY", _IN_REPOS, 1)
        params["repos"] = sorted(repos, key=str)
    if skip:
        taken = sorted(skip, key=lambda key: (str(key[0]), key[1]))
        statement = statement.replace(" ORDER BY", _SKIP, 1)
        params["skip_repos"], params["skip_numbers"] = [key[0] for key in taken], [key[1] for key in taken]
    rows = connection.execute(statement, params).fetchall()
    return [
        Due(
            cast(UUID, row[0]),
            int(row[1]),
            str(row[2]),
            cast(datetime, row[3]),
            row[4] is True,
            prepared and bool(row[10]),
            cast(datetime | None, row[5]),
            row[6] is True,
            row[7] is True,
            row[8] is True,
            _why(str(row[9]), renew=renew, asked=(row[0], row[1]) in asked),
        )
        for row in rows
    ]


@dataclass(frozen=True)
class Waiting:
    """What waits for a build after a change or near `BOUND_S` (`waiting`): how many heads, how long the oldest waits,
    the late ones (`LATE_S`), at most `LATE_SHOWN`, as `(repository, number, seconds)`, the longest wait first, and how
    many failed builds wait with nothing changed since (`failing`)."""

    count: int = 0
    oldest_s: float = 0.0
    late: tuple[tuple[str, int, float], ...] = ()
    failing: int = 0


def waiting(connection: Connection, now: datetime, repos: Collection[UUID]) -> Waiting:
    """The due changes of `repos` (`_WAITING`, one statement): the heads whose kept facts are older than their newest
    change and whose build did not fail since, each waiting since its change - a pull request without any build since
    the later of its change and the time this process first found it so (`_SEEN`), one with facts since the later of
    its change and the time it became due (`_DUE_SEEN`) -, the heads whose facts are older
    than `AGED_WAIT_S`, each waiting since the later of that age and the time it became due (`_AGED_SEEN`), and the
    failed builds apart. What was observed of a repository that left the scope is forgotten, also with an empty scope:
    back in it, its pull requests wait only since they are measured again (Review 2 of #5132)."""
    known = set(repos)
    for observed in (_SEEN, _DUE_SEEN, _AGED_SEEN):
        for key in [key for key in observed if key[0] not in known]:
            del observed[key]
    if not repos:
        _REPO_MEASURED.clear()
        return Waiting()
    statement = _WAITING if review_columns.records() else _WAITING.replace(_UNRECORDED, "", 1)
    rows = connection.execute(
        statement, {**_params(now), "repos": sorted(repos, key=str), "limit": WAITING_ROWS}
    ).fetchall()
    unbuilt = {(cast(UUID, row[0]), int(row[1])) for row in rows if row[4] is True and row[5] is not True}
    for key in [key for key in _SEEN if key[0] in known and key not in unbuilt]:
        del _SEEN[key]
    changed = {
        (cast(UUID, row[0]), int(row[1]))
        for row in rows
        if row[4] is not True and row[5] is not True and row[6] is True
    }
    for key in [key for key in _DUE_SEEN if key[0] in known and key not in changed]:
        del _DUE_SEEN[key]
    edge = now - timedelta(seconds=AGED_WAIT_S)
    aged = {
        (cast(UUID, row[0]), int(row[1])) for row in rows if row[5] is not True and row[7] is not None and row[7] < edge
    }
    for key in [key for key in _AGED_SEEN if key[0] in known and key not in aged]:
        del _AGED_SEEN[key]
    ages: list[tuple[str, int, float]] = []
    failing = 0
    for repo_id, number, name, at, never, failed, lagging, built_at in rows:
        if failed is True:
            failing += 1
            continue
        since = cast(datetime, at) if lagging is True else now
        key = (cast(UUID, repo_id), int(number))
        if never is True:
            since = max(since, _SEEN.setdefault(key, now))
        else:
            if key in changed:
                since = max(since, _DUE_SEEN.setdefault(key, _REPO_MEASURED.get(key[0], now)))
            if key in aged:
                seen = _AGED_SEEN.setdefault(key, _REPO_MEASURED.get(key[0], now))
                since = min(since, max(cast(datetime, built_at) + timedelta(seconds=AGED_WAIT_S), seen))
        ages.append((str(name), int(number), max(0.0, (now - since).total_seconds())))
    _REPO_MEASURED.clear()
    _REPO_MEASURED.update(dict.fromkeys(known, now))
    ages.sort(key=lambda age: (-age[2], age[0], age[1]))
    late = tuple(age for age in ages if age[2] > LATE_S)[:LATE_SHOWN]
    return Waiting(len(ages), ages[0][2] if ages else 0.0, late, failing)


def _opened_again(at: datetime, started: datetime | None, state: str) -> datetime:
    """The time of the row of a run GitHub opened again: just after the end the row holds (`at`, where its `state` says
    it ended) and after the start. A row that holds no end keeps its time once that lies after the start, so a build
    that finds nothing new writes nothing."""
    if state == "completed":
        return max(at, started or at) + TICK
    return at if started is None else max(at, started + TICK)


def _merge_checks(connection: Connection, org_id: UUID, pull: Due, merged: Any, now: datetime) -> None:
    """The check runs and statuses of GitHub's merge commit as `hub.core_check` rows of its SHA (E-67: kept once, where
    the head's are; module docstring, "Kept"): one row per kind and name, the newest run of a name, and one of its own
    for each run that does not prove who posted it (`derive.apart`). A row nothing changed on stays as it is, so its
    `read_at` says since when the check stands so: the tree of the merge conditions asks whether one changed after the
    decision (`agent_hub.merging.conditions`). A row an earlier build left goes where its run proves now what it did not
    before or the other way round, or where the run has another name. The run it had replaced there comes back
    (`handoff.uncover`), unless GitHub lists a proven one of the name. A run with a row of its own that is not listed
    keeps it, since GitHub lists the latest run of a name alone; where it had not ended, the mirror says whether it has
    (`end_apart`). GitHub's list says nothing of a run whose row was written after this build began (`now`), whichever
    row that is, since it may be older than the row; a newer run takes the row of an older one all the same. An older
    run never takes the row of a newer one that failed: the list may name it where the newer one had stood apart.

    The list names no time. A run it names unfinished that had ended before - by its row or by the mirror - was opened
    again, so its row's time lies just after that end and its start (`_opened_again`) and only a later end counts, also
    for a build whose list leaves the run out."""
    from agent_hub.pulls import handoff  # noqa: PLC0415 - the hand-off imports auto-merge

    sha, runs, statuses = merged
    lock_head(connection, pull.repo_id, sha)
    listed = {run["id"]: run["name"] for run in runs if run.get("id") is not None}
    doubted = {run["id"] for run in runs if run.get("id") is not None and run.get(checks.APART)}
    # the list says all about the runs it names
    end_apart(connection, pull.repo_id, sha, now, besides=listed.keys())
    held = connection.execute(
        "SELECT id, workflow, name, github_id, read_at > %s, status, updated_at, started_at FROM hub.core_check"
        " WHERE repo_id = %s AND head_sha = %s AND kind = 'check_run' ORDER BY id FOR UPDATE",
        (now, pull.repo_id, sha),
    ).fetchall()
    fresh = {ident for _, _, _, ident, newer, *_ in held if newer}
    judged = listed.keys() - fresh
    unfinished = {run["id"] for run in runs if run.get("id") in judged and run["status"] != "completed"}
    ends = ended_runs(connection, pull.repo_id, sha, unfinished, now)
    times = {ident: end.again for ident, end in ends.items() if end.again is not None}
    known = frozenset(times)
    gone: list[UUID] = []
    left: dict[int, set[tuple[str, str]]] = {}
    for row_id, workflow, name, ident, _, state, at, started in held:
        if ident not in judged:
            continue
        if at is not None:
            again = ident in unfinished and (state == "completed" or ident in known)
            kept = _opened_again(at, started, state) if again else at
            times[ident] = max(kept, times.get(ident, kept))
        apart = workflow.startswith(derive.APART)
        if apart is not (ident in doubted) or name != listed[ident]:
            gone.append(row_id)
            if not apart:
                left.setdefault(ident, set()).add((workflow, name))
    if gone:
        connection.execute("DELETE FROM hub.core_check WHERE id = ANY(%s)", (gone,))
    rows: dict[tuple[str, str, str], tuple[str, str | None, int]] = {}
    for run in sorted(runs, key=lambda item: item.get("id") or 0):
        if run.get("id") in judged:
            workflow = derive.apart(run["id"]) if run["id"] in doubted else ""
            rows[("check_run", workflow, run["name"])] = (run["status"], run["conclusion"], run["id"])
    for status in statuses:
        if status.get("id") is not None and ("status", "", status["context"]) not in rows:
            state = status["state"]
            rows[("status", "", status["context"])] = (
                "pending" if state == "pending" else "completed",
                None if state == "pending" else state,
                status["id"],
            )
    for (kind, workflow, name), (state, conclusion, ident) in rows.items():
        connection.execute(
            "INSERT INTO hub.core_check AS k (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
            " github_id, updated_at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE SET status = EXCLUDED.status,"
            " conclusion = EXCLUDED.conclusion, github_id = EXCLUDED.github_id,"
            " updated_at = CASE WHEN k.kind = 'check_run' AND k.github_id <> EXCLUDED.github_id"
            " THEN EXCLUDED.updated_at ELSE GREATEST(k.updated_at, EXCLUDED.updated_at) END,"
            " read_at = GREATEST(k.read_at, EXCLUDED.read_at)"
            " WHERE (k.read_at <= EXCLUDED.read_at OR k.github_id < EXCLUDED.github_id)"
            " AND (k.status, k.conclusion, k.github_id, k.updated_at) IS DISTINCT FROM"
            " (EXCLUDED.status, EXCLUDED.conclusion, EXCLUDED.github_id, GREATEST(k.updated_at, EXCLUDED.updated_at))"
            " AND (k.kind <> 'check_run' OR k.github_id <= EXCLUDED.github_id OR k.conclusion IS NULL"
            " OR k.conclusion <> ALL(%s))",
            (new_id(now), org_id, pull.repo_id, sha, kind, workflow, name, state, conclusion, ident,
             times.get(ident) if kind == "check_run" else None, now, list(derive.FAILURE)),
        )  # fmt: skip
    proven = {name for kind, workflow, name in rows if kind == "check_run" and not workflow}
    repo = handoff.Repo(pull.repo_id, org_id, None, frozenset())
    for ident, places in left.items():
        handoff.uncover(connection, repo, sha, ident, {place for place in places if place[1] not in proven}, now=now)


_NEWER = (
    " WHERE hub.core_pull_facts.built_at IS NULL OR hub.core_pull_facts.built_at <= EXCLUDED.built_at"
    " OR hub.core_pull_facts.source_read_at IS NULL OR hub.core_pull_facts.source_read_at < EXCLUDED.source_read_at"
)
"""Not over a build that was taken later and knew at least the same state: the reader and the job `pulls.ready` may
build one pull request beside each other, and the one that began first may end last. A build taken later is always kept,
so no stored time can hold the facts of a pull request back for ever."""


def keep(
    connection: Connection, org_id: UUID, pull: Due, now: datetime, *, built: Built | None, failure: str | None,
    proven_at: datetime | None = None,
) -> bool:  # fmt: skip
    """Keep the facts of a build (`built`), with the merge commit's checks as `hub.core_check` rows, or the failure
    that left none (`failure`); the facts of the last build stay beside a failure, and the decision takes no facts of
    a row with a failure (`kept`). `proven_at`: until when the facts prove that a workflow has no run (`_proven_at`),
    None for facts that prove nothing of it. False when a build of a newer state is kept already (`_NEWER`): then
    nothing is written."""
    if built is not None:
        merged = built.checked.merge
        done = connection.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read,"
            " merge_sha, failure, built_at, source_read_at, proven_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, %s, %s)"
            " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, base_ref = EXCLUDED.base_ref,"
            " facts = EXCLUDED.facts, checks_read = EXCLUDED.checks_read, merge_sha = EXCLUDED.merge_sha,"
            " failure = NULL, built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at,"
            " proven_at = EXCLUDED.proven_at"
            + _NEWER,
            (pull.repo_id, pull.number, org_id, built.head_sha, built.base_ref, Jsonb(built.facts),
             built.checked.read, None if merged is None else merged[0], now, pull.source_read_at, proven_at),
        )  # fmt: skip
        if done.rowcount and merged is not None:
            _merge_checks(connection, org_id, pull, merged, now)
        return bool(done.rowcount)
    done = connection.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, failure, built_at, source_read_at)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, number) DO UPDATE SET failure = EXCLUDED.failure,"
        " built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at" + _NEWER,
        (pull.repo_id, pull.number, org_id, failure, now, pull.source_read_at),
    )
    return bool(done.rowcount)


def slow(app: Any, now: datetime) -> bool:
    """Whether the reader's guard is slow: fewer than `SLOW_BELOW` points of a live window remain, so the
    reconciliation stretches (`RateGuard.reconcile_seconds`); then one build reads at a time and, but for one renewal
    every `SLOW_RENEW_S`, only changes are built (`build_due`)."""
    guard = getattr(app, "guard", None)  # a test's stand-in of the App without a guard reads as not slow
    period = None if guard is None else guard.reconcile_seconds(now.timestamp())
    return period is not None and period > RECONCILE_SECONDS


_LOOKED: dict[str, datetime] = {}
"""When the reader of this process last measured what waits (`look`, at most every `WAITING_EVERY_S`)."""
_RENEW_TURN: dict[str, bool] = {}
"""Whether the next build of this process goes by `_RENEWAL_RANK` (`_take`): every second one of those that do not come
first on either turn (`_FIRST`). A build that does leaves the turn as it is: otherwise such builds between the others
gave one side every contested build and the other none (Review 2 of #2864). Every other build passes the turn on by the
order it was taken in, never by what it is: a changed pull request that is also a renewal, taken in the order of the
changes, must not keep the turn there (Review 2 of #2918). Kept across the calls of `build_due`, since a call makes
only a build or two when each takes long (`PASS_S`)."""
SLOW_RENEW_S = 60
"""While the guard is `slow` the reader still gives one build in this many seconds to a renewal or to overdue facts
(`_take`): about 12 counted requests a minute of the fewer than `SLOW_BELOW` left until the window ends. Without it no
aged facts were read for the rest of the hour. Below `PAUSE_BELOW` points the guard holds every read, this one too."""
_SLOW_RENEWED: dict[str, datetime] = {}
"""When the reader of this process last took such a build while the guard was slow."""


def reset() -> None:
    """Forget the settled answers, what this process measured waiting, whose turn it is and what the builds asked
    and cost (`SETTLED`, `standing.STANDING`, `unchanged.UNCHANGED`, `readied.DRAFTS`, `buildhours.BUILDS`, `_SEEN`,
    `_DUE_SEEN`, `_AGED_SEEN`, `_REPO_MEASURED`, `_LOOKED`, `_RENEW_TURN`, `_SLOW_RENEWED`, `SHAPES`, `_IN_LANE`): the
    state a process starts with, for a test."""
    with _SETTLED_LOCK:
        SETTLED.clear()
    standing.STANDING.clear()
    unchanged.UNCHANGED.clear()
    readied.DRAFTS.clear()
    buildhours.BUILDS.clear()
    _SEEN.clear()
    _DUE_SEEN.clear()
    _AGED_SEEN.clear()
    _REPO_MEASURED.clear()
    _LOOKED.clear()
    _RENEW_TURN.clear()
    _SLOW_RENEWED.clear()
    SHAPES.clear()
    _IN_LANE.clear()


def look(connection: Connection, now: datetime, repos: Collection[UUID]) -> Waiting | None:
    """Measure what waits for a build after a change (`waiting`), at most every `WAITING_EVERY_S`: the gauges of
    `agent_hub.pulls.metrics.FACTS` and, for heads whose change waits longer than `LATE_S` or whose facts are older than
    `BOUND_S`, an error that names them;
    None when it is not time yet."""
    last = _LOOKED.get("at")
    if last is not None and (now - last).total_seconds() < WAITING_EVERY_S:
        return None
    _LOOKED["at"] = now
    found = waiting(connection, now, repos)
    pull_metrics.FACTS.waiting(found.count, found.oldest_s, failing=found.failing)
    if found.late:
        LOG.error(
            "pulls.facts late: %d open heads wait for their facts, the oldest %.0f s (more than %d s): %s",
            found.count,
            found.oldest_s,
            LATE_S,
            ", ".join(f"{repo}#{number} {seconds:.0f} s" for repo, number, seconds in found.late),
        )
    return found


def watch(context: Any, repos: Collection[UUID]) -> Waiting | None:
    """`look` in a transaction of its own: at the start of every pass of the reader (`build_due` with `urgent`) and
    also in a pass the guard holds, which builds nothing (`agent_hub.pulls.reader`), so the gauges stay current and a
    wait the hold causes is logged as late too (Review 2 of #2576). Before `WAITING_EVERY_S` passed it opens no
    transaction at all (hint of Review 2 of #2617)."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    last = _LOOKED.get("at")
    if last is not None and (context.clock() - last).total_seconds() < WAITING_EVERY_S:
        return None
    with transaction(context.pool) as connection:
        return look(connection, context.clock(), repos)


PASS_S = 30.0
"""The longest one call of `build_due` starts new builds, in seconds of the process's monotonic clock; a build that
started before it ends and is kept. The reader's own reads of a pass - the reconciliation and the queued reads - and
its second call thus wait at most this long plus one build (hint of Review 1 of #2576: up to 24 builds before them)."""
_monotonic = time.monotonic
"""The clock of `PASS_S` (a test replaces it)."""


def at_once(app: Any, *, held_back: bool) -> int:
    """How many builds read at once (`build_due`): one while the guard is slow, and one with a client whose requests do
    not run beside each other - the client of the one App of DFX Agent sends each request synchronously on the
    reader's loop by design (`agent_hub.dfx_app.reader_app`, `concurrent_reads` false), so four builders would only
    take turns there (Review 2 of #2576); `CONCURRENT` otherwise."""
    if held_back or getattr(app, "concurrent_reads", True) is not True:
        return 1
    return CONCURRENT


@dataclass
class _Pass:
    """The builds of one call of `build_due`: the pull requests taken (`taken`), the ones kept, the ones found finished,
    the first failure that ends the builds (a hold of the budget or any failure that is not a build's own), whether a
    take found nothing due (`drained`, so no other builder asks again), the builds in flight with their most, and the
    monotonic time the call started."""

    taken: set[tuple[UUID, int]] = field(default_factory=set)
    kept: int = 0
    finished: list[tuple[UUID, int]] = field(default_factory=list)
    stop: BaseException | None = None
    drained: bool = False
    flying: int = 0
    most: int = 0
    began: float = 0.0
    renewed: int = 0
    """Those of `kept` whose inputs did not change, so no build ran (`_renew`)."""
    missing: list[tuple[UUID, int]] = field(default_factory=list)
    """The pull requests whose build failed, kept facts nothing can be decided on (`_unread`) or met a failure that
    passes (`PASSING`): built once more (`agent_hub.pulls.told.again`), since no event would do it."""
    uncomputed: set[tuple[UUID, int]] = field(default_factory=set)
    """Those of `missing` whose merge state GitHub still computes (`MERGEABLE_UNREAD`): GitHub sends no event when it
    has computed it, so they are built again at a steady pace (`told.again` with `steady`, `told.STEADY_S`)."""
    renewals: bool = True
    """Whether renewals take their turns (`_RENEW_TURN`): in the reader's builds, while the guard is slow, only one
    every `SLOW_RENEW_S`; the job `pulls.ready` always renews."""
    undecided: Exception | None = None
    """The first failure of a decision after a build (`_decide`): it ends no build and is raised at the end of the
    call."""

    def going(self, limit: int) -> bool:
        """Whether a builder takes another pull request: no failure ended the call, something may still be due, fewer
        than `limit` were taken and `PASS_S` has not passed."""
        return self.stop is None and not self.drained and len(self.taken) < limit and _monotonic() - self.began < PASS_S


async def build_due(context: Any, app: GitHubApp, org_of: Mapping[UUID, UUID], *, urgent: bool = False) -> int:
    """Build the facts of the due pull requests (module docstring, "Due"): at most `PER_PASS` (`urgent`: only the
    changes, ranks up to `URGENT_RANK`, at most `URGENT_PER_PASS`), `at_once` at a time, new ones for at most
    `PASS_S`. Each build takes the next due pull request when it starts (`due` with `skip`, by `_RANK`), so a change
    written while the others build - a push, a check, a review record - is the next build, never behind a rebuild of
    facts that merely aged, except a renewal on its turn (`_RENEW_TURN`). Each is kept in its own
    transaction at the time it was taken. While the reader's guard is `slow` one build reads at a time and only changes
    are built, but for one renewal every `SLOW_RENEW_S`. A failure of the budget (`rules.read.HOLDING`) ends the builds
    of the pass - the builds in flight end and are kept, no other starts - and is raised to the reader; so does any
    failure outside a build, also of taking the next pull request, once every builder ended; any other failure of a
    pull request is kept as its `failure`. Only pull requests of the repositories of `org_of` are due (the reader's
    repositories in its organization's scope, ADR-1778): any other is neither built nor kept, and takes no place of the
    pass. The links of a pull request a build found finished are decided by the hub right after that build
    (`_follow`, `agent_hub.automerge.hubdecide`, ADR-695 section 10 point 9, ADR-3487), while the others still build; a
    decision that fails ends none of them and is raised at the end of the call (`_decide`).
    With `urgent` the call first measures what waits (`watch`). The number of builds kept."""
    if not org_of:
        return 0
    held_back = slow(app, context.clock())
    if urgent:
        watch(context, org_of.keys())

    state = _Pass(began=_monotonic(), renewals=not held_back)
    read = AppRead(app, context.clock, settled=SETTLED, stands=standing.STANDING)
    limit = URGENT_PER_PASS if urgent else PER_PASS
    changes = urgent or held_back
    readers = at_once(app, held_back=held_back)

    async def builder() -> None:
        while state.going(limit):
            try:
                job = _take(context, org_of, state, changes=changes)
                if job is None:
                    state.drained = True
                    return
                state.flying += 1
                state.most = max(state.most, state.flying)
                try:
                    with buildhours.measured(buildhours.READ, job.pull.trigger):
                        job = await _mirror(context, job)
                        if not _renew(context, state, job):
                            with one_build():
                                if not await _carry(context, read, state, job):
                                    await _build_one(
                                        context, read, org_of, state, job, records=review_columns.records()
                                    )
                finally:
                    state.flying -= 1
                _follow(context, state, job)
            except Exception as error:  # kept to end the other builds, raised once every builder ended
                state.stop = state.stop or error

    await asyncio.gather(*(builder() for _ in range(readers)))
    if state.kept:
        LOG.info(
            "pulls.facts built=%d renewed=%d urgent=%s slow=%s at_once=%d requests=%d settled=%d held=%d seconds=%.1f",
            state.kept,
            state.renewed,
            urgent,
            held_back,
            state.most,
            read.asked,
            read.settled,
            read.held,
            _monotonic() - state.began,
        )
    return _ended(state)


REPEATS = frozenset({buildhours.RETRY, buildhours.ASKED})
"""The words of `Due.trigger` for a build that only repeats the last one, which failed or left facts missing."""


def _step(job: _Job, *, repaired: bool) -> None:
    """The pull request noted for the coordinator's step of the tasks that drive it, right after the facts of its change
    were kept and decided: the job `coordinator.step` takes it, no build waits for it, and the sweep comes only once a
    minute (`agent_hub.coordinator.noted`, ADR-3487). `repaired`: the build repeated one that left them missing and has
    them now; the change itself is no news any more then (`Due.changed`), but the step after the first build did not
    know its facts. The guard of open pull requests waits for the facts of every pull request, whatever the mode of its
    task (`agent_hub.openpulls.noted`)."""
    if not (job.pull.changed or repaired):
        return
    key = (job.pull.repo_id, job.pull.number)
    if job.pull.coordinated:
        noted.note_pull(key)
    guard_noted.note_pulls([key])


def _note_uncomputed(state: _Pass, key: tuple[UUID, int], built: Built | None) -> None:
    """A build whose facts say that GitHub still computes the merge state (`MERGEABLE_UNREAD`) asks for steady builds
    (`_Pass.uncomputed`, `_missed`)."""
    if built is not None and built.facts.get(MERGEABLE_UNREAD) is True:
        state.uncomputed.add(key)


def _missed(state: _Pass, key: tuple[UUID, int]) -> bool:
    """Whether the build left facts missing, which are then asked for once more (`agent_hub.pulls.told.again`), at a
    steady pace while GitHub still computes the merge state (`_Pass.uncomputed`)."""
    if key not in state.missing:
        return False
    state.missing.remove(key)
    steady = key in state.uncomputed
    state.uncomputed.discard(key)
    again(key, steady=steady)
    return True


def _decide(context: Any, state: _Pass, job: _Job, **how: bool) -> None:
    """The hub's decision of the pull request right after its build (`hubdecide.decide_finished` with `how`). One that
    fails is logged and costs neither the coordinator's step nor another build; the call raises the first such failure
    once every builder ended (`_ended`)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - it imports the store, which imports this module

    pull = job.pull
    try:
        hubdecide.decide_finished(context.pool, context.clock, pulls=[(pull.repo_id, pull.number)], **how)
    except Exception as error:  # whatever fails, the other pull requests are built and decided
        LOG.exception("pulls.facts decision of %s#%d failed", pull.full_name, pull.number)
        state.undecided = state.undecided or error


def _reason(context: Any, state: _Pass, job: _Job, *, passed: bool, repaired: bool, patient: bool = False) -> None:
    """Name why the links of a pull request the decision did not take still wait (`hubdecide.name_waits`), only after
    news: a change, the first build, or facts that were missing and are there now (`repaired`, as `_step`). A renewed
    or an aged build says what the one before said, so it costs no statement here. `passed`: the decision just read
    the pull request. A failure is kept as in `_decide`."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - it imports the store, which imports this module

    pull = job.pull
    if not (pull.changed or pull.unbuilt or repaired):
        return
    try:
        key = (pull.repo_id, pull.number)
        hubdecide.name_waits(context.pool, context.clock, [key], patient=patient, passed=passed)
    except Exception as error:  # whatever fails, the other pull requests are built and decided
        LOG.exception("pulls.facts reason of %s#%d failed", pull.full_name, pull.number)
        state.undecided = state.undecided or error


def _ended(state: _Pass) -> int:
    """The number of builds kept, once every builder ended; the failure that ended the builds is raised, else the first
    one of a decision, so the job shows it."""
    failure = state.stop or state.undecided
    if failure is not None:
        raise failure
    return state.kept


def _follow(context: Any, state: _Pass, job: _Job) -> None:
    """What follows one build of the reader at once (`build_due`): facts that are missing are asked for once more
    (`_missed`), a finished pull request is decided, not at a device's next report (`_decide`), the links of any other
    changed one name why they wait (`_reason`), and the coordinator's job is told to take its step (`_step`). All of it
    asks the hub's own database alone. The decision and the name wait for no lock here (`hubdecide._decide_one`,
    `hubdecide._name_one`), and the step runs in a job of its own, so the builds of the call never wait for the global
    audit lock it takes."""
    key = (job.pull.repo_id, job.pull.number)
    missed = _missed(state, key)
    repaired = not missed and job.pull.trigger in REPEATS
    finished = key in state.finished
    if finished:
        state.finished.remove(key)
        _decide(context, state, job)
    _reason(context, state, job, passed=finished, repaired=repaired)
    _step(job, repaired=repaired)


@dataclass(frozen=True)
class _Job:
    """One pull request a build took (`_take`), with what its build needs beside it, and the time it was taken."""

    pull: Due
    org_id: UUID
    fell_back: bool
    visual: tuple[Any, ...]
    at: datetime
    held: heldchecks.Head | mirrored.Mirrored | None = None
    """The pull request as the deliveries hold it (`_mirror`), or the checks of a draft's head from the hub's own rows,
    where they are current (`heldchecks.head_of`)."""
    tips: standing.Tips = field(default_factory=dict)
    """The proven tips of the repository's branches (`standing.tips`)."""
    gated: tuple[str, ...] = ()
    """The bases whose releases wait for their release gate by the organization's setting (`mergerules.gated`)."""
    repairing: tuple[str, ...] = ()
    """The bases whose rule asks for the repair of an ignored test run (`mergerules.repairing`, `ignores`)."""
    noticing: tuple[str, ...] = ()
    """The bases whose rule has the hub judge the database change notice (`mergerules.noticing`,
    `database_notice.judge`); none: the hub judges no notice of the repository."""
    verified_rows: bool = False
    """Whether the repository owes the verified verdict on its rows by the setting (`mergerules.verified_rows`)."""
    since: datetime | None = None
    """Since when the change of the pull request waits for its facts (`_since`); None for a build of facts that merely
    aged or failed, whose lag is not measured (`_lagged`)."""


_IN_LANE: set[tuple[UUID, int]] = set()
"""The pull requests the job `pulls.ready` builds right now (`build_told`): the reader takes another one meanwhile. The
job itself builds also one the reader is at: that build may have begun before the change."""


def _take(context: Any, org_of: Mapping[UUID, UUID], state: _Pass, *, changes: bool) -> _Job | None:
    """The next due pull request of the pass (`due` with `skip`, the first by `_RANK`; `changes`: only a change;
    by `_RENEWAL_RANK` on a renewal's turn with `state.renewals`, without them once every `SLOW_RENEW_S`), taken for its
    build, with whether one of its tasks fell back (ADR-1882 amendment of 2026-12-23) and the visual review records of
    its head (ADR-1525, while `visual_carry.on`), in one transaction; None when nothing is due. Never one the job
    `pulls.ready` builds right now (`_IN_LANE`)."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    now = context.clock()
    if state.renewals:
        renew = _RENEW_TURN.get("next", False)
    else:
        last = _SLOW_RENEWED.get("at")
        renew = last is None or (now - last).total_seconds() >= SLOW_RENEW_S
    with transaction(context.pool) as connection:
        found = due(
            connection,
            now,
            1,
            prepared=basemerge.enabled(context.config.features),
            repos=org_of.keys(),
            urgent=changes,
            skip=state.taken | set(_IN_LANE.copy()),
            renew=renew,
        )
        if not found:
            return None
        if not found[0].first:  # a build that comes first on either turn uses up none
            if state.renewals:
                _RENEW_TURN["next"] = not renew
            elif renew:
                _SLOW_RENEWED["at"] = now
        state.taken.add((found[0].repo_id, found[0].number))
        return _job_of(connection, context, org_of, found[0], now)


def _job_of(connection: Connection, context: Any, org_of: Mapping[UUID, UUID], pull: Due, now: datetime) -> _Job | None:
    """The build of the due pull request `pull` with what it needs beside it (`_take`)."""
    from agent_hub.agents import review2_fallback  # noqa: PLC0415 - the agents package imports the models area

    key = (pull.repo_id, pull.number)
    fell_back = key in review2_fallback.for_pulls(connection, [key])
    visual = (
        record_store.visual_of_heads(connection, [key]).get(key, ()) if visual_carry.on(context.config.features) else ()
    )
    org_id = org_of.get(pull.repo_id)
    if org_id is None:  # cannot happen with `repos` above; never a KeyError that ends the reader's pass
        return None
    switches = context.config.features
    mirrored = switches is not None and mirror_checks.enabled_in(switches)
    held = heldchecks.head_of(connection, pull.repo_id, pull.number, now, enabled=mirrored)
    tips = standing.tips(connection, pull.repo_id, now)
    gated = mergerules.gated(connection, org_id, pull.full_name) if merge_inputs.enabled(switches) else ()
    repairing = mergerules.repairing(connection, org_id, pull.full_name)
    noticing = mergerules.noticing(connection, org_id, pull.full_name)
    verified = mergerules.verified_rows(connection, org_id, pull.full_name)
    return _Job(
        pull, org_id, fell_back, tuple(visual), now, held, tips, gated, repairing, noticing, verified, _since(pull, now)
    )


def _since(pull: Due, now: datetime) -> datetime | None:
    """Since when the change of the taken pull request `pull` waits for its facts, as `waiting` counts it: since the
    change, but for a pull request without any build not before this process first found it so (`_SEEN`), and for one
    with facts not before it became due (`_DUE_SEEN`); where no measurement found it yet, not before the last
    measurement of its repository (`_REPO_MEASURED`), or `WAITING_EVERY_S` ago after a start of the process. None for
    facts that merely aged or a build that failed since the change (`Due.changed`)."""
    if not pull.changed or pull.changed_at is None:
        return None
    key = (pull.repo_id, pull.number)
    seen = (_SEEN if pull.unbuilt else _DUE_SEEN).get(key)
    if seen is None:
        seen = _REPO_MEASURED.get(pull.repo_id, now - timedelta(seconds=WAITING_EVERY_S))
    return max(pull.changed_at, seen)


def _lagged(job: _Job, now: datetime) -> None:
    """Count the lag of facts just kept for a change (`_Job.since`) in the gauges of `pull_metrics.FACTS`, and name it
    in an error when it is longer than `LATE_S`: measured when the facts are kept, not when their build was taken
    (Review 2 of #2617), so the time of the build counts as well. Facts that were not built count nothing."""
    if job.since is None:
        return
    lag = max(0.0, (now - job.since).total_seconds())
    pull_metrics.FACTS.taken(lag, late=lag > LATE_S)
    if lag > LATE_S:
        LOG.error("pulls.facts late: %s#%d kept %.0f s after its change", job.pull.full_name, job.pull.number, lag)


PROJECTED_S = 2.0
"""The longest a build waits until the projector took the deliveries stored before it began, the one that named the
pull request among them; then GitHub is asked as before."""
PROJECTED_POLL_S = 0.05


def _unproven(job: _Job, proof: buildhours.Proof) -> _Job:
    """`job` as it was taken, without the pull request from the mirror; `proof` says whether the checks of a draft's
    head came from the hub's rows all the same (`heldchecks`)."""
    if job.held is not None:
        proof.mirror = buildhours.CHECKS
    return job


async def _mirror(context: Any, job: _Job) -> _Job:
    """`job` with the pull request as GitHub's deliveries hold it (`mirrored.load`), where they prove it: the switches
    of the mirror's checks are on and the hub compares its webhooks (`deliveryledger`)."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    switches, proof = context.config.features, buildhours.proof()
    on = switches is not None and mirror_checks.enabled_in(switches)
    hooks = ledger.current_hooks(context.config) if on else ()
    if not hooks:
        proof.nothing(buildhours.OFF)
        return _unproven(job, proof)
    began, through = _monotonic(), None
    while True:
        with transaction(context.pool) as connection:
            found = mirrored.load(
                context.pool, connection, job.pull.repo_id, job.pull.number, context.clock(), hooks=hooks,
                through=through, proof=proof,
            )  # fmt: skip
        if not isinstance(found, mirrored.Projecting):
            return _unproven(job, proof) if found is None else replace(job, held=found)
        if _monotonic() - began >= PROJECTED_S:
            return _unproven(job, proof)
        through = found.through if through is None else through
        await asyncio.sleep(PROJECTED_POLL_S)


def _unread(built: Built) -> bool:
    """Whether the build of a draft could not read who holds it (`draft_hold`, `ready_hold` `unavailable`): its facts
    are kept and fresh, but Ready is refused `facts_unavailable` on them (ADR-2939). Or whether GitHub still computes
    the merge state of one that is no draft (`MERGEABLE_UNREAD`): no merge is decided on its facts."""
    facts = built.facts
    if facts.get(MERGEABLE_UNREAD) is True:
        return True
    hold = facts.get(READY_HOLD)
    state = hold.get("state") if isinstance(hold, Mapping) else hold
    return facts.get("draft") is True and "unavailable" in (facts.get("draft_hold"), state)


def _noticing(job: _Job) -> dict[str, Any]:
    """The keyword `noticing` of `build` where the job's rule selects the notice (`_Job.noticing`), none otherwise: a
    callee of another form (a test's) is asked exactly as before the rule existed."""
    return {"noticing": job.noticing} if job.noticing else {}


def _inputs(context: Any, job: _Job) -> str:
    """What a build takes from the hub's own tables and switches, beside the pull request itself (`_build_one`)."""
    switches = context.config.features
    on = switches is not None and (switches.enabled(FINDING_CLASSES), merge_inputs.enabled(switches))
    pull = job.pull
    rules = (review_columns.records(), job.gated, job.repairing, job.noticing, job.verified_rows)
    return repr((job.fell_back, job.visual, pull.coordinated, pull.conflicted, on, *rules))


def _covers(
    read: AppRead, ask: Ask, job: _Job, base: str, merge: object, *, default: object = None
) -> dict[str, str] | None:
    """The branches with their tips a read of the build stands on, none for one that stands on another input of
    `unchanged`; None for a read nothing there answers for. `default` is the default branch of the repository, whose
    listing of the workflows a build may read beside the base's (`_left_out`)."""
    held, query = cast(mirrored.Mirrored, job.held), _query(dict(ask.params))
    path, root = ask.path, f"/repos/{held.repo}"
    if _ANNOTATIONS_RE.fullmatch(path) is not None:  # an empty list may still grow
        return {} if read.for_good(path) else None
    of_pull = (f"{root}/pulls/{held.number}", f"{root}/pulls/{held.number}/files", f"{root}/activity")
    of_repo = (root, f"{root}/rules/branches/{base}")
    if _defined(held, path, query):  # the definition or the workflows at the base's tip (`_definition`, `_heavy`)
        ref = dict(query)["ref"]
        names = {base, default} if _listing_ref(held, ask) is not None and isinstance(default, str) else {base}
        return {name: ref for name in sorted(names) if job.tips.get(name) == ref} or None
    if path in (*of_pull, *of_repo) or BLOBS in path or _fixed(path, query):
        return {}
    if _CONTENTS_RE.fullmatch(path) is not None:
        ref = dict(query).get("ref", "")
        return {ref: job.tips[ref]} if ref in job.tips else None
    if _stamped(held, path, query):
        return {}
    return None if held.answer(path, query, merge) is None else {}


def _defined(held: mirrored.Mirrored, path: str, query: heldchecks.Query) -> bool:
    """Whether a read is the definition of the checks at a SHA (`_definition_file`) in a repository whose light checks
    the platform runs, or the listing of the workflows at a SHA (`_base_workflows`) in any: it stands on the base only
    where that SHA is the base's proven tip (`_covers`), so a build that judged the definition or the listing of an
    older or newer commit than the proven one is not remembered, and one whose base moved since is built again
    (`unchanged.Seen.same` compares the tips). The listing of a default branch that is not the base stands on that
    branch in the same way, beside the base's own (`_seen`). The read of the tip itself (`_tip`) is no read a build
    stands on: it only names this SHA."""
    ref, root = dict(query).get("ref"), f"/repos/{held.repo}/contents/"
    return (
        (
            path == f"{root}{WORKFLOWS_DIR.rstrip('/')}"
            or (platform_light.platform_runs(held.repo) and path == f"{root}{gate.PATH}")
        )
        and len(query) == 1
        and ref is not None
        and _SHA_IN.fullmatch(ref) is not None
    )


def _listing_ref(held: mirrored.Mirrored, ask: Ask) -> str | None:
    """The SHA whose workflows a read lists (`_base_workflows`), None for any other read."""
    query = _query(dict(ask.params))
    if not ask.path.endswith(f"/{WORKFLOWS_DIR.rstrip('/')}") or not _defined(held, ask.path, query):
        return None
    return dict(query)["ref"]


STATUS_PAGES = frozenset((("page", str(number)), ("per_page", str(PAGE))) for number in range(1, CHECK_PAGES + 1))
"""The queries of the pages of the head's statuses the aggregate reads (`_newest_own`)."""


def _run_page(query: heldchecks.Query) -> str | None:
    """The name whose check runs `query` asks a page of as `_own_runs` does for a check or the aggregate, None for
    another query."""
    asked = dict(query)
    name = asked.pop("check_name", None)
    if asked.pop("filter", None) != "all" or not _reported(name):
        return None
    return name if tuple(sorted(asked.items())) in STATUS_PAGES else None


def _stamped(held: mirrored.Mirrored, path: str, query: heldchecks.Query) -> bool:
    """Whether a read is a page of the aggregate's list of the head's statuses (`_newest_own`) and the mirror proves
    every status of the head with its creator (`heldchecks.Head.flows`): then GitHub's answer the build read stays the
    same while the mirror's digest of those statuses does (`mirrored.checks_digest`, part of `Seen.digest`). GitHub
    never changes a status: a new state, description or creator is a new status with a new ID, which changes that
    digest, so a new or foreign status or a new stamp builds again. The build itself read the list at GitHub, with the
    descriptions the mirror does not keep: the mirror never stands for a creator or a description, it only shows that
    nothing was added. And the list the build judged agrees with that very mirror: the build answered the head's
    combined status from the mirror (else that read is covered by nothing and the build is not remembered), and it
    counted the list only where its newest status of the context is the one the mirror shows (`_agrees`); where they
    disagree the build noted `DISAGREED` and is never remembered (finding 1 of Review 2 of #3884). The base's
    definition stands on the base's proven tip (`_defined`).

    The same holds for a page of the list of the check runs of the aggregate's name, or of a check's (`_own_runs`),
    where the mirror names the App of every run of that name: a new run, and one that starts or ends, changes the
    digest. The controller names the digest of the definition anew only on a run that has not ended, which passes no
    head."""
    head, commit = held.head, f"/repos/{held.repo}/commits/{held.sha}"
    if head is None or not head.flows or head.sha != held.sha:
        return False
    if path == f"{commit}/check-runs" and (name := _run_page(query)) is not None:
        return all(run.app_id is not None for run in head.checks.runs if run.name == name)
    return (
        path == f"{commit}/statuses"
        and query in STATUS_PAGES
        and all(item.creator_login is not None for item in head.checks.statuses)
    )


def _seen(
    context: Any, read: AppRead, job: _Job, built: Built, asks: Collection[Ask], *, finished: bool, used: Used
) -> unchanged.Seen | None:
    """What the finished build was built from (`unchanged`), None where that module's docstring does not let a later
    due time rely on it."""
    held, base, path = job.held, built.base_ref, f"/repos/{job.pull.full_name}/pulls/{job.pull.number}"
    asked_at, pull = read.asked_at(path), _obj(read.known(path))
    changed, mergeable, tip = _time(pull.get("updated_at")), pull.get("mergeable"), job.tips.get(base)
    if not isinstance(held, mirrored.Mirrored) or not held.whole or tip is None or asked_at is None:
        return None
    if changed is None or changed < held.as_of or built.head_sha != held.sha or pull.get("draft") is not held.draft:
        return None
    final = held.draft or pull.get("mergeable_state") in unchanged.FINAL
    # the base's listing is always read first: one at another commit that is the default branch's tip proves nothing
    listed = {_listing_ref(held, ask) for ask in asks} - {None}
    elsewhere = bool(listed) and tip not in listed
    if not isinstance(mergeable, bool) or not final or elsewhere or built.facts.get("head_at") == _ms(job.at):
        return None
    merge = pull.get("merge_commit_sha") if isinstance(pull.get("merge_commit_sha"), str) else None
    tips, default = {base: tip}, _obj(_obj(pull.get("base")).get("repo")).get("default_branch")
    for ask in asks:
        found = _covers(read, ask, job, base, merge, default=default)
        if found is None:
            return None
        tips.update(found)
    # every branch it read, the default branch with the trusted rules as well as the base
    # what stands now, not when the pull request was taken: an answer may have expired during the build (Review 2 of
    # #3748)
    merged, stood = unchanged.merged_of(held, merge), standing.STANDING.stood(held.repo, base, context.clock())
    proven = used.settled(held.repo, tips, asked_at) and used.current(stood)
    if (merge is not None and merged is None) or not stood or not proven:
        return None
    return unchanged.Seen(
        _inputs(context, job), held.digest, held.sha, merge, merged, mergeable, tuple(sorted(tips.items())), base,
        stood, built_at=job.at, whole_at=job.at, finished=finished,
    )  # fmt: skip


def _remember(
    context: Any, read: AppRead, job: _Job, built: Built | None, asks: Collection[Ask], *, finished: bool, used: Used
) -> None:
    """Remember what the kept build was built from, or that nothing is known of it (`unchanged`); `built` None for one
    that failed or in which a read did. One that judged ignored rows is never remembered: a task they name may close
    (`ignores`)."""
    seen = None
    if built is not None and not _unread(built) and not ignores.judged(built):
        seen = _seen(context, read, job, built, asks, finished=finished, used=used)
    unchanged.UNCHANGED.keep((job.pull.repo_id, job.pull.number), seen)
    drafted = None
    if built is not None and not _unread(built) and not ignores.judged(built):
        drafted = _drafted(context, read, job, built, used)
    readied.DRAFTS.keep((job.pull.repo_id, job.pull.number), drafted)


def _merge_of(pull: Mapping[str, Any]) -> str | None:
    """GitHub's merge commit of its answer, as `_check_facts` takes it."""
    found = pull.get("merge_commit_sha")
    return found if isinstance(found, str) and SHA_RE.fullmatch(found) else None


def _drafted(context: Any, read: AppRead, job: _Job, built: Built, used: Used) -> readied.Drafted | None:
    """What the build of a draft was built from, for its Ready (`readied`); None for one that is no draft, that rests on
    what a person may do in the repository (`Used.people`), whose base or default branch had no proven and settled tip
    when the build's answers about its files were asked, or while the answers about the repository and the rules of the
    base do not both stand as the build read them."""
    repo = job.pull.full_name
    path = f"/repos/{repo}/pulls/{job.pull.number}"
    pull, asked_at = _obj(read.known(path)), read.asked_at(path)
    if built.facts.get("draft") is not True or not pull or asked_at is None or used.people:
        return None
    default = _obj(_obj(pull.get("base")).get("repo")).get("default_branch")
    if not isinstance(default, str):
        default = _obj(read.known(f"/repos/{repo}")).get("default_branch")
    names = {built.base_ref, str(default)}
    tips = {name: job.tips[name] for name in sorted(names) if name in job.tips}
    if len(tips) != len(names) or not used.settled(repo, tips, asked_at):
        return None
    stood = standing.STANDING.stood(repo, built.base_ref, context.clock())  # what stands now (`_seen`)
    if not standing.whole(stood, repo, built.base_ref) or not used.current(stood):
        return None
    proven = tuple(tips.items())
    return readied.Drafted(
        _inputs(context, job), readied.digest(pull), built.base_ref, proven, stood, _merge_of(pull), built_at=job.at
    )


def _grounds(context: Any, job: _Job, drafted: readied.Drafted, now: datetime) -> bool:
    """Whether all the build of the draft stood on beside the pull request is the same at `now` (`readied.Drafted`)."""
    return (
        all(job.tips.get(branch) == tip for branch, tip in drafted.tips)
        and standing.STANDING.stood(job.pull.full_name, drafted.base, now) == drafted.stood
        and drafted.inputs == _inputs(context, job)
    )


def _renew(context: Any, state: _Pass, job: _Job) -> bool:
    """Keep the facts of a pull request whose build would read exactly what the last one read, without a request and
    with the time they are proven for (`unchanged`); False when it must be built, also once the rule of the base merge
    reaches a pull request it did not reach at the last build (`basestate.owed`): only a build reads that state."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper
    from agent_hub.merging import requests  # noqa: PLC0415 - the merging area imports auto-merge

    pull, key = job.pull, (job.pull.repo_id, job.pull.number)
    seen = unchanged.UNCHANGED.of(key)
    if seen is None or not isinstance(job.held, mirrored.Mirrored):
        return False
    if not seen.same(_inputs(context, job), job.held, job.tips, job.at):
        return False
    with transaction(context.pool) as connection:
        if merge_inputs.enabled(context.config.features) and basestate.owed(connection, *key):
            return False
        proven = unchanged.renew(
            connection, key, seen, job.at, pull.source_read_at, proven_at=job.held.proven_at, aged_s=REBUILD_S
        )
        if proven is None:
            return False
        waited = requests.facts_kept(connection, job.org_id, pull.full_name, pull.number)
    unchanged.UNCHANGED.renewed(key, seen, proven)
    readied.DRAFTS.renewed(key, seen.built_at, proven)  # a Ready after it still finds these facts
    _renewed(state, job, context.clock(), waited=waited, finished=seen.finished)
    return True


def _decide_again(key: tuple[UUID, int]) -> None:
    """After the commit of the facts of `key`, kept or failed: the job `evaluation.decide` decides it at once, so the
    page shows what they say by this event and not by the job's interval (KONZEPT E-105). Memory only."""
    from agent_hub.evaluation import decide  # noqa: PLC0415 - the decision imports this module

    decide.again(*key)


def _kept_after(job: _Job, now: datetime, *, kept: bool) -> None:
    """After the commit of the facts of `job`, kept or failed, at the reader's time `now` read after that commit:
    decide it again (`_decide_again`) and, where facts were kept (`kept`), count their lag (`_lagged`). Never before
    the commit, so a transaction that rolls back counts nothing (Review 2 of #5132)."""
    _decide_again((job.pull.repo_id, job.pull.number))
    if kept:
        _lagged(job, now)


def _renewed(state: _Pass, job: _Job, now: datetime, *, waited: bool, finished: bool) -> None:
    """Count the facts kept without a build, committed before `now` (`_renew`, `_carry`): a change they keep counts its
    lag like a build's (`_kept_after`; Review 2 of #5132); `waited`: a live merge request waited for them."""
    from agent_hub.merging import requests  # noqa: PLC0415 - the merging area imports auto-merge

    key = (job.pull.repo_id, job.pull.number)
    if waited:
        wake(requests.EXECUTE_JOB)
    _kept_after(job, now, kept=True)
    state.kept += 1
    state.renewed += 1
    buildhours.ended(buildhours.RENEWED)
    if finished:
        state.finished.append(key)


async def _alone(read: AppRead, repo: str, number: int, shas: Iterable[str | None]) -> bool:
    """Whether none of the merge commits `shas` has a check, a status or a workflow run of its own."""
    for sha in shas:
        if sha is None:
            continue
        if await check_lists(read, repo, sha) != ([], []) or await workflow_runs(read, repo, sha, number):
            return False
    return True


async def _ready_answer(read: AppRead, job: _Job, drafted: readied.Drafted) -> tuple[bool, str | None] | None:
    """Whether GitHub merges the head now that it is out of draft (`_mergeable`), with its merge commit; None where its
    answer says anything else than the build of the draft read (`readied`), or not yet whether it can merge."""
    repo, number = job.pull.full_name, job.pull.number
    path = f"/repos/{repo}/pulls/{number}"
    pull = await computed(read, path, _obj(await read.again(path)))
    if pull.get("draft") is not False or uncomputed(pull) or readied.digest(pull) != drafted.pull:
        return None
    merge = _merge_of(pull)
    if not await _alone(read, repo, number, dict.fromkeys((drafted.merge, merge))):  # also of the same one: a new check
        return None
    unstable = pull.get("mergeable_state") == "unstable"
    lists = await check_lists(read, repo, str(_obj(pull.get("head")).get("sha"))) if unstable else None
    tip = dict(drafted.tips).get(drafted.base)  # the proven tip the build of the draft stood on (`_grounds`)
    return _mergeable(pull, lists, await _heavy(read, repo, tip, pull, lists) if unstable else frozenset()), merge


def _doubtful(connection: Connection, job: _Job, drafted: readied.Drafted) -> bool:
    """`mirrored.doubtful` of the facts of a draft; the build that follows then asks GitHub for the checks of the head,
    also where the mirror was loaded before the ledger found the loss (`Mirrored.doubt`)."""
    lost = mirrored.doubtful(connection, job.pull.repo_id, job.pull.number, drafted.built_at)
    if lost and isinstance(job.held, mirrored.Mirrored):
        job.held.doubt()
    return lost


async def _carry(context: Any, read: AppRead, state: _Pass, job: _Job) -> bool:
    """Keep the facts of a draft after its Ready, with one read of the pull request and of its merge commits' checks in
    place of a build (`readied`); False when it must be built, as after a lost delivery of the head's checks: only a
    build asks GitHub for them (`_doubtful`)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - it imports the store, which imports this module
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper
    from agent_hub.merging import requests  # noqa: PLC0415 - the merging area imports auto-merge

    pull, key = job.pull, (job.pull.repo_id, job.pull.number)
    times, drafted = TOLD.readied_of(key), readied.DRAFTS.of(key)
    if times is None or drafted is None or not _grounds(context, job, drafted, job.at):
        return False
    aged = job.at - timedelta(seconds=REBUILD_S)
    with transaction(context.pool) as connection:
        lost = _doubtful(connection, job, drafted)
        kept = None if lost else readied.kept(connection, key, times, drafted, aged)
    unread = (LIGHT_UNREAD, MIGRATIONS_UNREAD, MERGEABLE_UNREAD, CHANGES_UNREAD)
    apart = (GITHUB_MERGE, FORK_APPROVAL, release_hold.KEY)
    if kept is None or not readied.carriable(kept, unread, apart):
        return False
    holding, known = HELD.set(job.held), TIPS.set(job.tips)
    try:
        found = await _ready_answer(read, job, drafted)
    except GitHubAppError as error:
        _swallow(error)
        return False
    finally:
        TIPS.reset(known)
        HELD.reset(holding)
    if found is None:
        return False
    facts = readied.readied(kept, mergeable=found[0])
    with transaction(context.pool) as connection:
        # the grounds once more, at the time of now: a rule may have changed or its answer or the facts may have grown
        # too old while GitHub was asked (Review 2 of #3676 and of #3700), and the ledger may have found a loss
        now = context.clock()
        aged = now - timedelta(seconds=REBUILD_S)
        lost = _doubtful(connection, job, drafted)
        if (
            lost
            or not _grounds(context, job, drafted, now)
            or not readied.carry(connection, key, times, drafted, aged=aged, facts=facts, merge=found[1])
        ):
            return False
        waited = requests.facts_kept(connection, job.org_id, pull.full_name, pull.number)
    unchanged.UNCHANGED.keep(key, None)
    readied.DRAFTS.keep(key, None)
    built = Built("", drafted.base, facts, Checked(read=True))
    finished = hubdecide.finished_of(built, records=review_columns.records())
    _renewed(state, job, context.clock(), waited=waited, finished=finished)
    return True


def _proven_at(job: _Job, used: Used) -> datetime:
    """Until when the facts of the build prove that a workflow of the head has no run (`prflow.plan.Assessment`), by
    the source that gave the build the list of the head's workflow runs (`Used.runs_mirrored`). Where the mirror did,
    no lost delivery hides before `Mirrored.proven_at`, however long the ledger's walk took. Else GitHub itself was
    asked, after the build was taken: that the ledger proves the list (`heldchecks.Head.flows`) does not say that the
    mirror could give it. The runs of the merge commit do not count: a start runs on the head. A build that read no
    list names no workflow without a run, so its time proves nothing."""
    if used.runs_mirrored and isinstance(job.held, mirrored.Mirrored):
        return min(job.held.proven_at, job.at)
    return job.at


def _keep(connection: Connection, job: _Job, built: Built | None, failure: str | None, used: Used) -> bool:
    """`keep` for a build that ended, and how it ended for the count of the builds (`buildhours`)."""
    proven = _proven_at(job, used)
    done = keep(connection, job.org_id, job.pull, job.at, built=built, failure=failure, proven_at=proven)
    outcome = buildhours.KEPT if built is not None else buildhours.FAILED
    if failure == "moved":
        outcome = buildhours.MOVED
    buildhours.ended(outcome if done else buildhours.SUPERSEDED)
    return done


@contextlib.contextmanager
def _noting(job: _Job) -> Iterator[tuple[dict[Ask, None], list[str], Used]]:
    """The context of one build: what it may take from the deliveries and the proven tips of `job`, and what is noted of
    it: its reads, their failures and the shared answers it used."""
    asks: dict[Ask, None] = {}
    faults: list[str] = []
    used = Used()
    noted, heard, using = ASKS.set(asks), FAULTS.set(faults), USED.set(used)
    holding, known = HELD.set(job.held), TIPS.set(job.tips)
    try:
        yield asks, faults, used
    finally:
        TIPS.reset(known)
        HELD.reset(holding)
        USED.reset(using)
        FAULTS.reset(heard)
        ASKS.reset(noted)


def _wake_merges(*, waited: bool) -> None:
    """Begin the merge executor's next pass for facts just kept: a live merge request waited for them (`waited`), or one
    waits for the place they may have freed (`merging.basetake.holds`)."""
    from agent_hub.merging import basewait  # noqa: PLC0415 - the merging area imports auto-merge

    if waited:
        wake(basewait.EXECUTE_JOB)
    else:
        basewait.moved()


LINK_STATES_JOB = "contexts.link_states"
"""The job that stores what the rows of linked pull requests show (`agent_hub.contexts.linkstates.JOB`; that area
imports auto-merge)."""


def _wake_link_states(built: Built | None) -> None:
    """Wake `LINK_STATES_JOB` for the kept facts of a pull request from a fork: the row of its link then says that the
    hub starts no checks for it (`PR-LINK-FORK`)."""
    if built is not None and built.facts.get("fork") is True:
        wake(LINK_STATES_JOB)


async def _build_one(context: Any, read: AppRead, org_of: Mapping[UUID, UUID], state: _Pass, job: _Job, *,
                     records: bool) -> None:  # fmt: skip
    """Build, keep and count the facts of one taken pull request (`build_due`). Facts during whose build a delivery said
    a change of a repository or of a rule (`Used.changed`) are not kept: the build failed `outdated`, so nothing is
    decided on it, and the pull request is built once more like after every other failure (`_missed`)."""
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - it imports the store, which imports this module
    from agent_hub.automerge.store import PROTECTED_PATHS  # noqa: PLC0415 - the store imports the decision's modules
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper
    from agent_hub.merging import requests  # noqa: PLC0415 - the merging area imports auto-merge

    pull = job.pull
    switches = context.config.features
    classes = switches is not None and switches.enabled(FINDING_CLASSES)  # ADR-2294; no switches (a test's): off
    planned = switches is not None and switches.enabled(HUB_PR_ORCHESTRATION)  # the planner decides on every one
    built: Built | None = None
    failure: str | None = None
    with _noting(job) as (asks, faults, used):
        try:
            built = await build(
                read,
                pull.full_name,
                pull.number,
                protected=PROTECTED_PATHS,
                now=job.at,
                triage=pull.coordinated or planned,
                fell_back=job.fell_back,
                **_named(classes=classes, verified_rows=job.verified_rows),
                **_noticing(job),
            )
            built = await ignores.with_ignores(
                context, read, pull.full_name, pull.number, built, org_id=job.org_id, repo_id=pull.repo_id, now=job.at,
                repairing=job.repairing,
            )  # fmt: skip
            if pull.conflicted:  # ADR-1469: the files of both sides, only while the switch is on (`due`)
                built = await basemerge.with_overlap(read, pull.full_name, built)
            # ADR-1688: the inputs of the merge assessment, only while the executor is on
            if merge_inputs.enabled(switches):
                built = await merge_inputs.with_inputs(read, pull.full_name, built, gated=job.gated)
                # what the base changed since the head last contained it (ADR-1660 section 4)
                built = await basestate.with_state(context, read, pull, built)
            # the carry by the records (`visual_carry`): unchanged, and no read, without a visual record of the head
            built = await visual_carry.with_carry(read, pull.full_name, pull.number, built, job.visual)
        except GitHubAppError as error:
            if is_holding(error):
                raise
            failure = error.code
        except Unbuilt as error:
            failure = error.code
        except Moved:
            failure = "moved"
    if built is not None and asks:
        # the build's own read of it, never a request: a failure here would lose the finished build
        learn(pull.full_name, pull.number, _obj(read.known(f"/repos/{pull.full_name}/pulls/{pull.number}")), asks)
    with transaction(context.pool) as connection:
        if built is not None and used.changed():
            built, failure = None, "outdated"
        if not _keep(connection, job, built, failure, used):
            return  # a build of a newer state was kept meanwhile
        waited = requests.facts_kept(connection, job.org_id, pull.full_name, pull.number)
    _kept_after(job, context.clock(), kept=built is not None)
    finished = built is not None and hubdecide.finished_of(built, records=records)
    unsure = bool(faults) or (built is not None and basestate.unread(built.facts))
    # the hub's own base merge is proven before the head is decided (`takenin`)
    unsure = not await takenin.prove(context, read.app, job.org_id, pull, built) or unsure
    _remember(context, read, job, None if unsure else built, asks, finished=finished, used=used)
    if built is None or _unread(built) or not PASSING.isdisjoint(faults):
        state.missing.append((pull.repo_id, pull.number))
        _note_uncomputed(state, (pull.repo_id, pull.number), built)
    _wake_merges(waited=waited)
    _wake_link_states(built)
    state.kept += 1
    if finished:
        state.finished.append((pull.repo_id, pull.number))


OVERDUE_PER_CALL = 2
"""The most overdue facts (`_OVERDUE`) one call of `build_told` builds, and only while nothing a merge waits for is due:
the job passes every few seconds with `CONCURRENT` builders, so two of them stay free for the next event, and with the
reader's renewal turns, two builds a minute, it keeps `BOUND_S` for 80 open pull requests and more. Nothing bounds them
per minute: the facts of one are overdue again only `OVERDUE_S` after its build, so in that time each open pull request
is built once for its age, also when all of them are overdue at once after a pause. None while the budget is
`scarce`."""
TOLD_POLL_S = 0.1
"""How long an idle builder of `build_told` waits before it looks again whether an event named a pull request."""


@dataclass
class _Lane(_Pass):
    """The builds of one call of `build_told`: beside `_Pass`, the pull requests in flight (`now_at`), and for each one
    taken the number of the announcement its build knew of (`agent_hub.pulls.told`), 0 without one."""

    now_at: set[tuple[UUID, int]] = field(default_factory=set)
    knew: dict[tuple[UUID, int], int] = field(default_factory=dict)
    asked: set[tuple[UUID, int]] = field(default_factory=set)
    """The ones built once more because their facts stayed missing (`agent_hub.pulls.told`, `asked`)."""
    scarce: bool = False
    """Only live merge requests and reviewed pull requests without a failed check or a conflict are built (`_AWAITED`),
    also while their checks still run: the budget is below the job's reserve."""
    overdue: int = 0
    """The overdue facts taken (`OVERDUE_PER_CALL`)."""

    def skip(self, known: Mapping[tuple[UUID, int], int]) -> set[tuple[UUID, int]]:
        """The pull requests not to take: in flight, or built in this call and not announced again since."""
        return self.now_at | {key for key, number in self.knew.items() if known.get(key, 0) <= number}


def _take_told(context: Any, org_of: Mapping[UUID, UUID], state: _Lane) -> _Job | None:
    """The next pull request a merge waits for (`due` with `told`); None when there is none now, and then the
    announcements the statement saw are served: what they named is not due here. Before None, unless the budget is
    scarce, the oldest overdue facts of any open pull request (`OVERDUE_PER_CALL`)."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the reader's pool helper

    known, asked = TOLD.known(), TOLD.asked()
    skip = state.skip(known)
    now = context.clock()
    with transaction(context.pool) as connection:
        prepared = basemerge.enabled(context.config.features)
        found = due(
            connection,
            now,
            1,
            prepared=prepared,
            repos=org_of.keys(),
            skip=skip,
            renew=state.renewals,
            told=known.keys(),
            asked=asked.keys(),
            awaited=state.scarce,
        )
        if not found:
            for key, number in known.items():
                if key not in state.now_at:
                    TOLD.served(key, number)
            if state.scarce or state.overdue >= OVERDUE_PER_CALL:
                return None
            found = due(
                connection,
                now,
                1,
                prepared=prepared,
                repos=org_of.keys(),
                skip=skip | state.taken,
                renew=True,
                overdue=True,
            )
            if not found:
                return None
            state.overdue += 1
        key = (found[0].repo_id, found[0].number)
        state.taken.add(key)
        state.knew[key] = known.get(key, 0)
        if key in asked:
            state.asked.add(key)
        return _job_of(connection, context, org_of, found[0], now)


async def _next_told(context: Any, org_of: Mapping[UUID, UUID], state: _Lane, going: Callable[[], bool]) -> _Job | None:
    """`_take_told`, and while others still build again whenever an event named another pull request or a build asked
    for once more became due: neither waits for the end of a build of something else. `going` is asked before each
    take, also after a wait: the budget may have shrunk meanwhile."""
    while going():
        seen, due_then = TOLD.last, TOLD.asked().keys()
        job = _take_told(context, org_of, state)
        if job is not None:
            return job
        while TOLD.last == seen and TOLD.asked().keys() <= due_then:
            if not state.now_at:
                return None
            await asyncio.sleep(TOLD_POLL_S)
    return None


async def _warm(read: AppRead, job: _Job) -> None:
    """`warm` with what the hub's own rows answer of the pull request."""
    holding, tips = HELD.set(job.held), TIPS.set(job.tips)
    try:
        await warm(read, job.pull.full_name, job.pull.number)
    finally:
        TIPS.reset(tips)
        HELD.reset(holding)


async def build_told(context: Any, app: GitHubApp, org_of: Mapping[UUID, UUID], *, scarce: bool = False) -> int:
    """Build at once the facts a merge waits for (the job `pulls.ready`, ADR-2939): the due pull requests of the ranks
    up to `READY_RANK`, the ones an event named first (`agent_hub.pulls.told`), `CONCURRENT` beside each other - one
    while the guard is `slow` -, each after its reads were asked beside each other (`warm`), kept in a transaction of
    its own and decided at once (`hubdecide.decide_finished`). A pull request that changes again while it is built is
    built once more. `scarce` (the budget is below the job's reserve), and while the guard is `slow`: only live merge
    requests and reviewed pull requests without a failed check or a conflict, also while their checks still run
    (`_AWAITED`), their renewals included. No other job renews these in time then: the reader builds one at a time, the
    changes first, and renewed nothing while slow, so on 2026-12-27 the facts of finished pull requests passed
    `MAX_AGE_S` and every decision on them was `unknown`. While nothing of these is due and the budget is not scarce, up
    to `OVERDUE_PER_CALL` builds go to the oldest overdue facts of any open pull request (`BOUND_S`). Failures as in
    `build_due`. The number of builds kept."""
    if not org_of:
        return 0
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - it imports the store, which imports this module

    held_back = slow(app, context.clock())
    state = _Lane(began=_monotonic(), scarce=scarce or held_back)
    asked = 0

    async def one(job: _Job) -> None:
        nonlocal asked
        key = (job.pull.repo_id, job.pull.number)
        # one of its own: a pull request built again in this call must not meet the answers of the build before
        read = AppRead(app, context.clock, settled=SETTLED, stands=standing.STANDING)
        state.now_at.add(key)
        _IN_LANE.add(key)
        try:
            before = state.kept
            with buildhours.measured(buildhours.READY, job.pull.trigger):
                job = await _mirror(context, job)
                if not _renew(context, state, job):
                    with one_build():
                        if not await _carry(context, read, state, job):
                            await _warm(read, job)
                            await _build_one(context, read, org_of, state, job, records=review_columns.records())
            TOLD.served(key, state.knew[key])
            missed = _missed(state, key)
        finally:
            asked += read.asked
            state.now_at.discard(key)
            _IN_LANE.discard(key)
        if state.kept > before:
            if key in state.asked:
                wake(hubdecide.READY_JOB)  # a recorded Ready may have waited for these facts
            repaired = not missed and (key in state.asked or job.pull.trigger in REPEATS)
            _decide(context, state, job, patient=True)
            _reason(context, state, job, passed=True, repaired=repaired, patient=True)
            _step(job, repaired=repaired)

    async def builder(first: bool) -> None:
        def going() -> bool:
            # the budget may shrink during the call: then only the first builder goes on
            return state.going(PER_PASS) and (first or not slow(app, context.clock()))

        while going():
            try:
                job = await _next_told(context, org_of, state, going)
                if job is None:
                    return
                state.most = max(state.most, len(state.now_at) + 1)
                await one(job)
            except Exception as error:  # kept to end the other builds, raised once every builder ended
                state.stop = state.stop or error

    await asyncio.gather(*(builder(index == 0) for index in range(1 if held_back else CONCURRENT)))
    if state.kept:
        LOG.info(
            "pulls.ready built=%d renewed=%d at_once=%d requests=%d seconds=%.1f",
            state.kept, state.renewed, state.most, asked, _monotonic() - state.began,
        )  # fmt: skip
    return _ended(state)


# ---------------------------------------------------------------------------------------------- decided on


@dataclass(frozen=True)
class Kept:
    """The kept facts of a link's core pull request (`facts_of`): its head, the facts, whether the checks read in the
    build, and the check runs and statuses of the head and of the merge commit as `hub.core_check` keeps them
    (`(kind, name, status, conclusion)`)."""

    repo_id: UUID
    number: int
    head_sha: str
    facts: dict[str, Any]
    checks_read: bool
    checks: tuple[tuple[str, str, str, str | None], ...] = ()
    repo: str = ""
    """The core repository's full name, read with the facts (`kept_many`); empty where a caller builds `Kept` itself."""
    base: str = ""
    """The pull request's base branch, read with the facts (`kept_many`), likewise."""
    in_scope: bool = False
    """Whether the repository is in its organization's scope for the hub's merges: kept by the hub for the organization,
    listed and coordinated (the same scope `merging.requests` admits; the reader of ADR-1137 keeps the set), read with
    the facts (`kept_many`); False where a caller builds `Kept` itself."""
    built_at: datetime | None = None
    """When the hub built these facts (`hub.core_pull_facts.built_at`, read with them by `kept_many`): a new build is
    new facts, so a link waiting for the hand-over is decided anew (`agent_hub.automerge.store._settled`); None where a
    caller builds `Kept` itself."""
    reviews: tuple[Any, ...] | None = None
    """The review columns of the pull request (`review_columns.COLUMNS`, read with the facts by `kept_many`): with the
    switch `records_decide` they decide Review 1 and Review 2 (`facts_of`); None where a caller builds `Kept` itself."""


_KEPT_MANY = (
    "SELECT w.wg, w.epoch, w.tag, k.repo_id, k.number, k.pull_head, k.built_head, k.facts, k.checks_read, k.failure,"
    " k.built_at, k.source_read_at, k.changed_at, k.reader, k.read_error, k.read_failure, k.checks, k.repo_name,"
    " k.base, k.in_scope"
    " FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) w(wg, epoch, tag)"
    " JOIN LATERAL (SELECT ct.repo_id, ct.number, p.head_sha AS pull_head, f.head_sha AS built_head, "
    + holds.FACTS
    + ", f.checks_read, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error,"
    " r.read_failure AS read_failure, r.full_name AS repo_name, p.base,"
    " (r.unlisted_at IS NULL AND r.coordinated) AS in_scope,"
    # the check runs and statuses of the head and of the merge commit (E-67: `hub.core_check`, the unique key)
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.kind, c.name, c.status, c.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check c WHERE c.repo_id = ct.repo_id AND c.kind IN ('check_run', 'status')"
    " AND (c.head_sha = p.head_sha OR c.head_sha = f.merge_sha)) AS checks"
    " FROM hub.pr_involvement i JOIN hub.core_pull_task ct ON ct.id = i.id"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " JOIN hub.core_repo r ON r.id = ct.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = ct.repo_id AND f.number = ct.number"
    " WHERE i.wg_id = w.wg AND i.epoch = w.epoch AND i.tag = w.tag ORDER BY i.at DESC, i.id DESC LIMIT 1) k ON true"
)
"""The kept facts of many links (`kept_many`); the statement while the switch `records_decide` is off."""
_KEPT_MANY_RECORDED = (
    "SELECT w.wg, w.epoch, w.tag, k.repo_id, k.number, k.pull_head, k.built_head, k.facts, k.checks_read, k.failure,"
    " k.built_at, k.source_read_at, k.changed_at, k.reader, k.read_error, k.read_failure, k.checks, k.repo_name,"
    " k.base, k.in_scope, k.review1_result, k.review1_on_head, k.review2_result, k.review2_on_head, k.review1_class,"
    " k.review2_class, k.review1_at FROM unnest(%(wgs)s::uuid[], %(epochs)s::int[], %(tags)s::text[]) w(wg, epoch, tag)"
    " JOIN LATERAL (SELECT ct.repo_id, ct.number, p.head_sha AS pull_head, f.head_sha AS built_head, "
    + holds.FACTS
    + ", f.checks_read, f.failure, f.built_at, f.source_read_at, p.changed_at, r.reader, r.read_error,"
    " r.read_failure AS read_failure, r.full_name AS repo_name, p.base,"
    " (r.unlisted_at IS NULL AND r.coordinated) AS in_scope, " + review_columns.NAMED + ","
    # the check runs and statuses of the head and of the merge commit (E-67: `hub.core_check`, the unique key)
    " (SELECT COALESCE(jsonb_agg(jsonb_build_array(c.kind, c.name, c.status, c.conclusion)), '[]'::jsonb)"
    " FROM hub.core_check c WHERE c.repo_id = ct.repo_id AND c.kind IN ('check_run', 'status')"
    " AND (c.head_sha = p.head_sha OR c.head_sha = f.merge_sha)) AS checks"
    " FROM hub.pr_involvement i JOIN hub.core_pull_task ct ON ct.id = i.id"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " JOIN hub.core_repo r ON r.id = ct.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = ct.repo_id AND f.number = ct.number"
    " WHERE i.wg_id = w.wg AND i.epoch = w.epoch AND i.tag = w.tag ORDER BY i.at DESC, i.id DESC LIMIT 1) k ON true"
)
"""`_KEPT_MANY` with the review columns of each pull request, the classes their records confirm and the time of the
Review 1 record of exactly the head (`review_columns.NAMED`, `Kept.reviews`), read only while the switch
`records_decide` is on."""
_NO_JIT: LiteralString = "SELECT pg_catalog.set_config('jit', 'off', true)"
"""`kept_many` runs without JIT compilation, local to the caller's transaction (one statement, so psycopg may prepare
it; as `agent_hub.automerge.hubdecide.NO_JIT` and `agent_hub.contexts.store.NO_JIT` for theirs). With a plan of the
values of the largest report (100 links) the estimate of `_KEPT_MANY_RECORDED`, with its subplans of the review
columns per link, passed `jit_above_cost`, and compiling took about 310 ms on each of the first calls of a connection,
until the generic plan with its smaller estimate took over (`test_holds_timing.py`, the measuring run of #4209, where
every call is timed); the read itself takes about 10 ms. Since the probes of `owners.HEAD_OWN` in `holds.FACTS`
(ADR-695, addendum of 2026-12-29) the estimate of `_KEPT_MANY` without the review columns passes it as well, and
compiling took 330 to 365 ms of each call planned with its values (the measuring run of #4172)."""


def fresh(row: Sequence[Any], now: datetime, *, records: bool = False, repo: str | None = None) -> bool:
    """Whether a link's kept facts may be decided on (module docstring, "Decided on"): they are `current`, their
    build named the state of the rows of the heavy runs by the current judgement (`checks.ROWS`, whose name carries its
    version, ADR-3478), and they carry the evidence of the
    current version (`evidenced`, `EVIDENCE_CHECK`; `repo` the pull request's repository, which every deciding reader
    names, the assessor of Ready and the flow too, `agent_hub.prflow.facts`; None only where a caller reads no such
    repository). Facts of a build before either look like facts of rows found complete or of checks judged as the
    current build judges them, so the decision waits for the next build, and `due` builds them anew at once
    (`_UNNAMED`)."""
    return current(row, now, records=records) and checks.ROWS in row[2] and evidenced(row[2], repo)


def current(row: Sequence[Any], now: datetime, *, records: bool = False) -> bool:
    """Whether a link's kept facts say what holds now: built for exactly the pull
    request's current head without a failure since, at most `MAX_AGE_S` ago, after the reader's newest change of the
    pull request, its checks and its review comments, and while the reader reads the repository (not throttled, no
    read error, no failed read but GitHub's rate limit, whose hold the throttle names). `row`: pull head, built head,
    facts, failure, built at, source read at, changed at, reader, read error, read failure. With `records` (the switch
    `records_decide`, where the decision takes the class and the end of a draft hold from the records), facts of a
    build without the switch that may carry what only a review comment decided are not fresh either
    (`review_columns.comment_decided`): the decision waits for the next build. A reader of one fact that has nothing to
    do with the rows of the heavy runs asks this alone (`agent_hub.contexts.watch_text`: the title and text), and its
    `row` may hold that fact in place of all of them."""
    pull_head, built_head, facts, failure, built_at, source_at, changed_at, reader, read_error, read_failure = row
    if built_head is None or facts is None or failure is not None or pull_head != built_head:
        return False
    if records and review_columns.comment_decided(facts):
        return False
    if built_at < now - timedelta(seconds=MAX_AGE_S):
        return False
    if changed_at is not None and changed_at > source_at:
        return False
    readable = reader not in ("throttled", "not_configured") and read_error is None
    return readable and read_failure in (None, "rate_limited")


def decidable(row: Sequence[Any], now: datetime, *, records: bool = False, repo: str | None = None) -> bool:
    """Whether a merge may be decided on the kept facts of `row` (`fresh`, with the pull request's `repo`): not while
    GitHub had not computed the merge state (`MERGEABLE_UNREAD`), which is neither a head that may be merged nor one
    that may not. The coordinator and the pull request orchestration read other facts of the same row, so they ask
    `fresh` alone."""
    return fresh(row, now, records=records, repo=repo) and row[2].get(MERGEABLE_UNREAD) is not True


def of_head(row: Sequence[Any], *, records: bool = False) -> bool:
    """Whether the kept facts of `row` (as in `current`) are of exactly the pull request's current head, whatever their
    age and whatever changed since: what a page shows with their time while the hub reads them anew
    (`agent_hub.evaluation.decide`, `hub.core_pull_decision.shown_rules`), never what a merge or a Ready is decided on
    (`decidable`). Not after a failed build, whose time stands in the row in place of that of the facts, and not where
    only a review comment may have decided what they say (`review_columns.comment_decided`)."""
    pull_head, built_head, facts, failure, built_at = row[:5]
    if built_head is None or built_head != pull_head or failure is not None or built_at is None:
        return False
    return isinstance(facts, Mapping) and not (records and review_columns.comment_decided(facts))


def kept_many(
    connection: Connection, keys: Sequence[tuple[str, int, str]], now: datetime, *, records: bool = False
) -> dict[tuple[str, int, str], Kept]:
    """The kept facts of every link of `keys` in one statement (a report of many candidates, ADR-1191), by `(wg_id as
    text, epoch, tag)`; a link whose facts are not `decidable` is absent - the decision then names why
    (`agent_hub.automerge.reads`). With `records` (the switch `records_decide`) each also carries the review columns of
    its pull request (`_KEPT_MANY_RECORDED`, `Kept.reviews`), and facts of a build without the switch that may carry
    what only a comment decided are not fresh (`fresh` with `records`) where the records decide, in a repository in
    scope (`Kept.in_scope`, as `agent_hub.automerge.store` decides); without, none (`_KEPT_MANY`)."""
    wanted = list(dict.fromkeys(keys))
    if not wanted:
        return {}
    connection.execute(_NO_JIT)
    rows = connection.execute(
        _KEPT_MANY_RECORDED if records else _KEPT_MANY,
        {
            "wgs": [wg for wg, _epoch, _tag in wanted],
            "epochs": [epoch for _wg, epoch, _tag in wanted],
            "tags": [tag for _wg, _epoch, tag in wanted],
        },
    ).fetchall()
    found: dict[tuple[str, int, str], Kept] = {}
    for row in rows:
        repo_id, number, pull_head, built_head, facts, checks_read = row[3:9]
        # out of scope the comments decide (`store`): there facts of a build without the switch stay fresh as before
        read = (pull_head, built_head, facts, *row[9:16])
        if not decidable(read, now, records=records and bool(row[19]), repo=str(row[17])):
            continue
        checks = tuple((str(kind), str(name), str(state), conclusion) for kind, name, state, conclusion in row[16])
        found[(str(row[0]), int(row[1]), str(row[2]))] = Kept(
            cast(UUID, repo_id),
            int(number),
            str(pull_head),
            dict(facts),
            bool(checks_read),
            checks,
            str(row[17]),
            str(row[18]),
            bool(row[19]),
            cast(datetime | None, row[10]),
            tuple(row[20 : 20 + review_columns.COUNT]) if records else None,
        )
    return found


def named_checks(names: tuple[str, ...], found: Kept) -> str:
    """The state of the checks a link names (`rules.checks.named_state`) over the check runs and statuses of the head
    and the merge commit as `hub.core_check` keeps them: a status's state is its conclusion, `pending` while it is;
    `failure` when they did not read in the build. A named heavy check of the base's definition is not waited for, since
    it never runs, and its status counts for nothing; a check run of that name still counts (`leftovers.asked`)."""
    if not names:
        return "none"
    if not found.checks_read:
        return "failure"
    heavy = leftovers.of_facts(found.facts)
    names = leftovers.asked(names, heavy, ((kind, name) for kind, name, _state, _conclusion in found.checks))
    if not names:
        return "success"
    runs = [
        {"name": name, "status": state, "conclusion": conclusion}
        for kind, name, state, conclusion in found.checks
        if kind == "check_run"
    ]
    statuses = [
        {"context": name, "state": "pending" if state == "pending" else conclusion}
        for kind, name, state, conclusion in found.checks
        if kind == "status" and name not in heavy
    ]
    return checks.named_state(names, runs, statuses)


def light_open(kept: Mapping[str, Any]) -> bool:
    """`Facts.light_open` of the kept facts: a check beside the rows of the heavy runs is red, runs or is missing, by
    what the light checks alone say while the rows are not green (`ignores.LIGHT_KEY`, `checks.LIGHT_ALONE`, as
    `agent_hub.prflow.facts` reads them), else by all checks. What nobody knows counts as open."""
    details = kept.get(check_details.KEY)
    before = details.get(ignores.LIGHT_KEY) if isinstance(details, Mapping) else None
    alone = before if isinstance(before, Mapping) else kept.get(checks.LIGHT_ALONE)
    if kept.get("light_missing") is True:
        return True
    if isinstance(alone, Mapping):
        return alone.get("red") is not False or alone.get("checks") not in ("success", "none")
    return kept.get("red_checks") is not False or kept.get(checks.RUNNING) is True


def facts_of(found: Kept, conditions: Conditions, *, records: bool = False) -> Facts:
    """The `conditions.Facts` of the kept facts for a link with its conditions: its named checks (`named_checks`),
    `criteria` true - the hub's merge executor checks it right before its write with the workgroup's kept constraints
    (`agent_hub.mergepolicy.constraints.KeptCriteria`, ADR-1316 D-7; no device checks it since WP-29a) -, the hub's
    head key and facts key. With `records` (the switch `records_decide`), Review 1 and Review 2 are those of the pull
    request's review columns (`Kept.reviews`, `review_columns.words`; none read: both missing), never those the build
    parsed from the comments, the class the build owes holds only when the same records confirm it
    (`review_columns.confirmed_class`), a person's draft hold ends once the Review 1 record of exactly the head is
    newer than it (`review_columns.released`), and the facts key follows them. A head whose whole change is result
    rows of test runs (the kept fact `result_rows.KEY`) is owed no review: its reviews read as clean unless one
    recorded a defect (`conditions.without_review`)."""
    facts = dict(found.facts)
    rows = checks.rows_state(facts)
    alone = (REVIEW2_MODEL_READ, READY_HOLD, LIGHT_UNREAD, MIGRATIONS_SHOWN, release_hold.KEY, check_details.KEY)
    kept_apart = (
        checks.LIFECYCLE_OPEN,
        checks.IGNORED,
        checks.LIGHT_ALONE,
        checks.ROWS,
        checks.RUNNING,
        checks.WORKFLOW_RED,
        checks.UNREAD,
        checks.REFUSED,
        checks.GUARD_UNREAD,
        GITHUB_MERGE,
        holds.AFTER_PULLS,
        mergerules.KEY,
        leftovers.KEY,
    )
    for name in (*alone, MIGRATIONS_UNREAD, MERGEABLE_UNREAD, CHANGES_BY, CHANGES_UNREAD, *kept_apart):
        # the Ready rule's, the light start's, a resting task's, the coordinator's, the release executor's, the tree's,
        # the release page's or the stored CI's (`named_checks` reads it from `found`) alone: never part of auto-merge's
        # key or decision; of the named earlier pull requests only `earlier_open` is, and the setting of the merge is a
        # condition, no fact (`selfmerge.review2_after`)
        facts.pop(name, None)
    if records:
        reviewed = review_columns.words(found.reviews) if found.reviews is not None else ("missing", "missing")
        facts["review1"], facts["review2"] = reviewed
        confirmed = review_columns.confirmed_class(facts.get(review_columns.CLASS_OWED), found.reviews)
        if confirmed is not None:
            facts["change_class"], facts["class_check"] = confirmed, None
        if facts.get("draft_hold") == "held" and review_columns.released(
            facts.get(review_columns.HELD_AT), found.reviews
        ):
            facts["draft_hold"] = "none"
    named = named_checks(conditions.checks, found)
    methods_found = facts.pop("merge_methods", None)
    head = head_key(found.repo_id, found.number, found.head_sha)
    # `criteria` is no fact the hub builds: true unless a kept row names it (no build of the hub writes one)
    decided = {**facts, "named_checks": named, "criteria": facts.get("criteria", True)}
    # the key covers everything kept, the decision takes the fields of `Facts` (a kept value it does not know changes
    # the key, never the decision)
    known = {name for name in Facts.__dataclass_fields__ if name not in ("head_key", "facts_key", "head_sha")}
    # a hold is part of the key only while it stands: without one the key is that of the same facts before the holds
    # existed, so an attempt refused then is not ordered again; who wrote the pull request is no fact of its head, and
    # the summary blocks decide no merge; rules documents and their release only where the head changes some, so a
    # release lets a head that was refused before be ordered again
    keyed = {
        name: value
        for name, value in decided.items()
        if name not in (admins.FROM_ADMIN, owners.FROM_OWNER, SUMMARY_BOTH)
        and (name not in holds.NAMES or value is not False)
        and (name != rulesrelease.RULES_FILES or value != paths.RULES_NONE)
        and (name != rulesrelease.RELEASED or value is not False)
    }
    built = Facts(
        **{
            **{name: value for name, value in decided.items() if name in known},
            "head_key": head,
            "head_sha": found.head_sha,
            "facts_key": facts_key(found.head_sha, {**keyed, "merge_methods": methods_found}),
            "head_at": parse_time(str(facts["head_at"])),
            "merge_methods": None if methods_found is None else tuple(methods_found),
            "rows_open": rows != "success",  # Ready's alone, so no part of the key
            "rows_unread": rows == "pending",  # shown only, so no part of the key
            "light_open": light_open(found.facts),  # shown only, so no part of the key
            "checks_running": found.facts.get(checks.RUNNING) is True,  # the tell's alone, so no part of the key
            "workflow_red": found.facts.get(checks.WORKFLOW_RED),  # the tell's alone, so no part of the key
            "checks_unread": found.facts.get(checks.UNREAD) is True,  # the tell's alone, so no part of the key
            "guard_refused": found.facts.get(checks.REFUSED) is True,  # the tell's alone, so no part of the key
            "guard_unread": found.facts.get(checks.GUARD_UNREAD) is True,  # the tell's alone, so no part of the key
            "migrations_unread": found.facts.get(MIGRATIONS_UNREAD) is True,  # the tell's alone, so no part of the key
            "tell_judged": found.facts.get(TELL_CHECK) == TELL_VERSION,  # the tell's alone, so no part of the key
        }
    )
    # a head of result rows alone is owed no review (`result_rows`); the key above keeps what was read
    return without_review(built)
