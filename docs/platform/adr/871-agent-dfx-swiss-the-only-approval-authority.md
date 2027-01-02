# ADR-871: agent.dfx.swiss is the only approval authority, on the GitHub quota of its own App

Status: Accepted (2026-12-09)
Amended 2026-12-16 by [ADR-538](538-a-runner-is-only-hardware.md) section 4c (pull request #1396, subject to the owner's merge): the image builds read GitHub with a further App of their own, with Contents read and Metadata read only.
"DFX Agent" stays the App of the gate, the CI results and the company identity, and the reader App of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) exists beside it as well.
Amended on 2026-12-19 by the owner's decision that every GitHub function of the Agent runs under "DFX Agent" alone ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): the hub's merges and pull request writes use it too, and each host that signs for it holds a private key of its own.
By the owner's rule of the same day only production holds the App or any other real DFX credential; DEV and STG of the platform have no real access to a DFX repository, not even read-only, and test against isolated synthetic fixtures ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md#production-only)).
So the statements below that run the approval gate with this App on the central executor of DEV (section 6, section 8 steps 3 and 5, and the addenda of 2026-12-11 on phase 2 and phase 3) are superseded as far as they use this App or a real repository; how the gate stands today is the next amendment and its addendum.
Two points of that addendum stand against the owner's later clarifications of the same day and are open for the owner: it limits the environments the gate runs in, while the owner keeps features on in DEV and STG against isolated synthetic fixtures, and it refuses by the owner list `REAL_OWNERS` in code, while the owner lets no tenant name in code decide access.
The key of the company record (section 1) and the CI controller's copy are never copied, and the further Apps named above are retired by the single-App work.
Amended on 2026-12-19 by the owner's rule that DEV and STG never reach a real DFX repository ([addendum](#addendum-2026-12-19-no-real-dfx-repository-outside-production)): access is decided by the organization records an environment's hub holds, never by a name in code; turning `environments.dev` on is task #2184's step once that isolation is verified.
Amended on 2026-12-21 by the owner's order ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), "Correction of 2026-12-21 (owner order)"): the required check `agent/approval` is withdrawn for the `develop` rulesets of every repository of section 2.
No instruction applies a required status check to a `develop` branch, and a person can always merge into `develop` by hand; `staging` and `main` stay as decided.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md), for section 2: the platform changes no ruleset, and a person whom GitHub lets pass a required check, `agent/approval` included, does so on the platform as well.
The person's own GitHub account writes that merge or that approving review; the App passes no rule.
It submits an approving review in one case only: for a release a person approved with their passkey, in that person's name ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 7, amended on 2026-12-28).
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): section 2 is superseded where the approving review for a release needs the person's own passkey; the approval of their agent with full access, given with its own signature, has the same effect, and so has an approving review it gives in the person's name on their order.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, B1, C1 and C2).

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62), [E-19](../KONZEPT.md#e-19), [E-93](../KONZEPT.md#e-93)
- Deviates from DESIGN.md: no
- Summary: A pull request may be merged only when the check run `agent/approval` of the GitHub App "DFX Agent" (App 6080269, slug `dfx-agent`; "DFX agent CI", `dfx-agent-ci`, until 2026-12-10) is green on its current head; the rulesets require that check from that App alone.
  No ruleset of a `develop` branch requires it (withdrawn on 2026-12-21 by the owner's order, ADR-1921 correction): a person can always merge into `develop` by hand.
  The agent never submits an approving review; a person's approval keeps the meaning the rulesets give it.
  The App's gate judges each pull request by a versioned policy (`approval-policy.json`: Review 1 and Review 2 by the A38 guard's own rule or the owner's waiver line, every check of the head green, no conflict, the release rule `develop` -> `staging` -> `main`, merges into `main` by a person) and, once the guards stop doing it, also releases the held CI runs of a fork's pull request;
  a new head has no approval until it is judged.
  The gate and every other GitHub request of the organization act through the App's installation token, never through a person's token.
  Behind a feature switch per environment (`environments` in `approval-policy.json`, section 6).
  Carries out ADR-798 follow-up 2 for approvals.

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

The owner's binding decision on the design, 2026-12-09, in short: (1) no approving review by the agent; agent.dfx.swiss
posts the required check run `agent/approval` through the existing App "DFX agent CI", green only under the conditions
above, reset by a new head; human approvals keep their meaning; merges into `main` stay human-only. (2) The rulesets
of `app`, the API repository (where possible), `wallet-api`, `front-api` and `agent` require `agent/approval`. (3) The
A38 guard workflows (`dfx pr guard`, `a38 pr event`, `platform-review-hold` and their `workflow_run` and `schedule`
triggers) are dismantled once `agent/approval` is live, so no repository spends GitHub runners or API quota on gating;
nothing may be ungated in between (feature switch, switch-over, removal). (4) All agent GitHub traffic through the
App's installation token; CI results as check runs. (5) Self-hosted runners through agent.dfx.swiss for the lean
GitHub workflows, as a proposal only (section 11).

Addendum of 2026-12-10: the App the owner's decision names, "DFX agent CI" (slug `dfx-agent-ci`, bot
`dfx-agent-ci[bot]`), was renamed "DFX Agent" (slug `dfx-agent`, bot `dfx-agent[bot]`) when it became the
organization's company account (section 8 step 2).
Its ID 6 080 269, the `integration_id` of the rulesets, stays;
`GET /apps/dfx-agent` answers it, `GET /apps/dfx-agent-ci` no longer does.
Where this record quotes the decision or
the measurements of 2026-12-09 it keeps the old name; where it describes the App today it uses the new one.

### Measured on 2026-12-09

**Identities.**
- The platform's GitHub identities of the task owner (`github.list_identities`): one, the task owner's own
  user account (`source: own`, signing).
  No company record, no App record: ADR-681's App is built, but the DFX
  organization has not stored one (ADR-798 section 7, follow-up 2, still open).
- `dfx-agent-ci[bot]` is the App "agent CI" of spec 16 section 4.1 (decision D-4), created by `agent-ci setup` through
  GitHub's manifest flow and owned by DFXswiss.
  Its manifest (`agent_runner.ci.setup.PERMISSIONS`) asks
  `pull_requests: write`, `contents: read`, `statuses: write`; its key lies with the CI controller
  (`/var/agent-ci/app.pem`, runbook `ci-controller.md`).
  It posts the `agent/<name>` statuses and, since 2026-12-06,
  opens the release pull requests `develop -> staging` (in the API repository #6606 of 2026-12-06, #6656 of 2026-12-07
  and #6776; before that that user account opened them).
- The A38 guard workflows: one repository uses its own App (`dfxswiss-pr-guard`, `A38_GUARD_APP_CLIENT_ID` and
  `A38_GUARD_APP_PRIVATE_KEY`, per-run installation token); `agent`, `app`, `wallet-api` and `front-api` use the
  workflow's `GITHUB_TOKEN` (`github-actions[bot]`, the repository's own Actions budget) with `actions: write`.
- The release workflows `auto-release-pr.yaml` open release pull requests with `GITHUB_TOKEN` (here `agent` #826 by
  `github-actions[bot]`).

**Requests.**
Every `github.*` operation of every task runs with the one user token of that user account
(`ops.actor_client`, ADR-078), so the platform executor is the only consumer of that account's 5 000 `core` requests
per hour; the guards and the CI controller have budgets of their own.
The operation journal of the workgroup DFX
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
  (rulesets `develop` and `approve_develop`), 1 on `staging`, 2 on `main` (`approve_main`); `develop` 0 elsewhere.
  No
  ruleset requires `dismiss_stale_reviews_on_push` or `require_last_push_approval`; bypass lists are not readable
  without admin rights.
- Every one of the five repositories sets `workflow_approval.enabled: true` in `.github/pr-guard.json`: the guard
  workflow approves held `pull_request` runs (`POST /actions/runs/{id}/approve`) once the author's report and the
  review rule hold (`docs/a38-guard.md`, "How fork GitHub Actions are meant to work").
  `one_review_authors` lists the
  platform's accounts, so the guard asks one review of their pull requests.
- `PR-GUARD:APPROVAL:v1` asks a maintainer's APPROVED review for a change of workflows, `a38.json` or
  `pr-guard.json` (a policy migration); bots never count there.
- `platform-review-hold` in this repository holds its own CI until the Review 1 comment of the head exists and starts
  the held run again by itself (ADR-692).

So today approvals come from people (GitHub reviews on `staging` and `main`, policy migrations), from five guard
workflows (held runs) and from a workflow of this repository (the review hold).

**What gating costs in GitHub Actions.**
Workflow runs created on 2026-12-09 (GitHub's Actions pages, filter
`created:2026-12-09`; the API repository is private and not counted):

| Repository | `dfx pr guard` | `a38 pr event` | for comparison: the lean product CI |
|---|---:|---:|---|
| `agent` | 2 500+ (GitHub's counter stops there) | 934 | `platform-static` 556, `platform-web` 446 |
| `app` | 1 516 | 652 | `pr.yml` 424 |
| `wallet-api` | 425 | 205 | `wallet-api-ci` 150 |
| `front-api` | 221 | 35 | `test.yml` 82 |

At least 6 500 gating runs in one day in four repositories - more than their product CI - each a job on a runner and
a series of API reads (the guard's `schedule` sweeps every open pull request twice an hour).

**Does a GitHub App's approval count?**
GitHub's documentation ("About protected branches", "Approving a pull request
with required reviews") counts approving reviews "from people with write or admin permissions" and says nothing about
Apps.
Public reports of projects that tried it (for example a merge bot that refuses to approve without `contents:
write`) agree that an App's approval counts only when its installation holds `contents: write`, and that GitHub then
counts it exactly like any other account with write access - nothing distinguishes it, and nothing stops any other
account with write access from approving as well.
Since 2026-12-28 the App gives the review of a release a person approved with their passkey ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 7), so the first such release is this test on DFXswiss/agent.
A real test with the DFX App is part of the roll-out (section 8,
step 1); it could not be run from the session that wrote this record, which holds no App key.

## Decision

### 1. One identity: the organization's GitHub App

The DFX organization stores its GitHub App as company record (ADR-681 section 1), makes it the default of its
workgroups (ADR-681 section 3), and from then on every `github.*` operation, every background reader and the gate of
section 4 act as `<slug>[bot]` with the installation's own quota (5 000 per hour plus 50 per repository and per user
above 20, at most 12 500; ADR-798 section 7).
A person's token is used only where a person's identity is required
(ADR-113 section 1).
The gate never falls back to a person's token: without an App record whose installation names
the repository's owner it does nothing (`no_app`).

- **Which App** (owner decision of 2026-12-09: build on the existing App, create none): the App "DFX agent CI"
  (`dfx-agent-ci`, owner DFXswiss), which already opens the release pull requests (in the API repository #6606, #6656
  and #6776) and posts agent CI's results.
  It becomes the platform's one GitHub App: the CI controller's results (section
  10), the approval gate, and the company identity of ADR-681 for every `github.*` operation.
  Today it holds Contents
  read, Metadata read, Pull requests write, Commit statuses write and no events; section 10 lists what it is raised to.
  Since 2026-12-10 it is named "DFX Agent" (slug `dfx-agent`, bot `dfx-agent[bot]`, same ID 6 080 269; addendum
  above) and is the organization DFX's company account (section 8 step 2).
- **Permissions** after the change (the table of section 10): repository Checks read and write, Contents read and
  write, Pull requests read and write, Issues read and write, Actions read and write, Workflows read and write, Commit
  statuses read and write, Variables read, Metadata read; organization Variables read; the webhook active with the
  events of ADR-798 A1.
  Every token is narrowed per use (ADR-681 section 2): the gate's token holds `contents`,
  `pull_requests`, `statuses`, `actions_variables` and `organization_actions_variables` read, `checks` and `actions`
  write (`app.WANTED["github.approval_gate"]`); the CI controller's token is not narrowed and holds what the installation
  grants.
- **The private key** lives in the platform's credential vault: the organization's company record of the App, sealed
  under the organization's `cred` scope (ADR-681 section 1, E-50), opened by the central executor for one use; never a
  repository or organization secret, never in a VM, never printed.
  The CI controller keeps the copy it has on the pool
  devices (`/var/agent-ci/app.pem`, spec 16 section 4.1) until the controller's GitHub calls move to the central
  executor (ADR-538 P6); since that copy now signs for an App with more rights, rotating the key (GitHub keeps two
  active keys) and moving that copy are the first follow-up of the strip.

### 2. The agent's approval is a required check, not a review

A GitHub review approval cannot be reserved for one account: every account with write access can give one, and GitHub
counts an App's approval like any other.
So the agent never submits an approving review (owner decision); its approval
is a **required check from one App**:

- every ruleset of a branch that the policy names requires the status check `agent/approval` with `integration_id`
  6 080 269, the ID of "DFX Agent" (`GET /apps/dfx-agent`; until 2026-12-10 "DFX agent CI", `GET /apps/dfx-agent-ci`) - GitHub counts only check runs that App created, so no
  other App, workflow (`github-actions` is App 15 368), person or token can satisfy it;
  withdrawn on 2026-12-21 for every `develop` branch by the owner's order ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), correction): no instruction applies a required status check to a `develop` branch, and a person can always merge into `develop` by hand;
- the gate and agent CI post through the same App, so agent CI never reports under the gate's name: the CI
  definition reserves the check name `approval` (`definition.RESERVED`), and the controller's client refuses the
  context `agent/approval` as status and as check run - a check of the pull request's code can never satisfy the
  required check;
- one exception since 2026-12-24 (the owner's decision, [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 7): the person who clicks the release button gives an approving review with that click.
  It is submitted only after that person's verified passkey approval of a release of DFXswiss/agent, through their own GitHub account and for exactly the released commit; only the central executor submits it, never a runner device (ADR-1821 section 7); an agent, a session, an App and the hub still submit none;
  amended on 2026-12-28 by the owner's order (the same section 7): this one review is written by the App `dfx-agent` in the name of the person who approved, so that person needs no GitHub account; without a person's verified passkey over exactly that release no App submits any;
- the review requirements stay as they are (`required_approving_review_count` unchanged): a person's approval keeps
  its meaning, and where a ruleset asks for one, a merge needs both the person's approval and `agent/approval`;
- one bypass actor in those rulesets, the organization's admin role in "pull requests only" mode: what the gate leaves
  to a person by design (a change of CI workflows, every merge into `main`) is merged by a person who holds that role,
  on GitHub's page, and GitHub records the bypass; no App, workflow or other account bypasses;
- the organization setting "Allow GitHub Actions to create and approve pull requests" off, so no workflow token can
  submit an approval anyway;
- the organization's default workflow permissions "Read repository contents and packages permissions": a workflow's
  token can then write commit statuses only where its file asks for `statuses: write`, so a test of a pull request
  cannot post the A38 guard's status, and a pull request that changes a workflow file is not approved by the gate
  (section 4).
  Residual: an existing workflow that grants `statuses: write` to a job running the pull request's code
  could still post one; on 2026-12-09 only the five guard workflows and one release-status workflow ask it, all run
  from the default branch and none checks out or runs the pull request's code;
- `main` stays human-only: its ruleset also restricts updates (the rule "Restrict updates"), so only that bypass
  actor merges into it, and the workgroup keeps `main` as a protected branch, so `github.merge` refuses it as well.
  Amended on 2026-12-24 for the release of DFXswiss/agent by [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 12: an admin of the organization on the platform may release with named checks that did not pass, only where GitHub itself does not require them.
  A required check, `agent/approval` among them where a ruleset of `main` requires it, is never excepted on the platform; merging past it stays with a bypass actor on GitHub's page.
  Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): that person merges past it on the platform as well, through their own GitHub account where GitHub lets that account pass it, and GitHub records the bypass as before.

**Ruleset changes** (Settings → Rules → Rulesets of each repository, the owner's admin account; read on 2026-12-09
from the public rulesets pages; the API repository's rulesets were not readable and get the same change on its
`develop`, `staging` and `main` rulesets):

- Repository: `agent`
  - Ruleset (ID): `develop` (21100948)
  - Branch: develop
  - Change: add rule "Require status checks to pass": `agent/approval`, source "DFX Agent" (`integration_id` 6080269; "DFX agent CI" until 2026-12-10); add bypass: Organization admin, "For pull requests only"
  - Unchanged: 0 approvals, squash only, no force push, no deletion
  - Withdrawn on 2026-12-21 by the owner's order ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), "Correction of 2026-12-21 (owner order)"): no instruction applies a required status check to a `develop` branch; a person can always merge into `develop` by hand
- Repository: `agent`
  - Ruleset (ID): `staging` (29046077)
  - Branch: staging
  - Change: the same check and bypass
  - Unchanged: 1 approval, merge commits
- Repository: `agent`
  - Ruleset (ID): `main` (21100936)
  - Branch: main
  - Change: the same check and bypass; add rule "Restrict updates"
  - Unchanged: 1 approval, merge commits
- Repository: `app`
  - Ruleset (ID): `develop` (12266556)
  - Branch: develop
  - Change: check and bypass as above
  - Unchanged: 0 approvals
  - Withdrawn on 2026-12-21 by the owner's order (ADR-1921 correction): no instruction applies a required status check to a `develop` branch; a person can always merge into `develop` by hand
- Repository: `app`
  - Ruleset (ID): `staging` (29132565)
  - Branch: staging
  - Change: check and bypass
  - Unchanged: 1 approval
- Repository: `app`
  - Ruleset (ID): `main` (12266401)
  - Branch: main
  - Change: check (next to `Release source branch`) and bypass; "Restrict updates"
  - Unchanged: 1 approval, `Release source branch`
- Repository: `wallet-api`
  - Ruleset (ID): `develop` (26959307)
  - Branch: develop
  - Change: check and bypass
  - Unchanged: 0 approvals
  - Withdrawn on 2026-12-21 by the owner's order (ADR-1921 correction): no instruction applies a required status check to a `develop` branch; a person can always merge into `develop` by hand
- Repository: `wallet-api`
  - Ruleset (ID): `staging` (29132626)
  - Branch: staging
  - Change: check and bypass
  - Unchanged: 1 approval
- Repository: `wallet-api`
  - Ruleset (ID): `main` (26959341)
  - Branch: main
  - Change: check and bypass; "Restrict updates"
  - Unchanged: 1 approval
- Repository: `front-api`
  - Ruleset (ID): `develop` (21211984)
  - Branch: develop
  - Change: check and bypass (the second ruleset `approve_develop`, 21212021, needs no change)
  - Unchanged: 1 approval
  - Withdrawn on 2026-12-21 by the owner's order (ADR-1921 correction): no instruction applies a required status check to a `develop` branch; a person can always merge into `develop` by hand
- Repository: `front-api`
  - Ruleset (ID): `staging` (29124349)
  - Branch: staging
  - Change: check and bypass
  - Unchanged: 1 approval
- Repository: `front-api`
  - Ruleset (ID): `main` (21211974)
  - Branch: main
  - Change: check and bypass; "Restrict updates" (`approve_main`, 21212005, unchanged)
  - Unchanged: 2 approvals
- Repository: API repository
  - Ruleset (ID): `develop`, `staging`, `main`
  - Branch: each
  - Change: check and bypass; `main` "Restrict updates"
  - Unchanged: its review counts
  - Withdrawn on 2026-12-21 for its `develop` ruleset by the owner's order (ADR-1921 correction): no instruction applies a required status check to a `develop` branch; a person can always merge into `develop` by hand; `staging` and `main` stay as above

The check goes in only after the gate posts `agent/approval` on every open pull request of the repository (section 8
step 3); before, the ruleset would block every merge.

### 3. The approval policy as code

`src/agent_runner/github/approval-policy.json` (schema `approval-policy/v1`, `approval_policy.py`; every form error
approves nothing):

- `check_name` `agent/approval`; `check_app_id` the App whose check run of that name is the verdict (6 080 269, the
  rulesets' `integration_id`; read by the auto-merge facts of a repository in `a38.guard_removed`, second addendum of
  2026-12-11); `repositories` the patterns the rule applies to (`DFXswiss/*` and, since the
  addendum of 2026-12-26, two of 21gifts, since that of 2027-01-02 four of DFXServer; inventory, never an access decision, addendum of 2026-12-19);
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
- `environments`: the feature switch, one line per environment `dev`, `stg` and `prd` (section 6).

A repository may only narrow its rule in its trusted default branch's `.github/agent-approval.json` (the keys `bases`,
`required_checks`, `release_held_runs`, `review2_waiver`): fewer bases or heads (a base branch of the central policy
stays no feature head, also where the override leaves that base out), reviews where none were asked, a
person's merge where the agent merged, more checks, no release or more workflows never released, fewer waiver
accounts; anything wider fails closed, so a change merged by an agent never relaxes the gate.
The pull request's own
head never counts.

### 4. The gate

`agent_runner.github.approval_gate`, daemon task `github_approval_gate` of the central executor.
It is no operation:
no session can ask for an approval, and a person or session influences it only through the facts it reads.

- **Where.**
  Only on the one central executor of an environment: a platform device whose operator set
  `AGENT_RUNNER_APPROVAL_GATE=on` (off by default, refused on an organization's device; 05-runner.md), so no runner
  device and no second executor opens the App's key for it or judges twice (E-62).
- **When.**
  Every `pull_request`, `pull_request_review`, `issue_comment`, `check_suite`, `workflow_run` and `status`
  event of the webhook feed (ADR-798 addendum 1) names the pull request or commit to judge; `check_run` events are left
  out (the suite's event follows them).
  A `check_suite` event of a commit the gate published on in the last minute is
  most likely the suite of its own check run - but agent CI posts through the same App and shares that suite, so the
  event is never dropped: it is judged once that minute is over (the daemon wakes for it), whether or not GitHub
  names the pull request in it; a `status` or `workflow_run` event always wakes it at once.
  A burst is judged together after 10 s. A sweep every 10 minutes reads the
  list of open pull requests of each repository an event named before (one request, `304` while unchanged) and judges
  those whose head it has not judged, or not within an hour, so a lost delivery costs at most 10 minutes for a new head
  and an hour for a changed fact of a known head.
  Nothing polls while nothing changes.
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
  line.
  Added on 2026-12-30: `one_review_authors` counts here only where the reviews are comments, and `docs/a38.md`, "Which reviews Ready and a merge need", alone says who reads that key.
  The A38 status of the head is a required check, so the repository's A38 policy is met only when it is present
  and green - and it counts only as the newest status that one of the guard's accounts posted (`a38.accounts`:
  `github-actions[bot]`, `dfxswiss-pr-guard[bot]`; read with their creator, `GET …/commits/{sha}/statuses`), because
  the combined status names no poster and anybody who may write statuses could post that name.
  Any failure of the guard's code is a reason, never a pass.
  The files and the reviews are read by pull
  request, not by commit, so the facts count only when the guard judged the same head and the pull request still has
  it after every read; otherwise nothing is published or released and the next round judges the new head.
  A pull
  request that only contains the head commit (a branch stacked on it) does not count as sharing it.
- **Publication.**
  The verdict is a check run `agent/approval` on the head commit: `success` with "Approved by
  agent.dfx.swiss", or `failure` naming each open condition.
  An unchanged verdict on the same head is not posted again.
- **Dismissal.**
  A check run belongs to one commit: a push leaves the new head without `agent/approval`, so the merge
  is blocked at once, with no request; the gate judges the new head on its `pull_request` event.
  A changed verdict on
  the same head (a check turned red, a blocking Review 2) posts a new run, which GitHub's required check follows.
  When
  a pull request cannot be judged (a read fails), a success the gate published on the last head it knows of it is
  replaced by a `failure` naming the failed read, and so is every success of a repository whose rule cannot be read
  (an invalid override, a failed read): an uncertain state keeps no approval wherever the App can still write.
  Where it
  cannot (no installation token), the success stays until the next round that can write.
- **Held runs.**
  With `release_held_runs` the gate approves the initial `pull_request` runs of the head that GitHub
  holds for a fork (`action_required`, attempt 1) under the guard's own rule (`docs/a38-guard.md`, "How fork GitHub
  Actions are meant to work", step 5): the report gate holds (the gate's own assessment passed, or the guard's status
  from one of its accounts is `success`) and the full review rule holds (Review 1, Review 2 unless waived); only runs
  of this pull request's head repository and branch at its head commit, never a workflow of `never`, never for a
  shared head or a pull request that changes workflows.
  It never dispatches,
  re-runs or cancels a run, so a heavy suite (ADR-863: manual start only) is never started by it.
- **State.**
  What the daemon remembers (verdicts published, heads judged, runs released) is bounded at 10 000 entries
  per map, the oldest dropped first; events are queued only while the gate runs on the device, and the queue holds at
  most 10 000 (the sweep finds what it leaves out).
- **Reads.**
  Check runs are read page by page (`merge.checks_of`); the combined status 100 contexts at a time, and a
  commit with more contexts than listed (`total_count`) counts as not read whole - so does it for `github.get_checks`
  and the merge gate, which share the read.
  The held runs are listed with their filters as parameters.

### 5. Quota

- With section 1 that user account carries no platform traffic of the organization any more; the
  installation's budget is at least 5 000 and, with about ninety repositories in DFXswiss, the documented formula gives
  more (at most 12 500).
- The gate costs per judgment, counted from its code paths (not measured in production yet, follow-up 5): the pull
  request (2: again after every other read), the head's check runs and status (2), the base's rules (1), the open pull
  requests of the head commit (1), for an `a38` base its own read of the files (1) and the guard's reads (the pull
  request, the default branch's commit and `pr-guard.json`, the comments, the files, the review rules, the head commit
  and the commits that cover earlier review heads: about 7 to 10 `core`, and the review threads as one GraphQL query on
  the `graphql` budget), the guard's statuses with their creators (1), one check run when the verdict changed: about
  16 to 19 counted requests in the worst case; with `a38.inline` the guard's own assessment adds its reads (the pull
  request, its trusted configuration and policy at base and head, comments, files, commits, the workflow files,
  collaborator permissions, the variable: about 10 to 15 more, many of them `304` while unchanged; judged against the
  current base, the review read and the assessment each add the base tip and a compare for the merge base, 4,
  addendum of 2026-12-11), so about 35 for such a repository, fewer where conditional reads of unchanged things are
  free (ADR-370) and the App's kept answers survive the hourly token (ADR-809).
  A sweep costs one list per repository
  an event named and judges only new heads and heads not judged within the hour.
  With about 30 open pull requests,
  each pushed a few times and its CI finishing once per head, that is a few hundred to about 1 500 requests per hour on
  an installation budget of at least 5 000.
- Volume stays low by what exists: webhooks instead of polling (ADR-798 A1, `github.get_checks` with `wait_seconds`),
  GraphQL rounds of the watch (ADR-809; the keeper's too until ADR-1316 P9a), one scheduler per quota owner (ADR-798 section 3).
  The largest
  consumer today is agents reading `github.get_pull_request` again and again (4 453 today); answering a brief read
  from the webhook-kept state is follow-up 6.

### 6. Feature switch and environments

The switch is part of the versioned file: `environments` holds `dev`, `stg` and `prd`, each `true` or `false` on a line
of its own; which environment has it on is read from that file.
An environment runs the
commit of its branch (ADR-758), and the gate reads the environment from its hub's host (`dev-`, `stg-`, none:
production; a test hub on an address or `localhost` runs no gate).
So the gate runs in an environment only where the file of that environment's branch switches it on.
Switching an environment on or off is a change of exactly its line of this file in a pull request of its own (section
8); no test or document changes with it (CONTRIBUTING.md, "Switching a feature on or off is a one-line change").

### 7. The A38 guard workflows go: the gate takes over their judgment first

The guards today do four things in GitHub Actions: they judge the author's local CI report, the workflow and policy
migrations and the reviews, and publish `A38 / report (<base>)`; they approve held fork runs; they move a pull request
between Draft and Ready; they comment.
Only the first two gate a merge.
The gate takes them over repository by
repository, in three phases the versioned policy names (`a38` in `approval-policy.json`), so no repository is ever
without the A38 judgment:

1. **Feature switch** (today): the gate posts `agent/approval` and, through `required_checks`, demands the guard's
   status `A38 / report ({base})` present and green.
   The guard still judges; the gate adds its own conditions.
2. **Switch-over** (`a38.inline` names the repository): the gate also makes the guard's own assessment itself -
   `agent_cli.a38_guard.assess_pull` in `dry_run`, through the App's token, nothing written (`approval_gate.
   assess_sync`) - and demands it passes.
   The guard's attribution scan needs its patterns, which the guard workflows
   take from the Actions variable `A38_ATTRIBUTION_PATTERNS`; the gate reads the same variable (the repository's, else
   the organization's: App permission Variables read) and hands it to the guard's code for that one assessment (the
   guard reads it from the process environment; the gate sets it under a lock and restores it); without the variable
   every assessment fails, never passes.
   The guard's status stays required as well, so both judge and any
   disagreement shows as a red `agent/approval` with the gate's reasons.
   In the same window `release_held_runs.enabled`
   turns on and the repository's `pr-guard.json` sets `workflow_approval.enabled` false, so held runs have exactly one
   approver.
   (The addendum of 2026-12-11 records phase 2 for this repository: judged against the current base, held
   runs left with the guard.)
3. **Removal** (`a38.guard_removed` names the repository, which the policy refuses unless `a38.inline` names it too):
   the gate no longer demands the guard's status, and the repository's pull request deletes `a38-guard.yml` ("dfx pr
   guard", with its `schedule` and `workflow_run` triggers), `a38-pr-event.yml` ("a38 pr event") and, in this
   repository, the review hold of ADR-692 (`platform-review-hold`, `scripts/review_hold.py` and the `review 1` jobs of
   its workflows).
   Draft and Ready stay the author's (the lifecycle of `docs/pull-request-lifecycle.md` without
   auto-ready); the guard's comments end.
   CONTRIBUTING, `docs/a38.md` and `docs/a38-guard.md` say that the gate judges.
   (The second addendum of 2026-12-11 records phase 3 for this repository: `scripts/review_hold.py` stays, and
   auto-merge takes `agent/approval` where it took the guard's status.)

A deletion of workflow files is a change below `.github/workflows/`: the gate never approves it (section 4), and a
person merges it with the admin bypass of section 2 - the last act of the guard is a person's.

The release pull requests stay `agent CI`'s and the release workflows' (opening is no approval).

### 8. Migration

1. **Test (owner, once).**
   On a test repository whose ruleset requires the check `agent/approval` from `integration_id`
   6080269: (a) a check run `agent/approval` with `success` from another App and a commit status of that name from
   `GITHUB_TOKEN` - the merge stays blocked; (b) the same check run from "DFX Agent" (App 6080269) - the merge is allowed; (c) a
   push - the merge is blocked again; (d) a base whose `.agent/ci.json` names a check `approval` - agent CI refuses the
   definition and posts nothing under `agent/approval`, the merge stays blocked.
   Record the results in this ADR.
   (No approving review of the App is tested: the
   agent submits none.)
2. **App.**
   Raise the existing App `dfx-agent-ci` to the permissions and events of section 10 and accept them for its
   installation (all repositories of DFXswiss); generate a new private key in its settings and store it on the
   platform: `agent-platform github connect --org <DFX> --app-id <id of dfx-agent-ci> --private-key <file>`, then
   `github enable` and `github default set` for the workgroups (ADR-681 section 6).
   Switch the CI controller's
   repositories to `reports=both`, then, once the rulesets require check runs, to `reports=check_runs` (section 10;
   since 2026-12-30 straight to `check_runs`, once the hub reads both, ADR-4550).
   **Carried out on 2026-12-10**, apart from the two points below: the App was renamed "DFX Agent" (slug `dfx-agent`,
   bot `dfx-agent[bot]`, ID 6 080 269 unchanged); it holds Contents, Issues, Checks, Actions and Workflows read and
   write; it is installed on all repositories of DFXswiss and of DFX's second GitHub organization; it is stored with
   `github connect`, enabled for the workgroup DFX and set as the organization DFX's default.
   Still missing: the
   permission Variables read (repository and organization, section 10; needed for the gate's own A38 assessment of
   section 7) and the active webhook of section 10 (ADR-798 A1.7; until then no GitHub event reaches the gate).
3. **DEV** (amended on 2026-12-19: DEV holds no record of a real DFX organization and judges only the repositories of the organizations whose records its hub holds, see the addendum of that day).
   The operator sets `AGENT_RUNNER_APPROVAL_GATE=on` on the DEV central executor; the gate then judges in
   DEV the pull requests of the authorized fixture repositories of the test organizations whose records DEV's hub
   holds and whose patterns the inventory names, and its verdicts are compared there.
4. **Rulesets** (owner's admin account, per repository, the table of section 2): add the required check
   `agent/approval` from `integration_id` 6080269 and the admin bypass to `develop`, `staging`, `main`; then the `main`
   update restriction; then the organization settings of section 2 (Actions may not approve pull requests; default
   workflow token read-only).
   The review counts stay.
   Withdrawn on 2026-12-21 for `develop` of every repository by the owner's order (ADR-1921, "Correction of 2026-12-21 (owner order)"): no instruction applies a required status check to a `develop` branch; a person can always merge into `develop` by hand.
   The steps for `staging` and `main` stay.
5. **Production** (amended on 2026-12-19: STG, like DEV, holds no record of a real DFX organization, see the addendum of that day).
   `environments.prd` true in its own pull request, and `APPROVAL_GATE=on` on the production central executor.
6. **Switch-over, per repository** (section 7 phase 2): `a38.inline` names it and `release_held_runs.enabled` turns on
   in one pull request here; `workflow_approval.enabled` false in that repository's `pr-guard.json`.
   A week of both
   judging without disagreement before the next step.
   (For this repository the addendum of 2026-12-11 leaves
   `release_held_runs` off and the held runs with the guard.)
7. **Removal, per repository** (section 7 phase 3): `a38.guard_removed` names it here; then that repository's pull
   request deletes its guard workflows, merged by a person.

### 9. Rollback

Each step is undone alone, the last one first: reverting a repository's removal pull request brings its guard
workflows back, and taking it out of `a38.guard_removed` makes the gate demand the guard's status again; taking it out
of `a38.inline`, `release_held_runs.enabled` false and `workflow_approval.enabled` true give the held runs back to the
guard (for this repository only the first: its held runs never left the guard, addendum of 2026-12-11); removing the required check `agent/approval` from a ruleset gives the merge back to the review rules, which
never changed; `AGENT_RUNNER_APPROVAL_GATE=off` or `environments.<env>` false stops the gate at the next start of the
daemon - while a ruleset still requires `agent/approval`, that blocks merges, so the ruleset goes first;
`github default unset` gives the operations back to the person's account.
No data is migrated, so nothing has to be
restored.

### 10. agent CI reports as check runs (owner requirement of 2026-12-09)

agent CI's results (`agent/test`, `agent/checks`, `agent/format`, every `agent/<name>` and the aggregate `agent/ci`)
and the gate's `agent/approval` reach GitHub as check runs of the App, not as commit statuses that only say
`pending`:

- `agent_runner.ci.github.AppGitHub.check_run`: the first report of a check on a head creates the run (`POST
  /repos/{r}/check-runs`), a new text or the end updates it in place (`PATCH …/check-runs/{id}`), and since
  [ADR-4550](4550-the-ci-controllers-checks-show-as-running.md) every other new phase, as the start of a queued check, creates a new run and ends the one before as `cancelled`: `queued` while the check
  is held for Review 1 or waits for capacity, `in_progress` with `started_at` once it runs, `completed` with its
  conclusion (`success`; `failure` for a check that failed or timed out; `cancelled` for every `error` - superseded,
  closed, stopped, cancelled, the runner restarted -, which is no result, as in statuses mode; #900) and `completed_at`,
  so GitHub shows
  the duration; a check reported again after its run completed (a head checked again after the base changed its
  definition, a head that comes back) gets a new run of that name, because GitHub never moves a completed run back;
  `details_url` is the head's page on agent.dfx.swiss (ADR-691), `external_id` the definition's digest
  that the status carried in its description, the title and summary the result's text.
- Per repository the controller's configuration chooses (`reports`): `statuses` (the default, until the App holds
  Checks write), `both` (the transition, while a ruleset or the merge gate still reads `agent/<name>` statuses),
  `check_runs` (the target).
- The merge gate of `github.merge` counts the App's check run of a name as it counts its status: `success` under the
  current definition's digest (`merge.app_runs_of`), a run of an earlier definition left out of the head's state.
- The gate's `agent/approval` is a check run from the start (section 4).

**Permission changes of the App `dfx-agent`** (`dfx-agent-ci` until 2026-12-10; organization DFXswiss → Settings →
GitHub Apps → DFX Agent →
Permissions & events; then Settings → GitHub Apps → Installed → Configure → accept the new permissions; the owner's
admin account):

- Permission: Repository: Checks
  - Now: none
  - New: Read and write
  - Needed for: agent CI's check runs (section 10), the gate's `agent/approval` (section 4)
- Permission: Repository: Contents
  - Now: Read
  - New: Read and write
  - Needed for: the company identity's commits, pushes and merges (ADR-681); the gate itself only reads
- Permission: Repository: Pull requests
  - Now: Write
  - New: Read and write (unchanged)
  - Needed for: release pull requests, the gate's reads, the identity's pull requests
- Permission: Repository: Issues
  - Now: none
  - New: Read and write
  - Needed for: `github.comment`, issue operations of the identity (ADR-681 section 2)
- Permission: Repository: Actions
  - Now: none
  - New: Read and write
  - Needed for: release of held fork runs (section 4, after step 5), `github.get_job_logs`, `github.rerun`
- Permission: Repository: Workflows
  - Now: none
  - New: Read and write
  - Needed for: a push or merge of the identity that changes `.github/workflows/` (ADR-681 section 2)
- Permission: Repository: Commit statuses
  - Now: Write
  - New: Read and write (unchanged)
  - Needed for: `statuses` and `both` reports during the transition, the gate's reads
- Permission: Repository: Metadata
  - Now: Read
  - New: Read (unchanged)
  - Needed for: every token; the base branch's rules (`GET /rules/branches/{b}`)
- Permission: Repository: Variables
  - Now: none
  - New: Read
  - Needed for: the guard's attribution patterns for the gate's own A38 assessment (section 7)
- Permission: Organization: Variables
  - Now: none
  - New: Read
  - Needed for: the same, where the variable is the organization's
- Permission: Webhook
  - Now: inactive, no events
  - New: active, URL and secret of ADR-798 A1.7; events Check runs, Check suites, Workflow runs, Statuses, Pull requests, Pull request reviews, Issue comments, Pushes
  - Needed for: the gate's rounds and the end of polling
- Permission: Installation
  - Now: as today
  - New: All repositories of DFXswiss
  - Needed for: the gate and the identity reach every repository the rule applies to; the installation decides
    which repositories they reach (addendum of 2026-12-19)

State on 2026-12-10 (section 8 step 2): every row of the table is done except Repository: Variables, Organization:
Variables and the Webhook; the installation covers all repositories of DFXswiss and of DFX's second GitHub
organization.
"Now" is the
state of 2026-12-09.

Quota: an installation token has the installation's own budget (5 000 per hour, more with repositories and users of
the organization, at most 12 500), apart from the owner's account; a check run costs one write per phase change, and
the start of a queued check one more, which ends its queued run (four per check and head instead of three; ADR-4550).

### 11. Proposal (not decided): the lean GitHub workflows on runners of agent.dfx.swiss

The owner's fifth point, recorded as a proposal for a decision of its own.
GitHub's hosted runners give the
organization 20 concurrent jobs on the Free plan; the lean checks of five busy repositories (section "What gating costs"
above, about 1 700 runs a day besides the guards) queue behind each other.
Self-hosted runners cost nothing at GitHub
(no per-minute charge for self-hosted runners in public or private repositories) and would run on the platform's own
hardware.

- **What exists**: the CI controller of spec 16 already registers just-in-time runners for agent CI with the same App
  (scale sets per repository, runner groups of the Free plan, one VM per job, torn down after it; decisions D-2, D-4,
  D-9).
  It would serve the workflows' `runs-on: [self-hosted, dfxci]` labels the repositories already name for some
  jobs.
- **What it needs**: the App's organization permission "Self-hosted runners: Read and write" (spec 16 section 4.1;
  the minimum for organization runners); a runner group limited to the DFXswiss repositories and their lean workflows;
  ephemeral VMs (one job each) from the platform's golden, never the work VM of a session; no secrets beyond what the
  workflow is given; fork pull requests only after the gate's release (section 4), never automatically.
- **Risks to decide**: a public repository's workflow runs code of a pull request on our hardware - only ephemeral,
  isolated VMs without network access to the platform; capacity is shared with the sessions' work VMs (a pool of its
  own, ADR-817's queue rule); GitHub cannot start a job when the controller is down (a fallback label to hosted
  runners per workflow).
- **Not part of this decision**: no permission is requested and nothing is built for it here.

## Consequences

- A merge of DFXswiss needs the App's green `agent/approval` on its current head, next to the review approvals the
  rulesets already ask of people; labels and workflows approve nothing.
  A push takes the approval away by itself.
- Once every repository went through section 7, no GitHub runner and no Actions token is spent on gating (at least
  6 500 runs a day on 2026-12-09); the judgment runs once per event on the platform, on the App's own quota.
- The conditions are one versioned file and one pure function, tested on every branch (`test_approval_policy.py`,
  `test_approval_gate.py`); the review rule is the A38 guard's own code, so the gate and the guard cannot disagree on
  reviews.
- The person's GitHub account carries no platform traffic of the organization once section 8 step 2 is done.
- A person with write access can still click GitHub's "Approve and run" on a held run: GitHub offers no setting that
  reserves it.
  Such a run is visible (the guard's `PR-GUARD:CI-MANUAL:v1`), and it approves no merge, because the merge
  needs `agent/approval`.

## Follow-ups

1. The result of the real test (section 8 step 1) in this ADR.
2. The account IDs of the owner's Review 2 waiver line (`review2_waiver.accounts`).
3. Changes of CI workflows stay a person's merge with the admin bypass (section 4); whether the gate may judge them
   once the guards are gone (for example with a maintainer's comment line as for Review 2) is a decision of its own.
4. The switch-over and removal of section 7, one pull request per repository and phase.
5. The gate counts in the meter per quota owner (`agent_runner_github_requests_total`, type of work `approval_gate`).
6. A brief `github.get_pull_request` answered from what the webhooks keep, so repeated reads of an unchanged pull
   request cost no request.
7. The rest of section 8 step 2 (open since 2026-12-10): the App's permission Variables read (repository and
   organization) and its active webhook with the events of section 10.
8. The issue coordinator's `await_ready` for a repository in `a38.guard_removed`: take the gate's `agent/approval`
   (from the App `check_app_id`) instead of the guard's status and Ready (second addendum of 2026-12-11).
9. ~~The `develop` ruleset of this repository requires the check `check` of `platform-pr-check` (GitHub Actions, App
   15 368), so a person's merge also needs the light check that the guard's lifecycle demanded before (owner's admin
   account; second addendum of 2026-12-11).~~
   Withdrawn on 2026-12-21 by the owner's order ([ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), "Correction of 2026-12-21 (owner order)"): no ruleset of `develop` requires a status check, and GitHub never blocks a person's merge by hand into `develop` on a check.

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

## Addendum (2026-12-11): phase 2 for this repository, judged against the current base

Order of the owner (2026-12-11): A38 is fully part of agent.dfx.swiss; the platform releases a pull request only when
every A38 rule holds, so the separate A38 run in GitHub Actions is no longer needed.

- **Phase 2 for `DFXswiss/agent`** (section 7): `a38.inline` names it (pull request #932).
  The guard's status stays
  required until phase 3, so both judge.
- **The current base.**
  The guard workflow judges against the base GitHub recorded when the head was pushed
  (`pull.base.sha`), which GitHub does not move when the base branch moves: a pull request stayed red on an
  `a38.json` error already repaired on `develop`.
  The gate's own assessment (`approval_gate.current_pull`) judges
  against the tip of the base branch now (`GET /git/ref/heads/{base}`): the A38 policy and the workflow and
  configuration migrations are the base's of today.
  A local CI report may name that tip or the recorded base
  (`PullSnapshot.report_bases`), so a report does not go stale whenever `develop` moves; while the guard's status is
  still required (phase 2), only a report on the recorded base satisfies both.
  `REVIEW.md` binds the review prompt as
  the tip holds it (`evaluate_review_gate(rules_base_sha=…)`), so a branch older than `REVIEW.md` still needs the
  reminder; only the ancestry of covering reviews is measured after the merge base of the head and the tip
  (`PullSnapshot.review_base_sha`): a review of an earlier head covers later markdown-only commits when that head is
  after the merge base, which every commit of the pull request is - also for a head behind `develop`, where the
  recorded base would cover nothing.
  A tip or merge base that cannot be read is a reason, never a pass.
  The guard
  workflow itself is unchanged (`fetch_pull` sets neither field).
  While the guard's status is required (phase 2), a
  stale guard keeps `agent/approval` red in these cases; the stale base stops blocking with phase 3.
- **Two named limits of the current base.** (1) The guard classifies the head's own workflow jobs against the policy
  of the judged base: when `develop` adds or removes a classified workflow job after the branch point, the head fails
  closed ("policy classifies workflow jobs absent from the current head", or an unclassified job) until it takes
  `develop`; the report could not have run that job anyway.
  (Until 2026-12-19 CONTRIBUTING allowed taking `develop` only for a conflict, a migration number the platform names
  or the owner's order, so this was a known limit for the owner's decision; the owner's correction of 2026-12-19,
  [ADR-497 amendment](497-a-moved-target-branch-is-never-a-reason-to-wait.md#amendment-2026-12-19-the-merge-restriction-is-deleted),
  deleted that restriction, so the branch may take `develop` when the gate fails closed for this reason.)
  (2) "Now" is the moment of judgment: a push to the base wakes the gate for no pull request, so a green
  verdict stays until the next judgment of that pull request (an event of it, at the latest the sweep's re-judgment
  after `REJUDGE_S`, an hour) after `develop` tightened its policy.
  The guard never re-judges for a moved base at all.
- **Defect found on the way.**
  `assess_sync` passed no runtime revision, so on an installed runner (no Git worktree
  of this repository, no `A38_RUNTIME_REVISION` in its environment) the guard refused every assessment ("A38 runtime
  revision is unavailable"): phase 2 as shipped could not pass there.
  The revision only fills the links of the guard's comment, which the gate never posts; the gate now passes the
  base tip it judges against.
  The owner's Review 2 waiver now also lifts the same reason in the gate's own assessment.
- **Held runs** stay with the guard here: `release_held_runs` is one switch for every repository the policy serves, and
  turning it on would make the gate a second approver of the adopters that still run the guard.
  This repository runs
  no light check on a fork's pull request (ADR-902), so its guard has nothing to release; the switch moves with the
  first adopter that needs it.
- **Other adopters** (`app`, `wallet-api`, `front-api`, the API repository) stay in phase 1: section 8 asks a week of
  both judging per repository first, and the gate has not judged any of them yet.
  Each moves in its own pull request.
- **Live state, 2026-12-11.**
  No pull request of `DFXswiss/agent` carries a check run `agent/approval` (#914, #926,
  #928 read): the gate does not run on the DEV central executor yet.
  It needs section 8 step 2 (the App's Checks and
  Variables permissions and its webhook) and step 3 (`AGENT_RUNNER_APPROVAL_GATE=on` on the DEV central executor),
  both operator steps outside this repository.
- **Phase 3** (`a38.guard_removed`, the removal of `a38-guard.yml`, `a38-pr-event.yml` and the review hold) follows in
  its own pull request once phase 2 has judged real pull requests of this repository without disagreement (next
  addendum).

## Addendum (2026-12-11): phase 3 for this repository

The owner's order of the addendum above, carried to its end: the separate A38 run in GitHub Actions goes for
`DFXswiss/agent`.

- **Policy.**
  `a38.guard_removed` names `DFXswiss/agent`.
  The gate no longer demands `A38 / report ({base})` there
  (`read_facts` drops `GUARD_CHECK` from `required_checks` for such a repository); its own assessment
  (`assess_sync`, section 7 phase 2, against the current base) is the A38 judgment, and any reason of it keeps
  `agent/approval` red.
  `parse` still refuses a `guard_removed` entry that `inline` does not name.
  The other adopters
  keep phase 1 and the guard's status.
- **Removed.**
  `.github/workflows/a38-guard.yml` ("dfx pr guard", with its `schedule`, `workflow_run` and comment
  triggers) and `.github/workflows/a38-pr-event.yml` ("a38 pr event"); their exclusions in `.github/a38.json` and
  their entries in `lifecycle.ignored_workflows` of `.github/pr-guard.json`.
  The review hold workflows of ADR-692
  were already gone (ADR-863, ADR-902); `scripts/review_hold.py` stays, against what section 7 phase 3 planned: it is
  no hold of reviews any more but answers `released=false` to the `review 1` job of an old copy of `test.yml` or
  `platform-runner.yml` on a branch from before ADR-823, and a missing file would release that copy's heavy jobs.
- **Kept for the adopters.**
  The composite action `.github/actions/a38-guard`, `examples/a38-guard.yml`,
  `examples/a38-pr-event.yml`, `docs/a38-guard.md` and the guard's code (`agent_cli.a38_guard`), which the gate runs
  in-process.
  The adopters pin the action to a commit of this repository, so nothing they run changes with this
  pull request.
  `.github/pr-guard.json` stays as well: the gate reads `one_review_authors` from it and auto-merge its
  `auto_merge` keys and the required workflows and checks of `lifecycle`, while `workflow_approval` and the rest of
  `lifecycle` (`auto_ready`, the guard's Ready) have no reader in this repository any more (noted by #978, the parallel
  pull request of task 01a264a6 for the same phase, closed in favour of this one).
- **The issue coordinator** (`agent_cli.coordinator_a38`, `phase_await_ready`, `docs/issue-coordinator.md`) waits
  for `A38 / report (<base>)` and for the guard to set Ready.
  Neither comes any more for this repository, so a
  coordinator task of `DFXswiss/agent` cannot reach Ready by itself after this change; it stays in `await_ready`
  until a person merges or closes the pull request (marking it ready only records "PR left draft without a successful
  A38 status").
  Teaching it `agent/approval` is a change of the legacy coordinator of its own (follow-up 8).
- **The light checks.**
  The gate never demanded that the light checks ran: it requires the checks of the base
  branch's ruleset, every existing check green and at least one check, and its policy checks count only as commit
  statuses, so `platform-pr-check` (a check run) cannot be one.
  The guard's lifecycle demanded `platform-pr-check`
  before it set Ready, which gated no merge.
  With the guard gone, auto-merge still demands it
  (`lifecycle.required_workflows`, ADR-695); for a person's merge it is the ruleset's to require (follow-up 9).
  Withdrawn on 2026-12-21 (follow-up 9, ADR-1921 correction): no ruleset of `develop` requires it; the person who merges checks the light checks by hand.
  Who starts them (2026-12-18): this repository keeps its gate `ci-after-review-1.yml`; a repository whose phase 3
  also retired that gate names its light workflows in `lifecycle.light_workflows` of its trusted `.github/pr-guard.json`,
  and the platform's CI controller dispatches them after the defect-free Review 1 comment of the head (ADR-902,
  addendum of 2026-12-18), so the gate's verdict and auto-merge find their runs there as well.
- **Auto-merge.**
  ADR-695's hub condition `guard` demanded the guard's status; for a repository in
  `a38.guard_removed` the watching device now reports the gate's verdict in that fact instead
  (`automerge.approval_state`): the newest check run `agent/approval` on the head from the App the policy names in the
  new key `check_app_id` (6 080 269, the rulesets' `integration_id`), `success` only for a completed successful run; a
  run of that name from any other App (a workflow can name a check run anything) counts for nothing.
  The contract and
  the hub's conditions are unchanged.
- **The CI start rule** (`tests/platform/test_ci_start_rule.py`): no workflow of this repository may follow another
  (`workflow_run`) or run on a comment but the gate `ci after review 1`, and a guard workflow added again is refused
  as an automatic workflow nobody allowlisted.
  The guard's conditions stay proved on the examples.
  ADR-902's texts
  about the guard of this repository are its record; the guard's job they describe no longer runs here, and the gate's
  header comment that counts a guard job in the race cost stays pinned until that workflow changes for another reason.
- **Nothing ungated in between.**
  The policy entry and the deletion land in one commit of one pull request: there is
  no state of `develop` with the guard gone and its status still demanded, or the status no longer demanded while the
  gate does not assess.
  This pull request changes workflow files, so the gate never approves it (section 4); a person
  merges it with the admin bypass of section 2.
- **Precondition, not met on 2026-12-11.**
  ADR-871 asks phase 2 to judge real pull requests first.
  On 2026-12-11 no
  commit of `DFXswiss/agent` carries a check run `agent/approval` (the tip of `develop`, `6775b921`, and the open #968
  read): no central executor runs the gate yet (ADR-538 P2, #944, open; section 8 steps 2 and 3).
  The guard's status
  is no required check of the `develop` ruleset either, so until the gate runs, removing the guard leaves this
  repository's pull requests without any A38 judgment.
  This pull request was therefore to be merged only after the
  gate had posted `agent/approval` on real pull requests of this repository, red while an A38 rule is unmet and green
  once all hold (a head on a stale base included), with that evidence recorded in it.
- **Merged on the owner's approval, without that evidence (2026-12-12).**
  The owner approved the merge of #976 before
  the gate had judged any pull request (no commit of `DFXswiss/agent` carried `agent/approval` on 2026-12-12 either),
  and it is in `develop` as `e76cfc45`.
  From then until the gate runs, nothing judges A38 for this repository's pull
  requests into `develop`: a person who merges one checks the Review 1 and Review 2 comments valid for its head and
  its light checks by hand.
  Auto-merge of this repository waits meanwhile, since its `guard` fact is the gate's check
  run, which is missing (fail closed).
  The evidence is recorded here once the gate has judged.
  Before the gate judges
  this repository, it needs the rest of section 8 step 2 (follow-up 7: the App's active webhook, without which no
  event reaches the gate, and its permission Variables read, without which every A38 assessment fails and
  `agent/approval` never turns green), a platform device of DEV that runs as the central executor and reads the
  webhook feed (ADR-538 P2, #1028, which replaces #944) and step 3 (`AGENT_RUNNER_APPROVAL_GATE=on` on that device,
  with the policy's switch for `dev` on in `approval-policy.json`).
  The check becomes a merge gate only with the rulesets of step 4.
  For `develop` of every repository step 4 is withdrawn (owner order of 2026-12-21, ADR-1921 correction).
- **Fail-closed effects to expect.**
  A head pushed before the merge may still carry a red `A38 / report` status;
  every failing status of a head keeps `agent/approval` red, so such a head needs a new push.
  A branch from before the
  merge still carries the two workflow files: until it takes `develop`, the gate refuses it with "unclassified
  workflow job" (the policy at the tip no longer classifies them, limit 1 of the addendum above).
- **Until the release reaches STG and production.**
  The default branch is `develop`, so the guard stops posting
  `A38 / report (develop)` the moment this merges, while STG and production run the code and policy of `staging` and
  `main` (ADR-758), whose auto-merge facts still read the guard's status.
  From the merge until its release through
  `staging` to `main`, auto-merge of this repository's pull requests reports `guard` `missing` there and pauses (fail
  closed); the gate itself runs only where its environment switch in `approval-policy.json` is on.
  The release pull requests
  follow the merge as usual.
- **Rollback** (section 9): revert this pull request; the guard workflows, their exclusions and the demanded status
  come back together.

## Addendum (2026-12-18): phase 3 for the six adopters, held runs released where the guard is gone

The owner decided the hub-only merge on 2026-12-18 in the words "ich will das vollständig umgesetzt haben, nichts anderes, jetzt umsetzen! so wie ich es verlangt habe, nichts anderes!!!".
The owner merged the retirement of the guard in `DFXswiss/app` (#2259), `DFXswiss/front-api` (#96), `DFXswiss/wallet-api` (#220), `DFXswiss/packages` (#382), `DFXswiss/docs` (#171) and one private repository himself.
None of them runs `a38-guard.yml` or `a38-pr-event.yml` any more, so nothing posts `A38 / report (<base>)` there.
The week of both judging that section 8 step 6 asks was not held; the owner's order replaces it.

- Policy: `a38.inline` and `a38.guard_removed` name the six repositories next to `DFXswiss/agent`, in the runner's `approval-policy.json` and in the hub's copy (`agent_hub.automerge.rules.policy.SHIPPED`).
  Before, the gate and auto-merge still demanded the guard's status there, which no workflow posts any more, so every merge was held.
- Auto-merge and the hub's merge assessment read the gate's `agent/approval` for them, as for this repository (`guard_source` `approval`); a missing check run holds nothing there since the owner decision of 2026-12-14.
  The golden corpus of ADR-1658 changes only by the observation `guard_divergence`, which no longer applies to these repositories; no verdict changes.
- Held runs: `release_held_runs.enabled` is true, and the gate releases held runs only in a repository `a38.guard_removed` names (`approval_gate.judge`).
  `release_held_runs` is one switch for every repository the policy serves (`DFXswiss/*`); without that scope the gate would become a second approver beside a guard that still runs with `workflow_approval.enabled` true.
  The six repositories set `workflow_approval.enabled` false in their `.github/pr-guard.json` (`docs` names no `workflow_approval`), and no guard workflow runs there, so the gate is the only approver of their held runs.
  In this repository no light workflow has a `pull_request` trigger (ADR-902), so a fork's pull request has hardly any held run to release.
- The gate's own A38 assessment needs the Actions variable `A38_ATTRIBUTION_PATTERNS` (section 7, phase 2) and with it the App's permission Variables read, for the repository and the organization (section 8 step 2).
  This ADR records that permission as missing on 2026-12-10 and 2026-12-12 (follow-up 7), and no later record says it was granted.
  Until it is granted, every inline assessment of the seven repositories fails closed (`patterns_of` reads nothing, the guard's attribution scan refuses), so `agent/approval` stays red wherever the gate runs; auto-merge is not held by a missing `agent/approval`, but it is held by a red one.
  A failed assessment also leaves the report gate unmet (`report_ok`), so no held run is released either.
- Light checks: four of the six also lost the gate `ci-after-review-1.yml`; the CI controller dispatches their light workflows once their `.github/pr-guard.json` names `lifecycle.light_workflows` (ADR-902, addendum of 2026-12-18).
- Rollback (section 9): take a repository out of both lists and set `workflow_approval.enabled` true in its `.github/pr-guard.json` once its guard workflows are back.

## Addendum (2026-12-19): the gate's attribution patterns come from the trusted vendor list

The owner decided on 2026-12-19 (task 01a28a0d, hub-only merge 6) that the live App 6 080 269 ("DFX Agent") keeps its permissions: no permission, App, installation, secret or key changes.
The App holds no permission Variables read, so the gate cannot read `A38_ATTRIBUTION_PATTERNS`, and every inline assessment failed closed (addendum of 2026-12-18).

- Section 8 step 2 no longer needs Variables read (repository or organization) for the gate, and follow-up 7 keeps only the webhook; in its place stands the acknowledgement below.
  The rows Repository: Variables and Organization: Variables of section 10 are optional: with them the gate also reads the variable, without them an unreadable one needs the acknowledgement.
  `app.WANTED` still names both; the App's token is narrowed to what the installation grants (`app.narrowed`), so asking for them costs nothing.
- Source: the gate's patterns are derived from the reviewed list of AI vendor and model names the platform already keeps for its own texts (`vendor_names`, ADR-657), in the pure module `agent_runner.github.attribution`, once at import: `tool_tokens` are its names, `session_headers` are `<Name>-Session` for each, and `noreply_emails` are `noreply@` and `no-reply@` at each of its mail domains.
  The guard compares an address as a whole, so an entry is a whole address, never a domain.
  A change of the list is a reviewed pull request of this repository.
- Variable: where the repository's (else the organization's) variable is readable, its entries are added key by key without duplicates (`attribution.merged`).
  A variable the guard refuses, or a union over the guard's limits (50 entries per key), is handed to the guard as it is and fails every assessment with the guard's reason: nothing of it is dropped silently.
- Absent and unverifiable are kept apart (`approval_gate.patterns_of`).
  Read-only facts of an organization admin on 2026-12-19, no content accessed: the repository variable answers 404 on all seven repositories, the organization's answers the App 403, so an organization variable may exist with rules the gate cannot see.
  A 404 is a variable verified absent; when both are absent, the trusted patterns judge alone.
  A 403 or 401, or an answer without a value, is unverifiable: the gate's assessment keeps the reason `the prior attribution policy is unverifiable: the <repository|organization> variable A38_ATTRIBUTION_PATTERNS answered <status>` and never passes; any other failure of the read fails the judgment as before.
- Acknowledgement: the optional policy entry `a38.attribution` (`{"org_variable": "covered", "verified_digest": "<64 lower-case hex>"}`, `Policy.a38_org_covered`) is parsed alike in the runner's `approval_policy` and the hub's copy `agent_hub.automerge.rules.policy`.
  It lifts that reason for a 403 of the organization's variable only, and only while `verified_digest` equals the digest of the trusted set now (`attribution.TRUSTED_PATTERNS.version`, the SHA-256 of its canonical JSON).
  Any change of the trusted set re-opens the question and fails closed until a person verifies again; a 401 and a repository's variable are never covered; a readable variable is always added.
  Without the entry (the shipped policy) a 403 fails closed.
  This pull request does not set it: it is the decision of a person with access.
- Evidence (decision of 2026-12-22): the evidence for the entry needs a central synchronization of `A38_ATTRIBUTION_PATTERNS` into the Agent DB by the hub, which does not exist yet, and the App lacks the permission Variables read.
  [KONZEPT E-93](../KONZEPT.md#e-93) allows no GitHub read outside the hub's central synchronizer and knows no exception, so this pull request adds no command or sweep that reads the variable on its own.
  Until that synchronization exists no entry can be recorded, and a 403 of the organization's variable fails closed.
- Verdicts and patterns: every judgment reads the patterns anew; the gate keeps no version of them with a verdict (`Gate.judged` keeps the head and the time, as before), and the sweep reads no variable and covers only repositories an event named, as before.
  It judges a head again when the head changed or after `REJUDGE_S`, the rule it had before this addendum; no new trigger of a GitHub read and no new decision of the device ([KONZEPT E-93](../KONZEPT.md#e-93), [E-76](../KONZEPT.md#e-76)).
  A change of the patterns is noticed at the next judgment an event starts or after `REJUDGE_S` (plus at most one `SWEEP_S`).
  A 401 of the organization's variable ends its reason with `; a38.attribution covers a 403 only` when an entry exists, a 403 with `; a38.attribution names another trusted set` when the entry names another digest, and either with `; no a38.attribution covers it` without an entry.
  A verdict that changes publishes a new check run as before; one that stays the same is not posted again.
- The guard action, its example workflow and `agent_cli.a38_guard` are unchanged; an adopter's guard still takes `attribution_patterns` from its own variable.
- A pull request of the seven repositories whose title, body or commits carry a co-author, session header, banner, author or committer name or login that names one of the listed vendors or models, or uses one of the derived addresses, is red with the guard's reason, as the guard workflows judged it before.
- 100 ms rule (ADR-1191): the derivation is pure and runs at import; no endpoint of the Agent API and no database statement changes.

## Addendum (2026-12-19): no real DFX repository outside production

The owner's rule of 2026-12-19 supersedes every earlier step that let DEV or STG act on real DFX repositories.
DEV and STG are development environments with no access at all to a real DFX repository: no read, sync, fetch or clone, build, status, CI, approval, dispatch or write.
The real App "DFX Agent" (6080269) and every real DFX credential belong to production alone; DEV and STG work only with isolated synthetic fixtures.

The owner's clarification of the same day: features keep working in every environment, and access to a repository is a decision of the organization, never of repository code.

- Access: the gate reaches a repository only through a GitHub App record of an organization that the environment's hub released to the device and whose installation covers the repository's owner (`approval_gate.apps`, `app_for`), with a token GitHub narrows to that one repository (`app.AppTokens`); without such a record it reads and writes nothing there (`no_app`).
  So DEV and STG are isolated by separate organization configuration and identities: their hubs hold no record of a real DFX organization, only those of test organizations with authorized fixture repositories.
- No name in code decides access: `repositories` and the `a38` lists describe which repositories the rule and the A38 assessment apply to (inventory, read alike by the gate's rounds, `approval_gate.targets_of`, and by the review rule of a merge), so the gate and the merge side always agree where the rule applies.
  A name in the inventory never grants access: the gate judges a repository the rule applies to only where a record reaches it, and `no_app` otherwise.
  A record never widens the rule either: a repository outside the inventory is not judged, also where an installation covers it (decided on 2026-12-19 in task 01a28a0d under the owner's standing delegation, so production judges exactly as before and no further organization's pull requests get a verdict).
  A test organization's fixture repositories are judged once its patterns stand in the inventory; that entry describes coverage, its record decides access.
  The hub's host name only selects which environment's switch applies (`approval_policy.environment_of`; a host that is no DNS name selects none).
  The refusal of `dev` and `stg` against `DFXswiss` that #1781 added to `approval_policy.parse` and `Policy.enabled` (`REAL_OWNERS`) is removed again (#1792).
- Switch: this addendum changes no switch of `environments` in `src/agent_runner/github/approval-policy.json`; turning `environments.dev` or `environments.stg` on is a step of task #2184, which owns the switches, once the isolation of that environment is verified.
  `environments.prd` is the owner's separate step.
- Section 8 step 3 ("DEV") holds again once DEV's isolation is verified: the gate judges the repositories the inventory names of the organizations whose records DEV's hub holds.
- The hub's copy of the policy (`agent_hub.automerge.rules.policy`) leaves `environments` out and reads no switch, so it does not change.
- Every other path that can reach a repository from DEV or STG acts through the records and credentials of that environment's hub; pull request #1781 lists them, and their configuration, credentials and deployments are the owner's to change (task #2184); this addendum changes none of them.
- Rollback: revert #1792; the switch line alone changes no access.

## Addendum (2026-12-24): phase 3 for the last three repositories with a guard workflow

The hub takes over the function of the A38 guard, and no guard workflow runs for it any more.
`DFXswiss/wdk-protocol-fiat-dfx`, `DFXswiss/agent-core` and one private repository still carried `a38-guard.yml`; their own pull requests remove it.

- Policy: `a38.inline` and `a38.guard_removed` name the three repositories, in the runner's `approval-policy.json` and in the hub's copy (`agent_hub.automerge.rules.policy.SHIPPED`), as for the six adopters of the addendum of 2026-12-18.
  The policy matches exact names only, so the private repository is named in those two files alone, as the private repository of the six adopters is; no document names it.
  Without the entry, auto-merge reads the guard's status `A38 / report (<base>)` there (`guard_of`, `guard_source` `status`), which no workflow posts once the guard is removed, and a missing status holds the merge (`conditions._guard`); only a missing `agent/approval` of source `approval` holds nothing.
- Inline assessment: the three repositories carry `.github/a38.json` and `.github/pr-guard.json` on their default branch, which the gate reads wherever its environment switch is on.
- Held runs: the pull requests that remove the guard also set `workflow_approval.enabled` and `lifecycle.auto_ready` false in their `.github/pr-guard.json`, so the gate is the only approver of their held runs, as in the six adopters.
- Rollback (section 9): take a repository out of both lists once its guard workflows are back.

## Addendum (2026-12-26): two repositories of a second GitHub organization

The owner ordered on 2026-12-26 that the pull requests of `21gifts/app` and `21gifts/api` also run through the platform, by the same rules as those of DFXswiss.

- Policy: `repositories`, `a38.inline` and `a38.guard_removed` name the two repositories, in the runner's `approval-policy.json` and in the hub's copy (`agent_hub.automerge.rules.policy.SHIPPED`).
  They are named one by one, so another repository of that GitHub account is not judged.
  This replaces, for these two alone, the decision of the addendum of 2026-12-19 that no further organization's pull requests get a verdict.
- Rules: the bases, the Review 2 model and the conditions of a merge are those of every other repository of the policy.
  The hub merges into `develop` only, and `main` stays with a person.
  Who may have a pull request merged by the hub is no question of this policy; that rule holds for these repositories as for all others.
- Guard: both repositories still carry the workflow `dfx pr guard`, whose runs end at the start, before a job, so no `A38 / report (<base>)` ever comes.
  Without `a38.guard_removed` the merge would wait for that status forever; with it, the reviews and the light checks of the head decide as in the other repositories.
  Should the guard ever run again, its pending or red status still holds the merge as every check of the head does, and its green one decides nothing; its workflow is to be removed there by a pull request of its own.
- Access: the names grant none.
  The hub reads and writes there only once its App is installed for the repositories and an admin of the organization has named that installation.
  Two things change before that, with the deployment of this policy: `github.get_pull_request` names the model of Review 2 (`review2_model`) for their pull requests, and a pull request of a task of the platform that was merged there without its reviews can get the instruction to make them up ([ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md)).
- Order: the App is installed only once three rules are live.
  A repository that names no light check is held ([ADR-2869](2869-a-core-repository-of-a-second-organization-counts-once-the-app-reaches-it.md), pull request #2933).
  Only pull requests of the admins merge by themselves (pull request #2786).
  A pull request with a file below `.github/` waits for a person ([ADR-695](695-auto-merge-per-task-and-pull-request.md) section 4, pull request #2950).
- Light checks: those the repository's own trusted `.github/pr-guard.json` names.
  A head on which a required one of them did not run is missing it, and nothing merges on it; a workflow the file only lists for the approval of held runs (`workflow_approval.workflows`) is not missing when it did not run.
  A repository whose file is missing or names no light check would pass this rule; pull request #2933 holds these two repositories in that case ([ADR-2869](2869-a-core-repository-of-a-second-organization-counts-once-the-app-reaches-it.md)).
- Rollback: take the two names out of the three lists.

## Addendum (2027-01-02): four repositories of DFXServer

The owner decided on 2027-01-02 that the platform sets Ready and merges into `develop` by itself in the GitHub organization DFXServer as well ([ADR-5847](5847-the-hub-coordinates-the-repositories-of-dfxserver.md)).

- Policy: `repositories`, `a38.inline` and `a38.guard_removed` name the four repositories of DFXServer that are core repositories, one by one, in the runner's `approval-policy.json` and in the hub's copy.
  Another repository of that account is not judged.
- Rules: as in the addendum of 2026-12-26: the bases, the Review 2 model and the conditions of a merge are those of every other repository of the policy, and `main` stays with a person.
- Guard: two of them still run the workflow `dfx pr guard`.
  Its status comes from an account the policy does not count (`a38.accounts`), and it judges review comments, while the review records decide in a core repository.
  Without `a38.guard_removed` the merge would wait for that status forever.
  With it the status `A38 / report (<base>)` decides nothing, also a pending or red one: the hub leaves the verdicts on A38 out of the checks of the head (`policy.own_verdicts`).
  This corrects what the addendum of 2026-12-26 says of a guard that runs again.
- Ready: that guard returns a pull request without a review comment to draft, and it does so after the hub's Ready as well.
  So its workflow has to be removed there, by pull requests of their own, before the hub's Ready holds.
- Access: the names grant none, as in the addendum of 2026-12-26.
- Rollback: take the four names out of the three lists.
