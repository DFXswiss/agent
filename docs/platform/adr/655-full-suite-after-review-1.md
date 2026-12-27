# ADR-655: The full test suite of a pull request runs only after its defect-free Review 1

Status: Accepted (2026-12-04); amended by [ADR-889](889-one-ci-start-rule.md) (2026-12-10): the CI controller holds
only the heavy checks of a head for its Review 1 comment (they start only on a person's manual command); its light
checks start without it, on a pull request that is no draft or carries the label `ci`; amended by
[ADR-902](902-no-ci-before-review-1.md) (2026-12-10): the CI controller holds the light checks of a head for its Review 1
comment again, like the heavy ones, and only a release rule's head is not held.
Amended on 2026-12-24: what a pull request runs says [`images/harness/topics/tests.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone; the holds and the guard's order check below stay.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): with the last steps of P7 the session's guest makes the hold of §3 for `workvm_exec` and `test.run` and hands the runner the refusal code; the runner no longer reads the command, and for the CI controller's hold of §4 the central executor gives the `review` answer (§4a).
Until then this decision holds as written.
Amended on 2026-12-27 by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a Review 1 record the hub carried over to a new head counts as the Review 1 of that head, so such a head needs no new one.
Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): after Review 1 come the light checks, and a heavy run of a pull request waits until all of them are green.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The full test suite of a pull request runs only after the Review 1 comment of the same head is posted and reports no defect; a new head needs a new Review 1 comment before its next full run, and targeted tests of the changed files stay allowed.
  The A38 guard refuses a local CI report whose run started before that comment; the runner holds `agent a38 run` and `agent a38 job` in `workvm_exec` and `test.run` until the platform posted that comment, and the CI controller holds the checks of a pull request head until that comment exists (posted through the platform on its own device, or a comment the guard's own check counts,
  whichever device posted it; spec 16 section 18.6) - except, since 2026-12-06, the release pull request of a repository's release rule (spec 16 section 18.2, section 4 below).
  The rule text is `docs/a38.md`, "Full suite after Review 1".

The owner, 2026-12-04: "Ich bin der Meinung, muss so sein.
Also nur wenn der Review 1 Comment fertig ist und das Ding
mängelfrei ist, erst dann laufen die Tests, vorher nicht."
Confirmed: "Ja, zwingend so umsetzen.
Zwingend."
(Numbered after its pull request, `adr/README.md`.)

## Context

`docs/a38.md` let the local CI report and the review comment appear "in either order", and a plugin of the platform's
users told sessions that CI runs in parallel to the reviews.
On 2026-12-04 four full runs of a private product
repository were running at once, one of them for a pull request without any review comment.
Such a full run holds about five cores for minutes, and
it is wasted whenever Review 1 then finds a defect, because the fix is a new head that needs a new run.

## Decision

### 1. The rule

The order is: quick checks and targeted tests of the changed files; Review 1 until it finds no defect, then its comment
for the final head; the full suite and its local CI report on that head; Review 2 in parallel to the full suite or
after it.
A new head needs a new Review 1 comment before its next full run - also when the earlier comment still covers
the new head for the review gate because only markdown changed after it.
A markdown-only pull request runs no suite at
all.
The holds of fork pull requests stay as they are.

**Review 1 comment of a head**: a first review run (`conformity-a` with `logic-a`) that the guard counts and that names
exactly that head.
A first run counts only with `defects` 0, so a counted comment is the defect-free one.

**Full suite**: `agent a38 run`, `agent a38 job`, the command of a job of the A38 manifest or a script that runs it
under any file name, and the CI checks of the pull request.
**Targeted run**: a command that names the test files or
test IDs of the changed files.
A whole test directory is no targeted run.

### 2. The guard

`agent_cli.a38_review.first_review_on_head_at` finds the oldest counted first-run comment of the author that names
exactly the current head (each comment is judged alone, so a newer one never hides an older valid one).
`agent_cli.a38_guard.report_review_order_reason` compares the selected report with it.
The report records when its run
ended (`recorded_at`, truncated to whole seconds) and each job's duration, not when it started; every job ran between
start and end, so the run started at the latest one second after `recorded_at` minus its longest job.
The report is
refused only when that latest start is before the comment's `created_at`: a run that started after the comment is
never refused, and a run that provably started before it always is.
The reasons:

- `local CI run started before the defect-free Review 1 comment of this head; run the full suite again after that
  comment`;
- `local CI report needs the defect-free Review 1 comment of this head before its run; run the full suite again after
  that comment` when no such comment exists.

The check is part of the report gate (`assess_from_parts`, `report_order_reason`): the selection of the report and its
fingerprint stay as they were, so the guard's change detection (`reload_gate_report`) is unchanged; a report waiver
(write collaborator, markdown-only, guard-docs, public repository) still applies, because then no report is needed;
in `observe` mode the order is not checked, because it depends on the review gate, which does not fail an `observe`
assessment either.
The review gate is read before the report gate for this (`assess_pull`); it reads nothing new.
Evidence reuse after
approval keeps the original measurement time, so a proposal or bootstrap run measured before the Review 1 comment of
its head cannot be reused.

### 3. The runner

`agent_runner.workvm.full_suite`:

1. **What it holds** (`is_full_suite`): a command of the shell line that runs `agent a38 run` or `agent a38 job`, in
   every form `a38_command.is_a38_run` recognises (now with the subcommands as a parameter).
   These two produce or
   reproduce the A38 evidence and are recognised by what they run, not by a file name.
2. **The head** (`bundle_heads`, `targets`): the A38 run of a platform session runs in a clone of the bundle the task
   fetched with `github.bundle` (`docs/a38.md`, "Author procedure").
   The repository is the run's `--repository`, else
   the bundled repositories the command or its working directory names, else the task's newest bundle; its head is
   the `head_sha` of the newest succeeded bundle of it.
   Without a known head the run is refused (`NO_HEAD`): the
   platform does not let a full suite through on data it cannot read.
3. **Review 1** (`reviewed`): a succeeded `github.comment` whose result names run `first` and `head` equal to that
   head (the pull request head the guard's parser read when the platform posted the comment), and whose machine block
   names exactly that head (`declared_head`; the check also accepts a first run on an ancestor when only markdown
   changed after it, which is no Review 1 of the new head), in any task of the runner.
   `github.comment` runs the
   check for `a38_review` true and for every body with the review marker, so both count.
4. **Where**: the pre-check of `test.run` (`op_prechecks.py`) and `WorkVms.call` for `workvm_exec`,
   before any VM is used.
   Both refuse `params_invalid` with a message that names the
   repository, the short head and what to do; no contract changes, both already carry a message.

**Not decidable on the command line**: a CI script under any name (`scripts/ci.sh`, `ci/stage2.sh`, a copy) cannot be
told apart from a targeted run (`pytest tests/x.py` is both, ADR-552 section 1.3), and a script can be renamed.
A
refusal by file name would be bypassed by a rename and would block targeted runs.
Such a run is bound by the rule text
(`docs/a38.md`, the session rules `images/harness/RULES.md`) and produces no evidence: only `agent a38 run` writes a
local CI report, and the guard refuses one that started before Review 1.

### 4. The CI controller

The controller (`agent_runner.ci.controller`, spec 16 section 18.1) runs the checks of `.agent/ci.json` on every new
head of a pull request a platform session opened.
A queued check of a head starts only once the runner's new link
operation `review` (`ci.area.Area.review`, the same `full_suite.reviewed`) answers `first: true` for that repository
and head; it is asked once per tick while a check of the head is queued and the answer was no. Since 2026-12-05 (spec
16 section 18.6) the controller also reads the pull request's comments at GitHub, at most once per poll interval while
the runner says no. Such a comment releases the checks of a head only when **all** of these hold (decided by the
orchestrator on 2026-12-05 under the owner's order to finish the work without him - in translation: "Report when CI
runs in the [private product repository], do everything on your own!"): it was posted by the same account as the pull request's author, compared by the numeric GitHub
user ID, never by the login; its machine block is well-formed and names exactly that head SHA; it is the first run;
it reports 0 defects - and the guard's own check (`agent_cli.a38_review.check_comment`, the check `github.comment` runs
before it posts) counts it as the first run on that head.
Anything else releases nothing.
So a Review 1 comment a
session of another pool device posted releases the checks as well.
Until then the
check's status is `pending` "waiting for the defect-free Review 1 comment of this head" and the metric
`agent_ci_checks_held_total` counts the ticks; a runner or GitHub that does not answer holds it as well.
A new head is
a new `Head` and needs its own answer.
The holds of `workvm_exec` and `test.run` (section 3) still read the records of
the session's own device.

**Exception since 2026-12-06** (extension of D-12, owner's order, in translation: "I want CI to run there again"; spec
16 section 18.2): the release pull request of a repository's release rule (for example `develop` -> `main` from the
repository's own branch, equal repository IDs, never a fork) is not held.
Its commits were each reviewed in their own
pull request, so a Review 1 comment on the release pull request would review nothing new.
Every other pull request -
another pair of branches, or a fork with the same branch names - is held as above.

### 5. The session rules and the guide

`images/harness/RULES.md` got a section for it, today "What a pull request tests and measures"; the guide
(`src/agent_platform/guide.md`) names it next to ADR-552.

## Consequences

- A session that posts its Review 1 comment outside the platform cannot start a full suite through the platform; the
  message says to post it with `github.comment` and `a38_review`.
  The CI checks of its pull request are released by
  such a comment only under every condition of section 4 (decided by the orchestrator on 2026-12-05 under the owner's
  order to finish the work without him).
- GitHub Actions that a repository starts on every push are no run of the author and are not held by this rule.
  This repository holds its own: since [ADR-692](692-pull-request-ci-of-this-repository-after-review-1.md) its pull
  request suites on GitHub Actions wait for the defect-free Review 1 comment of the head as well.
- The script-owned issue coordinator (`agent_cli`, `docs/issue-coordinator.md`) still runs its suite (phase `tests`)
  before the first review pair and comment.
  Reordering it touches every phase transition of the coordinator and is a
  change of its own; until then the guard refuses the report it publishes before the first review comment, so its A38
  tasks reach Ready only with a report waiver of the target repository.
- A Review 1 that finds defects now costs no full run; the cost of a defect-free Review 1 is that the full suite starts
  after it instead of in parallel.
