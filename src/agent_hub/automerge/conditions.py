"""The conditions of auto-merge on the facts of one head (ADR-695 sections 2-4 and 10 point 4).

`first_missing` is a pure function: the workgroup switch, the merge account, the facts the hub built of the head
(`Facts`, `agent_hub.automerge.hubfacts`, ADR-1316 P5; null without fresh ones), the extra conditions of the link
(`Conditions`, decision D1) and the hub's time in, the first condition that is not met out - or None when every
condition holds and the hub may order the merge. The order is the order of `REASONS` (contracts/changes/ADR-695.md,
`enums/auto-merge-reasons.json`), so the link shows the first missing condition in the guard's words.

It fails closed: a value it does not know never passes. Every flag must be exactly `True` (or `False`) to pass, every
state exactly one of the passing words; anything else - an unknown word, a missing fact, a count of the wrong type - is
the condition's reason.

- `not_admin` (`agent_hub.automerge.admins`, the owner's decision of 2026-12-26): the pull request comes from no admin
  of the organization (`from_admin` not exactly `True`), so the hub neither merges it nor takes it out of draft by
  itself, whatever its setting, its task's mode or its class say. An admin's merge order lifts it, and a person's own
  request never asks it (`agent_hub.mergepolicy.engine`). It comes first of the conditions on the facts, so everybody
  sees at once that a person merges it; what else the head misses (`beside_author`) still decides the start of its light
  checks and what its task is told.
- **An owner's pull request** (`agent_hub.automerge.owners`, the owner's decision of 2026-12-28, ADR-695 addendum of
  that day): a pull request of a person the organization names in `hub.org_merge_owner` (`from_owner` exactly `True`)
  meets `not_admin`, `not_eligible` and `protected_path` (`owned`), and everything derived from `CHECKS` follows -
  `ready_wanted`, `holding`, `author_alone`, `beside_author`. Every other condition holds for it as for anybody.
- `waits_for`, `earlier_open` (`agent_hub.automerge.holds`): the pull request waits for a person
  (`agent_hub.personwaits`), or its line `Merge order` names an earlier pull request that is still open. They come
  before `draft`, so a held draft shows what it waits for, and hold Ready as well as the merge, whoever asked for it
  (`ready_wanted`, `agent_hub.operations.readying.refusal_of`).
- `no_change_yet` (`agent_hub.automerge.holds`, ADR-695, addendum of 2026-12-29): the head adds nothing to its base. No
  review, check, owner or merge order lifts it: such a pull request gets no Ready, no light checks and no merge.
- `release_base`: the base is one of the release branches the hub names (`base_release`), a base of `a38.exclude`
  (`base_excluded`), a base of a release rule (`base_release_rule`), or the repository's default branch while the
  trusted `.github/pr-guard.json` does not list it in `auto_merge.bases` (`base_default` without `base_listed`: a
  default branch that is no allowed base is a release branch, ADR-695 section 2), or the head is a branch of the release
  path (`head_release`; a device that does not report it, an older one, counts as a release). A listed default branch
  such as `develop` is allowed.
- `base_not_allowed`: the base is not listed in `auto_merge.bases` (default `["develop"]`).
- `guard` (owner decision of 2026-12-14, "merge by default"): `success` passes; a present verdict that is not
  `success` (`failure`, `pending`) never does. A missing verdict passes only where the guard is removed and the gate
  judges A38 (`guard_source` `approval`, the check run `agent/approval`): there the hub checks both reviews itself
  (`review1`, `review2`). A missing commit status of a guard workflow (`guard_source` `status`, or a device that does
  not name the source) does not pass.
- `review1`: only `clean` passes - the Review 1 comment the guard counts names exactly this head and reports no defect;
  `defects`, `missing` and a fact the device did not report (None) do not.
- `review2`: only `clean` passes - a counted second run whose block names exactly this head with the integer defects 0
  (a second run of an older head the guard lets cover it is `missing`, owner decision of 2026-12-15, DFXswiss/app#1983);
  `defects`, `missing` and `waived` (the word of an older runner for an opener of `one_review_authors` without a second
  run) do not - `one_review_authors` waives no Review 2 for a merge (ADR-1153). Where Review 2 follows the merge
  (`Conditions.review2_after`, ADR-1153 amendments of 2026-12-24, 2026-12-26 and 2026-12-27) a Review 2 that is still
  `missing` holds nothing, but `defects` does: a merge blocker recorded at the head holds the merge (`review2_holds`).
- `checks`: only `success` passes - every check of the head and of GitHub's merge commit ran and concluded `success`
  and every workflow and check the trusted lifecycle requires ran on them and passed; `none` (nothing ran but the
  documented skips and the verdicts on the pull request), skipped, neutral, cancelled, missing or pending checks do not
  (owner decision of 2026-12-15: the only check of DFXswiss/app#1983 was a skipped one). The hub leaves out only the
  documented skips: the runs of the workflows the trusted file lists in `lifecycle.ignored_workflows` (by check suite,
  whatever their conclusion), for a run without a check suite the cancellers' skipped `nothing to run` job, the
  unexpanded matrix placeholder (`agent_hub.automerge.rules.checks.documented_skip`), and the skipped runs of a
  workflow the base no longer has (`agent_hub.automerge.hubfacts._left_out`); workflow runs that do not read are
  `failure`.
- `migrations`: `success` and `undeclared` (a repository without `.agent/migrations.json`) pass. The hub judges the
  migrations of the head against the base's tip itself (`rules.migrations.state`), so `success` needs no status of a
  device; `missing` - no status and no judgement - passes only when the head changes no file of a migration series
  (`migration_files` exactly `False`).
- `pr_text`: the title and text keep CONTRIBUTING.md "Pull request text" (`wording` exactly `True`; the device folds a
  broken text into `criteria` as well, so a device that does not report `wording` still never passes).
- `rules_mixed` (ADR-4767, `agent_hub.automerge.rules.paths.rules_files`): the head changes rules documents of its
  repository together with other files; a list of files the hub did not read whole holds as such a one does, shown as
  `files_unread`. Nothing lifts it: no owner, order, switch, setting or class.
- `rules_release` (ADR-4767, `agent_hub.automerge.rulesrelease`): the head changes rules documents alone and no admin of
  the repository released exactly this pull request at exactly this head. Nothing else counts as that release. With it
  the head also meets `not_admin` and `not_eligible` (`released`, `rulesrelease.LIFTED`), as under a merge order, and
  nothing else: an admin decided on exactly this change.
- `merge_method`: `method_of` finds a method GitHub allows on the base (`merge_methods`); none, or a device that did not
  measure them, does not pass (fail closed).
- `named_checks`: only when the link names checks; then only `success` passes.
- `quiet_time`: only when the link sets a quiet time; it passes once at least that many minutes have passed since the
  head's commit.

`classed` is the class of the head (ADR-1276, rule of the owner of 2026-12-15, corrected by the owner on 2026-12-16):
it holds only for a `change_class` of `CLASSES` - `markdown` or `tests`, which the hub's facts carry from the paths of
the head, or `bugfix` or `feature_off`, which the pull request declares, both reviews of the head confirm and the hub
checks on mechanical facts only (`hubfacts.head_class`, `declared`), for every link (ADR-1316 P5) - and fails closed
for `none`, facts without a class (None) and any other value. Every link a person did not set `off` is a candidate
(owner decision of 2026-12-14, `agent_hub.automerge.store` "Candidate"), but only a head in a class may merge:
`not_eligible` is missing while the head is in no class, right after the reasons without facts, so a head that can
never merge shows why at once (`class_reason`, with the reason of a declared class that does not hold).

A **merge order** (ADR-1433, `agent_hub.automerge.orders`) is the exception: a person's central order to merge every
pull request of a person in a repository into an allowed base. A link it covers (`Conditions.merge_order`) needs no
admin behind it (`not_admin`), since an admin set the order, and no class - in the owner's words of 2026-12-16, "der hub
hat keine inteligenz, der kann nicht die art von einem pr erkennen" - and merges once every mechanical condition after
`not_eligible` holds: both reviews clean at the head, the checks green, no conflict, no protected path, no release, no
draft, not set off.

**What a draft shows** (`draft_reason`, ADR-695 addendum of 2026-12-31): `draft` stands before most
conditions, so the first missing condition of a finished draft says nothing about why the hub leaves it a draft. The
reason stored and shown for it is the one thing that keeps the hub from marking it ready, or `draft` while nothing does.
Every decision - Ready, the start of the light checks, what the task is told, the merge - still rests on
`first_missing`.

With the switch `hub_self_merge` (`agent_hub.automerge.selfmerge`) no head needs a class (`Conditions.self_merge`): the
hub merges every finished pull request of an admin into an allowed base once every condition after `not_eligible` holds,
as under a merge order; the class stays recorded information. Where an admin's release of the pull request or of its
task, or the organization's setting of the repository and base, names Review 1 (`agent_hub.automerge.mergerules`)
Review 2 then follows the merge (`Conditions.review2_after`): Review 1 and the checks decide as long as no Review 2 of
the head reported a defect, and a draft leaves draft only once its checks passed (`ready_wanted`), since nothing but
them is left to wait for.

**What a head with unknown files shows** (`FILES_UNREAD`, ADR-4767): while the hub does not know every changed file of
the head, `protected_path` and `rules_mixed` both hold it, since either could be true, and neither is known to be. The
reason stored and shown is then `files_unread`, the true one; what holds the head stays exactly the same.

`dispatch_wanted` is the hub's decision to have the light checks of ADR-902 started for a head that has none: the
first missing condition is `guard`, `review2` or `checks` (`DISPATCH_AFTER`), Review 1 of the head is clean, no check
failed but the verdicts on A38 (`red_checks` exactly `False`: the gate's `agent/approval` and the guard's status, which
`checks` includes, stay red while a required check is missing), and a workflow the repository requires has no run on
the head but skipped ones (`light_missing` exactly `True`; for a repository whose light checks the platform runs itself
also the missing aggregate status `agent/ci`, while a control check the hub judges stands in for its workflow's run,
ADR-3826). `ready_wanted` judges red checks the same way.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from agent_hub.automerge.rules.paths import RULES_MIXED, RULES_NONE, RULES_ONLY

REASONS = (
    "workgroup_off",
    "no_merge_account",
    "read_throttled",
    "read_failed",
    "not_tied",
    "not_core",
    "not_read_yet",
    "unread",
    "not_admin",
    "not_eligible",
    "closed",
    "waits_for",
    "earlier_open",
    "no_change_yet",
    "draft",
    "fork",
    "release_base",
    "base_not_allowed",
    "draft_hold",
    "guard",
    "review1",
    "review2",
    "checks",
    "migrations",
    "not_mergeable",
    "changes_requested",
    "pr_text",
    "merge_criteria",
    "protected_path",
    "rules_mixed",
    "rules_release",
    "merge_method",
    "approvals",
    "named_checks",
    "quiet_time",
)
"""The conditions in the order they are checked (contracts/changes/ADR-695.md, "Reasons"). Without facts of the head
the reason is one of `agent_hub.automerge.reads.READ_REASONS`, which name why (ADR-1316 P5); `unread`, the silent
reason before them, is never decided any more and stays only on rows a previous hub wrote."""
FILES_UNREAD = "files_unread"
"""The hub does not know every changed file of the head: its list at GitHub did not read or may be cut, or the kept
facts name no `rules_files` yet. It is no condition of its own but the name of `BY_FILES` while it is so (`_named`)."""
BY_FILES = ("protected_path", "rules_mixed")
"""The conditions on the changed files that hold a head whose files are not known (module docstring)."""
HEAVY_ROWS = "heavy_rows"
"""The rows of the heavy runs hold the hub's Ready of a draft: one is open or red (`Facts.rows_open` without
`Facts.rows_unread`)."""
SUMMARY_MISSING = "summary_missing"
"""The text of a draft lacks a summary block its repository requires (`Facts.summary_both`): with `HEAVY_ROWS` the holds
of Ready that are no condition of the merge (`holding`)."""
NO_READY_WRITER = "ready_writer_unavailable"
"""Nothing holds the draft, but the hub cannot write for the organization now, so it marks none ready
(`agent_hub.automerge.store._not_marked`)."""
READY_ENDED = "ready_stopped"
"""Nothing holds the draft, but every try of the hub to mark this head ready ended without the write
(`agent_hub.automerge.store._not_marked`, `readying.MAX_ATTEMPTS`)."""
READY_UNREAD = "ready_unread"
"""Nothing holds the draft, but the hub could not read whether a person does, which approval policy applies
(`agent_hub.automerge.store._not_marked`) or how the heavy runs ended (`Facts.rows_unread`, `draft_reason`), so its
Ready rule refuses until it reads them (`readying.refusal_of`)."""
CONFLICT = "not_mergeable"
"""GitHub reports a conflict with the base: a draft shows it while it does (`Facts.conflict`)."""
DRAFT_HOLDS = (HEAVY_ROWS, SUMMARY_MISSING, NO_READY_WRITER, READY_ENDED, READY_UNREAD)
"""The reasons only a draft shows (`draft_reason`, the last three `store._not_marked`, of them `READY_UNREAD` both).
They are no condition and never what `first_missing` answers."""
DRAFT_NAMED = frozenset(
    {
        "fork",
        "release_base",
        "base_not_allowed",
        "draft_hold",
        CONFLICT,
        "review1",
        "review2",
        "checks",
        "changes_requested",
        "pr_text",
        "protected_path",
        FILES_UNREAD,
        "merge_method",
        *DRAFT_HOLDS,
    }
)
"""Every reason a draft shows in place of the word `draft` (`_draft_waits`, `store._not_marked`)."""
HAND_OVER = ("executor_unavailable", "out_of_scope", "constraints_unjudged")
"""The reasons of a candidate whose every condition holds but whose attempt the hub cannot hand to its merge executor
(`agent_hub.automerge.store._not_handed`, WP-29a, RG-04): no executor to hand over to, or a writer that cannot write
for the organization now; a repository outside the organization's authorized scope; workgroup merge constraints the
executor cannot pass. The hub never hands such an attempt to a device; the link is decided again at its next report."""
OUTCOMES = ("refused", "outdated", "stopped")
"""The reasons after an attempt (`refused`, `outdated`) and after three refusals of one head (`stopped`)."""
CLASSES = ("markdown", "tests", "bugfix", "feature_off")
"""The classes of a head that may merge automatically (module docstring, ADR-1276 and its correction of 2026-12-16):
tests only and the Markdown records of tests, which the paths decide, and a bug fix and a feature behind a switch that
stays off on staging and production, which the pull request declares and the hub checks (`declared`)."""
CLASS_REASONS = (
    "unread",
    "no_class",
    "not_asked",
    "class_declaration",
    "class_unconfirmed",
    "class_paths",
    "bugfix_without_test",
    "switch_on",
    "switch_unread",
)
"""Why a head is in no class (`class_reason`, contracts/changes/ADR-1276.md), shown after `not_eligible`: the last six
name why the class the pull request declares does not hold (`declared.REASONS`)."""
NOT_ADMIN = "not_admin"
"""The pull request comes from no admin of the organization (module docstring)."""
METHODS = ("merge", "squash")
"""The merge methods the hub orders, in the order it prefers them (`method_of`): a merge commit keeps the reviewed,
signed commits; a squash commit holds exactly the reviewed tree. A rebase is never ordered: it writes new commits that
no review named."""


@dataclass(frozen=True)
class Facts:
    """The facts of the current head in the words of contracts/api/objects.json `auto_merge_facts`, built by the hub
    (`hubfacts.facts_of`, ADR-1316 P5)."""

    head_key: str
    facts_key: str
    open: bool
    draft: bool
    fork: bool
    draft_hold: str
    base_listed: bool
    base_release: bool
    base_default: bool
    base_excluded: bool
    base_release_rule: bool
    guard: str
    review2: str
    checks: str
    migrations: str
    mergeable: bool
    changes_requested: bool
    criteria: bool
    protected: bool
    approvals: int
    named_checks: str
    head_at: datetime
    change_class: str | None = None
    """The class of the head (`markdown`, `tests`, `bugfix`, `feature_off`, `none`); None when the kept facts carry
    none."""
    class_check: str | None = None
    """Why the class the pull request declares does not hold (`declared.REASONS`); None when it holds or none is
    declared."""
    review1: str | None = None
    """The Review 1 comment the guard counts on the head: `clean`, `defects` or `missing`; None from a device that does
    not report it (module docstring)."""
    head_release: bool | None = None
    """The head is a release branch of the same repository (`release_base`); None from a device that does not report
    it, which counts as a release."""
    guard_source: str | None = None
    """Where `guard` comes from: `status` (a guard workflow's commit status) or `approval` (the gate's check run of a
    repository whose guard is removed)."""
    migration_files: bool | None = None
    """The head changes a file of a migration series the base declares."""
    wording: bool | None = None
    """The title and text keep the repository's binding rule."""
    merge_methods: tuple[str, ...] | None = None
    """The merge methods GitHub allows on the base: the repository's settings and every ruleset of the base."""
    light_missing: bool | None = None
    """A workflow the repository requires has no run on the head or GitHub's merge commit but skipped ones."""
    red_checks: bool | None = None
    """A check failed other than the verdicts on A38 (the gate's `agent/approval`, the guard's status), which stay red
    while the light checks are missing; None from a device that does not report it, which counts as a red check."""
    head_sha: str | None = None
    """The head in the clear, of the hub's own facts of a core repository (ADR-1316 P5, `hubfacts.facts_of`): the
    orders name it, so the device checks the head without a key of its own."""
    class_owed: str | None = None
    """The declared class whose mechanical checks hold in a build of the switch `records_decide`, owed the confirmation
    of both counted review records (`review_columns.CLASS_OWED`): until they name it, `change_class` stays `none` with
    `class_unconfirmed`; None in every other build. Read only by `review_columns.reviews_of`."""
    draft_held_at: str | None = None
    """The time a person set the pull request to draft, for a hold that holds (`draft_hold` `held`) in a build of the
    switch `records_decide` (`review_columns.HELD_AT`): no review comment releases it there, the Review 1 record of
    exactly the head newer than it does (`review_columns.released`); None in every other build."""
    waits_for: bool = False
    """The pull request waits for a person (`agent_hub.personwaits`) as the deciding statement read it
    (`agent_hub.automerge.holds.FACTS`)."""
    earlier_open: bool = False
    """An earlier pull request the line `Merge order` names is open, read by the same statement."""
    no_change_yet: bool = False
    """The head adds nothing to its base, by the reader's count in the same statement or the build's own."""
    from_admin: bool = False
    """An admin's task created the pull request (`agent_hub.automerge.admins`), read by the same statement; false
    wherever nobody read it."""
    from_owner: bool = False
    """The pull request is a person's whose finished pull requests the hub merges at once (`agent_hub.automerge.owners`,
    the owner's decision of 2026-12-28), read by the same statement; false wherever nobody read it. It lifts
    `not_admin`, `not_eligible` and `protected_path` (`owners.LIFTED`) and nothing else."""
    summary_both: bool = True
    """The text has every summary block its repository requires (`hubfacts.SUMMARY_BOTH`); Ready alone asks it
    (`ready_wanted`), no condition of a merge does."""
    rows_open: bool = False
    """The check of the rows of the heavy runs is red, has open runs or no result yet (`rules.checks.ROWS`, ADR-3478);
    Ready alone asks it (`ready_wanted`), since a merge waits for `checks`."""
    rows_unread: bool = False
    """Of `rows_open`: the hub could read no result of that check (`rules.checks.rows_state` `pending`), so nobody
    knows of an open or red run: shown only, as `READY_UNREAD` in place of `HEAVY_ROWS` (`draft_reason`)."""
    rules_files: str | None = None
    """What the changed files are of the repository's rules documents (`rules.paths.rules_files`): `none`, `only` or
    `mixed`; None while the hub has not read them whole, which holds the merge as `mixed` does and is shown as
    `FILES_UNREAD`."""
    rules_released: bool = False
    """An admin of the repository released exactly this pull request at exactly this head (`rulesrelease.CORE`),
    read by the deciding statement; false wherever nobody read it. With `rules_files` `only` it lifts `rules_release`,
    `not_admin` and `not_eligible` (`released`)."""
    light_open: bool = False
    """A check beside the rows of the heavy runs is red, runs or is missing (`hubfacts.light_open`): shown only, as the
    reason `checks` of a draft (`draft_reason`), and asked by no decision."""
    checks_running: bool = False
    """A check of the head has no result yet (`rules.checks.RUNNING`): asked only by whether the task is told of a
    reason (`store._told`), by no condition; false in the facts of a build that does not name it."""
    workflow_red: bool | None = None
    """A required workflow or a check run really ended without success (`rules.checks.WORKFLOW_RED`), also without a
    check `red_checks` counts: asked only by whether the task is told of a reason (`store._told`), by no condition; None
    in the facts of a build that does not name it, which counts as red there."""
    checks_unread: bool = False
    """Checks or workflow runs did not read, and nothing that did is a failure (`rules.checks.UNREAD`): asked only by
    what the task is told (`store._told`, `store._blind`), by no condition; false in the facts of a build that does not
    name it."""
    checks_withheld: bool = False
    """`checks` is `failure` for something that may be none of the head (`rules.checks.WITHHELD`): asked only by what
    the task is told (`store._withheld`), by no condition."""
    guard_refused: bool = False
    """Beside `checks_unread` or `checks_withheld`, the gate's verdict is red for a reason that what did not read cannot
    change (`rules.checks.REFUSED`): asked only by what the task is told (`store._blind`, `store._withheld`), by no
    condition; false where nobody knows why the verdict is red."""
    guard_unread: bool = False
    """`guard` is `failure` because the verdict did not read (`rules.checks.GUARD_UNREAD`): asked only by what the task
    is told (`store._withheld`), by no condition."""
    migrations_unread: bool = False
    """`migrations` is `failure` because they did not read (`hubfacts.MIGRATIONS_UNREAD`): asked only by what the task
    is told (`store._withheld`), by no condition."""
    tell_judged: bool = True
    """The build named what it withholds (`hubfacts.TELL_CHECK`): without it nobody knows whether a `failure` of
    `checks`, `guard` or `migrations` is one, so the task hears of it once the next build said so, or the time of the
    head has passed (`store._withheld`); asked by no condition."""
    conflict: bool = False
    """The reader's row shows a conflict with the base (`reads.Read.conflict`): shown only, as the reason `CONFLICT` of
    a held draft (`draft_reason`), and asked by no decision - a draft's `mergeable` is never true, conflict or not."""
    rows_only: bool = False
    """The whole change of the head is result rows of test runs (`agent_hub.pulls.result_rows`, the kept fact of the
    build); false wherever no build said so. Such a head needs no review (`without_review`)."""


def without_review(facts: Facts) -> Facts:
    """`facts` as every decision reads them: of a head whose whole change is result rows (`Facts.rows_only` exactly
    `True`; CONTRIBUTING.md, "A merge never waives Review 2 or any fix") a review nobody recorded holds nothing, so
    Review 1 and Review 2 count as `clean` - neither is ordered, and neither Ready, the light checks nor the merge wait
    for one. A review recorded at the head all the same that names a defect stays `defects` and holds as for any head.
    Every other head is answered as it came."""
    if getattr(facts, "rows_only", False) is not True:
        return facts
    first = facts.review1 if facts.review1 == "defects" else "clean"
    second = facts.review2 if facts.review2 == "defects" else "clean"
    return replace(facts, review1=first, review2=second)


def classed(facts: Facts) -> bool:
    """The head falls in one of `CLASSES` (module docstring); anything else fails closed."""
    return facts.change_class in CLASSES


def class_reason(facts: Facts, *, asked: bool = True) -> str:
    """The reason shown after `not_eligible` for a head in no class: without a reported class `not_asked` for a link
    whose class the hub asks no device for (`asked` false: set `on` or of a task with the mode) and `unread` for one it
    asked (a runner before the classes); the reason of a declared class that does not hold (`class_check`, one of
    `CLASS_REASONS`); else `no_class` (`none`, or a word the hub does not know)."""
    if facts.change_class is None:
        return "unread" if asked else "not_asked"
    if facts.class_check in CLASS_REASONS[3:]:
        return str(facts.class_check)
    return "no_class"


def method_of(facts: Facts) -> str | None:
    """The merge method the hub orders: the first of `METHODS` GitHub allows on the base; None when it allows none of
    them or the device did not measure them."""
    allowed = facts.merge_methods if isinstance(facts.merge_methods, tuple) else ()
    return next((method for method in METHODS if method in allowed), None)


def _guard(facts: Facts) -> bool:
    """The guard's verdict holds the merge (module docstring)."""
    if facts.guard == "success":
        return False
    return not (facts.guard == "missing" and facts.guard_source == "approval")


def _migrations(facts: Facts) -> bool:
    """The migration status holds the merge (module docstring)."""
    if facts.migrations in ("success", "undeclared"):
        return False
    return not (facts.migrations == "missing" and facts.migration_files is False)


@dataclass(frozen=True)
class Conditions:
    """The extra conditions of a link (decision D1); the defaults add nothing."""

    github_approvals: int = 0
    checks: tuple[str, ...] = ()
    quiet_minutes: int = 0
    merge_order: bool = False
    """A person's merge order covers the link (ADR-1433, `agent_hub.automerge.orders`): the head needs no class - the
    hub never judges the kind of a pull request - and every other condition holds as for any link. Never stored with
    the link's conditions (`store.conditions_json`); the hub sets it from the orders when it reads the link."""
    self_merge: bool = False
    """The hub merges every finished pull request of an admin by itself (switch `hub_self_merge`,
    `agent_hub.automerge.selfmerge`): the head needs no class, every other condition holds. Never stored with the
    link's conditions; the hub sets it from the switch when it reads the link or the request."""
    review2_after: bool = False
    """Review 2 follows the merge of this pull request by an admin's release of it or of its task, or by the setting of
    its repository and base: a missing one does not hold it, one with a defect does (`review2_holds`,
    `selfmerge.review2_after`, ADR-1153 amendments of 2026-12-26, 2026-12-27 and 2026-12-30). Never stored with the
    link's conditions, as `self_merge`."""


NOT_YET = ("missing", "waived")
"""The words of a Review 2 nobody recorded at the head yet; `waived` is an older runner's (module docstring)."""


def review2_holds(review2: object, *, after: bool) -> bool:
    """Whether Review 2 holds the merge: everything but `clean` does. Where it follows the merge (`after`,
    `Conditions.review2_after`) one that is not there yet (`NOT_YET`) holds nothing; `defects` and a word nobody knows
    still do."""
    if review2 == "clean":
        return False
    return after is not True or review2 not in NOT_YET


def owned(facts: Facts) -> bool:
    """The pull request is a person's whose finished pull requests the hub merges at once (`Facts.from_owner`, module
    docstring); anything but exactly `True` is not, also facts that carry no such field."""
    return getattr(facts, "from_owner", False) is True


def released(facts: Facts) -> bool:
    """The head changes rules documents alone and an admin of the repository released exactly it (`rules_release`,
    module docstring); anything but exactly that is not, also facts that carry no such fields."""
    return getattr(facts, "rules_files", None) == RULES_ONLY and getattr(facts, "rules_released", False) is True


def _unclassed(facts: Facts, conditions: Conditions) -> bool:
    """`not_eligible` (module docstring): the head is in no class, no merge order covers the link, the hub does not
    merge every finished pull request by itself, the pull request is no owner's (`owned`) and its head is no released
    change of rules documents (`released`)."""
    lifted = conditions.merge_order is True or conditions.self_merge is True or owned(facts) or released(facts)
    return not lifted and not classed(facts)


def _not_admin(facts: Facts, conditions: Conditions) -> bool:
    """`not_admin` (module docstring): no admin's pull request, no owner's (`owned`), no admin's merge order covers it
    and no admin of the repository released its rules documents at this head (`released`)."""
    lifted = conditions.merge_order is True or owned(facts) or released(facts)
    return not lifted and facts.from_admin is not True


def _protected(facts: Facts) -> bool:
    """`protected_path` (module docstring): the head changes a protected path (an unknown value counts as one), and the
    pull request is no owner's (`owned`)."""
    return facts.protected is not False and not owned(facts)


def _rules_mixed(facts: Facts) -> bool:
    """`rules_mixed` (module docstring): anything but no rules document or rules documents alone."""
    return facts.rules_files not in (RULES_NONE, RULES_ONLY)


def _rules_release(facts: Facts) -> bool:
    """`rules_release` (module docstring): rules documents alone, without the release of exactly this head."""
    return facts.rules_files == RULES_ONLY and facts.rules_released is not True


def _release(facts: Facts) -> bool:
    """The base is a release branch (module docstring); an unknown value counts as one."""
    default_release = facts.base_default is not False and facts.base_listed is not True
    flags = (facts.base_release, facts.base_excluded, facts.base_release_rule, facts.head_release)
    return default_release or any(flag is not False for flag in flags)


def _count(value: object) -> int | None:
    """An integer that is no bool, else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _approvals(facts: Facts, conditions: Conditions) -> bool:
    """Fewer GitHub approvals of the head than the link asks for (a count of the wrong type is too few)."""
    approvals, needed = _count(facts.approvals), _count(conditions.github_approvals)
    return approvals is None or needed is None or approvals < needed


def _quiet(facts: Facts, conditions: Conditions, now: datetime) -> bool:
    """The link sets a quiet time that has not passed since the head's commit."""
    return bool(conditions.quiet_minutes) and now - facts.head_at < timedelta(minutes=conditions.quiet_minutes)


Missing = Callable[[Facts, Conditions, datetime], bool]
CHECKS: tuple[tuple[str, Missing], ...] = (
    (NOT_ADMIN, lambda facts, conditions, _now: _not_admin(facts, conditions)),
    ("not_eligible", lambda facts, conditions, _now: _unclassed(facts, conditions)),
    ("closed", lambda facts, _conditions, _now: facts.open is not True),
    ("waits_for", lambda facts, _conditions, _now: facts.waits_for is not False),
    ("earlier_open", lambda facts, _conditions, _now: facts.earlier_open is not False),
    ("no_change_yet", lambda facts, _conditions, _now: facts.no_change_yet is not False),
    ("draft", lambda facts, _conditions, _now: facts.draft is not False),
    ("fork", lambda facts, _conditions, _now: facts.fork is not False),
    ("release_base", lambda facts, _conditions, _now: _release(facts)),
    ("base_not_allowed", lambda facts, _conditions, _now: facts.base_listed is not True),
    ("draft_hold", lambda facts, _conditions, _now: facts.draft_hold != "none"),
    ("guard", lambda facts, _conditions, _now: _guard(facts)),
    ("review1", lambda facts, _conditions, _now: facts.review1 != "clean"),
    ("review2", lambda facts, conditions, _now: review2_holds(facts.review2, after=conditions.review2_after)),
    ("checks", lambda facts, _conditions, _now: facts.checks != "success"),
    ("migrations", lambda facts, _conditions, _now: _migrations(facts)),
    ("not_mergeable", lambda facts, _conditions, _now: facts.mergeable is not True),
    ("changes_requested", lambda facts, _conditions, _now: facts.changes_requested is not False),
    ("pr_text", lambda facts, _conditions, _now: facts.wording is not True),
    ("merge_criteria", lambda facts, _conditions, _now: facts.criteria is not True),
    ("protected_path", lambda facts, _conditions, _now: _protected(facts)),
    ("rules_mixed", lambda facts, _conditions, _now: _rules_mixed(facts)),
    ("rules_release", lambda facts, _conditions, _now: _rules_release(facts)),
    ("merge_method", lambda facts, _conditions, _now: method_of(facts) is None),
    ("approvals", lambda facts, conditions, _now: _approvals(facts, conditions)),
    ("named_checks", lambda facts, conditions, _now: bool(conditions.checks) and facts.named_checks != "success"),
    ("quiet_time", _quiet),
)
"""The conditions on the facts, in the order of `REASONS` after the reasons without facts (module docstring): each
predicate is true while its condition is missing."""


def _named(facts: Facts, reason: str | None) -> str | None:
    """The reason as it is stored and shown: `FILES_UNREAD` for one of `BY_FILES` while the changed files of the head
    are not known (module docstring), else `reason` itself."""
    known = facts.rules_files in (RULES_NONE, RULES_ONLY, RULES_MIXED)
    return FILES_UNREAD if reason in BY_FILES and not known else reason


def waits(facts: Facts) -> str | None:
    """What the pull request waits for: `waits_for`, `earlier_open` or a first change, `no_change_yet` (module
    docstring); None without any."""
    if facts.waits_for is not False:
        return "waits_for"
    if facts.earlier_open is not False:
        return "earlier_open"
    return "no_change_yet" if facts.no_change_yet is not False else None


def first_missing(
    facts: Facts | None, conditions: Conditions, now: datetime, *, enabled: bool, account: bool
) -> str | None:
    """The first condition of `REASONS` that is not met, None when the hub may order the merge (module docstring).
    Without facts it is `not_read_yet`: the decision names the precise reason from the hub's records of the link
    (`agent_hub.automerge.reads`), which this pure function does not read."""
    if enabled is not True:
        return "workgroup_off"
    if account is not True:
        return "no_merge_account"
    if facts is None:
        return "not_read_yet"
    return _named(facts, next((reason for reason, missing in CHECKS if missing(facts, conditions, now)), None))


def beside_author(facts: Facts, conditions: Conditions, now: datetime, missing: str | None) -> str | None:
    """`missing`, the first missing condition of the head, or what it misses besides `not_admin` when that is the first
    one: the start of its light checks (`dispatch_wanted`) and what its task is told do not depend on who wrote it."""
    if missing != NOT_ADMIN:
        return missing
    beside = (reason for reason, test in CHECKS if reason != NOT_ADMIN and test(facts, conditions, now))
    return _named(facts, next(beside, None))


DISPATCH_AFTER = ("guard", "review2", "checks")
"""The first missing conditions under which the light checks may be started (`dispatch_wanted`): every condition
before them holds, but `not_admin` - the pull request is open, waits for nobody, for no earlier one and for no first
change (`waits`), is no draft, no fork, into an allowed base and not held as a draft. The gate's verdict (`guard`)
stays red while a check the ruleset requires is missing, so it does not stop the start."""


READY_WAITS = frozenset(
    {
        "draft",
        "guard",
        "checks",
        "migrations",
        "not_mergeable",
        "merge_criteria",
        "rules_mixed",
        "rules_release",
        "approvals",
        "named_checks",
        "quiet_time",
    }
)
"""The conditions a draft may still miss when the hub has it marked ready (`ready_wanted`): besides the draft itself,
those that hold only once its checks ran - a draft starts none before its label `ci` or its ready state (ADR-902) - or
once GitHub reports it mergeable, which it never does for a draft; and the two on rules documents, which hold the merge
alone (ADR-4767)."""


def ready_wanted(facts: Facts, conditions: Conditions, now: datetime, missing: str | None) -> bool:
    """The draft of the head should be marked ready for review (`store`, "Ready"): it is the first missing condition,
    no person holds it (`draft_hold` `none`), Review 1 of the head is clean, no check failed but the verdicts on A38
    (`red_checks` exactly `False`), and every condition outside `READY_WAITS` holds - Review 2, no fork, no release, an
    allowed base, no change requested, the text, no protected path, a merge method. Where Review 2 follows the merge
    (`Conditions.review2_after`) a missing one is enough and the checks passed as well. A text without a required
    summary block waits (`Facts.summary_both`), though no merge waits for it, and so does a head whose rows of the
    heavy runs nobody found complete (`Facts.rows_open`)."""
    if facts.summary_both is not True or facts.rows_open is not False:
        return False
    if missing != "draft" or facts.draft_hold != "none" or facts.review1 != "clean" or facts.red_checks is not False:
        return False
    if conditions.review2_after is True and facts.checks != "success":
        return False
    return not any(test(facts, conditions, now) for reason, test in CHECKS if reason not in READY_WAITS)


def _draft_waits(facts: Facts, conditions: Conditions, now: datetime) -> tuple[tuple[str, bool], ...]:
    """What may hold the hub's Ready of a draft, in the order it is named (`draft_reason`), each with whether it does:
    what no work on the head lifts, a person's hold, a conflict with the base, during which no light check starts
    (`agent_hub.prflow.plan`), then the steps in the order they are done - Review 1, a merge blocker of Review 2, the
    light checks, the rows of the heavy runs, a Review 2 that is not there yet - then what the text and GitHub's
    settings owe, and last a verdict on those rows the hub could not read. Without the conflict, which is only named
    while something else holds the draft as well, they are exactly what `ready_wanted` asks."""
    lacks = {reason for reason, test in CHECKS if test(facts, conditions, now)}
    rows = facts.rows_open is not False
    unread = rows and facts.rows_unread is True
    red = facts.red_checks is not False
    owed = conditions.review2_after is True and facts.checks != "success"
    first = ("fork", "release_base", "base_not_allowed", "draft_hold")
    return (
        *((reason, reason in lacks) for reason in first),
        (CONFLICT, facts.conflict is True),
        ("review1", "review1" in lacks),
        ("review2", facts.review2 == "defects"),
        # the rows and Review 2 wait for the light checks, so of these the checks are named first
        ("checks", facts.light_open is not False and (rows or red or owed or "review2" in lacks)),
        (HEAVY_ROWS, rows and not unread),
        ("review2", "review2" in lacks),
        ("checks", red or owed),
        *((reason, reason in lacks) for reason in ("changes_requested", "pr_text")),
        (SUMMARY_MISSING, facts.summary_both is not True),
        *((reason, reason in lacks) for reason in ("protected_path", "merge_method")),
        (READY_UNREAD, unread),
    )


def draft_reason(facts: Facts, conditions: Conditions, now: datetime) -> str:
    """The one reason a draft shows: the first of `_draft_waits` that keeps the hub from marking it ready, and `draft`
    exactly while nothing does (`ready_wanted`): then the hub takes it out of draft itself, unless it cannot
    (`agent_hub.automerge.store._draft_shown`). What the hub does next is decided on the first missing condition alone,
    never on this."""
    if ready_wanted(facts, conditions, now, "draft"):
        return "draft"
    shown = next((reason for reason, holds in _draft_waits(facts, conditions, now) if holds), "draft")
    return _named(facts, shown) or shown


def author_alone(facts: Facts, conditions: Conditions, now: datetime) -> bool:
    """Only `not_admin` keeps the hub from the next step of the head: an admin's would be merged now, or taken out of
    draft (`ready_wanted`)."""
    beside = beside_author(facts, conditions, now, NOT_ADMIN)
    return beside is None or ready_wanted(facts, replace(conditions, merge_order=True), now, beside)


SESSION_ENDS = ("pr_text", SUMMARY_MISSING, "migrations", "changes_requested")
"""What holds a finished head that a session can remove (`holding`), in the order it is named: a change of the text
needs no new head, a requested change does."""


def holding(facts: Facts, conditions: Conditions, now: datetime) -> str | None:
    """What keeps the hub from the next step of a finished head - Ready of a draft (the conditions outside
    `READY_WAITS` and the summary blocks), else the merge -, None when nothing does. Of several the first one a session
    can remove (`SESSION_ENDS`), whoever has to merge: everything before a person's step is finished first. The
    coordinator orders the next job by it (`agent_hub.coordinator.finish`), only of a head whose rows of the heavy runs
    are complete, so `Facts.rows_open` is no hold here."""
    draft = facts.draft is not False
    missing = [reason for reason, test in CHECKS if test(facts, conditions, now)]
    left = [reason for reason in missing if not (draft and reason in READY_WAITS)]
    if draft and facts.summary_both is not True:
        left.append(SUMMARY_MISSING)
    return _named(facts, next((reason for reason in SESSION_ENDS if reason in left), left[0] if left else None))


def dispatch_wanted(facts: Facts, missing: str | None) -> bool:
    """The light checks of the head should be started (module docstring); `missing` is its first missing condition
    besides `not_admin` (`beside_author`): every condition before `DISPATCH_AFTER`
    holds, Review 1 of the head is clean (ADR-902 starts no CI before it), no check failed but the verdicts on A38
    (`red_checks`), and a required workflow has no run but skipped ones."""
    if missing not in DISPATCH_AFTER or facts.review1 != "clean":
        return False
    return facts.red_checks is False and facts.light_missing is True
