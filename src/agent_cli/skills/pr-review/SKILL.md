---
name: pr-review
description: >-
  Public review contract: quality and logic gates on a head SHA, model slot
  first then model slot second (providers default from ai-accounts.json and are changeable per task with agent task models). Requires spine. Review lanes execute no software. A human merges.
---

# Pull-request review contract

Requires **spine**.
Roles: `pr-reviewer-quality`, `pr-reviewer-logic`.
Order: model slot `first`, then model slot `second` (a coordinator A38 task with the external second review has no second slot; see Gates).
The provider of each configured slot (a driver that the device's `drivers.json` configures with a `lane` section) is the `models` value pinned on the task; the device's `ai-accounts.json` supplies the default at task creation (read it with `agent models first|second --task <uuid>`).
To run a slot with another provider, change the pin explicitly first with `agent task models --id <uuid> --slot first|second|implementer --vendor <provider> --reason "<why>"`; the change is recorded on the task and never applies silently.
Non-A38 tasks require both slots.
A coordinator A38 task requires `models.second: null` for the external second review, and a provider there when its worker sets `a38_second_review: "model"`; there is no built-in assignment.
The examples below name the provider pinned to each task slot; they do not assume a fixed vendor.
The same manifest must declare `lane_execution`.
The local harness's lane
starter starts review lanes on that external host; or a `delegate` declaration
names one local foreground operator command that runs each headless review lane
elsewhere.
Agent has no remote SSH execution mode of its own; the operator
command does the copy and transport.
`lane_execution` gates provider execution on this device; recording an Agent
for a lane started elsewhere does not need it.

Without this skill, `agent gate` and pr-reviewer `agent agent` commands refuse.

This file is the review contract.
Operators attach the skill; they do not
replace it with a second store or a side process.

## Gates

The static script starts every review lane and any implementation pass needed
to address findings.
Reviewers return findings to that script; they never start
subagents or interact with GitHub.
Gate recording and GitHub publication below
are script operations.
See
[DESIGN.md §19.1](../../../../DESIGN.md#191-responsibility-split).

Do not start a monitor, poll GitHub, or wait for CI or another review.
Return
findings or blockers to the script when the review work is exhausted.
The
script monitors events and informs a lane when further work is useful.

Two dimensions (quality, logic) and two slot stages (`review-1` = slot first,
then `review-2` = slot second).
The second stage runs only if
both first-slot dimensions are `approved`.
Exception: a coordinator A38 task with the external second review, the default,
pins `models.second: null`; it runs no second-slot lane, and its second review
comes from a human second reviewer as described in
[docs/issue-coordinator.md](../../../../docs/issue-coordinator.md).
With
`a38_second_review: "model"` the task pins `models.second` and the script runs
the second-slot lanes.

```bash
agent agent start --session <session-id> --task <uuid> --role pr-reviewer-quality --stage review-1 --vendor <first-slot-provider>
agent agent start --session <session-id> --task <uuid> --role pr-reviewer-logic --stage review-1 --vendor <first-slot-provider>
agent agent finish --id <uuid> --verdict approved|rejected|unavailable
agent gate record --task <uuid> --stage review-1 --dimension quality --vendor <first-slot-provider> \
  --verdict approved --head <sha> --agent <reviewer-uuid>
agent gate record --task <uuid> --stage review-1 --dimension quality --vendor <first-slot-provider> \
  --verdict rejected --head <sha> --agent <reviewer-uuid> --evidence "<findings>"
agent gate record --task <uuid> --stage review-1 --dimension quality --vendor <first-slot-provider> \
  --verdict unavailable --head <sha> --agent <reviewer-uuid> --evidence "<why>"
```

`gate record --verdict approved|rejected|unavailable` (`unavailable` needs `--evidence`).

Then the same two dimensions with `--vendor <second-slot provider>` and `--stage review-2`.

`--head` is lowercased and then compared as a string, so use the full
40-character SHA (64 in a SHA-256 repository) for every gate of a task; a short SHA counts as another head.
A `review-2` gate is
refused unless the latest `review-1` gates of both dimensions are `approved`,
by the first-slot provider, at that same head.
`--agent` names the finished
`pr-reviewer-<dimension>` row of that stage and provider; the inner-loop
`reviewer` role does not count.

Review lanes execute no software (no tests, builds, or servers).

The first review run reads `CONTRIBUTING.md` and `REVIEW.md` at the base
revision of the pull request, not at its head.
A pull request that changes either file does not replace that base text for
the rest of its diff.
Both files are binding.
Quality judges the change
against those files and against the skills attached to the review.
Logic
judges whether the change is sound and complete, and
whether it adds a second mechanism for a job those files say to reuse.
A
missing issue is not a defect.
The lane does not change files.
Its prompt contains this reminder on one line:
`Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files.`
Further sentences may follow.
They do not remove the task.
The sentence is a
reminder, not proof that the lane obeyed it.

Where review records decide, the hub compares a later head that only takes
`develop` in with the reviewed head and carries the clean record over, also when
the merge conflicted in nothing but Markdown and CSV files or the later commits
change nothing but CSV files
([A review carried over to a later head](../../../../docs/platform/pull-request-records.md)):
review such a head only when its page names the review as lapsed.
Where the reviews are comments, a later head that only merged the base or only
changed Markdown since the last reviewed head gets one reduced pass instead of
two full runs
([Reduced review of a later head](../../../../docs/a38.md#reduced-review-of-a-later-head)).
`agent a38 review-scope` names the class and writes that pass's prompt: the
earlier verdict stands, and the pass reads what the merges changed in the
files of the pull request and in the files they import directly together
with the text of the Markdown-only commits on that line, or the changed text.
A behaviour the merge changed in those files is a finding.
Where the reviews are records, no earlier verdict stands for any other later
head.
A head that only merged the base since the last head with a clean record of a
run gets that run as a review of the conflict resolution only
([Review records](../../../../docs/a38.md#review-records)).
The same command decides it with `--records --run <1 or 2>`,
`--reviewed-base <base commit>` and `--base-tip <proved base tip>`.
The platform's job names both commits; without a job both are the commit the
earlier review names as its base, never one computed now.
`--base-sha` is then the tip of the base branch in a new clone.
A commit of the branch's own in between, also one that changes only Markdown,
gets the full review, and so does a head without one of these commits or whose
base no longer holds them.

In a repository that adopts A38 (it has `.github/a38.json` on its default
branch, whether its guard workflow judges A38 or, as in `DFXswiss/agent`, the
approval gate of agent.dfx.swiss does), both dimensions of both stages also judge the change against
the general pull request quality rules of A38
([Pull request quality rules](../../../../docs/a38.md#pull-request-quality-rules)):
declared deviations, complete tests of every function the change adds or
changes, real tests instead of fake tests, a self-contained pull request,
every bug found reported, a feature switched by one line,
`docs/ci-runner-budget.md` updated with every change of the automatic jobs or
their measured figures, and `docs/ci-workflows.md` updated with every workflow
or platform check added, removed or renamed and every change of what starts
one, its runtimes measured or `—`, never estimated.
A violation is a finding.
The title and text of the pull request, as they stand on GitHub at the reviewed
head, are part of the change: a title or text that breaks the repository's
binding rule (`CONTRIBUTING.md`, "Pull request text" where it states one: the
title prefix, the labeled summary, the sections `Production impact` and
`Depends on`, or `Production impact: none — docs only` for a Markdown-only
pull request) is a finding of both stages.
The prompt of each lane
contains this sentence as well:
`Check this pull request against the pull request quality rules of A38 (docs/a38.md in DFXswiss/agent).`

A new endpoint, user-interface control, visible error text, clock or time
window, or permission check is a finding when an existing element in that
repository does the same job and the pull request does not name that element
and state the different job it has.
The same job is the purpose the caller
already has.
Different behavior is not a different job.
A helper the caller
does not see is outside this rule.
"Cannot" alone, a missing or empty reason,
or calling the finding not relevant does not clear it.
Setting the finding
aside does not clear it.
A hard requirement in those files cannot be waived
by a sentence in the pull request.
An existing element whose job is different
is not a substitute, and the review names the element and its job.

## Finding classes

While the hub's switch `finding_classes` is off, every finding of a stage is a defect as the sections above say.
While it is on, the hub's review jobs name it in their prompt, and the review works as `REVIEW.md` ("Three classes of finding") states:
- It reads the to-do list of the task first (`task.todo_list`); what stands there as open is known and is not reported again.
- It checks every to-do the pull request claims as done; one that is not done is a finding of the class `task_todo`.
- It gives every finding one class: `merge_blocker` with exactly one harm (`build`, `regression`, `security`, `data`, `money`, `rule`, `false_rule`), `task_todo`, or `hint`.
- Where a reviewer cannot decide between `merge_blocker` and `task_todo`, the harms `security`, `data` and `money` decide for the merge blocker and every other case for the to-do.
- A missing test is a `task_todo`, never a merge blocker of its own.
- A defect from before the pull request that it neither touches nor worsens is reported once and becomes a task of its own, not a finding of this pull request.
- Only merge blockers gate the stage and count as `defects`; in the machine block of a second-run comment `merge_blockers`, the same count, takes the place of `blocks_merge` ([Review completion](../../../../docs/a38.md#review-completion)).
- A reduced review of a later head (`agent a38 review-scope --classes`) does the same for the difference it reviews.

## Verdicts

- `approved` → close the matching checklist key with evidence.
- `rejected` → do not treat the stage as passed.
  `--evidence` is required.
  On a
  task that carries a pull request the evidence is queued as a review there, so
  the findings reach the author instead of stopping the task silently; the review
  is a `COMMENT`, never `REQUEST_CHANGES`, so it cannot hold a merge closed.
  `agent github pending` performs the HTTP.
  A task without a pull request
  records the rejection and reports that nothing was queued.

  On implement / resolve-conflicts, `agent gate record` returns the task to
  `implementing`.
  On workflow `review`, the task stays in pr-review and is not
  `done`.

  The evidence becomes the body of that review unaltered, under a generated
  heading naming vendor, dimension and head.
  Write it for the
  author and not for the lane: one finding per line, `file:line` first, then what
  is wrong in a sentence.
  Leave out `STATUS=`, session ids and anything else that
  only means something inside the runner — it reaches a human who has none of that
  context, and it buries the finding it is printed next to.
- If a vendor cannot run, record `unavailable` with `agent gate record`.
  That
  sets the task to `gate-blocked` only on workflows `implement`,
  `resolve-conflicts`, and `review`, and only from state `pr-review` or
  `pushing`.
  It does not write the checklist.
  Then close the matching gate
  checklist key with `close-step --status unavailable` and evidence.
  Do not
  record `approved`.
  Never record a gate for a provider the task does not pin;
  to switch provider, record `unavailable` first and then change the pin with
  `agent task models --id <uuid> --slot <slot> --vendor <provider> --reason "<why>"`.
  Do not substitute another vendor without changing the pin first.

Zero findings only after an explicit complete pass.
Empty, partial, timeout, or unavailable output is not zero findings.

A reported point that contradicts a verified repo rule or fact may be
dismissed with that evidence; it is not a defect.

A finding gates the stage only when this change introduced it.
In a repository
that adopts A38, its pull request quality rules make three exceptions: a function the change adds or
changes is in scope as a whole, so its missing tests (rule 2) and a fake test
offered for it (rule 3) gate even where they are older than the change, and a
bug follows rule 5 (below).
A rule the
surrounding code already broke is reported, not gated: put it in the `--evidence`
of the verdict you do record, say that it is inherited, and leave it to the
author.
Judge against the diff to the merge base, not the file as it now stands —
touching a line does not put everything about that line in scope.
The check is
cheap: if the same defect sits in code this change did not touch, it is
inherited.
Blocking a pull request on debt it did not create is how a review
stops being read.

Exposing a defect counts as introducing it.
If the change makes a pre-existing
fault reachable where it was not, more likely to be hit, or worse when it is,
gate on that: the fault is older than the change, the reachability is not.
Say
which of the two you are gating on, because they are fixed differently — the
author can undo the exposure without owning the fault.

In a repository that adopts A38, a pre-existing bug falls under rule 5 of its
pull request quality rules: the
review reports it with its place and evidence, and decides in writing whether
it is fixed in this pull request or deferred; a deferral it grants is listed
with its reason under `Set aside:`.
A bug left neither fixed nor granted a deferral is a defect.

## Coverage, handbook, contributing

`coverage_ok` and `handbook_ok`: `ja` / `nein` / `n_a` only from the **target
repository’s** written rules, with evidence.
`n_a` only when that repository
does not have the requirement.
In a repository that adopts A38, the A38 pull
request quality rules count as its written rules, so rule 2 sets the coverage
requirement there.

`contributing_ok` after the gates.
`deviation_declared` and
`deviation_granted` are separate.
An undeclared or ungranted break stays
`nein` on `contributing_ok`.

## Pull requests

The agent does not merge.
Open the draft pull request before any code is
written: the branch, one signed initial commit (empty is allowed), the push and
the draft
([pull request lifecycle](../../../../docs/pull-request-lifecycle.md)); a human
merges.
The tests the pull request touches and these review gates are Ready
requirements, not draft publication gates.

A draft plus local tests is not done.
Quality and logic of one model-slot stage
run in parallel on **this** head.
The session that authored the diff does not
sit those reviews.
Inner `review-loop` rounds are not these gates.
Stay draft
until both review runs on this head are approved.
The first review run is
`conformity-a` with `logic-a`.
The second review run is `conformity-b` with
`logic-b`.
That approval still
covers a later commit when the current head contains the reviewed commit,
that commit is after the pull request base, and every file changed between it
and the current head ends with `.md`.
The target
repository's written CI rules hold on this head.
CI stays bound to the current head.
Two review runs are required.
The checklist
keys for the second run are `n_a` with evidence exactly
`second review not posted` only when the pull request opener is listed in
`one_review_authors` in the trusted `.github/pr-guard.json` on the default branch.
That list is the
exception.
A missing file, a missing key, and an empty list keep the standard,
and `done` waits for both gates.
An entry that exists only on the pull request head does not count.
The frozen `dfx-local-ci/v1` format and legacy verifier do not
themselves determine applicability.
Private visibility alone is not A38 opt-in or
permission to skip GitHub CI.
Under the central [A38 standard](../../../../docs/a38.md)
and [guard guide](../../../../docs/a38-guard.md), private local code-gate equivalence
requires trusted-base opt-in through a valid A38 manifest, assessment against the
canonical active policy, and a separate live join against the actual latest
report-like GitHub comment by the PR author; public A38 adopters require the
author report in addition to cumulative GitHub CI.
Private repositories without that opt-in and non-A38 repositories retain their
existing written CI rules.
For applicable GitHub CI checks, `skipped` and `cancelled` are not green unless the workflow documents that skip.
A verified author A38 report on this head may treat a matching required check that concluded `skipped` or `neutral` as green; `cancelled` and failed still block.
Independently
required GitHub-only checks, technical merge restrictions, review gates, and
human merge remain required.
`agent allow --action pr-ready` only checks task state; do
not mark ready if it denies.
Then one comment whose lanes are exactly
`conformity-a` with `logic-a`, and a later comment whose lanes are exactly
`conformity-b` with `logic-b`.
Two reviews are required before Ready.
One
review is enough only when the pull request opener is listed in
`one_review_authors` in the trusted `.github/pr-guard.json` on the default branch.
A missing file, a missing key, or an empty list keeps two reviews required.
An entry that exists only on the pull request head does not count.
The second
comment does not replace the first-run comment and is not used when the guard
chooses the review comment, but it can complete the review rule that held fork
CI approval and Ready require.
Ready still requires it under the standard.
A newer one does not hide an older valid first-run
comment.
Choosing that comment ignores the second run.
While the switch `finding_classes` is on, as on agent.dfx.swiss
([ADR-2294](../../../../docs/platform/adr/2294-three-classes-of-finding-and-the-merge-condition.md)),
the machine block of a second-run comment names the integer `merge_blockers`,
equal to `defects`, and no `blocks_merge` key, as the worked comments whose
titles end with `merge blockers counted` show
([examples](../../../../examples/a38-review-comments.md)).
The hub refuses a Review 2 block that names `blocks_merge` while the switch is
on, and one whose `merge_blockers` differ from its `defects`.
While the switch is off, the block names the JSON boolean `blocks_merge` instead.
The newest
well-formed second-run comment that covers this head still returns a ready
pull request to draft when its `merge_blockers` is >= 1 (switch off: its
`blocks_merge` is true and `defects` is an integer >= 1).
The reason is `Review defects block the merge`.
A write hold does not keep Ready.
A newer well-formed second-run comment
with `merge_blockers` 0 (switch off: `blocks_merge` false) clears that.
A comment that does not parse, whose
declaration or human record is invalid (including a missing prompt or a
missing record), whose visible sentence does not match its merge signal, whose
pass-run titles do not name one shared non-empty review session, or whose
merge signal is not of the switch's shape paired with a counted `defects`, does
not clear an older blocking comment and does not itself return the pull request
to draft.
Under the standard that
comment leaves the second review missing (`second review comment missing`).
For an opener on the exception list, that absence does not fail Ready.
The
guard does not judge that name.
The titles and the lanes name the model the
review session ran with (provider, catalog label and model ID, for example
`Anthropic`, `Claude Opus 5.5`, `claude-opus-5-5`), never a session ID;
agent.dfx.swiss checks them against the model it recorded for a subagent session of the task
(KONZEPT E-80).
Older comments that name a review session stay readable.
Posted before the first run, the second
comment still does not replace the first-run comment.
If the only review comment is the second run, the result is
`review completion comment missing`.
The comment Ready reads is the first
run.
A pass run there that does not name one shared non-empty model in both
titles is `review title model missing`.
An `n_a` run names no model.
A comment that contains both full runs is neither comment
(reason `review runs must be separate comments`).
Then mark the GitHub
pull request Ready for review (`isDraft=false`).
That leave-draft step is
not merge and not pull-request completion.
A coordinator A38 task never sets
`isDraft=false`; the guard owns Ready (see docs/issue-coordinator.md).

## Approving

Once both review runs on **this** head are `approved` and CI on this head is
green, insert a `review.post` with `event: APPROVE` alongside the first review run comment.
A coordinator A38 task posts no `APPROVE`; the guard owns Ready.
One review is enough for that step only when the pull request opener is listed in
`one_review_authors` in the trusted `.github/pr-guard.json` on the default branch.
A missing file, a missing key, or an empty list keeps two reviews required.
An entry that exists only on the pull request head does not count.
That is a review this account submits on the pull request, not a merge and not
completion: the agent still does not merge, and a human still does.
Claim
completion only after that human merge is verified.

`APPROVE` is only for that state.
A rejected gate publishes `COMMENT`, never
`APPROVE` and never `REQUEST_CHANGES` — the executor refuses the last one, because an
account that can request changes can hold a merge closed through branch protection.

Locate these files with `agent skills path`.
