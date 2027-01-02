# ADR-1065: The A38 test and review protocol of the core repositories of DFX

Status: Accepted (2026-12-12, decision of the owner, with the owner's correction of the same day).
Extends
[ADR-758](758-three-environments-each-follows-its-branch.md) (section 3: what the release pull request `staging` ->
`main` needs before its merge) and [ADR-902](902-no-ci-before-review-1.md) (what the light checks after Review 1
cover); it replaces and weakens no rule of them or of [ADR-863](863-heavy-suites-only-by-manual-start.md) and
[ADR-889](889-one-ci-start-rule.md), except its amendment of 2026-12-16 (section 8), which overrides ADR-863, ADR-889 point 4 and ADR-902 for the newest staging head of `DFXswiss/agent`; its amendment of 2026-12-19 (section 11, the default CI budget) ends that override: the heavy suites start by hand again, also there.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md) for `DFXswiss/agent`: fresh results of the heavy tests take the place of a heavy run on exactly the release head (section 4 item 2), the items per heavy suite and `release suites` are gone (sections 7 to 11).
What a pull request and a release need says ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone, since 2026-12-24 for every core repository: wherever this decision asks for heavy suites on the release head, fresh results of the heavy tests take their place.
Section 3 stays as it is.
Changed by the [amendment of 2026-12-26](#13-amendment-of-2026-12-26-the-release-gate-is-an-ordinary-check): the release gate runs like an ordinary check of the release pull request, and nothing repeats it by itself.
Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): in stage 1 the touched heavy runs start after the light checks, no longer before Review 1.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59) (its entry "Seit 2026-12-12 ADR-1065")
- Deviates from DESIGN.md: no
- Summary: One protocol of three stages holds for every core repository of DFX.
  It is defined in `docs/a38.md` (section "Test and review protocol"), on top of the existing rules.
  A feature pull request goes into `develop`; after the defect-free Review 1 comment of its head the light checks run as before and cover every light test the change touches, selected fail-closed.
  The release pull request `develop` -> `staging` runs only the light checks.
  Before every merge of the release pull request `staging` -> `main`, every heavy suite of the repository (full CI, end-to-end, visual and the others), each started by hand (in `DFXswiss/agent` through its release suites, sections 9 and 11), has passed on exactly its head, together with a release review and the Cloudflare security review of the released range.
  A core repository without `staging` needs neither review for its release pull request `develop` -> `main` (owner decision of 2026-12-15); `DFXswiss/packages` has `staging` since 2026-12-26 (section 12).
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): in `DFXswiss/agent` fresh results of the heavy tests take the place of the heavy runs on a release head.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-12, verbatim except for one elision: `[...]` stands for the organization's name, which the name scan
of this repository does not allow directly before the word that follows it:

> feature pr erfolgen immer nach develop, grundsätzlich soll bei einem feature pr immer alle tests laufen gelassen
> werden, welche durch den pr berührt werden. wie man das am besten macht weiss ich nicht.
> release pr develop to main soll nur die schnellen leichten co tests besitzen
> release pr staging to main soll per default die vollständige testsuite haben inkl vollem ci test, e2e test und co.
> diese schweren tests sollen jeweils manuell aktiviert werden müssen, sie müssen manuell aktiviert werden, gehören
> aber grundsätzlich zum standardprotokoll und sollten immer stattfinden bevor wir nach main mergen.
> auch ein pr review sollte stattfinden und ein cloudeflar security review (gibts n repo für, haben wir schon mehrfach
> genutzt und in intern dokumentiert)
> das ist das setup wie ich es für alle [...] core repos haben möchte.
> gib das einem task damit der das unter A38 als Protokoll definiert und wir uns zukünftig daran halten

The owner's correction of the same day: the protocol complements the existing rules and replaces none.
"No CI before
Review 1" (ADR-902) and "heavy suites only by manual start" (ADR-863, ADR-889) stay exactly as they are.
The touched
tests of a feature pull request run after the Review 1 comment of its head within that start rule; the heavy suites
stay manual and become a mandatory step before every merge `staging` -> `main`. "release pr develop to main" means the
release pull request `develop` -> `staging`.

## Decision

### 1. One protocol, defined in A38

The protocol is part of the A38 standard (`docs/a38.md`, section "Test and review protocol"): its three stages, who
starts what, what blocks the merge, the table of the core repositories and the wiring of the Cloudflare security
review.
An adopting repository points to it and does not copy it, as for every A38 rule.

### 2. Stage 1: feature pull request (always into `develop`)

Everything of ADR-902 and ADR-863 holds unchanged.
In addition, the light checks that start after the defect-free
Review 1 comment of the head cover every light test the change touches.
Which tests a change touches is decided per
repository by the selector A38 names (`jest --findRelatedTests`, the Lerna package graph, or the whole light suite)
and fails closed: a changed path that no rule maps, a change of the build or test infrastructure (workflows,
dependency and lock files, test configuration, shared fixtures), a deleted or renamed source file, and a selector that
errors or cannot read the change list select the whole light suite.
A touched test that is heavy by the repository's
definition (it needs a service, a database, a browser or a Docker build) stays a heavy suite: it starts only by hand,
as before, and runs at the latest in stage 3, where in `DFXswiss/agent` a person starts it through the release suites (sections 9 and 11).
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): for `DFXswiss/agent` ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone says when and how such a test runs.

### 3. Stage 2: release pull request `develop` -> `staging`

Only the light checks as today: in `DFXswiss/agent` from the push run of its head (ADR-957), in the other repositories
from the release pull request's own run.
No review comments and no heavy suite: unchanged.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): nothing of it for `DFXswiss/agent`; the status `heavy results check` a person can post there informs and is required nowhere.
Changed by the [amendment of 2026-12-27 in ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early): in `DFXswiss/agent` the light checks of the head of `develop` also judge both lists, so a red, missing or too old row holds this merge.
Changed by section 12 for `DFXswiss/packages`.

### 4. Stage 3: release pull request into `main`

Before every merge of the release pull request `staging` -> `main`, on exactly its head:

1. the light checks (unchanged);
2. every heavy suite of the repository, each started on that head by a person (in `DFXswiss/agent` through its
   release suites, sections 9 and 11), green;
3. the release review: one review run of the diff between `main` and the head, posted on the release pull request
   without the A38 review marker, naming the head and reporting no defect (posting it without the marker is a proposal
   that waits for the owner's confirmation);
4. the Cloudflare security review of the released range (section 5), passed.

A new head needs 2 and 3 again; 4 then needs a run over the added commits only.
The merge needs all four.
A required
check of `main` that is green only when every heavy suite succeeded on that head, set by the repository's
administrators, enforces 2; until a repository has one, the person who merges checks 1 to 4 on the head.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): in `DFXswiss/agent` item 2 is fresh results of the heavy tests in the result file at that head; a new head needs a new check, but no new run while the results are fresh.

A core repository without `staging` (`DFXswiss/packages`, `DFXswiss/docs`) reaches `main` through its release pull request `develop` -> `main`.
It needs only its own checks of that pull request: items 3 and 4 and the release gate (section 7) do not apply to it, and item 2 has nothing to run, since neither repository has a heavy suite.
This is the owner's decision of 2026-12-15, asked whether to remove the release gate from `DFXswiss/packages` and whether that holds for `DFXswiss/docs` too: "ja, entfernen, auch für docs".
Until then this section asked for both reviews there.
Changed by section 12 for `DFXswiss/packages`, which has `staging` and a release gate since the owner's order of 2026-12-26; for `DFXswiss/docs` this stays.

### 5. The Cloudflare security review

The tool is [`cloudflare/security-audit-skill`](https://github.com/cloudflare/security-audit-skill), skill
`security-audit`, at the commit the organization's internal security-audit procedure pins (today
`c1c8a8c1471069fb0e188eeaff69b8e8db6564a8`), profile `deep`.
It has run several times on the core repositories; the
procedure and the record of every run are in the organization's internal repository.

- Stage: the release pull request into `main` (stage 3), as a scoped run over the commits from the tip of `main` to
  the head, judged at the head, source only.
- Who starts it: a person, at stage 3; on agent.dfx.swiss it is an audit task of its
  own whose sub-agents run read-only.
- Its output: the procedure's artifacts (`findings.json` and `coverage-ledger.json`, each checked by the tool's
  validator, and `REPORT.md`, `FINDINGS-DETAIL.md`, `NEEDS-VALIDATION.md`), recorded in the internal repository, and
  one comment on the release pull request that names the head, the range and the result.
- Passed: the run status is `complete`, both validators passed, and no `confirmed` finding of severity `critical`,
  `high` or `medium` whose root cause the range introduced or changed is open on the head.
  Findings `needs_validation`,
  `low` and `informational` do not block; each is entered in the organization's list of security findings with an
  owner.
  This pass criterion is a proposal that waits for the owner's confirmation.
- Not for the organization's internal repository: it holds documents only, no code that runs, so the review has no
  trust boundary to check there.

### 6. Where two rules meet

Each conflict in one line, with the reading that keeps both rules:

- Release review vs "release pull requests get no review comments" (`CONTRIBUTING.md:24`, `docs/platform/adr/902-no-ci-before-review-1.md:32`): the release review carries no A38 review marker, so it is no Review 1 or Review 2 comment, starts no gate and counts for no guard.
- Stage 3 vs "a heavy suite that did not run is no missing check" (`CONTRIBUTING.md:25`): that sentence keeps holding for every pull request into `develop`; stage 3 is a condition of the merge into `main` only.
- Stage 3 vs "a release pull request is outside the A38 scope" (`docs/platform/adr/758-three-environments-each-follows-its-branch.md:80`, `docs/a38.md:80`): that scope is the guard's (its report and review-record gates, `a38.exclude`) and stays; stage 3 is a merge condition the person who merges checks, and no guard judges it.
- Stage 1 "every touched test runs" vs "a test that needs a database is heavy" (`CONTRIBUTING.md:90`): in this repository and the private API repository the unit tests need PostgreSQL, so they stay heavy, start only by hand and run at the latest in stage 3, where in this repository a person starts them through the release suites (sections 9 and 11).

### 7. The release gate shows each item (owner decision of 2026-12-14)

On the release pull request DFXswiss/agent#1079 the heavy suites had been started by hand, but the only entry among its
checks was one failed status of the gate, because a suite was still running; the owner called that a bug and wants no
name of the standard on a release pull request.
So, in every core repository with a release gate:

- No check, status, job or workflow name of the gate contains `A38`; the gate's workflow is `release gate`, and its job
  is named apart from every status context (`release gate run`), since a skipped check run of a status context's name
  would count for that required status.
- Each item is a commit status of its own on the head, linked to its deciding run: `release gate / <suite>` per heavy
  suite (`pending` while not started, `pending` while running, `success` when its newest run and every job of it
  succeeded, `failure` otherwise), `release gate / release review` and `release gate / Cloudflare security review`
  (`pending` while not recorded, `success` when passed, `failure` on a `fail` record or a blocked entry).
- The overall `release gate` is `success` only when every item is `success`, `failure` when any item is `failure`,
  else `pending`; it is the status `main` requires.
- Every run of the gate posts only the statuses that changed (section 8 for the required run).

This section changes only what the gate shows, and when; section 8 changes who starts the heavy suites of item 2 of section 4 in `DFXswiss/agent`.
Section 10 shows the items in the job summary of the gate's run behind the one status `release gate` instead of a status each.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): in `DFXswiss/agent` one item `heavy results` takes the place of the items per heavy suite.

### 8. Amendment of 2026-12-16: green CI on the newest commit, the suites start by themselves

Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the gate of `DFXswiss/agent` starts and requires no heavy suite on any head; its order without a cancelled check and the rules of its records stay.
Changed by the [amendment of 2026-12-26](#13-amendment-of-2026-12-26-the-release-gate-is-an-ordinary-check): the gates of `DFXswiss/agent`, `DFXswiss/app` and `DFXswiss/wallet-api` run on no schedule and by no dispatch any more.

The owner's words of 2026-12-16, in order:

- "Der neuere Lauf wartet, statt den älteren abzubrechen, das wäre falsch, veraltete läufe brechen wir ab, aber auf dem neusten commit, da verlange ich grüne ci"
- "das muss wo immer möglich immer auf github laufen, Minuten auf 0 gilt nur für privat repos"
- on the gate showing "not started - start by hand" for the four heavy suites and "not recorded yet" for both records: "das scheint mir ein fehler zu sein"
- on the required run of the release pull request: "c" - the required run always ends green, and the merge into `main` is held by the status `release gate` alone, accepted only from the gate workflow's source GitHub Actions.

Observed: on the staging head 6a6c2fdc the required run of DFXswiss/agent#1434 cancelled itself while the gate was
`pending` and left the only red check of the commit; on the develop head 52986222 three gate runs that GitHub's
concurrency cancelled as superseded stood as cancelled checks.

So, overriding ADR-863 and ADR-902 for the newest staging head and the sentences of section 7 they replace:

- The gate starts the heavy suites: every judging run dispatches, on GitHub Actions with the workflow token, each heavy
  suite that has no counted run at the newest staging head, once per head; a newer head gets its own runs, and the
  older head's run is cancelled by the newer run of the same suite.
- GitHub promises no `workflow_run` event for a run the workflow token dispatched, so the gate also runs four times an
  hour on a schedule, off the full hour, and normally judges a suite it started within about 15 minutes after the suite
  ended.
- GitHub may delay or drop a scheduled run; the status then stays `pending`, and a dispatch of the gate on `main`
  judges at once.
- A run of the gate that breaks anywhere sets the overall status of every open release pull request it can read to
  `pending` before it ends red, so a run it superseded never leaves an older `success` standing.
- The required run of the release pull request judges and posts like every other run and ends green; only a run that
  breaks ends red.
  It never cancels itself.
- No run of the gate is in a shared concurrency group, so GitHub cancels none; the gate's script keeps the order: a
  run waits for older judging runs, and a run that finds a newer judging run ends green as superseded.
  Changed on 2027-01-02: a run also looks for a newer one while it judges, and it waits only for older runs that are in progress.
  When that wait reaches its limit, the run judges instead of breaking, since no older run can post a verdict that late.
- ~~The ruleset of `main` requires the status `release gate` from the source GitHub Actions; an admin sets that source.~~
  Changed by the [amendment of 2026-12-27 of ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging): nobody applies such a ruleset without a bypass for the owner, so only the hub's merges wait for that status.
  A workflow a branch adds with `statuses: write` posts from the same source, so the status stays forgeable as the
  gate's header says; "Require workflows to pass" for this file no longer holds the merge by the run's conclusion.
- A record still needs a comment of a GitHub user of type User with write access whom an admin lists in
  `A38_RELEASE_RECORDERS`; an App cannot post one, so the platform posts records only through such a listed user
  account.

### 9. Addendum of 2026-12-17: the heavy suites run live in the release pull request

Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the workflow `release suites` is removed and this section no longer applies.

Observed: on DFXswiss/agent#1434 (staging -> main, head fa7047f) the gate showed seven `pending` statuses after the
suite `test` had passed and `platform-web` had been cancelled.
The suites the gate dispatched with the workflow token showed on the commit but in no pull request's Checks, their
end started no `workflow_run` event, and the schedule ran three times that day, so nothing judged the head again.

So, for the newest staging head and changing how section 8 starts the suites:

- A push to `staging` starts the workflow `release suites` (`.github/workflows/platform-release-suites.yml`) on exactly
  the pushed commit; it calls each heavy suite as a reusable workflow.
- GitHub shows the push runs of a pull request's head commit in its Checks, so every job of every heavy suite shows in
  the release pull request `staging` -> `main` itself: queued, running, its duration, its result with `cancelled`, its
  log, and GitHub's own re-run.
- A push by a person starts `workflow_run` events, so the gate judges when that run starts and ends; after each suite
  the job `report <suite>` dispatches the gate on `main`, so a suite's status follows within seconds of its end.
- The job `report <suite>` dispatches only when the gate file of `main` names `platform-release-suites.yml`: an
  older gate of `main` does not count the called suites and would start each suite's own workflow, which cancels
  the called suite in its group and runs it again.
- The gate counts that run for each suite next to a run of the suite's own workflow at the same head, and the newest
  decides; there the suite's jobs of the latest attempt decide once the suite ended, and a job that did not pass links
  its own log.
- The gate dispatches `release suites` only when no run of it shows at the staging head within its wait (a push GitHub
  started no workflow for), and dispatches nothing while every suite has a run at the head, so no suite starts twice.
- One exception remains on the release that brings `release suites` to `main`: the release pull request's required
  `pull_request` run of the gate runs the file of `main` under its ruleset, so that older gate can start each suite's
  own workflow once more for that head; the statuses count the newer run, and the exception ends once the workflow
  is on `main`.
- A staging head from before that workflow gets each missing suite dispatched on its own, as in section 8.
- Only a push to `staging` starts it; an ordinary pull request gets no run and no gate job from it.
- The statuses, the records, the required status `release gate`, the exact head and its comparison with case stay as
  in sections 7 and 8.

### 10. Addendum of 2026-12-18: one status, the items in the job summary

A user asked for a concise Checks display on the release pull request DFXswiss/agent#1560: next to the native jobs of
the release suites, the gate added seven statuses (`release gate` and one per suite and record) that repeated what the
jobs show.

So, changing only how section 7 shows the items:

- The gate creates one commit status on the head, `release gate`.
  No ruleset of `main` requires it ([amendment of 2026-12-27 of ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)); the hub's merges wait for it.
  The one exception is that of [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 12, which an administrator of the organization approves for `staging` -> `main` of `DFXswiss/agent`.
  Its description says how many items passed and which are open (`N of M passed; waiting for: ...`) or the first that
  failed.
- Its link opens the judging run, whose job summary lists every item - each light check, each heavy suite with its
  progress, each record - with its kind, state, detail and deciding run, job log or comment, every job that did not
  pass with a link to its log, and which reviews are still open.
- The link carries a fragment of the digest of every item (`#gate-<digest>`): a changed detail posts the status again
  with the link of the run that shows it; another evaluation of the same state posts nothing.
- No item status (`release gate / <suite>`, `release gate / release review`, `release gate / Cloudflare security
  review`) is created.
  A head that already carries one, posted by an older gate file (the file of `main` that the required `pull_request`
  run uses until this change is released), keeps it updated under the rules of section 7, so it never stands stale;
  GitHub deletes no status.
- Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the summary lists the light checks, the one item `heavy results` and the records.
- Every state, rule and link of section 7 stays: a suite not started or running and a record not posted are `pending`,
  never `failure`; the overall status is `success` only when every item passed, on exactly the head.
- GitHub limits what stays visible: the check run `release gate run` of the required `pull_request` run, the job
  `release source branch`, the jobs of each called suite and the four jobs `report <suite>` remain checks of their own.
  The gate's job cannot carry the name `release gate` (a skipped check run of that name would satisfy the required
  status, section 7), and the jobs of a called workflow always show one by one.

### 11. Amendment of 2026-12-19: the default CI budget - the heavy suites start by hand again

Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): `release suites` is removed, and no heavy suite is needed on the release head; the gate still starts none, and the budget, the light checks and the approvals stay as written here.
Changed by the [amendment of 2026-12-26](#13-amendment-of-2026-12-26-the-release-gate-is-an-ordinary-check): no comment, no run of a light check and no schedule starts the gate of `DFXswiss/agent`, `DFXswiss/app` or `DFXswiss/wallet-api` any more, so the points here on what judges a head again no longer apply.

The user's order of 2026-12-19: every push to `develop`, `staging` and `main`, with its release pull request updates
and every automatic follow-up, stays at or under the default CI budget of `CONTRIBUTING.md` (600 runner-seconds),
staging without exception; work beyond it is started explicitly and stays mandatory on the right head.

Measured (first attempts, the sum of each assigned job's runner time): the push of staging head 4eb845f started the
release suites run 50482897830, which alone spent 25,376 runner-seconds; the light checks' `workflow_run` events of the
same push started gate runs that waited for each other for about 20 minutes each.

So, superseding only the automatic starts of sections 8 and 9:

- No push starts `release suites`: its only trigger is `workflow_dispatch`.
  A person starts it on `staging` once the release head stands (`gh workflow run platform-release-suites.yml --ref
  staging`, or Actions -> release suites -> Run workflow); it calls each heavy suite on exactly that head, as in
  section 9, and its jobs show in the release pull request's Checks.
  Corrected by [ADR-2111](2111-dispatched-runs-report-a-commit-status.md): GitHub lists no check run of a dispatched run in a pull request's checks, so the suites show there as commit statuses `... (workflow_dispatch)`, one per suite, one per job for `platform-web` and for `platform-runner` also the one of its guest tests `platform-guest-linux`, each linking its run.
  A cancelled run of a suite ends its status that still stands `pending` as `error` ("cancelled"), linking the run to start again, in the suite's own run and in the release suites alike ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md), amendment of 2026-12-23).
  A person may also start a suite's own workflow there; the newest counted run decides, as before.
- The gate starts no suite: not on any event, not as the fallback of section 9, not on its schedule.
  It holds `actions: read` and no right to dispatch.
  A suite without a counted run at the head stays `pending` ("not started - start the release suites by hand on
  staging"), so the required status `release gate` holds the merge into `main` until every heavy suite, both records
  and the light checks passed on exactly that head (fail closed); the evidence it requires is unchanged.
- The first attempt of a light check's `push` run on `staging` starts no judging gate run (its job is skipped and takes
  no runner): a release head passes only after its heavy suites, which a person starts after the push and whose events,
  reports and the schedule judge the head again.
  A re-run of a light check (attempt 2 or later) and a light run a person dispatched are judged on request, while in
  progress and on completion, so a head that passed never keeps a stale `success` while a newer run of a light check
  runs or failed; every run of a heavy workflow is judged as before.
- The schedule stays four times an hour: a scheduled run is an event of its own, independent of any push, and the
  fallback for a delayed or dropped event.
- The separate release approvals stay: the release review and the Cloudflare security review records, the record rule,
  the recorders and the status `release gate`, which the hub's merges wait for (exception: section 10) and no ruleset of `main` requires.
- Which gate file runs: the release pull request's `pull_request` run uses the file of its merge ref
  (`refs/pull/<n>/merge`, for a release pull request the tree of `staging`), so it starts no suite from the merge of
  this amendment into `staging` on; the `workflow_run`, comment and schedule runs use the default branch's file,
  `develop`.
  Only a dispatch of the gate on `main` runs main's file; since release #1805 (main 814752e) it holds this amendment,
  so no gate file on `main`, `staging` or `develop` starts a suite.
- Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (an owner decision): `platform-web` of the release suites also holds the checks that no push runs any more, the web and E2E static checks, the web consistency and UI tests and the release build checks of the web client, in its jobs `web`, `vitest` and the new `e2e static`.
  The gate requires `web` and `e2e static` by name (`REQUIRED_JOBS`), so a run of `platform-web` without one of them never passes; every job of the run must succeed, as before.

### 12. Amendment of 2026-12-26: DFXswiss/packages releases through staging

The owner's order of 2026-12-26: `DFXswiss/packages` gets the same release process as `DFXswiss/agent`.
So the decision of 2026-12-15 in section 4 no longer holds for that repository; for `DFXswiss/docs` it stays.

- Its changes reach `main` through `develop` -> `staging` -> `main`, and stage 3 asks there for the light checks, the release review and the Cloudflare security review of exactly the head.
- In stage 2 its release pull request `develop` -> `staging` has only the source check `release source branch`; the merge into `staging` runs `PR CI` whole on the `staging` head, and stage 3 reads that run.
  A merge through the hub also needs a green `PR CI` run of the `develop` head, which a person starts by hand on `develop` where the head has none.
- Its gate, `.github/workflows/release-gate.yml`, has no item for heavy results, since the repository has no heavy suite.
- It sets a commit status per item (`release gate / <item>`) next to `release gate`, as section 7 describes and the order asks; section 10 does not apply there.
- The merge into `main` publishes nothing: the stable npm release stays a person's own dispatch.

### 13. Amendment of 2026-12-26: the release gate is an ordinary check

The owner's words: «Wiederholte Release-Prüfung soll es nicht geben, die soll prüfen wenn der commit gepusht wird, sonst nicht, einfach ganz normal wie immer»

So the release gate of `DFXswiss/agent`, `DFXswiss/app` and `DFXswiss/wallet-api` runs when the release pull request `staging` -> `main` is opened or reopened, when a commit is pushed to it, and through GitHub's own re-run button.
Nothing else starts it: no schedule, no comment, no run of another workflow, no dispatch and no poller in their place.
Amended on 2026-12-28 for `DFXswiss/agent` by a newer order of the owner ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 15): the release automation starts the gate once, by a dispatch on `staging` with the number of the pull request it just opened.

- What relied on the other starts now needs a person's re-run of the check: the release review and the Cloudflare security review, which are recorded after the push;
  a light check that ends after the gate's run or runs again; a run of the gate that broke or that GitHub dropped; and a result, a measurement or an ignored row whose time ended while the status was green.
- Both reviews stay required on exactly the head.
  Whoever merges re-runs the check once both are recorded and the light checks ended; until then the status is `pending` and holds the merge.
- The 72 hours and `ignored_until` stay and are judged at the moment of the run.
  A green status names no time and nothing ends it, so whoever merges long after the run re-runs the check first.
- In `DFXswiss/agent` the newest run is the one to re-run: a re-run keeps the ID of its run, and an older run ends as superseded.
- In `DFXswiss/agent` a run judges only the pull request that started it, at the commit of its event, and looks for no other release pull request.
  A run that breaks sets the status of that commit to `pending`, which replaces the sentence of section 8 on every open release pull request.
  Amended on 2026-12-28 for `DFXswiss/agent`: a run whose time runs out sets the same `pending`, which names the time limit, and ends green instead of red; it ends red only when GitHub does not take that status either.
  Amended on 2026-12-29 for `DFXswiss/agent`: the run has 120 s instead of 40 s, its job 3 minutes instead of 1, and it waits up to 60 s instead of 15 s for an older run.
  The checks of the two lists did not end in time at the release #4093, and a time limit is a safety net far above a healthy run ([ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md)).
  When GitHub drops the run of a newer commit, that commit has no status, which holds the merge until the pull request is closed and reopened or gets a commit.
- GitHub holds the first run of a release pull request the release automation opened until a person approves it or closes and reopens the pull request.
  In `DFXswiss/agent` the dispatch of 2026-12-28 judges that head instead; the held run, approved later, judges by the same rules or ends as superseded when it is the older run.
- The gate of `DFXswiss/agent` runs the file and the scripts of the merge ref of the release pull request, whose tree is that of `staging`.
  Every commit there came through a reviewed pull request, the gate judges no other head branch, and `release source branch` fails every pull request into `main` from another one.
  So no pull request brings a gate of its own that lets it into `main`; what stays is the forged status of section 8.

## Consequences

- A merge `staging` -> `main` costs one full run of every heavy suite and one scoped security review per release head.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): in `DFXswiss/agent` a result serves every release while it is fresh.
- A core repository without `staging` pays neither (section 4).
- Feature pull requests keep their flow; only the selection their light checks run is defined.
- Where a repository has no required check of `main` for its heavy suites yet, the person who merges checks stage 3;
  the A38 table says which repository has what.
