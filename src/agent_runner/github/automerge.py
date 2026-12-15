"""Auto-merge on the watching device: the facts the hub decides on and the merge it orders (ADR-695 section 10 points 3
and 5, `contracts/changes/ADR-695.md`; 05-runner.md section 11.5).

The hub decides auto-merge (ADR-820, E-76); this module measures and carries out, and decides nothing. A link of the
central watch (`github.watch`, ADR-608) whose assignment item carries `auto_merge` is a candidate the hub chose; for it
the watch reports the facts of the pull request's current head (`item`) and carries out an `attempt` the hub ordered
(`carry_out`), each with the merge account the hub names (`identity_id`, an organization's company record, ADR-681) and
with no other identity.

**Order** (`order_of`): the item's `auto_merge` as the contract gives it - `identity_id`, `protected_paths`,
`release_bases`, `checks` and `attempt` (null or `{id, head_key, facts_key, merge_method}`; an attempt without a
method of `ORDERED_METHODS` is out of form), and the flags `by_class` and `finished` (true or absent). An order that
misses a field or holds one out of form is no order: its facts are reported null (ADR-820 section 4,
`decision_missing`), never filled with a default of the device's own, and its attempt is not carried out. An
`identity_id` null, which the hub sends only for a link whose attempt's outcome it has not taken while the workgroup
holds the link (switch off, no valid merge account),
names no account: the device reads nothing and carries nothing out (with an `attempt` such an order is out of form).

**Pending attempt** (`pending_attempt`, `unbegun`): for a link whose outcome is pending and that may not carry it out
(no candidate any more, or restarted by a person's setting) the hub sends `attempt` null and only the attempt's ID.
The device carries nothing out for it and reads no facts; an ID it has no row for it never began, so it writes the
row as `outdated` - the fact of its records, written as `begin` writes a row, so a later order of the same ID is never
carried out either - and a row it has stays as it is.
The oldest outcome the hub has not taken is reported as always (`outcome_of`), also without facts. A link the device
cannot open (`unopened_item`: no record of its session, no key of its epoch) carries nothing out and reads nothing: the
attempt its item names - `attempt` or `pending_attempt` - is taken as a pending one, and its report carries the oldest
outcome the hub has not taken, with facts null.

**Settled** (`unreported`, `settle`): after each round the watch names the device's unreported attempt rows to the hub
(`POST /v1/device/auto-merge-attempts`, at most `SETTLE_PAGE`) and marks reported, also without an outcome, exactly
those the hub answers it no longer awaits - it took their outcomes (the answer of the report was lost) or no link waits
for them any more (no auto-merge any more, another device, the link removed). The hub decides; the device records it.

**Facts** (`read_facts`), every one a flag, a state word, a count or a time - no name, path or text of the repository
reaches the hub; the head and the facts only as opaque keys (`crypto.prnotice.head_key`, `facts_key`). A fact that
cannot be read is its failing value (below), never a pass; a pull request, trusted configuration or head that cannot be
read at all, or a head that moved while the facts were read (`Moved`), is no facts at all (null):

- `open`, `draft`, `fork` (the head's repository is not the base's, also a deleted fork), `mergeable` (GitHub's
  `mergeable` true and `mergeable_state` `clean`) of `GET /pulls/{n}`;
- from the trusted `.github/pr-guard.json` on the default branch's tip (`trusted_config`; a missing file is the
  defaults, a file the guard's own schema refuses, `agent_cli.pr_guard_config`, is no facts): `base_listed` (the
  base in `auto_merge.bases`, default `["develop"]`), `base_excluded` (in `a38.exclude`), and the repository's
  `auto_merge.protected_paths`; `base_release` (one of the hub's `release_bases`), `base_default` (the default
  branch), `base_release_rule` (a base of the release rule of spec 16 section 18.2 in the shipped approval policy,
  `approval_policy`: a base that takes only named heads; true when the policy does not load);
- `draft_hold` as lifecycle reconciliation reads it (`agent_cli.a38_guard.load_draft_hold`, released by a first-run
  review comment on the head that is newer than the hold, as `agent_cli.pr_lifecycle._draft_hold_state` classifies it):
  `none`, `held`, `pending` (no person's hold and the timeline ends on a Ready while the pull request is still a draft;
  on a ready pull request that is `none`, as reconciliation lets it hold, `hold_state`), else `unavailable`;
- `guard`: the newest commit status `A38 / report (<base>)` on the head that one of the guard's accounts posted
  (`approval_policy` `a38.accounts`, `approval_gate.trusted_states`): `success`, `failure` (also `error`), `pending`,
  `missing`; unread `failure`. For a repository whose guard workflows are removed (`a38.guard_removed` of the shipped
  approval policy, ADR-871 section 7 phase 3) the gate judges A38 itself, so the fact is the gate's verdict instead
  (`approval_state`): the newest check run `agent/approval` (`check_name`) on the head that the approval App
  (`check_app_id`, the rulesets' `integration_id`) created - `success` for a completed run that succeeded, `pending`
  while it is not completed, `failure` for any other conclusion, `missing` without such a run; a run of that name from
  another App counts for nothing, and a list that does not read whole is `failure`;
- `review2`: the newest second-run review comment the guard counts on the head (`agent_cli.a38_review`: its first- and
  second-run selection functions, without the reduced review's cover of `evaluate_review_gate`, ADR-1193 - a Review 2
  carried over a head that only merged the base counts for Ready only, never for a merge, ADR-1153 - judged as the
  review rule of every merge judges it, `review_rule.review2_of`): `clean`
  with defects 0 and, where the central approval policy names a Review 2 model for the base
  (`review_rule.central_model`), that model on every pass lane, and only when its block names exactly the head and
  reports the integer defects 0 (`judged`: a second run of an older head the guard lets cover the head is `missing`);
  `defects` with any (also a blocking one), else `missing` - also for a run of another model, for an opener in
  `one_review_authors` of the trusted file (it waives no Review 2 for a merge, ADR-1153) and when it cannot be read;
- `checks`: the check runs and statuses of the head together with those of GitHub's merge commit (`merge_commit_sha`),
  each of which must have run and passed (`ran_state` over both lists, stricter than Ready's `merge.checks_state`): a
  run `success` only - skipped, neutral, cancelled and every other conclusion `failure` -, a status `success` only.
  Left out are only the documented skips (`documented_skip`): the runs of the workflows the trusted file lists in
  `lifecycle.ignored_workflows`, matched by their check suite whatever their conclusion (`ignored_suites`), and, for a
  run without a check suite, the cancellers' skipped `nothing to run` job of ADR-957 (`CANCELLER_JOB`), plus the
  placeholder of a matrix job that never expanded (`placeholder`). `none` when no check ran (none at all, nothing but
  such runs, or only the verdicts on the pull request - the guard's status, the gate's check run, `agent/migrations` -,
  which test nothing), which never passes; a list read only in part, or not at all, and workflow runs that do not read
  while the lifecycle names ignored workflows, `failure`. Stricter still for what the trusted file's `lifecycle`
  requires (`required_lifecycle`: `required_workflows`, the `conditional_workflows` the base or a label of the pull
  request selects, and the `required_checks` of those workflows, matched as
  `agent_cli.pr_lifecycle.required_check_matches` does): every required workflow needs its deciding run on the head or
  the merge commit (`GET /actions/runs`, `workflows_state`) and every required check a run or status on them
  (`required_state`), each `success` only - a skipped, neutral, cancelled or other conclusion is `failure`, one that is
  missing or still runs `pending`;
- `migrations`: `undeclared` when the base declares no `.agent/migrations.json`, else the head's status
  `agent/migrations` (`success`, `failure` also for `error`, `pending`, `missing`); unread `failure`;
- `changes_requested`: a review `CHANGES_REQUESTED` that is the newest approving, requesting or dismissed review of its
  author; `approvals`: the accounts whose newest review of the head approved it (`criteria.approvals_of`, at most 100)
  and that may write the repository (`writers`: write, maintain or admin, a permission that does not read is none),
  never the merge account's own user (none while its login is unknown); unread true and 0;
- `criteria`: the merge account is none of the people of the head (decision D4, always, `duties_apart`: its own
  GitHub user, `FactsApi.resolve_own_user`, is not the pull request's author, not the author or committer of a commit
  of the pull request, and did not post the Review 1 or Review 2 comment the guard counts), and the workgroup's merge
  criteria and separate duties hold for it (`criteria.refusal` of ADR-094 sections 5-6 on the verdicts and committers
  this device knows; the merger is no session); unread false - also an own user or a list of comments that cannot be
  read;
- `protected`: a changed path (or the old path of a rename) matches the hub's `protected_paths` or the repository's
  (`gitignore`-like globs, `matches`); a list GitHub cuts (`MAX_FILES`, fewer files than `changed_files`) or one that
  cannot be read is protected;
- `named_checks`: `none` without named checks, else over each name the head's runs and statuses (both lists):
  `failure` when one did not pass (a run concluded other than `success` - skipped and neutral too - or a status other
  than `success` or `pending`), `missing` when one is absent, `pending` while one runs, else `success`; unread
  `failure`;
- `head_at`: when the head reached the pull request's branch - the newest of the head commit's committer time (which
  the author sets and may backdate) and the time GitHub's repository activity (`GET /activity` of the head branch)
  names for the push that set the branch to the head; without such a push time (none listed, a fork, a list that does
  not read) the time of the read, so a quiet time always waits a full period. `facts_key` leaves `head_at` out
  (`prnotice.UNKEYED`): a time of the read differs on every read and would turn every ordered merge `outdated`, an
  endless loop of orders; the head key pins the head and the hub checks the quiet time on the reported `head_at` - with
  the time of the read a quiet time never passes (fail closed), without a quiet time the merge goes on.

**Classes** (ADR-695 addendum of 2026-12-14, ADR-1276; `classes_of`, `classify`). An order with `by_class` true -
since ADR-1276 the hub sends it for every candidate, because only a head in a class merges - has its facts carry
`change_class` and, for `none`, `class_reason` (no other order does, so an older hub never gets the fields). The class
is decided from the trusted `.github/auto-merge.json` of the default branch's tip (`CLASSES_PATH`; schema
`auto-merge/v1`, `parse_classes`: `classes.markdown`, `classes.tests`, `classes.feature_off` and `classes.bugfix`,
each `paths` - 1-64 `gitignore`-like globs, `matches` - and optional `except`; `feature_off` with `flags` `{file,
environment}`, `bugfix` with an optional `regression_test`), the pull request's full list of changed paths at the head
(`changed_paths`: every file, both paths of a rename; a deletion is a change of its path), its text, the repository's
feature switches and the two counted review comments, in this order:

- `markdown` when every path is a `.md` file that the class's `paths` match and its `except` does not, else `tests`
  likewise without the `.md` rule (`change_class`): the paths alone decide, nothing is declared;
- else the class the text declares in exactly one value of the lines `Auto-merge class: <class>` (`declaration`;
  `undeclared` without one, `declaration_invalid` for a value that is no class or two that differ), whose `paths`
  must take every path (`paths`: the repository leaves out migrations, CI and deploy files there);
- `bugfix` with `regression_test` needs a changed path of the tests class (`no_regression_test`);
- `feature_off` names its switches in lines `Feature flag: <name>` (`declared_flags`, `flag_missing` without one): in
  the `features/v1` file `flags.file` at the head each is present (`flag_missing`) and off for `flags.environment`
  at the head and at the base (`flag_on`), no other switch goes on in that environment or is removed while on
  (`features_changed`, `switch_reason`), and each appears as a word in a line the change adds outside that file and
  the tests (`flag_unused`, `used`; a patch GitHub does not show proves nothing);
- a declared class counts only when the counted Review 1 and Review 2 comments of the head each name it once in a line
  `Auto-merge class: <class>` (`confirmation`, read with the guard's selection in `guard_sync`): else `unconfirmed`,
  with every other fact read, so the hub shows the reviews first.

Everything else is `none`, also an empty list, a list GitHub may have cut or that does not read (`unread`), a
missing file, a file out of form (an unknown key, a pattern out of form) or a class the file does not name
(`no_classes`), and a switches file that does not read (`unread`). A head in no class for any reason but `unconfirmed`
needs no other fact: its facts are reported at once with every other fact at its failing value (`unclassed`), so a
link in no class costs the trusted file and the file list, not the guard's reads. The patterns are the repository's,
never the device's: a repository without the file has no class. After an attempt merged, the device posts one comment
on the pull request with the merge account naming the class and the head (`report_merge`; a comment that fails
changes nothing of the outcome); every merge of the hub is told to the task ("Told").

**Finished** (owner decision of 2026-12-14: "du musst sicherstellen dass das vom agent hub gemacht wird, wenn du es
machen musst ist es ein bug!"). An order with `finished` true comes from a hub that merges every finished pull
request by default; its facts carry eight more, each measured and never judged here (no other order carries them,
so an older hub, whose contract forbids an unknown fact, never gets one):

- `head_release`: the head is a branch of the same repository named in the hub's `limits.release_heads`, without
  case (`merge_release.release_facts`); true when the hub names none or the head's repository does not read;
- `review1`: the first run the guard counts on the head (`select_review_comment`, `review1_of`): `clean` with defects
  0, `defects` with any, `missing` without one or when the review's facts do not read;
- `guard_source`: `approval` where the shipped approval policy removed the repository's guard (the fact `guard` is
  then the check run `agent/approval`), else `status` (`guard_of`);
- `migration_files`: a changed path is a `.sql` file directly in a series directory the base declares
  (`migration_files`); true when that does not read;
- `wording`: the title and text keep the repository's rule (`text_keeps`; also folded into `criteria` as before);
- `merge_methods`: the methods GitHub allows on the base (`merge_methods`: the repository's `allow_*` settings and the
  `allowed_merge_methods` of every `pull_request` rule active on the base; none when nothing names them or a read
  fails);
- `light_missing`: a workflow the trusted lifecycle requires has no run at all on the head or the merge commit
  (`lifecycle_of`); false when it requires none or the runs do not read;
- `red_checks`: a check run or status of the head or the merge commit failed (`merge.checks_state`) other than the
  verdicts on A38 themselves - the gate's check run `agent/approval` and the guard's status `A38 / report (<base>)`,
  which stay red while the light checks are missing (`own_verdicts`); true when the lists do not read whole. Unlike
  `checks` it leaves out agent CI's merge gate as well, which holds a head whose light checks never ran.

**Dispatch** (`dispatch`): the hub's answer may order the start of the CI gate of ADR-902 for a head without light
checks (`{head_key, workflow}`); the device starts it with the merge account (`DISPATCH_TYPE`, `actions: write`) by
`workflow_dispatch` on the default branch with the input `pr`, only while the head is still the ordered one, and
never twice for one order. A repository without that workflow (GitHub's `404` of the start) is told to the task
(`NO_WORKFLOW`), since nothing else would show why the light checks never start; any other failed call is told as
well, with its code (`NOT_DISPATCHED`, `failure_code`), because the hub does not order the start again for that head.

**Ready** (`ready`): the hub's answer may order a finished draft marked ready for review (`{head_key}`); the device
marks it with the merge account (`READY_TYPE`, the GraphQL mutation of `pull_update.TO_READY`) only while the head is
still the ordered one and the pull request still a draft, and never twice for one order. Its light checks are then
started by a later `dispatch`, as for any pull request that is no draft. The hub's `readied` notice is handed only
when the mutation went through; a failed call is told instead, with its code (`NOT_READY`): the pull request is still a
draft and the hub does not order it again for that head.

**Told** (`tell_text`): the answer's `tell` (merged, refused, stopped, readied, or the reason that holds a finished
head) is
written as a notice here, with the repository, the number and the head the device read (`TELL_TEXTS`; a head it did not
read as `UNKNOWN_HEAD`) and a red guard in the words of its source (`GUARD_TEXTS`: the guard's status or the gate's
check run `agent/approval`), and the watch hands it to the link's session; the hub never sees the text.

**The checks of `github.merge` in the facts.** Three checks of `github.merge` that no fact of the contract names are
reported as the failing value of the nearest fact, so the hub never orders a merge `github.merge` would refuse (the
least change of the contract, `contracts/changes/ADR-695.md`): a base the workgroup protects (`protected_branches`,
`operations.rules.protected`; `github.merge` refuses it `branch_protected`) is `criteria` false - a merge rule of the
workgroup that does not hold; a title or text of the pull request that breaks the binding rule of its repository
(`text_keeps`, `merge.text_refusal`, CONTRIBUTING.md "Pull request text"; a rule or file list that does not read
breaks it) is `criteria` false as well; agent CI's merge gate of a gated repository (`merge.gate_of`, spec 16 section
18.1 step 7) that holds the head (`gate_passes`: `merge._decide` with the gate alone) is `checks` `failure`, and so
is a head the light-check rule of every merge holds (`light_passes`, `checks_rule`, ADR-1153 decision 10). The
attempt runs the text check once more right before the call (`merge_checks`): a text edited since is `refused`
`rights_denied`.

**Attempt** (`carry_out`): an attempt ID is carried out at most once on this device - its row in
`runner.auto_merge_attempt` is written before anything else (`begin`), and an ID with a row is never carried out again,
also after a restart. Like `github.merge` on a base with migration series (ADR-855), the device then reads the pull
request's base and takes `github.merge`'s lock of the repository and base (`merge.serialised`, `merge.lock_key`), so
no `github.merge` of this device and no other attempt passes its checks against the same tip; under the lock it reads
the facts again, and only when the head key and the facts key are the ones the hub decided on and the base is still the
locked one (`same`) does it run `github.merge`'s own checks (`merge_checks`): `merge._decide` with the merger as no
session - open and not a draft, exactly the head, the workgroup's protected branches, merge criteria and separate
duties, agent CI's merge gate, the text rule, the A38 review rule of the head (`review_rule.refusal`, ADR-1153) and
its light checks (`checks_rule.refusal`) - and the migration check against the current tip of the base
(`merge.migration_refusal`).
A protected base or a rule or gate that does not hold is `refused` `rights_denied`, a migration refusal `refused`
`merge_outdated`, a pull request that changed (not open, another head or base) `outdated`. Only then does the device
call `PUT /repos/{r}/pulls/{n}/merge` with `sha` = that head and the `merge_method` the hub ordered, with the
merge account (`MERGE_TYPE` scope); GitHub's `405` is `refused` `rights_denied`, `409` `refused` `merge_outdated`, any
other failure `refused` `upstream_error` (`github_not_connected` when the account cannot be opened). A failure that may
have lost GitHub's answer (a timeout, a `5xx`, an answer out of form) is never `refused` on the first read: when GitHub
then reports the pull request merged at the ordered head it is `merged`, else the row keeps no outcome (`UNSETTLED`) and
is settled like a row the daemon stopped in, on a later round and never in the round of the call - GitHub may complete
the merge moments later; whether it did is decided by the hub's next order and the pull request, never by a timer of
the device (ADR-820). Settled without a merge of the ordered head it is `outdated` with the code `upstream_error`, which
the hub counts against the head like a refusal (three stop the link). Any failure before
the call - the lock's bounded wait ran out, the base or a check did not read - is `outdated` and nothing is called (no
refusal of the head). The outcome is kept until the hub took the
report that carried it (`outcome_of`, `acknowledge`); a row the daemon stopped in during the merge call is settled by
the pull request itself, read with the merge account: `merged` when GitHub reports it merged - at exactly the ordered
head while the order still names the attempt (`merged_now`) -, else `outdated` - so
while the order names no merge account (`identity_id` null), or the device cannot open the link, it is reported only
once the account is valid again and the link opens, and nothing merges meanwhile - unless the hub answers that it no
longer awaits it ("Settled"). The wipe of a closed task keeps the task's rows until each is reported
(`agent_runner.taskwipe.wipe`, gate `auto_merge`), unless the device recorded the task `gone`: the hub never ends an
attempt of a task the device may no longer read, so those rows go with the wipe.

Nothing is logged with a repository, branch or path.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from agent_cli.a38_errors import GuardError
from agent_cli.pr_guard_config import load_pr_guard_config
from agent_runner.credentials import acting, identities
from agent_runner.crypto import prnotice
from agent_runner.github import (
    app,
    approval_gate,
    approval_policy,
    checks_rule,
    keeper,
    merge,
    merge_release,
    migration_numbers,
    ops,
    pull_text,
    pull_update,
    review_rule,
)
from agent_runner.github.a38 import Transient
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.rules import branch_valid, protected
from agent_runner.operations.settings import MergeCriteria, WorkgroupSettings
from agent_runner.orgs.db import session as store_session
from agent_runner.reviews import criteria, store
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv

CONFIG_PATH = ".github/pr-guard.json"
CLASSES_PATH = ".github/auto-merge.json"
"""The trusted file of a repository's classes (module docstring, "Classes"), read on the default branch's tip."""
CLASSES_SCHEMA = "auto-merge/v1"
PATH_CLASSES = ("markdown", "tests")
"""The classes the changed paths alone decide, in the order they are tried: a head of `.md` files the tests class also
takes is `markdown`."""
DECLARED_CLASSES = ("feature_off", "bugfix")
"""The classes the pull request's text declares and both review comments confirm (ADR-1276, module docstring
"Classes")."""
CLASS_NAMES = (*PATH_CLASSES, *DECLARED_CLASSES)
NO_CLASS = "none"
MAX_CLASS_PATTERNS = 64
CLASS_PATTERN_RE = re.compile(r"^[ -~]{1,255}$")
FLAG_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
"""A feature switch's name as `features.json` names it."""
MAX_FLAGS = 8
"""At most this many `Feature flag:` lines in one pull request's text."""
DECLARATION_LABEL = "auto-merge class"
FLAG_LABEL = "feature flag"
_EMPHASIS = re.compile(r"[*`]")
"""Bold and code marks around a label or a value (`labelled`); an underscore belongs to a switch's name."""
_LABELLED = re.compile(r"^(?:[-+]\s+)?_?([A-Za-z][A-Za-z -]*?)_?\s*:\s*(\S.*?)\s*$")
DEFAULT_BASES = ("develop",)
MIGRATIONS = "agent/migrations"
MERGE_TYPE = merge_release.TYPE
"""The scope of the merge call's client (`app.WANTED`: `contents: write`): the type of `github.merge`."""
ORDERED_METHODS = ("merge", "squash")
"""The merge methods an attempt may name (the hub's choice, `auto_merge_order.merge_method`)."""
DISPATCH_TYPE = "github.ci_dispatch"
"""The scope of the client that starts the CI gate (`app.WANTED`: `actions: write`, `dispatch`)."""
NO_WORKFLOW = "no_workflow"
"""The device's own notice of a `dispatch` GitHub answered `404`: the repository has no such workflow (`dispatch`)."""
NOT_DISPATCHED = "dispatch_failed"
"""The device's own notice of a `dispatch` whose call failed otherwise, with the failure's code (`dispatch`)."""
NOT_READY = "not_ready"
"""The device's own notice of a `ready` whose call failed, with the failure's code: the pull request is still a draft
(`ready`)."""
READY_TYPE = "github.ci_ready"
"""The scope of the client that marks a draft ready for review (`app.WANTED`: `pull_requests` and `contents` write,
`ready`)."""
WORKFLOW_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}\.ya?ml$")
READS = ("pull_requests", "issues", "checks", "statuses", "actions")
"""What the facts' client reads beyond `contents` (`app.reading`): the pull request, its files, reviews, comments,
commits and timeline, the head's check runs, statuses and workflow runs (the repository activity is `contents`)."""
WORKFLOW_PAGES = 10
"""At most this many pages of a commit's workflow runs; a longer list does not read (`failure`)."""
APPROVAL_PAGES = 10
"""At most this many pages of a head's check runs named `agent/approval` (`approval_state`); a longer list does not
read (`failure`)."""
MAX_FILES = 3000
"""GitHub lists at most this many files of a pull request: a list that long may be cut (`protected`)."""
FILE_PAGES = MAX_FILES // 100
MAX_APPROVALS = 100
MAX_COMMITS = 250
"""GitHub lists at most this many commits of a pull request: a list that long may be cut (`criteria` false)."""
MERGED, REFUSED, OUTDATED = "merged", "refused", "outdated"
UNSETTLED = "unsettled"
"""What `carry_out` answers for an attempt whose merge call's answer was lost and that GitHub does not report merged
at the ordered head yet: its row keeps no outcome, and `outcome_of` settles it on a later round, never this one."""
REFUSALS: Mapping[int | None, str] = {
    403: "rights_denied",
    405: "rights_denied",
    409: "merge_outdated",
    422: "rights_denied",
}
"""GitHub's clear refusals of the merge call: `405` (not mergeable by its rules) and `409` (the head moved) as
`github.merge` passes them on (`merge._put`), and `403` (the merge account may not merge) and `422` (GitHub refuses the
request, for example a merge method the base does not allow) as `rights_denied` - each `refused`, counted against the
head. Any other failure - a timeout, a `5xx`, an answer out of form - is `upstream_error`, whose outcome stays unsettled
until GitHub tells whether it merged (`carry_out`)."""
CHECK_REFUSALS: Mapping[str, str] = {"branch_protected": "rights_denied", "rights_denied": "rights_denied"}
"""The refusals of `github.merge`'s own checks (`merge._decide`) that refuse the attempt, by the code it reports (the
contract's codes: a protected base is `rights_denied`); its other refusals - not open or a draft, another head - mean
that the pull request changed: `outdated`."""
NO_TIME = datetime(1970, 1, 1, tzinfo=UTC)
"""The creation time of the merger's stand-in session (`merger_session`; `github.merge`'s checks never read it)."""
WRITE_ROLES = frozenset({"admin", "maintain", "write"})
"""The permissions of a collaborator whose approval counts (`may_write`)."""
DECISIVE = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
"""The review states that replace an author's earlier one; `COMMENTED` and `PENDING` change nothing."""
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$")
NAME_MAX = 1024


class Unread(Exception):
    """A source every fact needs (the trusted configuration) does not read in its form: no facts."""


class Moved(Exception):
    """The head moved while the facts were read: no facts (the next round reads the new head)."""


@dataclass(frozen=True)
class Attempt:
    id: str
    head_key: str
    facts_key: str
    merge_method: str = "merge"
    """The method of the merge call the hub chose (module docstring, "Attempt"); an order without it is out of
    form."""


@dataclass(frozen=True)
class Order:
    """The hub's `auto_merge` of an assignment item (module docstring, "Order")."""

    identity_id: str | None
    protected_paths: tuple[str, ...]
    release_bases: frozenset[str]
    checks: tuple[str, ...]
    attempt: Attempt | None
    pending: str | None = None
    """The ID of `pending_attempt`: reported, never carried out (module docstring, "Pending attempt")."""
    by_class: bool = False
    """The facts carry the head's class (module docstring, "Classes"; every candidate of a hub of ADR-1276)."""
    finished: bool = False
    """The hub decides the owner's rule of 2026-12-14: the facts of it are reported (module docstring, "Finished")."""


@dataclass(frozen=True)
class Keys:
    """`k_head` and `k_facts` of the link's workgroup epoch (`crypto.prnotice`)."""

    head: bytes
    facts: bytes


@dataclass(frozen=True)
class Target:
    """One link the watch reads for auto-merge (`watch.Link`'s part of it)."""

    wg_id: str
    epoch: int
    tag: str
    task_id: str
    session_id: str
    repo: str
    number: int
    keys: Keys

    @property
    def key(self) -> tuple[str, int, str]:
        return (self.wg_id, self.epoch, self.tag)


@dataclass(frozen=True)
class Read:
    """The facts of one head, that head and the base branch they were read against."""

    facts: dict[str, Any]
    head_sha: str
    base_ref: str


def keys_of(workgroup_key: bytes) -> Keys:
    return Keys(prnotice.head_mac_key(workgroup_key), prnotice.facts_mac_key(workgroup_key))


def _names(value: object, low: int, high: int) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not low <= len(value) <= high:
        return None
    if not all(isinstance(item, str) and 0 < len(item) <= NAME_MAX for item in value):
        return None
    return tuple(value)


def attempt_of(value: object) -> Attempt | None:
    """An attempt `{id, head_key, facts_key, merge_method}` in its form, else None (also without a method of
    `ORDERED_METHODS`: the device chooses none of its own)."""
    if not isinstance(value, Mapping):
        return None
    ident, head, facts = value.get("id"), value.get("head_key"), value.get("facts_key")
    method = value.get("merge_method")
    if not isinstance(ident, str) or not UUID_RE.fullmatch(ident) or method not in ORDERED_METHODS:
        return None
    if not isinstance(head, str) or not KEY_RE.fullmatch(head) or not isinstance(facts, str):
        return None
    return Attempt(ident, head, facts, str(method)) if KEY_RE.fullmatch(facts) else None


def pending_of(value: object) -> str | None:
    """The ID of a `pending_attempt` `{id}` in its form, else None."""
    if not isinstance(value, Mapping) or set(value) != {"id"}:
        return None
    ident = value["id"]
    return ident if isinstance(ident, str) and UUID_RE.fullmatch(ident) else None


def order_of(value: object) -> Order | None:
    """The order of an item's `auto_merge` (module docstring), None when a field is missing or out of form: also an
    `attempt` without a merge account, or with a `pending_attempt`."""
    if not isinstance(value, Mapping):
        return None
    identity, attempt = value.get("identity_id", ...), value.get("attempt", ...)
    paths = _names(value.get("protected_paths"), 1, 64)
    bases = _names(value.get("release_bases"), 1, 16)
    checks = _names(value.get("checks"), 0, 20)
    if identity is not None and (not isinstance(identity, str) or not UUID_RE.fullmatch(identity)):
        return None
    # the contract knows only `by_class: true` and `finished: true` (absent otherwise)
    flags_out_of_form = any(name in value and value[name] is not True for name in ("by_class", "finished"))
    if attempt is ... or paths is None or bases is None or checks is None or flags_out_of_form:
        return None
    ordered = attempt_of(attempt)
    if attempt is not None and (ordered is None or identity is None):
        return None
    pending = None
    if "pending_attempt" in value:
        pending = pending_of(value["pending_attempt"])
        if pending is None or ordered is not None:
            return None
    return Order(identity, paths, frozenset(bases), checks, ordered, pending, "by_class" in value, "finished" in value)


# -- the facts -------------------------------------------------------------------------------------------------------


def _glob(pattern: str) -> re.Pattern[str]:
    """A `gitignore`-like pattern: `**/` any directories, `**` anything, `*` and `?` within one path segment; a pattern
    without a slash matches in every directory, a directory's pattern also what lies below it."""
    text = pattern.strip("/") if pattern.strip("/") else pattern
    found = [] if "/" in text else ["(?:.*/)?"]
    index = 0
    while index < len(text):
        if text.startswith("**/", index):
            found.append("(?:.*/)?")
            index += 3
        elif text.startswith("**", index):
            found.append(".*")
            index += 2
        elif text[index] == "*":
            found.append("[^/]*")
            index += 1
        elif text[index] == "?":
            found.append("[^/]")
            index += 1
        else:
            found.append(re.escape(text[index]))
            index += 1
    return re.compile("".join(found) + "(?:/.*)?")


def matches(paths: Iterable[str], patterns: Iterable[str]) -> bool:
    """Whether a path matches one of the patterns (`_glob`)."""
    compiled = [_glob(pattern) for pattern in patterns]
    return any(found.fullmatch(path) for path in paths for found in compiled)


async def trusted_config(client: GitHubClient, repo: str, default_branch: str) -> dict[str, Any]:
    """The `.github/pr-guard.json` of the default branch's tip, `{}` when there is none; `Unread` for one that is no
    file of a JSON object."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{CONFIG_PATH}", params={"ref": default_branch})
    except GitHubError as error:
        if error.kind == "not_found":
            return {}
        raise
    content = answer.data.get("content") if isinstance(answer.data, dict) else None
    if not isinstance(content, str):
        raise Unread("no file")
    try:
        # the guard's own schema (`pr_guard_config.load_pr_guard_config`): a file the guard refuses is no facts
        return load_pr_guard_config(base64.b64decode(content).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):  # `PrGuardConfigError` is a `ValueError`
        raise Unread("out of form") from None


@dataclass(frozen=True)
class Flags:
    """Where the feature switches of a repository are (`feature_off.flags` of `.github/auto-merge.json`): the file of
    the schema `features/v1` and the environment that is production."""

    file: str
    environment: str


@dataclass(frozen=True)
class ChangeClass:
    """One class of `.github/auto-merge.json`: the globs a path must match (`paths`) and those it must not
    (`except_`); for `feature_off` where the switches are (`flags`), for `bugfix` whether a changed path of the tests
    class must prove the fix (`regression_test`)."""

    paths: tuple[str, ...]
    except_: tuple[str, ...] = ()
    flags: Flags | None = None
    regression_test: bool = False

    def takes(self, path: str) -> bool:
        return matches((path,), self.paths) and not matches((path,), self.except_)


def _patterns(value: object, *, low: int) -> tuple[str, ...]:
    if not isinstance(value, list) or not low <= len(value) <= MAX_CLASS_PATTERNS:
        raise ValueError("patterns out of form")
    if not all(isinstance(item, str) and CLASS_PATTERN_RE.fullmatch(item) for item in value):
        raise ValueError("pattern out of form")
    if len(set(value)) != len(value):
        raise ValueError("duplicate pattern")
    return tuple(value)


CLASS_KEYS: Mapping[str, frozenset[str]] = {
    "markdown": frozenset({"paths", "except"}),
    "tests": frozenset({"paths", "except"}),
    "feature_off": frozenset({"paths", "except", "flags"}),
    "bugfix": frozenset({"paths", "except", "regression_test"}),
}
"""The keys each class may have; `flags` is required for `feature_off`."""


def _flags(value: object) -> Flags:
    """`feature_off.flags`: `{file, environment}`, a path of the repository and a name; `ValueError` otherwise."""
    if not isinstance(value, dict) or set(value) != {"file", "environment"}:
        raise ValueError("flags out of form")
    file, environment = value["file"], value["environment"]
    if not isinstance(file, str) or not CLASS_PATTERN_RE.fullmatch(file) or any(c in file for c in "*?"):
        raise ValueError("flags file out of form")
    if not isinstance(environment, str) or not FLAG_RE.fullmatch(environment):
        raise ValueError("flags environment out of form")
    return Flags(file.strip("/"), environment)


def parse_classes(text: str) -> dict[str, ChangeClass]:
    """The classes of a `.github/auto-merge.json` (module docstring, "Classes"); `ValueError` for a file out of form -
    any unknown key or value fails the whole file, so no class is taken from it."""
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) - {"schema", "classes"} or data.get("schema") != CLASSES_SCHEMA:
        raise ValueError("not an auto-merge/v1 file")
    raw = data.get("classes", {})
    if not isinstance(raw, dict) or set(raw) - set(CLASS_NAMES):
        raise ValueError("unknown class")
    found: dict[str, ChangeClass] = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict) or "paths" not in entry or set(entry) - CLASS_KEYS[name]:
            raise ValueError("class out of form")
        if name == "feature_off" and "flags" not in entry:
            raise ValueError("feature_off without flags")
        regression = entry.get("regression_test", False)
        if not isinstance(regression, bool):
            raise ValueError("regression_test out of form")
        found[name] = ChangeClass(
            _patterns(entry["paths"], low=1),
            _patterns(entry.get("except", []), low=0),
            _flags(entry["flags"]) if "flags" in entry else None,
            regression,
        )
    return found


async def classes_of(client: GitHubClient, repo: str, default_branch: str) -> dict[str, ChangeClass]:
    """The classes of the trusted `.github/auto-merge.json` on the default branch's tip; none for a missing file, one
    out of form or one that does not read (fail closed: a head is then in no class)."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{CLASSES_PATH}", params={"ref": default_branch})
        content = answer.data.get("content") if isinstance(answer.data, dict) else None
        if not isinstance(content, str):
            return {}
        return parse_classes(base64.b64decode(content).decode("utf-8"))
    except (GitHubError, ValueError, UnicodeDecodeError):
        return {}


def change_class(paths: list[str] | None, classes: Mapping[str, ChangeClass]) -> str:
    """The class the changed paths alone decide (module docstring, "Classes"): the first of `PATH_CLASSES` that takes
    each path, `markdown` only for `.md` files; `NO_CLASS` for no path, a list that may be cut or does not read, or no
    such class."""
    if not paths:
        return NO_CLASS
    for name in PATH_CLASSES:
        found = classes.get(name)
        if found is None or (name == "markdown" and not all(path.endswith(".md") for path in paths)):
            continue
        if all(found.takes(path) for path in paths):
            return name
    return NO_CLASS


def labelled(text: object, label: str) -> list[str]:
    """The values of every line of `text` that reads `<label>: <value>` (module docstring, "Classes"): the label in
    any case, as a list item (`-`, `*`, `+`) or not, bold, in `_..._` or in code marks; the value without them."""
    if not isinstance(text, str):
        return []
    found: list[str] = []
    for line in text.splitlines():
        match = _LABELLED.fullmatch(_EMPHASIS.sub("", line).strip())
        if match is not None and match.group(1).strip().lower() == label:
            value = match.group(2)
            if len(value) > 2 and value.startswith("_") and value.endswith("_"):
                value = value[1:-1]
            found.append(value)
    return found


def declaration(body: object) -> tuple[str | None, str | None]:
    """The class the pull request's text declares (`Auto-merge class: <class>`, module docstring "Classes"):
    `(class, None)`, `(None, "undeclared")` without such a line, `(None, "declaration_invalid")` for a value that is
    no class or for two lines that differ."""
    values = set(labelled(body, DECLARATION_LABEL))
    if not values:
        return None, "undeclared"
    if len(values) != 1 or next(iter(values)) not in CLASS_NAMES:
        return None, "declaration_invalid"
    return next(iter(values)), None


def declared_flags(body: object) -> tuple[str, ...] | None:
    """The feature switches the text names (`Feature flag: <name>`, 1 to `MAX_FLAGS`); None for none, too many or a
    name out of form."""
    names = list(dict.fromkeys(labelled(body, FLAG_LABEL)))
    if not 1 <= len(names) <= MAX_FLAGS or not all(FLAG_RE.fullmatch(name) for name in names):
        return None
    return tuple(names)


def confirmation(comments: Iterable[Mapping[str, Any] | None]) -> str | None:
    """The class every counted review comment confirms (`Auto-merge class: <class>` once in its body, module docstring
    "Classes"); None when one is missing, names none, names two or they differ."""
    found: set[str] = set()
    for comment in comments:
        values = set(labelled(None if comment is None else comment.get("body"), DECLARATION_LABEL))
        if len(values) != 1:
            return None
        found |= values
    return next(iter(found)) if len(found) == 1 else None


def switches(text: str, environment: str) -> dict[str, bool]:
    """The switches of a `features/v1` file in one environment; `ValueError` for a file out of form (a switch without a
    boolean for the environment too)."""
    data = json.loads(text)
    features = data.get("features") if isinstance(data, dict) and data.get("schema") == "features/v1" else None
    if not isinstance(features, dict):
        raise ValueError("not a features/v1 file")
    found: dict[str, bool] = {}
    for name, entry in features.items():
        environments = entry.get("environments") if isinstance(entry, dict) else None
        value = environments.get(environment) if isinstance(environments, dict) else None
        if not isinstance(value, bool):
            raise ValueError("switch out of form")
        found[str(name)] = value
    return found


async def _switches(client: GitHubClient, repo: str, flags: Flags, ref: str) -> dict[str, bool] | None:
    """`switches` of the flags file at `ref`; `{}` when the file does not exist there, None when it does not read."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{flags.file}", params={"ref": ref})
    except GitHubError as error:
        return {} if error.kind == "not_found" else None
    content = answer.data.get("content") if isinstance(answer.data, dict) else None
    try:
        return None if not isinstance(content, str) else switches(base64.b64decode(content).decode(), flags.environment)
    except (ValueError, UnicodeDecodeError):
        return None


def switch_reason(names: tuple[str, ...], head: Mapping[str, bool], base: Mapping[str, bool]) -> str | None:
    """Why the switches do not keep the change out of production (module docstring, "Classes"), None when they do:
    `flag_missing` for a named switch the head's file lacks, `flag_on` for one that is on in production at the head
    or at the base, `features_changed` when the change switches any other feature on in production or removes one
    that was on."""
    for name in names:
        if name not in head:
            return "flag_missing"
        if head[name] is not False or base.get(name, False) is not False:
            return "flag_on"
    if any(on and not base.get(name, False) for name, on in head.items()):
        return "features_changed"
    if any(on and name not in head for name, on in base.items()):
        return "features_changed"
    return None


def used(names: tuple[str, ...], files: Iterable[Mapping[str, Any]], skip: Callable[[str], bool]) -> bool:
    """Whether every named switch appears as a word in a line the change adds to a file `skip` does not leave out (the
    flags file, the tests): the change reads the switch. A file whose patch GitHub does not show proves nothing."""
    added: list[str] = []
    for item in files:
        name, patch = item.get("filename"), item.get("patch")
        if not isinstance(name, str) or skip(name) or not isinstance(patch, str):
            continue
        added += [line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
    return all(any(re.search(rf"\b{re.escape(name)}\b", line) for line in added) for name in names)


async def _feature_reason(
    client: GitHubClient,
    repo: str,
    number: int,
    *,
    body: object,
    found: ChangeClass,
    tests: ChangeClass | None,
    head: str,
    base_ref: str,
) -> str | None:
    """Why a head declared `feature_off` is not in the class (`flag_*`, `features_changed`, `unread`), None when its
    switches keep it out of production (module docstring, "Classes")."""
    names, flags = declared_flags(body), found.flags
    if names is None or flags is None:
        return "flag_missing"
    at_head = await _switches(client, repo, flags, head)
    at_base = await _switches(client, repo, flags, base_ref)
    if at_head is None or at_base is None:
        return "unread"
    reason = switch_reason(names, at_head, at_base)
    if reason is not None:
        return reason
    try:
        files = [
            ops.obj(item) for item in await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
        ]
    except GitHubError:
        return "unread"

    def skip(path: str) -> bool:
        return path == flags.file or (tests is not None and tests.takes(path))

    return None if used(names, files, skip) else "flag_unused"


async def classify(
    client: GitHubClient,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    *,
    classes: Mapping[str, ChangeClass],
    paths: list[str] | None,
    head: str,
    base_ref: str,
) -> tuple[str, str | None]:
    """The class of the head and, for `none`, why (module docstring, "Classes"): a class of the paths alone first, else
    the class the text declares when its paths, its regression test or its switches hold. A declared class still needs
    the reviews' confirmation (`confirmation`, in `read_facts`)."""
    if not classes or not paths:
        return NO_CLASS, "no_classes" if not classes else "unread"
    by_paths = change_class(paths, classes)
    if by_paths != NO_CLASS:
        return by_paths, None
    body = pull.get("body")
    declared, why = declaration(body)
    found = None if declared is None else classes.get(declared)
    if declared is None or found is None:
        return NO_CLASS, why or "no_classes"
    if declared in PATH_CLASSES or not all(found.takes(path) for path in paths):
        return NO_CLASS, "paths"
    tests = classes.get("tests")
    if declared == "bugfix":
        proven = tests is not None and any(tests.takes(path) for path in paths)
        return ("bugfix", None) if proven or not found.regression_test else (NO_CLASS, "no_regression_test")
    reason = await _feature_reason(
        client, repo, number, body=body, found=found, tests=tests, head=head, base_ref=base_ref
    )
    return ("feature_off", None) if reason is None else (NO_CLASS, reason)


def _listed(section: object, key: str, absent: tuple[str, ...]) -> tuple[str, ...]:
    """A list of names of a section of the normalized trusted file (`load_pr_guard_config` checked its form), `absent`
    without it."""
    value = section.get(key) if isinstance(section, dict) else None
    return absent if value is None else tuple(value)


def release_rule_bases() -> frozenset[str] | None:
    """The bases of the release rule (spec 16 section 18.2) in the shipped approval policy: the bases that take only
    named heads; None when the policy does not load."""
    try:
        policy = approval_policy.load()
    except approval_policy.PolicyInvalid:
        return None
    return frozenset(name for name, base in policy.rule.bases.items() if base.heads is not None)


async def approval_state(client: GitHubClient, repo: str, head: str, policy: approval_policy.Policy) -> str:
    """The gate's verdict on the head (module docstring, `guard` of a repository whose guard is removed): the newest
    check run `check_name` that the App `check_app_id` created; a run of that name from any other App counts for
    nothing."""
    runs = await client.items(
        f"/repos/{repo}/commits/{head}/check-runs",
        key="check_runs",
        max_pages=APPROVAL_PAGES,
        query={"check_name": policy.check_name, "filter": "all"},
    )
    newest: Mapping[str, Any] | None = None
    for raw in runs:
        run = ops.obj(raw)
        app_data = run.get("app")
        app_id = app_data.get("id") if isinstance(app_data, dict) else None
        ident = run.get("id")
        if run.get("name") != policy.check_name or type(app_id) is not int or app_id != policy.check_app_id:
            continue
        if type(ident) is not int:
            return "failure"  # a run of the App without an ID cannot be ordered: no verdict to rely on
        if newest is None or ident > newest["id"]:
            newest = run
    if newest is None:
        return "missing"
    if newest.get("status") != "completed":
        return "pending"
    return "success" if newest.get("conclusion") == "success" else "failure"


async def guard_of(client: GitHubClient, repo: str, head: str, base_ref: str) -> tuple[str, str]:
    """`guard` and `guard_source` (module docstring): the gate's verdict (`approval`) where the shipped policy removed
    the repository's guard, else the guard's commit status (`status`, also when the policy does not load)."""
    name = approval_policy.GUARD_CHECK.replace(approval_policy.BASE_TOKEN, base_ref)
    try:
        policy = approval_policy.load()
    except approval_policy.PolicyInvalid:
        return "failure", "status"
    try:
        if policy.a38_for(repo)[1]:
            return await approval_state(client, repo, head, policy), "approval"
        found = await approval_gate.trusted_states(client, repo, head, (name,), policy.a38_accounts)
    except GitHubError:
        return "failure", "approval" if policy.a38_for(repo)[1] else "status"
    state = found.get(name)
    if state is None:
        return "missing", "status"
    return {"success": "success", "pending": "pending"}.get(state, "failure"), "status"


Lists = tuple[list[dict[str, Any]], list[dict[str, Any]]]


async def _lists(client: GitHubClient, repo: str, sha: str) -> Lists | None:
    """The check runs and statuses of a commit (`merge.checks_of`, each run with its check suite), None when they were
    read only in part or not at all."""
    try:
        found = await merge.checks_of(client, repo, sha, suites=True)
    except GitHubError:
        return None
    if found["truncated"] is True:
        return None
    return list(found["check_runs"]), list(found["statuses"])


def run_state(run: Mapping[str, Any]) -> str:
    """A check run of a named check: `pending` while it runs, `success` only for the conclusion `success` - a skipped,
    neutral, cancelled or other conclusion is `failure` (a named check that did not pass never passes)."""
    if run["status"] != "completed":
        return "pending"
    return "success" if run["conclusion"] == "success" else "failure"


def status_state(status: Mapping[str, Any]) -> str:
    """A commit status of a named check: `success` and `pending` as they are, any other state `failure`."""
    return {"success": "success", "pending": "pending"}.get(str(status["state"]), "failure")


def named_state(names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The state of the named checks over the runs and statuses (module docstring)."""
    if not names:
        return "none"
    states = []
    for name in names:
        found = [run_state(run) for run in runs if run["name"] == name]
        found += [status_state(status) for status in statuses if status["context"] == name]
        states.append(_worst(found) if found else "missing")
    for word in ("failure", "missing", "pending"):
        if word in states:
            return word
    return "success"


def required_lifecycle(
    config: Mapping[str, Any], base_ref: str, labels: frozenset[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The workflows and the checks the trusted file's `lifecycle` requires of the pull request (module docstring,
    `checks`), as `agent_cli.pr_lifecycle` selects them: `required_workflows`, each of `conditional_workflows` whose
    `base_branches` name the base or whose `labels_any` name a label of the pull request, and the `required_checks` of
    those workflows; nothing without a `lifecycle`. Whether it is `enabled` does not matter: what the repository
    requires holds for an automatic merge (`load_pr_guard_config` checked the form)."""
    lifecycle = config.get("lifecycle")
    if not isinstance(lifecycle, Mapping):
        return (), ()
    paths = set(lifecycle["required_workflows"])
    for condition in lifecycle.get("conditional_workflows", []):
        if base_ref in condition["base_branches"] or labels & set(condition["labels_any"]):
            paths.add(condition["workflow"])
    checks = lifecycle.get("required_checks", {})
    ordered = tuple(sorted(paths))
    return ordered, tuple(name for path in ordered for name in checks.get(path, []))


def check_matches(name: object, required: str) -> bool:
    """`agent_cli.pr_lifecycle.required_check_matches` (that module is not the runner's to import): the exact name, or
    the job of a reusable workflow, `<required> / <called>`; another prefix (`Testing` for `Test`) does not match."""
    return isinstance(name, str) and (name == required or name.startswith(required + " / "))


def _worst(states: Iterable[str]) -> str:
    """`failure` when a state is neither `success` nor `pending`, else `pending` when one is, else `success`."""
    found = set(states)
    if found - {"success", "pending"}:
        return "failure"
    return "pending" if "pending" in found else "success"


def required_state(names: tuple[str, ...], runs: list[dict[str, Any]], statuses: list[dict[str, Any]]) -> str:
    """The required checks over the runs and statuses of the head and the merge commit: each needs one, and every one
    of them `success` - a run that ended otherwise (skipped, neutral and cancelled too) or a status that is not
    `success` or `pending` is `failure`; a name without any, or one still running, `pending`. A skipped or neutral
    placeholder of a matrix job that never expanded (`${{` in its name) is no result (as Ready reads it)."""
    states: list[str] = []
    for required in names:
        found = [
            str(run["conclusion"]) if run["status"] == "completed" else "pending"
            for run in runs
            if check_matches(run["name"], required) and not placeholder(run)
        ]
        found += [str(status["state"]) for status in statuses if check_matches(status["context"], required)]
        states += found or ["pending"]
    return _worst(states)


def placeholder(run: Mapping[str, Any]) -> bool:
    """A skipped or neutral run of a matrix job that never expanded (`${{` in its name): the guard documents it as no
    result (`agent_cli.pr_lifecycle.is_unexpanded_github_expression`); one of the documented skips
    (`documented_skip`)."""
    return run["conclusion"] in {"skipped", "neutral"} and "${{" in str(run["name"])


CANCELLER_JOB = "nothing to run"
"""The one job of the canceller's called workflow (`ci-cancel-nothing.yml`, ADR-957 point 4): skipped by design, its
check run is named `nothing to run` or `<calling job> / nothing to run`."""


def documented_skip(run: Mapping[str, Any], ignored: frozenset[int]) -> bool:
    """A check run that is no result of the head (`ran_state`): a placeholder (`placeholder`), a run of a workflow the
    trusted lifecycle ignores (its check suite in `ignored`, `ignored_suites`), or - only for a run GitHub names no
    check suite for, where the suite cannot decide - the skipped `nothing to run` job of a canceller (`CANCELLER_JOB`).
    A run with a suite outside `ignored` is a result, whatever its name."""
    suite = run.get("suite")
    if placeholder(run) or (suite is not None and suite in ignored):
        return True
    name = str(run["name"])
    canceller = name == CANCELLER_JOB or name.endswith(" / " + CANCELLER_JOB)
    return suite is None and canceller and run["status"] == "completed" and run["conclusion"] == "skipped"


def ran_state(
    runs: list[dict[str, Any]],
    statuses: list[dict[str, Any]],
    verdicts: frozenset[str],
    ignored: frozenset[int] = frozenset(),
) -> str:
    """The state of every check of the head and the merge commit for an automatic merge (module docstring, `checks`):
    the documented skips are left out (`documented_skip`: placeholders, the runs of the lifecycle's ignored workflows
    `ignored`, the cancellers' `nothing to run`); `none` when no check ran - none at all, only such skips, or only the
    verdicts on the head (`verdicts`: the guard's status, the gate's check run and `agent/migrations`, which judge the
    pull request and test nothing) -, else each run `success` only (a skipped, neutral, cancelled or other conclusion is
    `failure`, one that still runs `pending`) and each status `success` only (`pending` while it waits, any other state
    `failure`), the verdicts included. Stricter than Ready's `merge.checks_state`, which takes skipped and neutral as
    passed: a head whose only check was skipped never merges by itself."""
    kept = [run for run in runs if not documented_skip(run, ignored)]
    ran = [run for run in kept if run["name"] not in verdicts]
    if not ran and all(status["context"] in verdicts for status in statuses):
        return "none"
    return _worst([run_state(run) for run in kept] + [status_state(status) for status in statuses])


def workflows_state(paths: tuple[str, ...], runs: list[dict[str, Any]]) -> str:
    """The required workflows over the workflow runs of the head and the merge commit (`_workflow_runs`): the newest run
    of each (`created_at`, then ID) decides, except a skipped one while an older run of it did work; only `success`
    passes, another conclusion is `failure`, a workflow without a run or whose run still goes `pending`. So the newest
    run that did work decides, and only without one the newest skipped run (`_newest`; of two runs at the same time the
    one GitHub listed first)."""
    states: list[str] = []
    for path in paths:
        own = [run for run in runs if run["path"] == path]
        worked = [run for run in own if not _skipped(run)]
        deciding = _newest(worked or own)
        if deciding is None or deciding["status"] != "completed":
            states.append("pending")
        else:
            states.append(str(deciding["conclusion"]))
    return _worst(states)


def _newest(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The run with the latest `created_at`, then the highest ID (`_workflow_runs`), read in GitHub's listing; None
    without a run."""
    found: dict[str, Any] | None = None
    for run in runs:
        if found is None or run["order"] > found["order"]:
            found = run
    return found


def _skipped(run: Mapping[str, Any]) -> bool:
    """A completed run GitHub concluded `skipped`: no job of it ran."""
    return bool(run["status"] == "completed" and run["conclusion"] == "skipped")


async def _workflow_runs(client: GitHubClient, repo: str, sha: str, number: int) -> list[dict[str, Any]]:
    """The workflow runs of a commit (`GET /actions/runs?head_sha=`); a run linked only to other pull requests is left
    out (no evidence for this one). `GitHubError` when the list does not read in its form or is longer than
    `WORKFLOW_PAGES` pages."""
    found = await client.items(
        f"/repos/{repo}/actions/runs", key="workflow_runs", max_pages=WORKFLOW_PAGES, query={"head_sha": sha}
    )
    runs: list[dict[str, Any]] = []
    for raw in found:
        item = ops.obj(raw)
        links = item.get("pull_requests")
        if isinstance(links, list) and links and not any(ops.obj(link).get("number") == number for link in links):
            continue
        ident, suite = item.get("id"), item.get("check_suite_id")
        runs.append(
            {
                "path": item.get("path"),
                "status": item.get("status"),
                "conclusion": item.get("conclusion"),
                "order": (str(item.get("created_at") or ""), ident if type(ident) is int else 0),
                "suite": suite if type(suite) is int else None,
            }
        )
    return runs


async def ignored_suites(
    client: GitHubClient, repo: str, number: int, config: Mapping[str, Any], shas: tuple[str, ...]
) -> frozenset[int] | None:
    """The check suites of the workflow runs of the head and the merge commit whose workflow the trusted file's
    `lifecycle.ignored_workflows` names (as `agent_cli.pr_lifecycle` leaves them out of Ready's inventory: the
    cancellers of ADR-957, the CI gate); their check runs are no result of the head (`ran_state`). Empty without a
    lifecycle or ignored workflows, without a read; None when the workflow runs do not read (fail closed)."""
    lifecycle = config.get("lifecycle")
    ignored = set(lifecycle.get("ignored_workflows", [])) if isinstance(lifecycle, Mapping) else set()
    if not ignored:
        return frozenset()
    try:
        runs = [run for sha in shas for run in await _workflow_runs(client, repo, sha, number)]
    except GitHubError:
        return None
    return frozenset(run["suite"] for run in runs if run["path"] in ignored and run["suite"] is not None)


async def migrations_state(client: GitHubClient, repo: str, base_ref: str, statuses: list[dict[str, Any]]) -> str:
    """`undeclared`, or the head's status `agent/migrations` (module docstring)."""
    try:
        declared = bool(await migration_numbers.read_series(client, repo, base_ref))
    except migration_numbers.SeriesError:
        declared = True  # a declaration that does not fit is a declaration: its status decides
    if not declared:
        return "undeclared"
    found = [status["state"] for status in statuses if status["context"] == MIGRATIONS]
    if not found:
        return "missing"
    return {"success": "success", "pending": "pending"}.get(found[0], "failure")


def changes_requested(reviews: Iterable[tuple[str | None, str, str | None]]) -> bool:
    """A `CHANGES_REQUESTED` that is still its author's newest decisive review (oldest first); an author GitHub does not
    name counts on its own."""
    newest: dict[str, str] = {}
    for author, state, _commit in reviews:
        if state in DECISIVE:
            newest[author or ""] = state
    return "CHANGES_REQUESTED" in newest.values()


def duties_apart(merger: int, commits: Iterable[Mapping[str, Any]]) -> bool:
    """Whether the merge account's GitHub user is neither the author nor the committer of any commit of the pull
    request (GitHub's `author` and `committer` users; a commit whose e-mail GitHub maps to no user names none)."""
    for commit in commits:
        for role in ("author", "committer"):
            user = commit.get(role)
            if isinstance(user, dict) and user.get("id") == merger:
                return False
    return True


async def criteria_hold(
    client: GitHubClient,
    pool: Any,
    settings: WorkgroupSettings,
    *,
    wg_id: str,
    repo: str,
    number: int,
    head: str,
    checks_state: str,
    approvals: frozenset[str],
    merger: int | None,
    people: frozenset[int] | None,
) -> bool:
    """Decision D4 for the merge account, always (`duties_apart`), then ADR-094 sections 5-6 for it
    (`criteria.refusal`; the merger is no session, so no verdict is its own and it made no commit of a session)."""
    if merger is None or people is None or merger in people:
        return False
    listed = [ops.obj(item) for item in await client.items(f"/repos/{repo}/pulls/{number}/commits")]
    if len(listed) >= MAX_COMMITS or not duties_apart(merger, listed):
        return False
    wanted, separate = settings.merge_criteria, settings.separate_duties
    committers: frozenset[str] = frozenset()
    verdicts: tuple[store.Verdict, ...] = ()
    if separate or wanted.passed_verdicts > 0:
        shas = {str(item.get("sha")).lower() for item in listed}
        async with store_session(pool) as conn:
            committers = frozenset(await store.committers(conn, wg_id, shas))
            verdicts = tuple(await store.verdicts(conn, wg_id, repo, number, kept=True))
    facts = criteria.Facts(
        head_sha=head,
        session_id="",
        verdicts=verdicts,
        committers=committers,
        checks_state=checks_state,
        approvals=approvals,
    )
    return criteria.refusal(wanted, separate, facts) is None


async def changed_paths(client: GitHubClient, repo: str, number: int, changed: object) -> list[str] | None:
    """Every path the pull request changes (and the old path of a rename); None when GitHub's list may be cut."""
    files = await client.items(f"/repos/{repo}/pulls/{number}/files", max_pages=FILE_PAGES)
    if len(files) >= MAX_FILES or not isinstance(changed, int) or len(files) < changed:
        return None
    found: list[str] = []
    for raw in files:
        item = ops.obj(raw)
        found += [name for name in (item.get("filename"), item.get("previous_filename")) if isinstance(name, str)]
    return found


async def _paths(client: GitHubClient, repo: str, number: int, pull: Mapping[str, Any]) -> list[str] | None:
    """`changed_paths`, None also when the list does not read."""
    try:
        return await changed_paths(client, repo, number, pull.get("changed_files"))
    except GitHubError:
        return None


def _ms(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _time(value: object) -> datetime | None:
    """A time of GitHub's answer with its zone, else None."""
    try:
        found = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


async def push_time(client: GitHubClient, repo: str, branch: object, head: str) -> datetime | None:
    """The newest time GitHub's repository activity of `branch` (newest first, one page) names for a change that set
    the branch to `head` - GitHub's own clock, unlike a commit's dates; None when there is none or it does not read."""
    if not branch_valid(branch):
        return None
    params: dict[str, str | int] = {"ref": f"refs/heads/{branch}", "per_page": 100}
    try:
        found = (await client.request("GET", f"/repos/{repo}/activity", params=params)).data
    except GitHubError:
        return None
    times = [
        _time(item.get("timestamp"))
        for item in (found if isinstance(found, list) else [])
        if isinstance(item, dict) and item.get("after") == head
    ]
    known = [stamp for stamp in times if stamp is not None]
    return max(known) if known else None


async def head_time(client: GitHubClient, repo: str, head: str, branch: object) -> str:
    """`head_at` (module docstring): the newest of the head commit's committer time and its push time; the time of the
    read without a push time."""
    pushed = await push_time(client, repo, branch, head)
    if pushed is None:
        return _ms(datetime.now(UTC))
    try:
        data = ops.obj((await client.request("GET", f"/repos/{repo}/commits/{head}")).data)
        committed = _time(ops.obj(ops.obj(data.get("commit")).get("committer")).get("date"))
    except GitHubError:
        committed = None
    return _ms(pushed if committed is None else max(pushed, committed))


class FactsApi(approval_gate.GateApi):
    """The guard's synchronous interface on the merge account's client (`approval_gate.GateApi`): its own user is the
    App's bot for a company App, else the account `GET /user` names."""

    def resolve_own_user(self) -> tuple[int, str]:
        if self.client.company_app:
            return super().resolve_own_user()
        status, data, _headers = self.request("GET", "/user")
        found = data if isinstance(data, dict) else {}
        user, login = found.get("id"), found.get("login")
        if status != 200 or type(user) is not int or not isinstance(login, str):
            raise GuardError("guard identity unavailable")
        return user, login


def hold_state(status: str, hold: Any, *, draft: bool, head: str, first_head: str, first_created_at: str) -> str:
    """The draft hold as `agent_cli.pr_lifecycle._draft_hold_state` classifies it and lifecycle reconciliation lets it
    hold (that module is not the runner's to import): a hold is released by a first-run review comment that names the
    current head and is newer than it. `load_draft_hold`'s `pending` - no person's hold, and the newest draft or ready
    event is a Ready - holds only while the pull request is a draft (`draft`: the timeline has not caught up), as
    reconciliation holds it; a ready pull request it leaves unheld, else every pull request that ever was a draft would
    wait forever."""
    from agent_cli.a38_review import _utc  # noqa: PLC0415 - the guard's own time reader

    if status == "pending":
        return "pending" if draft else "none"
    if status != "ok":
        return "unavailable"
    if hold is None:
        return "none"
    named, held = _utc(first_created_at) if first_created_at else None, _utc(hold.created_at)
    released = bool(first_head) and first_head == head and named is not None and held is not None and named > held
    return "none" if released else "held"


def judged(comment: Mapping[str, Any] | None, head: str) -> str:
    """A counted review comment judged for an automatic merge of `head`: `clean` when its block names exactly `head`
    (without case) and reports the integer defects 0, `defects` when it names `head` and any other integer, `missing`
    without a comment, for a block that does not parse, that names another head - an ancestor the guard lets the review
    cover as well - or whose defects are no integer (a bool `false` is none)."""
    from agent_cli.a38_review import ReviewError, parse_review_block  # noqa: PLC0415

    if comment is None:
        return "missing"
    try:
        payload = parse_review_block(str(comment.get("body") or ""))
    except ReviewError:
        return "missing"
    named, defects = payload.get("head"), payload.get("defects")
    if not isinstance(named, str) or named.lower() != head.lower() or type(defects) is not int:
        return "missing"
    return "clean" if defects == 0 else "defects"


def review2_of(status: str, comment: Mapping[str, Any] | None, head: str, model: str | None = None) -> str:
    """`review2` of the guard's selection of the newest second run (module docstring): the one review rule of every
    merge (`review_rule.review2_of`, no waiver, exactly `head` with the integer defects 0, as `github.merge` applies
    it) in the words of the contract - a stale run, one of an older head, one whose defects are no integer or one of
    another model than `model` is `missing`."""
    found = review_rule.review2_of(status, comment, model, head=head)
    return found if found in ("clean", "defects") else "missing"


def review1_of(first: Mapping[str, Any] | None, head: str) -> str:
    """`review1` of the guard's choice of the first run (`select_review_comment`, module docstring): its judgement on
    exactly `head` (`judged`) - `clean` for a counted comment that names the head and reports defects 0, `defects` for
    one with any, `missing` without one, for a block that does not parse or for one of another head.

    It is not `label_ci.review1_head`, the rule of the CI gate `ci-after-review-1.yml`: the merge needs the Review 1 the
    guard counts (the guard's own choice of comment, poster and head, `select_review_comment`: a comment of the pull
    request's author), while the gate judges the poster by its author association or the platform App's allowlist. The
    hub's start of the gate is a `workflow_dispatch`, whose script reads the block as strict JSON, so a spaced
    `"defects": 0` starts the light checks as well; only the gate's `issue_comment` trigger asks for the compact text.
    A clean comment of an author the gate does not count (another bot) is clean here but starts no light checks
    (`docs/platform/runbooks/auto-merge.md`, "Missing light checks")."""
    return judged(first, head)


@dataclass(frozen=True)
class Guarded:
    """What the guard's readers give (`guard_sync`): `draft_hold` and `review2`, the merge account's own GitHub user
    (`merger` and its login `merger_login`, None when it cannot be resolved) and the people of the head it must not be
    (`people`: the pull request's author and the posters of the Review 1 and Review 2 comments the guard counts; None
    when they cannot be read)."""

    draft_hold: str
    review2: str
    merger: int | None = None
    people: frozenset[int] | None = None
    merger_login: str | None = None
    review1: str = "missing"
    """`review1_of` the guard's choice of the first run; `missing` when the review's facts did not read."""
    confirmed: str | None = None
    """The class both counted review comments confirm (`confirmation`, ADR-1276); None when they do not agree on one
    or cannot be read."""


def poster(comment: Mapping[str, Any]) -> int | None:
    """The GitHub user ID of a comment's poster; None when it names none in its form."""
    user = comment.get("user")
    ident = user.get("id") if isinstance(user, dict) else None
    return ident if type(ident) is int else None


def people_of(author_id: object, comments: Iterable[Mapping[str, Any] | None]) -> frozenset[int] | None:
    """The author and the posters of the counted review comments (`comments`, None for a run without one); None when one
    of them names no user."""
    if type(author_id) is not int:
        return None
    found = {author_id}
    for comment in comments:
        if comment is None:
            continue
        ident = poster(comment)
        if ident is None:
            return None
        found.add(ident)
    return frozenset(found)


def guard_sync(api: FactsApi, repo: str, number: int, head: str, config: Mapping[str, Any]) -> Guarded:
    """The guard's facts as it reads them (`Guarded`; synchronous: in a worker thread) with the guard's selection
    functions, not its whole judgement of Ready: no reduced review's cover (`a38_review._reduced_review_cover`,
    ADR-1193), so a Review 2 counts only for exactly `head` (ADR-1153). Any failure of the guard's code is the failing
    value, only a transient GitHub failure is raised."""
    from agent_cli import a38_guard, a38_review, readme_only  # noqa: PLC0415

    guard: Any = api
    try:
        snap = a38_guard.fetch_pull(guard, repo, number)
        guard_id, guard_login = api.resolve_own_user()
    except Transient:
        raise
    except Exception:  # fail closed: the guard's code may raise anything on an answer it does not expect
        return Guarded("unavailable", "missing")
    review1, review2, first_head, first_created_at = "missing", "missing", "", ""
    people: frozenset[int] | None = None
    confirmed: str | None = None
    try:
        comments = a38_guard.collect_comments(guard, repo, number)
        markdown_only = readme_only.pull_markdown_and_guard_docs(api, repo, number)[0]
        rules_bound = a38_review.review_rules_bound(api, repo, snap.base_sha)
        committed_at = a38_review._head_committed_at(api, repo, head)
        if rules_bound is not None and committed_at is not None and snap.head_sha == head:
            covered, unread, stale = a38_review._covering_review_heads(
                api, repo, head, comments, base_sha=snap.base_sha, author_id=snap.author_id, guard_user_id=guard_id
            )
            covered[head] = committed_at
            args: dict[str, Any] = {
                "author_id": snap.author_id,
                "guard_user_id": guard_id,
                "committed_at": committed_at,
                "head": head,
                "markdown_only": markdown_only,
                "rules_bound": rules_bound,
                "covered_at": covered,
                "ancestry_unavailable": unread,
                "stale_heads": stale,
            }
            first, _reasons = a38_review.select_review_comment(comments, **args)
            review1 = review1_of(first, head)
            status, second = a38_review._second_run_selection(comments, **args)
            review2 = review2_of(status, second, head, review_rule.central_model(repo, snap.base_ref))
            people = people_of(snap.author_id, (first, second))
            confirmed = confirmation((first, second))
            if first is not None:
                record: dict[str, Any] = {}
                a38_review._record_review_comment(record, "first", first)
                first_head, first_created_at = record.get("first_head", ""), record.get("first_created_at", "")
    except Transient:
        raise
    except Exception:  # the review's facts fail closed; the hold is still read
        review1, review2, people, confirmed = "missing", "missing", None, None
    try:
        status, hold = a38_guard.load_draft_hold(guard, repo, number, guard_user_id=guard_id)
    except Transient:
        raise
    except Exception:
        return Guarded("unavailable", review2, guard_id, people, guard_login, review1, confirmed)
    found = hold_state(
        status, hold, draft=snap.draft, head=head, first_head=first_head, first_created_at=first_created_at
    )
    return Guarded(found, review2, guard_id, people, guard_login, review1, confirmed)


async def _branches(client: GitHubClient, repo: str, pull: Mapping[str, Any]) -> tuple[str, str]:
    """The base branch and the repository's default branch (the pull request names it, else `GET /repos/{r}`)."""
    base = ops.obj(pull.get("base"))
    base_ref, default = base.get("ref"), ops.obj(base.get("repo")).get("default_branch")
    if not branch_valid(default):
        default = ops.obj((await client.request("GET", f"/repos/{repo}")).data).get("default_branch")
    if not branch_valid(base_ref) or not branch_valid(default):
        raise ops.invalid()
    return str(base_ref), str(default)


def _fork(pull: Mapping[str, Any], repo: str) -> bool:
    """The head's repository is not the base's (a deleted fork names none)."""
    head_repo = ops.obj(pull.get("head")).get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    return not isinstance(name, str) or name.lower() != repo.lower()


def _labels(pull: Mapping[str, Any]) -> frozenset[str]:
    """The names of the pull request's labels (none when GitHub lists none in its form)."""
    found = pull.get("labels")
    if not isinstance(found, list):
        return frozenset()
    return frozenset(name for name in (ops.obj(label).get("name") for label in found) if isinstance(name, str))


async def lifecycle_of(
    client: GitHubClient,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    shas: tuple[str, ...],
    base_ref: str,
    lists: Lists,
) -> tuple[str, bool]:
    """What the trusted `lifecycle` requires (`required_lifecycle`) over the head and the merge commit, and
    `light_missing` (module docstring): the state is `success` also when it requires nothing, and the workflow runs are
    read only when it names a workflow (`failure` when they or the labels do not read); `light_missing` is whether a
    required workflow has no run at all on the head or the merge commit - false when the lifecycle requires none or the
    runs do not read."""
    try:
        paths, names = required_lifecycle(config, base_ref, _labels(pull))
        if not paths:
            return "success", False
        runs = [run for sha in shas for run in await _workflow_runs(client, repo, sha, number)]
    except GitHubError:
        return "failure", False
    missing = any(all(run["path"] != path for run in runs) for path in paths)
    return _worst((workflows_state(paths, runs), required_state(names, *lists))), missing


def own_verdicts(base_ref: str) -> frozenset[str]:
    """The names of the verdicts on A38 themselves (module docstring, `red_checks`): the guard's status
    `A38 / report (<base>)` and the gate's check run `check_name` of the shipped approval policy; only the guard's when
    the policy does not load, so the gate's run then counts like any check (fail closed)."""
    names = {approval_policy.GUARD_CHECK.replace(approval_policy.BASE_TOKEN, base_ref)}
    with contextlib.suppress(approval_policy.PolicyInvalid):
        names.add(approval_policy.load().check_name)
    return frozenset(names)


def red_checks(lists: Lists, base_ref: str) -> bool:
    """`red_checks` (module docstring): a check run or status of the lists failed (`merge.checks_state`) other than the
    verdicts on A38 (`own_verdicts`), which stay red while the light checks are missing."""
    names = own_verdicts(base_ref)
    runs = [run for run in lists[0] if run["name"] not in names]
    statuses = [status for status in lists[1] if status["context"] not in names]
    return merge.checks_state(runs, statuses) == "failure"


def checks_with(state: str, required: str) -> str:
    """The `checks` fact of Ready's state of every check and the state of what the lifecycle requires."""
    if state == "none" and required == "success":
        return "none"
    return _worst(("success" if state == "none" else state, required))


async def _check_facts(
    client: GitHubClient,
    repo: str,
    number: int,
    pull: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    head: str,
    base_ref: str,
    order: Order,
) -> dict[str, Any]:
    """`checks`, `migrations` and `named_checks` (module docstring)."""
    merge_sha = pull.get("merge_commit_sha")
    other = merge_sha if isinstance(merge_sha, str) and ops.SHA_RE.fullmatch(merge_sha) else head
    head_lists = await _lists(client, repo, head)
    merge_lists: Lists | None = ([], []) if other == head else await _lists(client, repo, other)
    both = None
    if head_lists is not None and merge_lists is not None:
        both = (head_lists[0] + merge_lists[0], head_lists[1] + merge_lists[1])
    try:
        migrations = "failure" if head_lists is None else await migrations_state(client, repo, base_ref, head_lists[1])
    except GitHubError:
        migrations = "failure"
    checks, light_missing = "failure", False
    if both is not None:
        shas = (head,) if other == head else (head, other)
        required, light_missing = await lifecycle_of(
            client, repo, number, pull, config, shas=shas, base_ref=base_ref, lists=both
        )
        ignored = await ignored_suites(client, repo, number, config, shas)
        if ignored is not None:  # workflow runs that do not read leave `checks` `failure` (fail closed)
            checks = checks_with(ran_state(*both, own_verdicts(base_ref) | {MIGRATIONS}, ignored), required)
    return {
        "checks": checks,
        "light_missing": light_missing,
        "red_checks": True if both is None else red_checks(both, base_ref),
        "migrations": migrations,
        "named_checks": "none"
        if not order.checks
        else ("failure" if both is None else named_state(order.checks, *both)),
    }


async def may_write(client: GitHubClient, repo: str, login: str) -> bool:
    """Whether GitHub names `login` a collaborator with write, maintain or admin permission on the repository
    (`GET /repos/{r}/collaborators/{login}/permission`, its `role_name` or `permission`); one that does not read is
    not."""
    try:
        data = ops.obj((await client.request("GET", f"/repos/{repo}/collaborators/{login}/permission")).data)
    except GitHubError:
        return False
    return data.get("role_name") in WRITE_ROLES or data.get("permission") in WRITE_ROLES


async def writers(
    client: GitHubClient, repo: str, approvers: frozenset[str], merger_login: str | None
) -> frozenset[str]:
    """The approvers that count (module docstring, `approvals`): those who may write the repository (`may_write`, at
    most `MAX_APPROVALS` read, in the order of their logins), never the merge account itself - none while its own
    login is unknown."""
    if merger_login is None:
        return frozenset()
    others = sorted(login for login in approvers if login.lower() != merger_login.lower())
    return frozenset([login for login in others[:MAX_APPROVALS] if await may_write(client, repo, login)])


async def _review_facts(
    client: GitHubClient,
    pool: Any,
    settings: WorkgroupSettings,
    *,
    target: Target,
    head: str,
    checks: str,
    guarded: Guarded,
) -> dict[str, Any]:
    """`changes_requested`, `approvals` and `criteria` (module docstring)."""
    try:
        reviews = [key for _entry, key in await merge._reviews(client, target.repo, target.number)]
        requested = changes_requested(reviews)
        approvers = await writers(client, target.repo, criteria.approvals_of(reviews, head), guarded.merger_login)
    except GitHubError:
        requested, approvers = True, frozenset()
    try:
        holds = await criteria_hold(
            client,
            pool,
            settings,
            wg_id=target.wg_id,
            repo=target.repo,
            number=target.number,
            head=head,
            checks_state=checks,
            approvals=approvers,
            merger=guarded.merger,
            people=guarded.people,
        )
    except GitHubError:
        holds = False
    count = len(approvers)
    return {
        "changes_requested": requested,
        "approvals": count if count < MAX_APPROVALS else MAX_APPROVALS,
        "criteria": holds,
    }


class Refusal(Exception):
    """A refusal of `github.merge`'s own checks (`merge._decide`'s `failure`): its operation error code."""

    def __init__(self, code: str, *, message: str = "", **_: Any) -> None:
        super().__init__(message)
        self.code = code


def merger_session(target: Target) -> records.LocalSession:
    """The merger as `github.merge`'s checks see it: no session (the ID is empty, so no verdict or commit is the
    merger's own, ADR-695 section 10 point 5), in the link's workgroup."""
    return records.LocalSession(
        id="",
        task_id=target.task_id,
        org_id="",
        wg_id=target.wg_id,
        vm_id=None,
        parent_id=None,
        depth=0,
        state="running",
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=None,
        created_at=NO_TIME,
        ready_at=None,
        ended_at=None,
    )


def _params(target: Target, head: str) -> dict[str, Any]:
    return {"repo": target.repo, "number": target.number, "head_sha": head}


async def gate_passes(
    client: GitHubClient,
    pool: Any,
    settings: WorkgroupSettings,
    *,
    target: Target,
    head: str,
    gate: merge.Gate | None,
) -> bool:
    """Whether agent CI's merge gate of a gated repository lets the head merge, read by `github.merge`'s own checks
    (`merge._decide` with the gate and none of the workgroup's rules, which `criteria` reads); true for a repository
    without the gate. Any refusal, or a read that fails, holds the merge."""
    if gate is None:
        return True
    only = replace(settings, merge_criteria=MergeCriteria(), separate_duties=False, protected_branches=())
    try:
        await merge._decide(
            client,
            pool=pool,
            session=merger_session(target),
            settings=only,
            params=_params(target, head),
            failure=Refusal,
            gate=gate,
        )
    except (Refusal, GitHubError):
        return False
    return True


async def light_passes(client: GitHubClient, repo: str, number: int, head: str) -> bool:
    """Whether the light-check rule of every merge lets the head merge (`checks_rule.refusal`, as `github.merge`
    judges it); a refusal or a read that fails holds the merge."""
    try:
        await checks_rule.refusal(client, repo, number, head=head, failure=Refusal)
    except (Refusal, GitHubError):
        return False
    return True


async def text_keeps(client: GitHubClient, repo: str, number: int, pull: Mapping[str, Any]) -> bool:
    """Whether the pull request's title and text keep the binding rule of its repository (`pull_text`, as
    `merge.text_refusal` judges them); a rule or file list that does not read does not."""
    try:
        return not pull_text.judged(pull, await pull_text.facts_of(client, repo, number, pull))
    except GitHubError:
        return False


UNCLASSED: Mapping[str, Any] = {
    "open": False,
    "draft": True,
    "fork": True,
    "draft_hold": "unavailable",
    "base_listed": False,
    "base_release": True,
    "base_default": True,
    "base_excluded": True,
    "base_release_rule": True,
    "guard": "missing",
    "review2": "missing",
    "checks": "failure",
    "migrations": "failure",
    "mergeable": False,
    "changes_requested": True,
    "criteria": False,
    "protected": True,
    "approvals": 0,
}
"""Every fact but the class at its failing value: the facts of a head in no class, which are not read (module
docstring, "Classes")."""


def unclassed(target: Target, order: Order, head: str, base_ref: str, reason: str | None = None) -> Read:
    """The facts of a head in no class (`UNCLASSED`, `change_class` `none` with `class_reason`, `head_at` the time of
    the read)."""
    facts: dict[str, Any] = {
        **UNCLASSED,
        "named_checks": "failure" if order.checks else "none",
        "head_at": _ms(datetime.now(UTC)),
        "change_class": NO_CLASS,
        "class_reason": reason or "unread",
    }
    keys = {
        "head_key": prnotice.head_key(target.keys.head, head_sha=head, tag=target.tag),
        "facts_key": prnotice.facts_key(target.keys.facts, facts=facts, head_sha=head, tag=target.tag),
    }
    return Read({**keys, **facts}, head, base_ref)


async def merge_methods(client: GitHubClient, repo: str, base_ref: str) -> list[str]:
    """`merge_methods` (module docstring, owner decision of 2026-12-14): the methods GitHub allows on the base - a
    repository setting that is `false` forbids its method, and every `pull_request` rule of the rulesets active on the
    base (`GET /repos/{r}/rules/branches/{base}`) that names `allowed_merge_methods` allows only those. A setting GitHub
    does not show to the account restricts nothing, but at least one source must name the methods: with neither a
    setting nor such a rule, or with an answer that does not read, none (the hub then orders nothing).

    The methods and their settings are `github.merge`'s (`merge.METHODS`, `merge.SETTING_OF`). The reading is not
    `merge.base_rules`: that one only words a refusal after the fact, so it allows every method when nothing names one,
    reads a missing ruleset list (`404`) or an `allowed_merge_methods` out of form as no limit and raises on any other
    failure; the hub orders a merge on this fact, so it fails closed on each of them."""
    try:
        data = ops.obj((await client.request("GET", f"/repos/{repo}")).data)
        params: dict[str, str | int] = {"per_page": 100}
        rules = (await client.request("GET", f"/repos/{repo}/rules/branches/{base_ref}", params=params)).data
        if not isinstance(rules, list):
            raise ops.invalid()
        flags = {method: data.get(flag) for method, flag in merge.SETTING_OF.items()}
        allowed = {method for method, value in flags.items() if value is not False}
        known = any(isinstance(value, bool) for value in flags.values())
        for raw in rules:
            rule = ops.obj(raw)
            named = ops.obj(rule.get("parameters") or {}).get("allowed_merge_methods")
            if rule.get("type") != "pull_request" or named is None:
                continue
            if not isinstance(named, list):
                raise ops.invalid()
            allowed &= set(named)
            known = True
    except GitHubError:
        return []
    return [method for method in merge.METHODS if method in allowed] if known else []


async def migration_files(client: GitHubClient, repo: str, base_ref: str, paths: list[str] | None) -> bool:
    """`migration_files` (module docstring): a changed path (or the old path of a rename) is a `.sql` file directly in
    a series directory the base declares (`migration_numbers.relevant`); true when the declaration does not fit or does
    not read, or the file list may be cut."""
    if paths is None:
        return True
    try:
        series = await migration_numbers.read_series(client, repo, base_ref)
    except (migration_numbers.SeriesError, GitHubError):
        return True
    return migration_numbers.relevant(series, [migration_numbers.Change(path, "modified") for path in paths])


async def class_first(
    client: GitHubClient, repo: str, number: int, pull: Mapping[str, Any], *, head: str, refs: tuple[str, str]
) -> tuple[str, str | None, list[str] | None]:
    """The class of the head, why it is in none, and the changed paths it read (module docstring, "Classes"): the
    trusted classes of the default branch's tip (`refs`: the base and the default branch), the paths only when the
    repository names classes (`classify`)."""
    base_ref, default = refs
    classes = await classes_of(client, repo, default)
    paths = await _paths(client, repo, number, pull) if classes else None
    found, why = await classify(client, repo, number, pull, classes=classes, paths=paths, head=head, base_ref=base_ref)
    return found, why, paths


async def read_facts(
    client: GitHubClient,
    *,
    pool: Any,
    settings: WorkgroupSettings,
    target: Target,
    order: Order,
    gate: merge.Gate | None = None,
    names: tuple[frozenset[str], frozenset[str]] | None = None,
) -> Read:
    """The facts of the pull request's current head (module docstring); `GitHubError`, `Unread` or `Moved` when there
    are none. `gate`: the merge gate of agent CI of a gated repository (`merge.gate_of`); `names`: the release branches
    the hub sends (`merge_release.release_names`; None: `head_release` is true)."""
    repo, number = target.repo, target.number
    pull = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE)
    base_ref, default = await _branches(client, repo, pull)
    found_class: str | None = None
    if order.by_class:
        # the class first (module docstring, "Classes"): a head in no class needs no other read
        found_class, why, paths = await class_first(client, repo, number, pull, head=head, refs=(base_ref, default))
        if found_class == NO_CLASS:
            return unclassed(target, order, head, base_ref, why)
    else:
        paths = await _paths(client, repo, number, pull)
    config = await trusted_config(client, repo, default)
    section = config.get("auto_merge")
    bases = _listed(section, "bases", DEFAULT_BASES)
    own_protected = _listed(section, "protected_paths", ())
    excluded = _listed(config.get("a38"), "exclude", ())
    rule_bases = release_rule_bases()
    measured = None if names is None else merge_release.release_facts(merge_release.branches_of(pull, repo), names)
    facts: dict[str, Any] = {
        "open": pull.get("state") == "open" and pull.get("merged") is not True,
        "draft": pull.get("draft") is True,
        "fork": _fork(pull, repo),
        "base_listed": base_ref in bases,
        "base_release": base_ref in order.release_bases,
        "base_default": base_ref == default,
        "base_excluded": base_ref in excluded,
        "base_release_rule": rule_bases is None or base_ref in rule_bases,
        "mergeable": pull.get("mergeable") is True and pull.get("mergeable_state") == "clean",
    }
    facts["guard"], guard_source = await guard_of(client, repo, head, base_ref)
    facts.update(await _check_facts(client, repo, number, pull, config, head=head, base_ref=base_ref, order=order))
    light_missing, red = facts.pop("light_missing"), facts.pop("red_checks")
    if not await gate_passes(client, pool, settings, target=target, head=head, gate=gate):
        facts["checks"] = "failure"  # agent CI's merge gate holds the merge as `github.merge` would
    if not await light_passes(client, repo, number, head):
        facts["checks"] = "failure"  # the light-check rule holds the merge as `github.merge` would (`checks_rule`)
    api = FactsApi(client, asyncio.get_running_loop())
    try:
        guarded = await asyncio.to_thread(guard_sync, api, repo, number, head, config)
    except Transient as transient:
        raise transient.error from None
    facts["draft_hold"], facts["review2"] = guarded.draft_hold, guarded.review2
    facts.update(
        await _review_facts(client, pool, settings, target=target, head=head, checks=facts["checks"], guarded=guarded)
    )
    if protected(base_ref, settings.protected_branches):
        facts["criteria"] = False  # `github.merge` refuses a base the workgroup protects (`branch_protected`)
    text = await text_keeps(client, repo, number, pull)
    if not text:
        facts["criteria"] = False  # `github.merge` refuses a text that breaks the repository's rule (`text_refusal`)
    facts["protected"] = paths is None or matches(paths, (*order.protected_paths, *own_protected))
    facts["head_at"] = await head_time(client, repo, head, ops.obj(pull.get("head")).get("ref"))
    if found_class in DECLARED_CLASSES and guarded.confirmed != found_class:
        # a declared class counts only once Review 1 and Review 2 of this head both confirm it (ADR-1276)
        facts["change_class"], facts["class_reason"] = NO_CLASS, "unconfirmed"
    elif found_class is not None:
        facts["change_class"] = found_class
    if order.finished:  # the facts of the owner's rule of 2026-12-14 (module docstring, "Finished")
        facts.update(
            {
                "head_release": measured is None or measured["head_release"] is not False,
                "review1": guarded.review1,
                "guard_source": guard_source,
                "migration_files": await migration_files(client, repo, base_ref, paths),
                "wording": text,
                "merge_methods": await merge_methods(client, repo, base_ref),
                "light_missing": light_missing,
                "red_checks": red,
            }
        )
    again = ops.obj((await client.request("GET", f"/repos/{repo}/pulls/{number}")).data)
    if ops.obj(again.get("head")).get("sha") != head:
        raise Moved
    keys = {
        "head_key": prnotice.head_key(target.keys.head, head_sha=head, tag=target.tag),
        "facts_key": prnotice.facts_key(target.keys.facts, facts=facts, head_sha=head, tag=target.tag),
    }
    return Read({**keys, **facts}, head, base_ref)


# -- the device's records ----------------------------------------------------------------------------------------------

BEGIN = (
    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, head_key) VALUES (%s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (id) DO NOTHING RETURNING id"
)
UNBEGUN = (
    "INSERT INTO runner.auto_merge_attempt (id, task_id, wg_id, epoch, tag, outcome, done_at)"
    " VALUES (%s, %s, %s, %s, %s, 'outdated', now()) ON CONFLICT (id) DO NOTHING RETURNING id"
)
FINISH = "UPDATE runner.auto_merge_attempt SET outcome = %s, code = %s, done_at = now() WHERE id = %s"
UNREPORTED = (
    "SELECT id::text, outcome, code, head_key FROM runner.auto_merge_attempt WHERE wg_id = %s AND epoch = %s"
    " AND tag = %s AND reported_at IS NULL ORDER BY created_at, id LIMIT 1"
)
ACKNOWLEDGE = (
    "UPDATE runner.auto_merge_attempt SET reported_at = now() WHERE id = ANY(%s::uuid[]) AND outcome IS NOT NULL"
    " AND reported_at IS NULL"
)
SETTLED_TARGET = "/v1/device/auto-merge-attempts"
"""The hub's route that names the attempts it no longer awaits (module docstring, "Settled")."""
SETTLE_PAGE = 100
"""The IDs of one question (the route's `ids`, at most 100)."""
OPEN = "SELECT id::text FROM runner.auto_merge_attempt WHERE reported_at IS NULL ORDER BY created_at, id LIMIT %s"
SETTLE = "UPDATE runner.auto_merge_attempt SET reported_at = now() WHERE id = ANY(%s::uuid[]) AND reported_at IS NULL"


async def begin(env: SessionEnv, target: Target, attempt: Attempt) -> bool:
    """Write the attempt's row with the head key it was ordered for (`outcome_of` settles a row without an outcome only
    by a merge of exactly that head); False when it has one already (carried out before: never again)."""
    row = (attempt.id, target.task_id, target.wg_id, target.epoch, target.tag, attempt.head_key)
    async with env.transaction() as conn:
        cur = await conn.execute(BEGIN, row)
        return await cur.fetchone() is not None


async def unbegun(env: SessionEnv, target: Target, attempt_id: str) -> bool:
    """A pending attempt this device has no row for was never begun here: its row is written `outdated` (module
    docstring, "Pending attempt"), so `begin` refuses the ID ever after; True when it was written, False when the
    device has a row for it (kept as it is)."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNBEGUN, (attempt_id, target.task_id, target.wg_id, target.epoch, target.tag))
        return await cur.fetchone() is not None


async def finish(env: SessionEnv, attempt_id: str, outcome: str, code: str | None) -> None:
    async with env.transaction() as conn:
        await conn.execute(FINISH, (outcome, code, attempt_id))


async def acknowledge(env: SessionEnv, ids: list[str]) -> None:
    """The hub took the reports that carried these outcomes: they are reported no more (the rows stay, so an ID is
    never carried out twice)."""
    if ids:
        async with env.transaction() as conn:
            await conn.execute(ACKNOWLEDGE, (ids,))


async def unreported(env: SessionEnv) -> list[str]:
    """The IDs of the attempt rows the hub has not taken yet, the oldest first (at most `SETTLE_PAGE`)."""
    async with env.transaction() as conn:
        cur = await conn.execute(OPEN, (SETTLE_PAGE,))
        return [str(row[0]) for row in await cur.fetchall()]


async def settle(env: SessionEnv, ids: list[str]) -> None:
    """The hub no longer awaits these attempts (module docstring, "Settled"): their rows are reported no more - also a
    row without an outcome - and stay, so an ID is never carried out twice."""
    if ids:
        async with env.transaction() as conn:
            await conn.execute(SETTLE, (ids,))


# -- the merge account -------------------------------------------------------------------------------------------------


async def identity_data(context: Any, identity_id: str) -> dict[str, Any] | None:
    """The data of the merge account's record for `ops.identity_client`; None when it is no company record of an
    organization this device can fetch."""
    found = await identities.meta(context, identity_id)
    if found is None or found.owner_kind != identities.ORG:
        return None
    return {"github_identity": found.id, "identity_owner": found.owner, "identity_kind": identities.ORG}


async def scope_of(env: SessionEnv, target: Target) -> tuple[Any, WorkgroupSettings] | None:
    """The stand-in operation of the link's task (acting for the task owner while the owner writes in the workgroup,
    ADR-636, as the watch reads) and the workgroup's settings; None for a session this device does not hold, an owner
    who left and a repository outside the workgroup's list."""
    async with env.transaction() as conn:
        session = await records.get(conn, target.session_id)
        owner = None if session is None else await acting.writing_owner(env.context, conn, session)
        settings = None if session is None else await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    if session is None or owner is None or settings is None or not settings.allows(target.repo):
        return None
    return keeper.Stand(owner, session.wg_id, task_id=session.task_id, session_id=session.id), settings


@contextlib.asynccontextmanager
async def merger_client(
    env: SessionEnv, target: Target, order: Order, op_type: str, reads: tuple[str, ...] = ()
) -> AsyncIterator[tuple[GitHubClient, WorkgroupSettings]]:
    """A client of the merge account scoped to the link's repository (`op_type`, with `reads` to read), and the
    workgroup's settings; `ops.NotConnected` when there is none (also when the order names no merge account)."""
    if order.identity_id is None:
        raise ops.NotConnected
    scope = await scope_of(env, target)
    data = None if scope is None else await identity_data(env.context, order.identity_id)
    if scope is None or data is None:
        raise ops.NotConnected
    operation, settings = scope
    with app.reading(*reads):
        async with ops.identity_client(env.context, ops.on_repo(operation, target.repo, op_type), data) as client:
            yield client, settings


async def facts_of(env: SessionEnv, target: Target, order: Order) -> Read | None:
    """The facts of the link's head (`read_facts`) with the merge account, None when there are none (any failure: fail
    closed)."""
    try:
        gate = merge.gate_of(env.context, target.repo)
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, settings):
            return await read_facts(
                client,
                pool=env.context.pool,
                settings=settings,
                target=target,
                order=order,
                gate=gate,
                names=merge_release.release_names(env.desired),
            )
    except Exception as exc:  # no facts: the hub's reason is `unread`, nothing merges
        env.log(f"runner.github auto_merge unread session_id={target.session_id} error={type(exc).__name__}")
        return None


async def merge_call(
    env: SessionEnv, target: Target, order: Order, head: str, method: str = "merge"
) -> tuple[str, str | None]:
    """`PUT …/pulls/{n}/merge` at exactly `head` with the method the hub ordered (`method`), with the merge account
    (module docstring). Its client is opened with the reading scope reset (`merge._own_permissions`): the call runs
    inside the facts' client's `app.reading` scope, and its token holds only the merge type's permissions."""
    path = f"/repos/{target.repo}/pulls/{target.number}/merge"
    try:
        with merge._own_permissions():
            async with merger_client(env, target, order, MERGE_TYPE) as (client, _settings):
                answer = await client.request("PUT", path, body={"sha": head, "merge_method": method})
    except ops.NotConnected:
        return REFUSED, "github_not_connected"
    except GitHubError as error:
        return REFUSED, REFUSALS.get(error.status, "upstream_error")
    except Exception:  # any other failure of the call: refused, the hub counts it against the head
        return REFUSED, "upstream_error"
    data = answer.data if isinstance(answer.data, dict) else {}
    return (MERGED, None) if data.get("merged") is True else (REFUSED, "upstream_error")


def same(found: Read, attempt: Attempt, base_ref: str) -> bool:
    """The facts read under the lock are the ones the hub decided on (head key and facts key) and on the base the lock
    serialises (a pull request retargeted meanwhile is not)."""
    keys = (found.facts["head_key"], found.facts["facts_key"])
    return keys == (attempt.head_key, attempt.facts_key) and found.base_ref == base_ref


async def merge_checks(
    env: SessionEnv, client: GitHubClient, settings: WorkgroupSettings, *, target: Target, head: str, base_ref: str
) -> tuple[str, str | None] | None:
    """`github.merge`'s own checks right before the call, under the lock (module docstring, "Attempt"): its checks of
    the pull request, the workgroup's protected branches, merge criteria and separate duties and agent CI's merge gate
    (`merge._decide`, the merger no session), then the migration check against the current tip of the base
    (`merge.migration_refusal`, ADR-855); the outcome of a refusal, None when the merge may be called."""
    try:
        found = await merge._decide(
            client,
            pool=env.context.pool,
            session=merger_session(target),
            settings=settings,
            params=_params(target, head),
            failure=Refusal,
            gate=merge.gate_of(env.context, target.repo),
        )
    except Refusal as refusal:
        code = CHECK_REFUSALS.get(refusal.code)
        return (OUTDATED, None) if code is None else (REFUSED, code)
    if found != base_ref:
        return OUTDATED, None
    try:
        await merge.text_refusal(client, target.repo, target.number, Refusal)
        # the A38 review rule of every merge on exactly this head (`github.merge`'s check, ADR-1153)
        await review_rule.refusal(client, target.repo, target.number, head=head, base_ref=base_ref, failure=Refusal)
        # the light checks of exactly this head (`github.merge`'s check, ADR-1153 decision 10)
        await checks_rule.refusal(client, target.repo, target.number, head=head, failure=Refusal)
    except Refusal:
        return REFUSED, "rights_denied"  # the text, reviews or light checks broke the rule since the facts were read
    # the facts' client reads the pull request's files (`READS` has `pull_requests`, `merge.MIGRATION_READS`)
    refused = await merge.migration_refusal(client, repo=target.repo, number=target.number, base_ref=base_ref)
    return None if refused is None else (REFUSED, "merge_outdated")


async def _carried(
    env: SessionEnv,
    target: Target,
    order: Order,
    attempt: Attempt,
    reader: Callable[[], Awaitable[Read | None]],
    *,
    seen: list[Read],
) -> tuple[str, str | None]:
    """The attempt under `github.merge`'s lock of the repository and base (`merge.serialised`, ADR-855 section 1): the
    base read first, then under the lock the facts read again and compared (`same`), `github.merge`'s own checks
    (`merge_checks`), and only then the merge call. A failure once the call answered (letting go of the reader's
    client) does not change its outcome. `seen` takes the facts the merge call was made on."""
    called: list[tuple[str, str | None]] = []
    try:
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, settings):
            base_ref = str((await merge._pull(client, target.repo, target.number))["base_ref"])
            async with merge.serialised(env.context.pool, merge.lock_key(target.repo, base_ref), base_ref):
                found = await reader()
                if found is None or not same(found, attempt, base_ref):
                    return OUTDATED, None
                refused = await merge_checks(
                    env, client, settings, target=target, head=found.head_sha, base_ref=base_ref
                )
                if refused is not None:
                    return refused
                seen.append(found)
                called.append(await merge_call(env, target, order, found.head_sha, attempt.merge_method))
    except Exception:
        if not called:
            raise
    return called[0]


async def carry_out(
    env: SessionEnv,
    target: Target,
    order: Order,
    attempt: Attempt,
    *,
    read: Callable[[], Awaitable[Read | None]] | None = None,
) -> str | None:
    """Carry out the attempt the hub ordered (module docstring, "Attempt"); its outcome, None when this device carried
    it out before, `UNSETTLED` when the merge call's answer was lost and GitHub does not report the pull request merged
    at the ordered head yet (the row then keeps no outcome until `outcome_of` settles it on a later round).
    `read`: the facts' reader (`facts_of`)."""
    if not await begin(env, target, attempt):
        return None
    reader = read or (lambda: facts_of(env, target, order))
    seen: list[Read] = []
    try:
        outcome, code = await _carried(env, target, order, attempt, reader, seen=seen)
    except ops.NotConnected:
        outcome, code = REFUSED, "github_not_connected"
    except Exception:
        # before the merge call (`merge_call` answers every failure of its own): the lock's bounded wait for another
        # merge onto the base ran out (`merge.BUSY`, an `OperationFailed`), or the base or the checks did not read -
        # nothing was called and nothing about the head is refused, the hub decides again
        outcome, code = OUTDATED, None
    lost = outcome == REFUSED and code == "upstream_error" and seen
    merged = await merged_now(env, target, order, attempt.head_key) if lost else False
    if lost and not merged:
        # the merge call was made and its answer was lost or out of form, and GitHub does not report the pull request
        # merged at the ordered head - or cannot be read - right now: GitHub may still complete the merge moments
        # later, so this first read decides nothing. The row keeps no outcome, like a row the daemon stopped in, and
        # `outcome_of` settles it from the pull request on a later round, when the hub's next order or the pull request
        # itself decides: `merged` at the ordered head, else `outdated` with `upstream_error` - never `refused`, since a
        # merge needs its `merged` row and GitHub refused nothing the device saw (the hub counts it like a refusal)
        env.log(f"runner.github auto_merge session_id={target.session_id} outcome=unsettled code=-")
        return UNSETTLED
    if merged:
        # the merge call was made, but its answer was lost or out of form while GitHub merged the pull request at
        # exactly the ordered head: the outcome is the merge, so the hub writes its `merged` audit row (a merge without
        # that row is a defect)
        outcome, code = MERGED, None
    await finish(env, attempt.id, outcome, code)
    env.log(f"runner.github auto_merge session_id={target.session_id} outcome={outcome} code={code or '-'}")
    if outcome == MERGED and order.by_class and seen:
        await report_merge(env, target, order, seen[0])
    return outcome


CLASS_TITLES: Mapping[str, str] = {
    "markdown": "a Markdown-only",
    "tests": "a tests-only",
    "feature_off": "a feature behind a switch that is off in production",
    "bugfix": "a bug-fix",
}


def merge_comment(change: str, head: str) -> str:
    """The comment of a merge of a head in a class (module docstring, "Classes"): the class and the head, one
    sentence."""
    noun = "" if change == "feature_off" else " pull request"
    return (
        f"Merged automatically as {CLASS_TITLES[change]}{noun} (class `{change}` of the trusted"
        f" `{CLASSES_PATH}`, ADR-1276) at head {head}, after every auto-merge condition of ADR-695 held on that head."
    )


async def report_merge(env: SessionEnv, target: Target, order: Order, found: Read) -> bool:
    """Post `merge_comment` on the merged pull request with the merge account; False when it could not be posted (the
    merge stands, nothing is tried again)."""
    change = found.facts.get("change_class")
    if change not in CLASS_TITLES:
        return False
    path = f"/repos/{target.repo}/issues/{target.number}/comments"
    try:
        async with merger_client(env, target, order, "github.comment") as (client, _settings):
            await client.request("POST", path, body={"body": merge_comment(str(change), found.head_sha)})
    except Exception as exc:  # the merge happened; the comment is its report only
        env.log(f"runner.github auto_merge comment_failed session_id={target.session_id} error={type(exc).__name__}")
        return False
    return True


async def merged_now(env: SessionEnv, target: Target, order: Order, head_key: str | None) -> bool | None:
    """Whether GitHub reports the pull request merged at exactly the head of `head_key`, the head the hub ordered the
    attempt for (a merge of another head, a person's merge of a newer one, is no outcome of the attempt: False); None
    when it cannot be read. Without a head key - a row written before the device recorded it - no merge can be the
    attempt's: False (Review 2 of #1228 at 92738b7, fail closed)."""
    try:
        async with merger_client(env, target, order, ops.READ_CONTENTS, READS) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
    except Exception:
        return None
    if pull.get("merged") is not True or head_key is None:
        return False
    sha = ops.obj(pull.get("head")).get("sha")
    if not isinstance(sha, str) or not ops.SHA_RE.fullmatch(sha):
        return False
    return prnotice.head_key(target.keys.head, head_sha=sha, tag=target.tag) == head_key


async def outcome_of(
    env: SessionEnv, target: Target, order: Order | None, *, unsettled: str | None = None
) -> dict[str, Any] | None:
    """The oldest outcome of the link the hub has not taken yet, as the report carries it; a row without an outcome (the
    daemon stopped during its merge call, or the call's answer was lost) is settled first by the pull request
    (`merged_now`) - None while that cannot be read, and None for the attempt `unsettled`, whose answer was lost in this
    very round: GitHub may still complete its merge, so the round after, on the hub's next order, settles it."""
    async with env.transaction() as conn:
        cur = await conn.execute(UNREPORTED, target.key)
        row = await cur.fetchone()
    if row is None:
        return None
    ident, outcome, code, recorded = str(row[0]), row[1], row[2], row[3]
    if outcome is None and ident == unsettled:
        return None
    if outcome is None:
        # the head of the attempt - the order's when it still names it, else the one its row recorded (an attempt the
        # order names only by its ID) - so only a merge of exactly that head is its outcome
        ordered = order.attempt if order is not None and order.attempt is not None else None
        head_key = ordered.head_key if ordered is not None and ordered.id == ident else recorded
        merged = None if order is None else await merged_now(env, target, order, head_key)
        if merged is None:
            return None
        # not merged after a merge call without a clear answer: `outdated` with `upstream_error`, which the hub counts
        # against the head like a refusal, so a GitHub that keeps failing stops the link (`agent_hub.automerge.store`)
        outcome, code = (MERGED, None) if merged else (OUTDATED, "upstream_error")
        await finish(env, ident, outcome, code)
    return {"id": ident, "outcome": str(outcome), "code": code}


Head = tuple[str, str, str | None]
"""What a round read of a link's head for the notices (`item`): its key, the head and the fact `guard_source` (None
when the facts carry none)."""


async def item(
    env: SessionEnv, target: Target, raw: object, heads: dict[tuple[str, int, str], Head] | None = None
) -> dict[str, Any]:
    """The `auto_merge` of the link's report item: an ordered attempt carried out first, then the facts of the head as
    it is now, and the outcome the hub has not taken yet (module docstring); for a pending attempt nothing is carried
    out or read, an attempt without a row is recorded `outdated` (`unbegun`), and the outcome is reported. `heads`
    takes the head key, the head and the guard's source of the facts read, by link (`tell_text` names the head the
    hub's `tell` means and the source of a red guard)."""
    order = order_of(raw)
    found = None
    unsettled = None
    if order is not None:
        if order.pending is not None:
            await unbegun(env, target, order.pending)
        elif order.attempt is not None and await carry_out(env, target, order, order.attempt) == UNSETTLED:
            unsettled = order.attempt.id  # settled on a later round only (`outcome_of`)
        if order.pending is None and order.identity_id is not None:
            found = await facts_of(env, target, order)
    if found is not None and heads is not None:
        source = found.facts.get("guard_source")
        heads[target.key] = (str(found.facts["head_key"]), found.head_sha, None if source is None else str(source))
    attempt = await outcome_of(env, target, order, unsettled=unsettled)
    return {"facts": None if found is None else found.facts, "attempt": attempt}


# -- the orders of the answer: the light checks and the notice to the task ---------------------------------------------


async def dispatch(
    env: SessionEnv, target: Target, order: Order, wanted: object, told: list[dict[str, Any]] | None = None
) -> bool:
    """Start the CI gate the hub ordered in its answer (`dispatch {head_key, workflow}`, module docstring "Dispatch"):
    with the merge account, only while the pull request's head is the one of `head_key` - `POST
    /actions/workflows/{workflow}/dispatches` on the default branch with the input `pr`. The gate checks the Review 1
    comment of the head itself and dispatches the light workflows for exactly that head. False when the order is out
    of form, names no merge account, the head moved or any call failed (nothing is tried again: the hub orders once per
    head). GitHub's `404` of the start itself means the repository has no such workflow: then a notice to the task
    (`no_workflow`, `TELL_TEXTS`) is added to `told`, because nothing else would show why its checks never start; any
    other failure of a call adds the notice `dispatch_failed` with its code (`failure_code`, for example GitHub's `403`
    of a merge account without `actions: write`)."""
    head_key, workflow = _field(wanted, "head_key"), _field(wanted, "workflow")
    if order.identity_id is None or not isinstance(head_key, str) or not KEY_RE.fullmatch(head_key):
        return False
    if not isinstance(workflow, str) or not WORKFLOW_RE.fullmatch(workflow):
        return False
    started = False
    try:
        async with merger_client(env, target, order, DISPATCH_TYPE) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
            head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE)
            if prnotice.head_key(target.keys.head, head_sha=head, tag=target.tag) != head_key:
                env.log(f"runner.github auto_merge dispatch_moved session_id={target.session_id}")
                return False
            _base, default = await _branches(client, target.repo, pull)
            body = {"ref": default, "inputs": {"pr": str(target.number)}}
            started = True
            await client.request("POST", f"/repos/{target.repo}/actions/workflows/{workflow}/dispatches", body=body)
    except Exception as exc:  # the order of one head only: the hub does not order it again for the same head
        env.log(f"runner.github auto_merge dispatch_failed session_id={target.session_id} error={type(exc).__name__}")
        if told is not None:
            missing = started and isinstance(exc, GitHubError) and exc.status == 404
            event = NO_WORKFLOW if missing else NOT_DISPATCHED
            code = None if missing else failure_code(exc)
            told.append({"event": event, "reason": None, "code": code, "head_key": head_key, "workflow": workflow})
        return False
    env.log(f"runner.github auto_merge dispatched session_id={target.session_id}")
    return True


async def ready(
    env: SessionEnv, target: Target, order: Order, wanted: object, told: list[dict[str, Any]] | None = None
) -> bool:
    """Mark the draft ready for review as the hub ordered in its answer (`ready {head_key}`, module docstring "Ready"):
    with the merge account, only while the pull request's head is the one of `head_key` and it is still a draft - the
    GraphQL mutation `markPullRequestReadyForReview` with its node id (`pull_update.TO_READY`; the REST API cannot
    change it). True only when the mutation went through. False when the order is out of form, names no merge account,
    the head moved, the pull request is no draft any more or any call failed (nothing is tried again: the hub orders
    once per head); a failed call adds the notice `not_ready` with its code (`failure_code`) to `told`, because the
    task would otherwise wait for a draft nobody marks ready."""
    head_key = _field(wanted, "head_key")
    if order.identity_id is None or not isinstance(head_key, str) or not KEY_RE.fullmatch(head_key):
        return False
    try:
        async with merger_client(env, target, order, READY_TYPE) as (client, _settings):
            pull = ops.obj((await client.request("GET", f"/repos/{target.repo}/pulls/{target.number}")).data)
            head = ops.text(ops.obj(pull.get("head")).get("sha"), ops.SHA_RE)
            if prnotice.head_key(target.keys.head, head_sha=head, tag=target.tag) != head_key:
                env.log(f"runner.github auto_merge ready_moved session_id={target.session_id}")
                return False
            if pull.get("draft") is not True:
                return False  # a person marked it ready meanwhile: nothing to do
            node = ops.text(pull.get("node_id"), pull_update.NODE_ID_RE)
            await client.graphql(pull_update.TO_READY, {"id": node})
    except Exception as exc:  # the order of one head only: the hub does not order it again for the same head
        env.log(f"runner.github auto_merge ready_failed session_id={target.session_id} error={type(exc).__name__}")
        if told is not None:
            told.append({"event": NOT_READY, "reason": None, "code": failure_code(exc), "head_key": head_key})
        return False
    env.log(f"runner.github auto_merge readied session_id={target.session_id}")
    return True


def failure_code(exc: BaseException) -> str:
    """The code of a failed `ready` or `dispatch` in its notice: GitHub's HTTP status (`GitHub 403`), else GitHub's
    closed kind of the failure (`GitHub unreachable`), else the class name of the error (no message: it could carry a
    repository or path)."""
    if isinstance(exc, GitHubError):
        return f"GitHub {exc.status}" if exc.status is not None else f"GitHub {exc.kind}"
    return type(exc).__name__


def _field(value: object, key: str) -> object:
    return value.get(key) if isinstance(value, Mapping) else None


TELL_TEXTS: Mapping[str, str] = {
    "merged": (
        "The hub merged pull request {repo}#{number} at head {head}: Review 1 and Review 2 were clean on exactly that"
        " head and every auto-merge condition held (ADR-695, owner decision of 2026-12-14). Nothing is left to do for"
        " its merge."
    ),
    "refused": (
        "{refuser} refused the hub's merge of pull request {repo}#{number} at head {head} ({code}). The hub orders it"
        " again on new facts of the head and stops after three refusals."
    ),
    "stopped": (
        "The hub stopped merging pull request {repo}#{number} at head {head} after three refused merges ({code}); the"
        " last refusal came from {refuser_lower}. A person decides now: once the cause is fixed, a person sets the pull"
        " request's auto-merge again or merges it."
    ),
    "readied": (
        "Pull request {repo}#{number} is finished at head {head} (Review 1 and Review 2 clean), so the hub had the"
        " draft marked ready for review; the hub merges it once every condition holds on that head, its light checks"
        " among them."
    ),
    "waiting": (
        "Pull request {repo}#{number} is finished at head {head} (Review 1 and Review 2 clean), but the hub cannot"
        " merge it: {reason}. Fix it with a new head, or ask a person; the hub merges by itself once it holds."
    ),
    NO_WORKFLOW: (
        "The hub had the light checks of pull request {repo}#{number} at head {head} started, but the repository has"
        " no workflow {workflow} on its default branch (GitHub answered 404), so they never start and the hub cannot"
        " merge it. Ask a person to add the CI gate of ADR-902 or to start the checks by hand."
    ),
    NOT_DISPATCHED: (
        "The hub had the light checks of pull request {repo}#{number} at head {head} started, but the start with the"
        " workgroup's merge account failed ({code}), so they did not start and the hub does not start them again for"
        " this head. Ask an admin of the organization to grant the merge account `Actions: write`, or push a new head"
        " or start the checks by hand."
    ),
    NOT_READY: (
        "Pull request {repo}#{number} is finished at head {head} (Review 1 and Review 2 clean), but marking the draft"
        " ready for review with the workgroup's merge account failed ({code}), so it is still a draft and the hub does"
        " not try again for this head. Ask an admin of the organization to grant the merge account `Pull requests:"
        " write` and `Contents: write`, or ask a person to mark it ready."
    ),
}
"""The notices of the hub's `tell` (module docstring, "Told"), written by the device: the hub never sees them."""
REASON_TEXTS: Mapping[str, str] = {
    "guard": "the guard's verdict on the head is red",
    "checks": "a check of the head is red",
    "migrations": "the migration check agent/migrations is not green",
    "not_mergeable": "GitHub cannot merge it cleanly (a conflict, or a merge state that is not clean)",
    "changes_requested": "a review requests changes",
    "pr_text": "the title or text breaks the rule of CONTRIBUTING.md, section Pull request text",
    "merge_criteria": "the workgroup's merge criteria or separate duties do not hold for the merge account",
    "protected_path": "it changes a protected path of ADR-695 section 4, so a person merges it",
    "merge_method": "GitHub allows neither a merge commit nor a squash on its base",
}
"""The reasons of a `waiting` notice; `guard` names its source where the facts of the head named one
(`GUARD_TEXTS`)."""
GUARD_TEXTS: Mapping[str, str] = {
    "status": "the guard's commit status A38 / report on the head is red",
    "approval": "the approval gate's check run agent/approval is red",
}
"""The reason `guard` by the fact `guard_source` of the head (module docstring, "Finished")."""
REFUSERS: Mapping[str, str] = {
    "upstream_error": "GitHub",
    "github_not_connected": "The device (the workgroup's merge account could not be opened)",
    "rights_denied": (
        "GitHub (its rules, or the merge account's rights) or the device's own check right before the merge call (a"
        " protected base, the merge criteria, the text, the reviews or the light checks)"
    ),
    "merge_outdated": "GitHub (409, the head moved) or the device's own migration check against the base",
}
"""Who refused a merge, by the refusal code of the outcome (`REFUSALS`, `CHECK_REFUSALS`, `merge_checks`): a code
both GitHub's answer and the device's own check give names both."""
UNKNOWN_REFUSER = "GitHub or the device's own check right before the merge call"
"""Who refused a merge whose code `REFUSERS` does not know."""
UNKNOWN_HEAD = "the head the hub decided on (this device did not read it)"
"""The head of a notice whose head this device did not read (`tell_text`): the notice is handed all the same."""


def tell_text(tell: object, repo: str, number: int, head: str | None, guard_source: object = None) -> str | None:
    """The notice of the hub's `tell` (`TELL_TEXTS`) for the head it names (`UNKNOWN_HEAD` when the device did not read
    it), the reason `guard` in the words of its source (`GUARD_TEXTS`, `guard_source` of the head's facts); None for a
    `tell` out of form or a waiting reason without a text."""
    event, reason, code = _field(tell, "event"), _field(tell, "reason"), _field(tell, "code")
    template = TELL_TEXTS.get(str(event))
    if template is None or (event == "waiting" and str(reason) not in REASON_TEXTS):
        return None
    words = REASON_TEXTS.get(str(reason), "")
    if reason == "guard":
        words = GUARD_TEXTS.get(str(guard_source), words)
    shown = UNKNOWN_HEAD if head is None else head
    workflow = _field(tell, "workflow")
    named = workflow if isinstance(workflow, str) and WORKFLOW_RE.fullmatch(workflow) else "of the CI gate"
    refuser = REFUSERS.get(str(code), UNKNOWN_REFUSER)
    return template.format(
        repo=repo,
        number=number,
        head=shown,
        code=code or "no code",
        reason=words,
        workflow=named,
        refuser=refuser,
        refuser_lower="the" + refuser[3:] if refuser.startswith("The ") else refuser,
    )


async def unopened_item(env: SessionEnv, target: Target, raw: object) -> dict[str, Any] | None:
    """The `auto_merge` of the report of a link this device cannot open (module docstring, "Pending attempt"); None for
    an item without an order in its form, which then carries no `auto_merge`. The attempt it names - ordered or
    pending - is never carried out: like a pending attempt, one without a row is recorded `outdated` (`unbegun`) and the
    oldest outcome the hub has not taken is reported; a row without an outcome stays unreported (no pull request is
    read)."""
    order = order_of(raw)
    if order is None:
        return None
    named = order.pending if order.attempt is None else order.attempt.id
    if named is not None:
        await unbegun(env, target, named)
    return {"facts": None, "attempt": await outcome_of(env, target, None)}
