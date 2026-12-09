# ADR-871: agent.dfx.swiss is the only approval authority, on the GitHub quota of its own App

Status: Accepted (2026-12-09)

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62), [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: A pull request may be merged only when the check run `agent/approval` of the organization's GitHub App is green on its current head; the rulesets require that check from that App alone, so no review approval of a person, a session, a workflow or a label decides a merge any more. The App's gate judges each pull request by a versioned policy (`approval-policy.json`: Review 1 and Review 2 by the A38 guard's own rule or the owner's waiver line, every check of the head green, no conflict, the release rule `develop` -> `staging` -> `main`, merges into `main` by a person) and, once the guards stop doing it, also releases the held CI runs of a fork's pull request; a new head has no approval until it is judged. The gate and every other GitHub request of the organization act through the App's installation token, never through a person's token. Behind a feature switch: on in DEV, off in STG and production. Carries out ADR-798 follow-up 2 for approvals.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-09 (decided), in short: (1) only agent.dfx.swiss grants approvals - the approval GitHub requires
for a merge, the release of held CI runs (a fork's run approval, the A38 "approval required" holds) and every start of
a heavy suite; nobody and nothing else (no other session, no workflow, no label) grants them. (2) agent.dfx.swiss
approves only when defined conditions hold, at least: a valid Review 1 (and Review 2 where the repository's rule
requires it, or the documented owner line "ohne review 2: ...") on the current head, every required check of that head
green (none failed, cancelled or pending), no merge conflict, a base the release rule allows (`develop` -> `staging` ->
`main`; merges into `main` stay human-only), and the repository's CONTRIBUTING/A38 policy met; a new head voids the
approval. (3) agent.dfx.swiss must not use the owner's GitHub quota.

### Measured on 2026-12-09

**Identities.**
- The platform's GitHub identities of the task owner (`github.list_identities`): one, the user account
  `TaprootFreakAI` (`source: own`, signing). No company record, no App record: ADR-681's App is built, but the DFX
  organization has not stored one (ADR-798 section 7, follow-up 2, still open).
- `dfx-agent-ci[bot]` is the App "agent CI" of spec 16 section 4.1 (decision D-4), created by `agent-ci setup` through
  GitHub's manifest flow and owned by DFXswiss. Its manifest (`agent_runner.ci.setup.PERMISSIONS`) asks
  `pull_requests: write`, `contents: read`, `statuses: write`; its key lies with the CI controller
  (`/var/agent-ci/app.pem`, runbook `ci-controller.md`). It posts the `agent/<name>` statuses and, since 2026-12-06,
  opens the release pull requests `develop -> staging` (for example in the API repository #6656 of 2026-12-07 and #6606
  of 2026-12-06; before that the account `TaprootFreakAI` opened them).
- The A38 guard workflows: one repository uses its own App (`dfxswiss-pr-guard`, `A38_GUARD_APP_CLIENT_ID` and
  `A38_GUARD_APP_PRIVATE_KEY`, per-run installation token); `agent`, `app`, `wallet-api` and `front-api` use the
  workflow's `GITHUB_TOKEN` (`github-actions[bot]`, the repository's own Actions budget) with `actions: write`.
- The release workflows `auto-release-pr.yaml` open release pull requests with `GITHUB_TOKEN` (here `agent` #826 by
  `github-actions[bot]`).

**Requests.** Every `github.*` operation of every task runs with the one user token of `TaprootFreakAI`
(`ops.actor_client`, ADR-078), so the platform executor is the only consumer of that account's 5 000 `core` requests
per hour; the guards and the CI controller have budgets of their own. The operation journal of the workgroup DFX
(`list_workgroup_operations`, group by type), 2026-12-09:

| | 00:00 - 20:40 UTC | 13:00 - 14:00 UTC |
|---|---:|---:|
| `github.get_pull_request` | 4 453 | 323 |
| `github.bundle` | 2 471 | 178 |
| `github.get_checks` | 2 450 | 183 |
| `github.commit` | 1 903 | 141 |
| `github.push` | 1 844 | 140 |
| `github.checkout` | 1 836 | 159 |
| `github.comment` | 1 305 | 129 |
| `github.update_pull_request` | 1 215 | 101 |
| `github.get_issue` | 1 212 | 59 |
| `github.get_job_logs` | 835 | 41 |
| others | 1 950 | 119 |
| **all `github.*`, succeeded** | **about 21 500** | **1 573** |

At the cost per operation of ADR-798 (one to three counted requests, more for a commit or a pull request with files)
the hour 13:00 - 14:00 alone is about 4 500 - 5 000 counted requests: the budget of one account per hour.

**Approvals and holds today.**
- Rulesets (read from GitHub's ruleset pages; the API repository is private and its rulesets need an admin's read):
  `required_approving_review_count` 1 on `staging` and `main` in `agent`, `app`, `wallet-api`; `app` `main` also
  requires the check `Release source branch` (`integration_id` 15368, GitHub Actions); `front-api` 1 on `develop`
  (rulesets `develop` and `approve_develop`), 1 on `staging`, 2 on `main` (`approve_main`); `develop` 0 elsewhere. No
  ruleset requires `dismiss_stale_reviews_on_push` or `require_last_push_approval`; bypass lists are not readable
  without admin rights.
- Every one of the five repositories sets `workflow_approval.enabled: true` in `.github/pr-guard.json`: the guard
  workflow approves held `pull_request` runs (`POST /actions/runs/{id}/approve`) once the author's report and the
  review rule hold (`docs/a38-guard.md`, "How fork GitHub Actions are meant to work"). `one_review_authors` lists the
  platform's accounts, so the guard asks one review of their pull requests.
- `PR-GUARD:APPROVAL:v1` asks a maintainer's APPROVED review for a change of workflows, `a38.json` or
  `pr-guard.json` (a policy migration); bots never count there.
- `platform-review-hold` in this repository holds its own CI until the Review 1 comment of the head exists and starts
  the held run again by itself (ADR-692).

So today approvals come from people (GitHub reviews on `staging` and `main`, policy migrations), from five guard
workflows (held runs) and from a workflow of this repository (the review hold).

**Does a GitHub App's approval count?** GitHub's documentation ("About protected branches", "Approving a pull request
with required reviews") counts approving reviews "from people with write or admin permissions" and says nothing about
Apps. Public reports of projects that tried it (for example a merge bot that refuses to approve without `contents:
write`) agree that an App's approval counts only when its installation holds `contents: write`, and that GitHub then
counts it exactly like any other account with write access - nothing distinguishes it, and nothing stops any other
account with write access from approving as well. A real test with the DFX App is part of the roll-out (section 8,
step 1); it could not be run from the session that wrote this record, which holds no App key.

## Decision

### 1. One identity: the organization's GitHub App

The DFX organization stores its GitHub App as company record (ADR-681 section 1), makes it the default of its
workgroups (ADR-681 section 3), and from then on every `github.*` operation, every background reader and the gate of
section 4 act as `<slug>[bot]` with the installation's own quota (5 000 per hour plus 50 per repository and per user
above 20, at most 12 500; ADR-798 section 7). A person's token is used only where a person's identity is required
(ADR-113 section 1). The gate never falls back to a person's token: without an App record whose installation names
the repository's owner it does nothing (`no_app`).

- **Which App** (owner decision of 2026-12-09: build on the existing App, create none): the App "DFX agent CI"
  (`dfx-agent-ci`, owner DFXswiss), which already opens the release pull requests (in the API repository #6656 and
  #6776) and posts agent CI's results. It becomes the platform's one GitHub App: the CI controller's results (section
  10), the approval gate, and the company identity of ADR-681 for every `github.*` operation. Today it holds Contents
  read, Metadata read, Pull requests write, Commit statuses write and no events; section 10 lists what it is raised to.
- **Permissions** after the change (repository): Checks read and write, Contents read and write, Pull requests read
  and write, Issues read and write, Actions read and write, Workflows read and write, Commit statuses read and write,
  Metadata read; the webhook active with the events of ADR-798 A1. Every token is narrowed per use (ADR-681 section 2):
  the gate's token holds `contents`, `pull_requests` and `statuses` read, `checks` and `actions` write
  (`app.WANTED["github.approval_gate"]`); the CI controller's token is not narrowed and holds what the installation
  grants.
- **The private key** lives in the platform's credential vault: the organization's company record of the App, sealed
  under the organization's `cred` scope (ADR-681 section 1, E-50), opened by the central executor for one use; never a
  repository or organization secret, never in a VM, never printed. The CI controller keeps the copy it has on the pool
  devices (`/var/agent-ci/app.pem`, spec 16 section 4.1) until the controller's GitHub calls move to the central
  executor (ADR-538 P6); since that copy now signs for an App with more rights, rotating the key (GitHub keeps two
  active keys) and moving that copy are the first follow-up of the strip.

### 2. Who may approve: nobody, the gate decides

A GitHub review approval cannot be reserved for one account: every account with write access can give one, and GitHub
counts an App's approval like any other. So the merge gate is not a review but a **required check from one App**:

- every ruleset of a branch that the policy names requires the status check `agent/approval` with `integration_id` the
  App's ID - GitHub counts only check runs that App created, so no other App, workflow (`github-actions` is App 15368),
  person or token can satisfy it;
- `required_approving_review_count` 0 in those rulesets: review approvals no longer gate anything, so nobody else's
  approval matters;
- one bypass actor in those rulesets, the organization's admin role in "pull requests only" mode: what the gate leaves
  to a person by design (a change of CI workflows, every merge into `main`) is merged by a person who holds that role,
  on GitHub's page, and GitHub records the bypass; no App, workflow or other account bypasses;
- the organization setting "Allow GitHub Actions to create and approve pull requests" off, so no workflow token can
  submit an approval anyway;
- the organization's default workflow permissions "Read repository contents and packages permissions": a workflow's
  token can then write commit statuses only where its file asks for `statuses: write`, so a test of a pull request
  cannot post the A38 guard's status, and a pull request that changes a workflow file is not approved by the gate
  (section 4). Residual: an existing workflow that grants `statuses: write` to a job running the pull request's code
  could still post one; on 2026-12-09 only the five guard workflows and one release-status workflow ask it, all run
  from the default branch and none checks out or runs the pull request's code;
- `main` stays human-only: its ruleset also restricts updates (the rule "Restrict updates"), so only that bypass
  actor merges into it, and the workgroup keeps `main` as a protected branch, so `github.merge` refuses it as well.

### 3. The approval policy as code

`src/agent_runner/github/approval-policy.json` (schema `approval-policy/v1`, `approval_policy.py`; every form error
approves nothing):

- `check_name` `agent/approval`; `repositories` the patterns the gate serves (`DFXswiss/*`);
- `bases`: `develop` takes any head that is no base branch and asks `reviews: a38`; `staging` takes only `develop`,
  `main` only `staging` - a listed head only from the repository itself, never a fork's branch of that name - both
  `reviews: none` (a release pull request: each of its commits was reviewed in its own pull request, the rule ADR-692
  already applies to their CI); `merge` `agent` or `human` (`main`);
- `required_checks` `["A38 / report ({base})"]`: checks every head needs present and green besides those the base
  branch's rulesets require, so a check that was never posted blocks as a red one does;
- `release_held_runs` `{enabled: false, never: []}`: off until the guards stop approving held runs (section 8 step 5),
  so there is never a second approver; `never` names workflows the gate never releases;
- `review2_waiver` `{prefix: "ohne review 2:", accounts: []}`: the owner's line `ohne review 2: <head commit> <reason>`
  counts only from the GitHub account IDs listed (none yet: the owner names them, section 8) and only for the head
  commit it names (at least seven hex digits); a commit's dates are set by whoever made it, so no time is compared;
- `environments` `{dev: true, stg: false, prd: false}`: the feature switch (section 6).

A repository may only narrow its rule in its trusted default branch's `.github/agent-approval.json` (the keys `bases`,
`required_checks`, `release_held_runs`, `review2_waiver`): fewer bases or heads (a base branch of the central policy
stays no feature head, also where the override leaves that base out), reviews where none were asked, a
person's merge where the agent merged, more checks, no release or more workflows never released, fewer waiver
accounts; anything wider fails closed, so a change merged by an agent never relaxes the gate. The pull request's own
head never counts.

### 4. The gate

`agent_runner.github.approval_gate`, daemon task `github_approval_gate` of the central executor. It is no operation:
no session can ask for an approval, and a person or session influences it only through the facts it reads.

- **Where.** Only on the one central executor of an environment: a platform device whose operator set
  `AGENT_RUNNER_APPROVAL_GATE=on` (off by default, refused on an organization's device; 05-runner.md), so no runner
  device and no second executor opens the App's key for it or judges twice (E-62).
- **When.** Every `pull_request`, `pull_request_review`, `issue_comment`, `check_suite`, `workflow_run` and `status`
  event of the webhook feed (ADR-798 addendum 1) names the pull request or commit to judge; `check_run` events are left
  out (the suite's event follows them), and so is a `check_suite` event that names only a commit the gate published on
  in the last minute - the suite of its own check run; a `status` or `workflow_run` event always wakes it. A burst is judged together after 10 s. A sweep every 10 minutes reads the
  list of open pull requests of each repository an event named before (one request, `304` while unchanged) and judges
  those whose head it has not judged, or not within an hour, so a lost delivery costs at most 10 minutes for a new head
  and an hour for a changed fact of a known head. Nothing polls while nothing changes.
- **What** (`evaluate`, a pure function): open and no draft; a base of the policy and a head the release rule allows;
  into a base that asks reviews, no change below `.github/workflows/` or `.github/actions/` (a workflow can post any
  commit status, the A38 report included, and such a change is the guard's policy migration, which a person decides;
  a file list GitHub cuts at 3 000 refuses too; a release pull request carries only workflows reviewed in their own
  pull requests);
  no other open pull request with the same head commit (a check run belongs to a commit, so a shared head would share
  the verdict); `mergeable` true (unknown is not approved); every check the base branch's rulesets require
  (`GET /repos/{r}/rules/branches/{b}`; GitHub also matches its App at the merge) and every `required_checks` of the
  policy - only as a commit status, since a workflow the pull request adds can name a check run anything - present on
  the head, and every check
  run and status of the head green - none failed, cancelled, held (`action_required`) or still running, at least one
  exists, and the list was read whole - except `agent/approval` itself; for `reviews: a38` the A38 guard's own rule
  (`agent_cli.a38_review.evaluate_review_gate` with the trusted `pr-guard.json`: Review 1 on the head, Review 2 unless
  `one_review_authors` waives it, no blocking second run, no open review thread), Review 2 also waived by the owner's
  line. The A38 status of the head is a required check, so the repository's A38 policy is met only when it is present
  and green. Any failure of the guard's code is a reason, never a pass. The files and the reviews are read by pull
  request, not by commit, so the facts count only when the guard judged the same head and the pull request still has
  it after every read; otherwise nothing is published or released and the next round judges the new head. A pull
  request that only contains the head commit (a branch stacked on it) does not count as sharing it.
- **Publication.** The verdict is a check run `agent/approval` on the head commit: `success` with "Approved by
  agent.dfx.swiss", or `failure` naming each open condition. An unchanged verdict on the same head is not posted again.
- **Dismissal.** A check run belongs to one commit: a push leaves the new head without `agent/approval`, so the merge
  is blocked at once, with no request; the gate judges the new head on its `pull_request` event. A changed verdict on
  the same head (a check turned red, a blocking Review 2) posts a new run, which GitHub's required check follows. When
  a pull request cannot be judged (a read fails), a success the gate published on the last head it knows of it is
  replaced by a `failure` naming the failed read, and so is every success of a repository whose rule cannot be read
  (an invalid override, a failed read): an uncertain state keeps no approval wherever the App can still write. Where it
  cannot (no installation token), the success stays until the next round that can write.
- **Held runs.** With `release_held_runs` the gate approves the initial `pull_request` runs of the head that GitHub
  holds for a fork (`action_required`, attempt 1) once the base asks no reviews or Review 1 of the head exists
  (ADR-692), never a workflow of `never`, never a run of another commit, never for a shared head or a pull request
  that changes workflows. It never dispatches,
  re-runs or cancels a run, so a heavy suite (ADR-863: manual start only) is never started by it.
- **State.** What the daemon remembers (verdicts published, heads judged, runs released) is bounded at 10 000 entries
  per map, the oldest dropped first; events are queued only while the gate runs on the device, and the queue holds at
  most 10 000 (the sweep finds what it leaves out).
- **Reads.** Check runs are read page by page (`merge.checks_of`); the combined status 100 contexts at a time, and a
  commit with more contexts than listed (`total_count`) counts as not read whole - so does it for `github.get_checks`
  and the merge gate, which share the read. The held runs are listed with their filters as parameters.

### 5. Quota

- With section 1 the account `TaprootFreakAI` carries no platform traffic of the organization any more; the
  installation's budget is at least 5 000 and, with about ninety repositories in DFXswiss, the documented formula gives
  more (at most 12 500).
- The gate costs per judgment, counted from its code paths (not measured in production yet, follow-up 5): the pull
  request (2: again after every other read), the head's check runs and status (2), the base's rules (1), the open pull
  requests of the head commit (1), for an `a38` base its own read of the files (1) and the guard's reads (the pull
  request, the default branch's commit and `pr-guard.json`, the comments, the files, the review rules, the head commit
  and the commits that cover earlier review heads: about 7 to 10 `core`, and the review threads as one GraphQL query on
  the `graphql` budget), one check run when the verdict changed: about 15 to 18 counted requests in the worst case, fewer where conditional reads of unchanged things are
  free (ADR-370) and the App's kept answers survive the hourly token (ADR-809). A sweep costs one list per repository
  an event named and judges only new heads and heads not judged within the hour. With about 30 open pull requests,
  each pushed a few times and its CI finishing once per head, that is a few hundred to about 1 500 requests per hour on
  an installation budget of at least 5 000.
- Volume stays low by what exists: webhooks instead of polling (ADR-798 A1, `github.get_checks` with `wait_seconds`),
  GraphQL rounds of the keeper and the watch (ADR-809), one scheduler per quota owner (ADR-798 section 3). The largest
  consumer today is agents reading `github.get_pull_request` again and again (4 453 today); answering a brief read
  from the webhook-kept state is follow-up 6.

### 6. Feature switch and environments

The switch is part of the versioned file: `environments.dev` true, `stg` and `prd` false. An environment runs the
commit of its branch (ADR-758), and the gate reads the environment from its hub's host (`dev-`, `stg-`, none:
production; a test hub on an address or `localhost` runs no gate). So the release of this change to `staging` and
`main` ships the code switched off there; switching STG and then production on is a one-line change of this file in a
pull request of its own, after DEV has run (section 8).

### 7. What changes elsewhere

- Until section 8 step 5 nothing changes for held runs: the guards approve them as `docs/a38-guard.md` describes and
  the gate releases none (`release_held_runs.enabled` false). In step 5 the A38 guard stops approving held runs -
  `workflow_approval.enabled` false in each repository's `pr-guard.json`, and its workflow drops `actions: write` -
  and the same pull request of this repository switches `release_held_runs.enabled` on, so there is never a moment
  with two approvers. That change of `pr-guard.json` and of a workflow is a policy migration of the guard: the guard
  itself asks a maintainer's review for it, which stays a person's act until the guard reads `agent/approval` instead
  (follow-up 3); the texts of `docs/a38-guard.md`, `docs/a38.md` and CONTRIBUTING change with it.
- `platform-review-hold` (ADR-692) stays as long as heavy suites wait for Review 1; once the gate's verdict is the
  merge gate, its re-run is replaced by the gate's release of held runs (follow-up).
- The release pull requests stay `agent CI`'s and the release workflows' (opening is no approval).

### 8. Migration

1. **Test (owner, once).** With the new App on a test repository whose ruleset requires 1 approving review and the
   check `agent/approval` from the App's `integration_id`: (a) an approving review of the App without `contents: write`
   and with it - read `reviewDecision` of the pull request (GraphQL) after each; (b) a check run `agent/approval` with
   `success` from another App and from `GITHUB_TOKEN` - the merge stays blocked; (c) the same from the App - the merge
   is allowed; (d) a push - the merge is blocked again. Record the results in this ADR.
2. **App.** Raise the existing App `dfx-agent-ci` to the permissions and events of section 10 and accept them for its
   installation (all repositories of DFXswiss); generate a new private key in its settings and store it on the
   platform: `agent-platform github connect --org <DFX> --app-id <id of dfx-agent-ci> --private-key <file>`, then
   `github enable` and `github default set` for the workgroups (ADR-681 section 6). Switch the CI controller's
   repositories to `reports=both`, then, once the rulesets require check runs, to `reports=check_runs` (section 10).
3. **DEV.** The operator sets `AGENT_RUNNER_APPROVAL_GATE=on` on the DEV central executor; the gate then judges in
   DEV only; its check runs appear on the pull requests of DFXswiss but nothing requires them yet. Compare its
   verdicts with the guard's Ready for a week.
4. **Rulesets** (owner's admin account, per repository, in this order): add the required check `agent/approval` with
   the App's `integration_id` to `develop`, `staging`, `main`; then set `required_approving_review_count` 0; then the
   `main` update restriction; then the organization setting of section 2.
5. **Held runs.** `workflow_approval.enabled` false and `actions: write` removed in the five repositories, and
   `release_held_runs.enabled` true here, in the same window (section 7).
6. **STG, production.** `environments.stg`, then `environments.prd` true, each in its own pull request, and
   `APPROVAL_GATE=on` on that environment's central executor.

### 9. Rollback

Each step is undone alone: `AGENT_RUNNER_APPROVAL_GATE=off` or `environments.<env>` false stops the gate at the next
start of the daemon; removing the
required check `agent/approval` from a ruleset and restoring `required_approving_review_count` gives the merge back to
review approvals; `workflow_approval.enabled` true gives the held runs back to the guard; `github default unset` gives
the operations back to the person's account. No data is migrated, so nothing has to be restored.

### 10. agent CI reports as check runs (owner requirement of 2026-12-09)

agent CI's results (`agent/test`, `agent/checks`, `agent/format`, every `agent/<name>` and the aggregate `agent/ci`)
and the gate's `agent/approval` reach GitHub as check runs of the App, not as commit statuses that only say
`pending`:

- `agent_runner.ci.github.AppGitHub.check_run`: the first report of a check on a head creates the run (`POST
  /repos/{r}/check-runs`), every later one updates it in place (`PATCH …/check-runs/{id}`): `queued` while the check
  is held for Review 1 or waits for capacity, `in_progress` with `started_at` once it runs, `completed` with its
  conclusion (`success`, `failure`, `cancelled` for a head a newer one superseded) and `completed_at`, so GitHub shows
  the duration; `details_url` is the head's page on agent.dfx.swiss (ADR-691), `external_id` the definition's digest
  that the status carried in its description, the title and summary the result's text.
- Per repository the controller's configuration chooses (`reports`): `statuses` (the default, until the App holds
  Checks write), `both` (the transition, while a ruleset or the merge gate still reads `agent/<name>` statuses),
  `check_runs` (the target).
- The merge gate of `github.merge` counts the App's check run of a name as it counts its status: `success` under the
  current definition's digest (`merge.app_runs_of`), a run of an earlier definition left out of the head's state.
- The gate's `agent/approval` is a check run from the start (section 4).

**Permission changes of the App `dfx-agent-ci`** (organization DFXswiss → Settings → GitHub Apps → DFX agent CI →
Permissions & events; then Settings → GitHub Apps → Installed → Configure → accept the new permissions; the owner's
admin account):

| Permission | Now | New | Needed for |
|---|---|---|---|
| Repository: Checks | none | Read and write | agent CI's check runs (section 10), the gate's `agent/approval` (section 4) |
| Repository: Contents | Read | Read and write | the company identity's commits, pushes and merges (ADR-681); the gate itself only reads |
| Repository: Pull requests | Write | Read and write (unchanged) | release pull requests, the gate's reads, the identity's pull requests |
| Repository: Issues | none | Read and write | `github.comment`, issue operations of the identity (ADR-681 section 2) |
| Repository: Actions | none | Read and write | release of held fork runs (section 4, after step 5), `github.get_job_logs`, `github.rerun` |
| Repository: Workflows | none | Read and write | a push or merge of the identity that changes `.github/workflows/` (ADR-681 section 2) |
| Repository: Commit statuses | Write | Read and write (unchanged) | `statuses` and `both` reports during the transition, the gate's reads |
| Repository: Metadata | Read | Read (unchanged) | every token; the base branch's rules (`GET /rules/branches/{b}`) |
| Webhook | inactive, no events | active, URL and secret of ADR-798 A1.7; events Check runs, Check suites, Workflow runs, Statuses, Pull requests, Pull request reviews, Issue comments, Pushes | the gate's rounds and the end of polling |
| Installation | as today | All repositories of DFXswiss | the gate and the identity reach every repository the policy serves |

Quota: an installation token has the installation's own budget (5 000 per hour, more with repositories and users of
the organization, at most 12 500), apart from the owner's account; a check run costs one write per phase change (at
most three per check and head), the same count as the statuses it replaces.

## Consequences

- A merge of DFXswiss needs the App's green `agent/approval` on its current head; reviews, labels and workflows no
  longer approve anything. A push takes the approval away by itself.
- The conditions are one versioned file and one pure function, tested on every branch (`test_approval_policy.py`,
  `test_approval_gate.py`); the review rule is the A38 guard's own code, so the gate and the guard cannot disagree on
  reviews.
- The person's GitHub account carries no platform traffic of the organization once section 8 step 2 is done.
- A person with write access can still click GitHub's "Approve and run" on a held run: GitHub offers no setting that
  reserves it. Such a run is visible (the guard's `PR-GUARD:CI-MANUAL:v1`), and it approves no merge, because the merge
  needs `agent/approval`.

## Follow-ups

1. The result of the real test (section 8 step 1) in this ADR.
2. The account IDs of the owner's Review 2 waiver line (`review2_waiver.accounts`).
3. The A38 guard takes `agent/approval` as the authorization of a policy migration instead of a maintainer's review.
4. `platform-review-hold` replaced by the gate's release of held runs.
5. The gate counts in the meter per quota owner (`agent_runner_github_requests_total`, type of work `approval_gate`).
6. A brief `github.get_pull_request` answered from what the webhooks keep, so repeated reads of an unchanged pull
   request cost no request.

## Alternatives considered

- **An approving review of the App** as the merge gate: counts only with `contents: write`, and GitHub counts every
  other write account's approval the same way - "only agent.dfx.swiss approves" could not be enforced.
- **CODEOWNERS with the App as owner**: GitHub accepts only users and teams as code owners, and an App is neither.
- **Required reviewers of a ruleset** (teams per path): an App cannot be a team member.
- **An environment with required reviewers** for the CI runs: reviewers must be users or teams, and the approval is a
  person's act again.
- **The CI controller's App `agent CI`** as identity: its key is on the pool devices; a company identity that writes,
  merges and approves belongs to the central executor only (E-62).
- **An operation `github.approve` a session requests**: any session with the right could ask for an approval, which
  the owner's first requirement excludes.
