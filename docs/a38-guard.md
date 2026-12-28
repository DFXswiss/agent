# dfx pr guard

dfx pr guard explains a repository's centrally defined [A38 rules](a38.md), checks the newest author report that meets the requirements, and maintains one friendly English/German comment.
Adopters keep only their manifest, integration, `docs/ci-runner-budget.md`, `docs/ci-workflows.md`, and contributing pointer; this guide is not copied into consumer repositories.
The guard never checks out or executes pull-request code.
A valid report is a consistent author declaration, not cryptographic proof of execution.

## The platform judges the same rules (ADR-871)

agent.dfx.swiss approves a pull request with the check run `agent/approval` ([ADR-871](platform/adr/871-agent-dfx-swiss-the-only-approval-authority.md)).
For a repository its approval policy names in `a38.inline` (since 2026-12-18 `DFXswiss/agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and one private repository, since 2026-12-24 also `wdk-protocol-fiat-dfx`, `agent-core` and another private repository), the platform makes this guard's assessment itself, read only, and `agent/approval` turns green only when it passes.
Since 2026-12-26 the policy also names `21gifts/app` and `21gifts/api` there.
It judges against the tip of the base branch now, not the base GitHub recorded when the head was pushed, so a policy error already repaired on the base branch does not block; a local CI report may name either of the two bases for the platform, but the guard accepts only the recorded one, so while both judge, name the recorded base.
When the base branch adds or removes a workflow job its `a38.json` classifies after the branch point, the head fails until it takes the base branch in; this is a known limit that waits for the owner's decision (ADR-871 addendum), not a new reason to merge the base.
Until the repository is also in `a38.guard_removed`, the guard's status `A38 / report (<base>)` stays required as well: both judge, and a disagreement shows as a red `agent/approval`.

**`DFXswiss/app`, `front-api`, `wallet-api`, `packages`, `docs` and one private repository are in `a38.guard_removed`** since the owner retired their guard on 2026-12-18 ([ADR-871](platform/adr/871-agent-dfx-swiss-the-only-approval-authority.md), addendum of 2026-12-18): what the next paragraph says of `DFXswiss/agent` holds there as well.
Their `.github/pr-guard.json` sets `workflow_approval.enabled` false (or names none): the platform's gate approves their held fork runs after the review rule, and only in a repository whose guard is removed, so it never becomes a second approver beside a guard that still runs.

**`DFXswiss/wdk-protocol-fiat-dfx`, `agent-core` and one private repository are in `a38.guard_removed`** since their guard workflows were retired ([ADR-871](platform/adr/871-agent-dfx-swiss-the-only-approval-authority.md), addendum of 2026-12-24): what the next paragraph says of `DFXswiss/agent` holds there as well.
The pull requests that retire their guard also set `workflow_approval.enabled` and `lifecycle.auto_ready` false in their `.github/pr-guard.json`, as for the six repositories above.

**`21gifts/app` and `21gifts/api` are in `a38.guard_removed`** since 2026-12-26 ([ADR-871](platform/adr/871-agent-dfx-swiss-the-only-approval-authority.md), addendum of 2026-12-26).
Their guard workflow is still there, but its runs end before the first job, so its status never comes; the next paragraph holds there as well.

**`DFXswiss/agent` itself is in `a38.guard_removed`** (ADR-871 section 7, phase 3): it runs neither `a38-guard.yml` nor `a38-pr-event.yml` any more, and no guard status is required there.
The platform's own assessment is the A38 judgment of its pull requests, and a report may name the tip of the base branch or the recorded base.
This guard posts no status there, moves no pull request between Draft and Ready and writes no comment; Draft and Ready are the author's ([pull request lifecycle](pull-request-lifecycle.md), without auto-ready), and auto-merge (ADR-695) takes the platform's `agent/approval` from its App (`check_app_id` of the approval policy) where it took the guard's status.
Until the gate has posted `agent/approval` on that repository's pull requests into `develop` (not yet on 2026-12-12), nothing judges these rules there: the person who merges checks the review comments valid for the head and its light checks by hand, and auto-merge waits (ADR-871, phase-3 addendum).
The composite action `.github/actions/a38-guard`, the examples and this guide stay unchanged for the repositories that still run the guard.
A repository whose guard and gate `ci-after-review-1.yml` are retired gets its light checks from the platform's CI controller once its `.github/pr-guard.json` names `lifecycle.light_workflows` ([Optional continuous readiness](#optional-continuous-readiness); [ADR-902](platform/adr/902-no-ci-before-review-1.md), addendum of 2026-12-18).

## Installation

The adopting repository's file checklist (manifest, `pr-guard.json`, `docs/ci-runner-budget.md`, `docs/ci-workflows.md`, contributing pointer, and what not to copy) is in [Adopting A38 in a repository](a38.md#adopting-a38-in-a-repository).
This section is only the guard workflow.

Install the [example workflow](../examples/a38-guard.yml) on the target repository's default branch.
Replace `USES_REF_PIN_ME` with a reviewed, published **full commit SHA** of this repository.
The example is not deployable until that placeholder is replaced.
Keep the guard's executable action pinned even when approving policy migrations.
This revision requires two review comments before Ready.
One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch.
A missing file, a missing key, or an empty list keeps two reviews required.
An entry that exists only on the pull request head does not count.
An adopter that still pins an older SHA keeps that older Ready rule until the pin moves to this revision.
From this revision on, the input `attribution_patterns` is required as well: set the Actions variable described in [Attribution patterns](#attribution-patterns) before the pin moves.

### Installation without pull_request_target

Install the [event signal](../examples/a38-pr-event.yml) next to the guard workflow.
GitHub restricts `pull_request_target` on public repositories by default, and an Actions policy that allows it again allows it for every workflow of the repository, each with a write token in pull-request context.
The guard therefore never uses it: the event signal runs on `pull_request` with `permissions: {}`, checks out nothing and runs no pull-request code, and the guard workflow lists its name `a38 pr event` under `workflow_run`, next to the light workflows the repository's gate dispatches after Review 1.
Adapt the event signal's release branch pairs to the repository's release path (trigger,
job condition and first step alike).
The guard then runs from the trusted default branch with its write token, resolves the open pull request of the run's head through the API (`workflow_run.pull_requests` is not trusted) and reads every fact live.
An installation that still names `pull_request_target` moves both files in one reviewed change; the pinned action needs no new revision for it, because the guard revision 3528240c62d72e8f50f8ec5ddda0c4d213f0f04a and every later one already resolves a run's open pull request by its head repository and branch and by its head SHA (`_reconcile_workflow_run`);
an older pin must move at least to that revision first.
If a person re-runs the event signal by hand, the guard may name it in its informational comment about manually started CI.

**No CI before Review 1** ([ADR-902](platform/adr/902-no-ci-before-review-1.md), the owner's rule for every repository of the organization): on a pull request no run that takes a runner starts before a Review 1 comment names its current head, the guard's and the signal's included.
A task of agent.dfx.swiss in the working mode `coordinator` is no exception ([ADR-1478](platform/adr/1478-coordinator-light-checks-on-push.md) as amended on 2026-12-24).
The examples follow it, and an adopter installs them so:

- **The signal only for the release pull requests.** [examples/a38-pr-event.yml](../examples/a38-pr-event.yml) triggers only on pull requests into the release bases (`staging`, `main`) and its job runs only for a release pull request from the repository's own branch (`develop` -> `staging`, `staging` -> `main`);
  every other pull request gets no run or a skipped job, which takes no runner, and its first step fails a case variant of these branches (such as `Develop`) in bash before anything else.
  Adapt the branch pairs to the repository's release path (for example `develop` -> `main` only), in the trigger, the job condition and the first step alike.
- **The guard job only for marker comments and the runs after Review 1.**
  In [examples/a38-guard.yml](../examples/a38-guard.yml) the job runs on a comment only when it carries `<!-- A38-REVIEW:v1 -->` or `<!-- DFX-LOCAL-CI:v1 -->` and its poster is no bot (`user.type` is not `Bot`) with the author association `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR`,
  or is an allowlisted platform App (the guard counts reviews by user ID); on `workflow_run` only for a successful run of event `pull_request` whose head is `develop` or `staging` of this repository (a release pull request's; a completed `pull_request` run of a fork or of any other head starts no guard job;
  GitHub compares `head_branch` without case, so branch names must not be a case variant of the long-lived branches) or for a completed run of event `workflow_dispatch` (the light checks the repository's gate dispatched after Review 1), never for a cancelled or skipped run or a push run (a light run that a new commit or the close of its pull request cancelled starts no guard job);
  the schedule and a manual run stay.
  A light run dispatched in the race between the gate's check and its dispatch, whose head moved, fails in its first step.
  The failed run of that race is no cancelled run: it completes as `failure`, so the guard's `workflow_run` branch starts one guard job for it (a standard runner, at most 4 minutes, the guard's timeout for a pull request's run), which reads the pull request and builds or tests nothing; that job is part of the accepted cost of the race.
  List the repository's light workflows next to `a38 pr event` under `workflow_run` (the comment in the example says where), never a heavy suite and never the guard itself.
  Every other event gets a skipped job in an idle group of its own.
  A pull request from a case variant of a release branch of this repository (such as `Develop` into `staging`) passes the job conditions of `a38 pr event` and the light workflows, which GitHub compares without case, but their first steps compare in bash, with case, and fail before anything else, and `release source branch` fails it in its first step as well;
  the guard's `workflow_run` branch takes a `pull_request` run only when it ended `success`, so such a head costs only the seconds of the failing first steps and starts no guard job.
  A failed `pull_request` run of a real release pull request reaches the guard through its schedule instead.
- **The light checks behind a gate.**
  The repository's light workflows lose their ordinary `pull_request` trigger and get `workflow_dispatch` (inputs `pr`, `head`), `push` to the long-lived branches and `pull_request` only for the release pull requests, with the job condition of ADR-902 (a dispatch whose `inputs.head` is not `github.sha` runs and fails in its first step, without checkout, since a skipped job would count as passed);
  a gate workflow on `issue_comment` dispatches them once a Review 1 comment of the current head exists (a draft only with the label `ci`), and a canceller per light workflow on `push` of a feature branch and on a closed pull request shares its group with a skipped job.
  `DFXswiss/agent`'s `.github/workflows/ci-after-review-1.yml` is the reference of the gate.
  `DFXswiss/agent` itself goes one step further ([ADR-957](platform/adr/957-fewer-ci-runs-per-head.md)): its light workflows have no `pull_request` trigger at all, since a release pull request takes the results of the push run of its head's commit, and one canceller, `.github/workflows/ci-cancel.yml`, runs once per push with one job per target in that target's group,
  each job only calling `.github/workflows/ci-cancel-nothing.yml`, whose one job is skipped; the example keeps the release `pull_request` trigger of the light workflows.
  The label `ci` is set only once Review 1 of the head ended without a defect, right before its comment, and never earlier ([the order of the runs](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md)).
  On a draft, a person sets the label `ci` first, then the Review 1 comment is posted.
  If the label comes after the comment, GitHub starts nothing by itself: the platform starts the gate once per pull request and head - when it adds `ci` itself, and through its CI controller when it finds `ci` on a draft whose current head has a Review 1 comment the A38 guard counts, whoever set the label (ADR-1145).
  The Review 1 comment is never posted again for this: the platform refuses a second review comment of the same kind for the same head with the same result (`review_duplicate`, ADR-1145).
  Before a defect-free Review 1 comment names the current head, only a person sets the label `ci`: the platform refuses every operation of an agent, task, subagent or bot that would add `ci` (any case, with surrounding whitespace) to a pull request before then, and to an issue at all (`label_forbidden`, ADR-983); removing `ci` is always allowed.
  The one exception is the platform's own Review 1: when it posts a defect-free Review 1 comment the A38 guard counts on a draft without `ci`, it sets `ci` right before the comment, so the gate finds the label (ADR-1145).
  So an agent sets `ci` on a draft only after that comment, and the platform then dispatches the gate for the head (ADR-1145).
  Before each dispatch the gate reads the light workflow's file at the head SHA and dispatches only a file that declares the input `head`, with `head` and, where declared, `pr`: its first step then checks the head, and its run is in the group a newer commit's canceller joins.
  Any other file - one without inputs (a branch created before this rule carries the old light workflows, which would run without head check, and no newer commit of that branch cancels them), one without `workflow_dispatch`, or a missing one - is skipped with the notice "take develop once; the new head needs its own dispatch".
  There is no dispatch without inputs and no second try: any dispatch or read error fails the gate.
  The `pull_request` runs of such a branch's pull request use the workflow files of the merge commit GitHub computed for it, which can still hold the old ones for a while after this rule reached the default branch, so an event of that pull request can start the old workflows until GitHub recomputes the merge commit; take the default branch in once (Old branches, below).
  A commit message with `[skip ci]`, `[ci skip]`, `[no ci]`, `[skip actions]` or `[actions skip]`, or with the trailer `skip-checks: true` or `skip-checks:true`, starts no `push` and no `pull_request` workflow for that commit (a dispatch and the gate are not skipped):
  in a push it skips that push's cancellers, so the runs of the older commit go on, and in the head commit of a pull request it also skips the pull request's `pull_request` runs, the canceller of its close included, so closing such a pull request cancels nothing.
  Such markers must not be used on a branch of this repository.
- **The pin.**
  The composite action needs no new revision for this: the guard resolves the open pull request of a completed run by its head repository, branch and SHA, not by `workflow_run.pull_requests`, so a dispatched light run reaches it as well.
  Keep the reviewed pin; it must be at least 3528240c62d72e8f50f8ec5ddda0c4d213f0f04a.
  Without the signal on ordinary pull requests the guard learns of their pushes, edits and Ready from the review comments, the completed light runs the gate dispatched after Review 1 and its schedule (twice an hour).
- **Fork pull requests.**
  A pull request from a fork gets no CI from the gate: a dispatch runs only branches of this repository, and the fork's head is never pushed to a branch of this repository and dispatched there, because that would run the fork's workflow files with this repository's secrets.
  A person takes the change into a branch of this repository by a new commit only after a review confirmed that no change of `.github/`, a workflow or a script is taken over unreviewed; that branch's pull request then follows the gate like every other.
- **Old branches.**
  A branch created before this rule carries the old workflow files until it takes the default branch.
  The `pull_request` runs of its pull request (without a merge conflict; with one, GitHub starts no `pull_request` run at all) use the workflow files of the merge commit GitHub computed for the pull request, not those of the tip of the default branch.
  That merge commit can still hold the old workflow files for a while after this rule reached the default branch, so an event of such a pull request can start the old workflows on a runner, without the gate, until GitHub recomputes the merge commit (a new push to the branch, or the default branch taken in).
  Once the merge commit carries the default branch's new files, an event of such a pull request starts none of them, and its pull request starts no run of its required light check until the branch takes the default branch and gets a Review 1 comment for the new head.
  Check runs belong to the commit, not to the pull request: only a run dispatched by the gate or started by a person for that head counts.
  The cancellers of its close run as well, from the merge commit, once it carries the new files.
  Only a push to such a branch fires no canceller, since a push runs the workflow files of the pushed commit, which has none.
  Remedy: take the default branch in once - merge it into the branch - so its next head and the merge commit GitHub computes for it follow this rule, and post a Review 1 comment for that head; nobody dispatches the branch's old light workflows by hand, which run without the head check.
  Such a branch carries no cancellers until the default branch is merged into it once, so until then a newer commit pushed to it cancels no run a person started by hand on it;
  the close of its pull request does cancel such a run, since the cancellers of the close run from the merge commit and join the same group, unless the pull request has a merge conflict or its merge commit still holds the old workflow files.
  The gate dispatches nothing for such a branch.
- **Comments.**
  The gate's job runs only for a Review 1 comment of an `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` who is no bot (`user.type` is not `Bot`), whose write access the gate then checks, or of an allowlisted platform App, and the guard's job for A38 review and local-report comments (`<!-- A38-REVIEW:v1 -->`, `<!-- DFX-LOCAL-CI:v1 -->`) of the same posters,
  whose reviews the guard counts by user ID; both are part of the review process - they read the comment and the pull request through the API, check out no code of it and build or test nothing - and are no CI of the change.
  The JSON of a Review 1 comment must be compact, as the review tools write it (`"defects":0`, no space): a spaced form (`"defects": 0`) does not start the gate, whose job condition looks for the compact text, while the CI controller, which uses the guard's parser, accepts it; the CI controller then starts the gate for that head, whose dispatch reads the comment with the guard's parser (ADR-1145).
  Organization members with a private membership appear as `CONTRIBUTOR`, so the gate's and the guard's comment condition accept the author associations `OWNER`, `MEMBER`, `COLLABORATOR` and `CONTRIBUTOR` only for a comment whose `user.type` is not `Bot`;
  before it dispatches, the gate checks the poster's permission (`GET /repos/{repo}/collaborators/{login}/permission`: its field `permission` is `write`, `maintain` or `admin`, so a custom role with write access counts), else it logs a notice and stops; the guard counts reviews by user ID itself.
  A bot or App account has an author association too: GitHub gives it `CONTRIBUTOR` once one of its commits is on the default branch, so `github-actions[bot]`, `renovate[bot]` or `dependabot[bot]` can comment as `CONTRIBUTOR`, and the association of a comment whose `user.type` is `Bot` therefore never counts.
  Such a comment counts only when its login is on the explicit allowlist `dfx-agent[bot]`, the App that opens the platform's pull requests and posts their Review 1 comments (the platform App's only current login: a login on the allowlist that no account holds could later be registered by anyone), and the gate skips the permission check for it, since the App is no collaborator;
  any other bot is refused.
  The CI controller uses the guard's count, which compares numeric user IDs, so it accepts the bot author's own comment.

The [composite action](../.github/actions/a38-guard/action.yml) uses pinned setup-python and PyYAML 6.0.2, and imports only the trusted action's sources through `github.action_path/../../../src`.
Both Python steps run from the trusted action directory with safe-path mode (`python -P`), and replace inherited `PYTHONPATH` with the trusted source path, preventing consumer modules from shadowing the guard or its installer.
It does not install dependencies or run scripts from the consumer checkout.
Install the package's declared dependencies for standalone use; there is no fallback YAML parser.

The guard's comment and JSON expose three different immutable links:

- `standard_url` is `DFXswiss/agent` `docs/a38.md` at the exact trusted guard runtime SHA.
- `guard_docs_url` is this guide at that same runtime SHA.
- `policy_url` is the consumer `.github/a38.json` at the active base SHA or exact approved head SHA, including the head repository for an approved fork migration.

`policy_url` is derived assessment output only.
It is not an `a38/v1` manifest input or schema field.
The fixed `documentation: docs/a38.md` token identifies the central standard and does not assert that the consumer has that file.
Central documentation links never use the consumer head, consumer base, active policy revision, or a moving branch.

For the composite action, `A38_RUNTIME_REVISION` is overwritten from `${{ github.action_ref }}` on the guard step.
Composite context values must be passed through `env`, as documented by [GitHub's contexts reference](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts).
The value must be a lowercase 40- or 64-hex commit SHA; a branch or moving tag fails clearly.
`github.sha` is not suitable because it identifies consumer workflow context.

Standalone execution accepts the same explicit trusted `A38_RUNTIME_REVISION`.
Without it, source-checkout fallback is allowed only when the loaded module is exactly `<root>/src/agent_cli/a38_guard.py`, `<root>/.git` belongs to that root, Git reports the same top-level using explicit `--git-dir` and `--work-tree`, and `HEAD` is lowercase 40- or 64-hex.
The lookup is anchored to the module source root, removes inherited `GIT_*` variables, and never discovers from the current directory or an enclosing consumer checkout.
A non-Git packaged install requires the explicit trusted revision; it never guesses `develop` or another moving ref.
Closed PRs, ignored events, and empty all-open scans remain successful no-ops and do not need provenance resolution.

The token requires contents write, pull requests write, issues write and statuses write.
Listing workflow runs for the informational `PR-GUARD:CI-MANUAL:v1` comment needs Actions read (`actions: read`).
Approving held fork workflow runs and pending environment deployments needs Actions write (`actions: write`).
`markPullRequestReadyForReview` needs `contents: write` on `GITHUB_TOKEN` or it returns HTTP 200 with `isDraft` unchanged (`Resource not accessible by integration`).
Publishing the guard comment on a pull request needs `pull-requests: write` for `GITHUB_TOKEN`; `issues: write` alone is not enough and yields 403.
Policy migrations also require permission to read collaborators' effective repository permissions.
If that API is unavailable, the migration fails closed.
Use a dedicated GitHub App or service account with the necessary repository access for external operation.
Tokens are taken from `GH_TOKEN` or `GITHUB_TOKEN` and never printed.
Optional input `actor_app_slug` sets `A38_ACTOR_APP_SLUG` and names the GitHub App whose installation token is passed as `token`.
Empty or unset keeps the previous resolver: `GET /user` first, and the official Actions bot only when that call returns 401, 403 or 404 and `GITHUB_ACTIONS` is `true`.
An adopter passing a user token with no slug gets that user.
When it is set, the acting identity comes from that app slug: `GET /user` supplies a normal user or PAT, and on 401, 403, or 404 the guard resolves `<slug>[bot]` and accepts it only when the record is HTTP 200, the id is an integer, the login matches exactly, and `type` is `Bot`.
That lookup is not limited to GitHub Actions, so the same variable works on a trusted external host.
An adopter repository with high pull-request traffic can use this dedicated app token so the guard draws on the app's own REST rate-limit pool.
`GET /user` answers 403 for an App installation token and for the Actions `GITHUB_TOKEN`, because both are installation tokens.
The author id echoed by the guard's own first comment write is a first-write fail-fast, not proof that the token belongs to the configured app.
It catches a slug that does not match the token's app on first contact and fails closed when it does.
It is not a guarantee: no single write happens on every run, so a run that only updates or leaves a comment unchanged never reaches it, and a PATCH response echoes the comment's original author, not the account that performed the edit, so the same check on an update path would detect nothing.
Only comments owned by that one numeric acting user may be updated.
Editing a comment does not transfer its authorship, so on the first run after an adopter switches tokens the guard posts a new comment instead of editing the comment authored by the previous identity, once per open pull request.
A slug that does not name the app whose installation token is passed leaves the guard acting under an identity that is not its own, so it does not recognise its own comments, posts a new one on every run, and those writes start further runs.
Therefore the token and the slug must come from the same app-token step, as the example shows.
Pass `token` and `actor_app_slug` from the same `actions/create-github-app-token` step, using its `token` output and its `app-slug` output, so the token and the slug cannot drift apart:

```yaml
- id: app-token
  uses: actions/create-github-app-token@v3
  with:
    client-id: ${{ vars.APP_CLIENT_ID }}
    private-key: ${{ secrets.APP_PRIVATE_KEY }}
- uses: DFXswiss/agent/.github/actions/a38-guard@USES_REF_PIN_ME
  with:
    token: ${{ steps.app-token.outputs.token }}
    actor_app_slug: ${{ steps.app-token.outputs.app-slug }}
```

Actions must actually be available for event-driven operation.
When Actions are blocked or unavailable, run the same reconciler on a trusted external host:

```sh
agent pr-guard --repo OWNER/NAME --all-open --dry-run
agent pr-guard --repo OWNER/NAME --all-open
```

Schedule that command externally when Actions are unavailable; no daemon is installed.
The example workflow also reconciles all open PRs at minutes 17 and 47 of every hour and uses workflow-level concurrency groups (one `pr` group per pull request, keyed by its number, and for a completed run that names no pull request a fallback group keyed by its head repository and branch, each with at most one waiting run,
versus one `sweep` group) so PR events cannot starve all-open reconciliation.
A run with nothing to do gets an `idle` group of its own, so it never replaces a waiting run, and its job is skipped (No CI before Review 1, above).
Such runs are: every comment that carries neither the review marker `<!-- A38-REVIEW:v1 -->` nor the local-report marker `<!-- DFX-LOCAL-CI:v1 -->`, the guard's own marker comments included;
every comment with one of these markers whose poster is a bot other than the allowlisted platform App `dfx-agent[bot]` (`user.type` Bot), whatever its author association, or a person whose author association is not `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` - a comment of that App is kept, since a pull request it opened gets its Review 1 from it, and the guard counts reviews by user ID;
every cancelled or skipped run; every `pull_request` run that did not end `success` (a failed release run reaches the guard through its schedule); and every completed run that is neither a release pull request's nor a dispatched light run's. Its manual dispatch accepts either a PR number or `all_open=true`.
GitHub Actions does not guarantee delivery of every pending concurrency event, so scheduled reconciliation recovers missed events, base changes and permission changes.
Immutable SHA-addressed contents, trees and blobs, and a commit read by SHA when the answer is that commit, are cached within the API client, up to 256 entries; comments, reviews, permissions and PR snapshots are never cached.

## Attribution patterns

The guard fails a pull request whose title, body or commits carry AI tool attribution: a `Co-Authored-By` trailer whose display name names a configured tool or whose address is a configured noreply address, a session header, a `generated with …` banner that names a tool, or a commit author, committer or login that names a tool or uses a configured noreply address.
The guard action ships no tool names.
The adopter supplies them through the action input `attribution_patterns`, which the [example workflow](../examples/a38-guard.yml) binds to the Actions variable `A38_ATTRIBUTION_PATTERNS`:

```yaml
attribution_patterns: ${{ vars.A38_ATTRIBUTION_PATTERNS }}
```

A repository or organization variable is maintained by administrators and is readable by the guard's `workflow_run`, `issue_comment` and scheduled runs on the default branch; one organization variable can serve every adopter in the organization.
The composite action passes the input to the guard as the environment variable `A38_ATTRIBUTION_PATTERNS`, and a standalone run (`agent pr-guard`) reads that same variable.

The value is one JSON object with exactly these keys (placeholder values):

```json
{
  "tool_tokens": ["tool-a", "tool-b"],
  "session_headers": ["Tool-A-Session"],
  "noreply_emails": ["noreply@tool-a.example"]
}
```

- Key: `tool_tokens`
  - Matched as: Whole words, ignoring case, in co-author display names, in `generated with …` banners and in commit author names, committer names and logins.
    Mailbox domains are not matched.
- Key: `session_headers`
  - Matched as: A line that starts with the header followed by `:`, ignoring case and leading blanks.
- Key: `noreply_emails`
  - Matched as: A co-author address or a commit author or committer email equal to the entry, ignoring case.

Every key is required and holds a non-empty list of at most 50 strings.
Each string has at most 100 characters and no whitespace.
A token starts and ends with a letter, digit or underscore.
A session header contains no `:`.
An address contains `@`.
Entries are literals, not regular expressions.
Unknown keys are rejected.

When the value is empty, missing or invalid, the guard never passes silently.
For every pull request it assesses, the attribution scan is replaced by a hard-fail reason: `AI attribution patterns are not configured: set the dfx pr guard input attribution_patterns`, or `AI attribution patterns are invalid: <detail>`.
That reason takes the same path as an attribution hit: `enforce` posts a failing status and Ready is never set, `observe` reports it as advisory, and the run exits 1.
The comment tells maintainers what to configure, and each run also prints one `::error` annotation.
Closed pull requests and excluded target branches are not scanned and stay unchanged.
An adopter that keeps an older pin is unaffected until the pin moves.

### The patterns of the approval gate

The approval gate of agent.dfx.swiss makes the guard's assessment itself for the repositories its policy names in `a38.inline` ([ADR-871](platform/adr/871-agent-dfx-swiss-the-only-approval-authority.md), addendum of 2026-12-19).
It does not depend on the Actions variable: its GitHub App holds no permission to read Actions variables.
Its patterns are derived from the reviewed list of AI vendor and model names that the platform keeps for its own texts (`src/agent_runner/github/vendor_names.py`, [ADR-657](platform/adr/657-no-vendor-or-model-names-in-github-texts.md)), in `src/agent_runner/github/attribution.py`:

- `tool_tokens`: every name of that list.
- `session_headers`: `<Name>-Session` for every name.
- `noreply_emails`: `noreply@<domain>` and `no-reply@<domain>` for every mail domain of that list.

The gate reads the repository's variable `A38_ATTRIBUTION_PATTERNS`, else the organization's, as a workflow's `vars.` would:

- Readable: its entries are added to these lists, key by key and without duplicates; a variable the guard refuses, or a union over the limits above, fails every assessment with the guard's reason.
- 404 on both: verified absent; the derived lists alone judge.
- 403 or 401 (the variable may exist and the gate cannot see it), or an answer without a value: unverifiable, and every assessment fails closed with the reason `the prior attribution policy is unverifiable: ...`.
- The one exception: a 403 of the organization's variable while the approval policy (`src/agent_runner/github/approval-policy.json`) carries `"a38": {"attribution": {"org_variable": "covered", "verified_digest": "<digest>"}}` and `<digest>` is the SHA-256 of the derived lists as they are now.
  Any change of the derived lists changes the digest and fails closed again until a person verifies again.
  A readable variable is always added, also with the entry.
- Any other failure of the read fails the judgment of the pull request, which withdraws an earlier success.

The evidence for that entry needs a central synchronization of `A38_ATTRIBUTION_PATTERNS` into the Agent DB by the hub, which does not exist yet; the gate's App also lacks the permission Variables read.
Every GitHub read outside the hub's central synchronizer is excluded (KONZEPT E-93), so until that synchronization exists no entry can be recorded, the shipped policy carries none, and a 403 of the organization's variable fails closed.

Every judgment reads the patterns anew; the gate keeps no version of them with a verdict, and the sweep reads no variable itself: it judges a head again when its head changed or after `REJUDGE_S`, as for every other fact.
A change of the patterns is therefore noticed at the next judgment an event starts for the pull request or after `REJUDGE_S` (plus at most one `SWEEP_S`).
The composite action and the example workflow are unchanged: an adopter's guard still takes its patterns from the input `attribution_patterns`, and the action ships no tool names.

### Company accounts need a human co-author

Optional `company_accounts` in the trusted `.github/pr-guard.json` on the default branch lists GitHub logins of company accounts (at most 64, ignoring case, no duplicates; an invalid list makes the file invalid like any other key).
A login may be the bot login of a GitHub App, `<slug>[bot]` (the company identity of a team organization on agent.dfx.swiss, [ADR-681](platform/adr/681-github-app-company-identity.md), [setup](github-app-company-identity.md)); `one_review_authors` never takes a bot login.
A pull-request commit whose GitHub author or committer login is listed must carry at least one `Co-Authored-By` trailer of a human: a trailer that the attribution patterns above do not flag, with a display name, and whose display name and GitHub noreply login (`<id>+<login>@users.noreply.github.com`) are not a listed company account.
A bot is never that human: a trailer whose display name or noreply login ends in `[bot]` (for example `<id>+<slug>[bot]@users.noreply.github.com`) does not count, listed or not.
A commit without one is a hard-fail reason `commit <sha7>: company account commit without a human co-author` and takes the path of an attribution hit.
A missing file, a missing key or an empty list checks nothing.
An entry that exists only on the pull request head does not count.
The trailer of the person who gave the instruction is allowed and, for these accounts, required; a trailer naming a tool or a model stays forbidden. agent.dfx.swiss writes that trailer only when the person has an own GitHub account; a company commit of a person without one is made without it (ADR-113 section 3) and fails here, on the pull request, until the person connects an own account.

## Trust and policy

The authoritative PR API supplies the target repository, exact head SHA, exact base SHA, target branch, actual boolean visibility and numeric author ID.
Immutable PR-head workflow trees and files, approved head policy, and proposed `.github/pr-guard.json` bytes are read through the base/target repository at the exact validated head SHA (Git object network).
Repository-scoped tokens cannot list private fork trees directly; `head_repo` remains provenance only and is never replaced by a merge ref or other mutable tip.
Base policy at the base SHA still comes from the target repository.
The merge base comes from the compare endpoint of the base/target repository for the exact base and head SHAs.
Missing repository identity or visibility fails closed.

### Target-branch scope (`.github/pr-guard.json`)

A38 applicability is **repository configuration**, except for the built-in exact-`main` skip when `main` is **not** the default branch.
The repository default branch is not itself a built-in enforce/exclude decision; it locates the file and decides that skip.
Optional [`.github/pr-guard.json`](../examples/pr-guard.json) on the trusted default-branch revision selects which PR **target** branches enforce A38:

```json
{
  "schema": "pr-guard/v1",
  "a38": {
    "enforce": ["integration"],
    "exclude": ["release"],
    "default": "enforce"
  }
}
```

- Field: `schema`
  - Meaning: Exactly `pr-guard/v1`.
- Field: `a38.enforce`
  - Meaning: Bounded array of exact target branch names that require A38.
- Field: `a38.exclude`
  - Meaning: Bounded array of exact target branch names that skip A38.
- Field: `a38.default`
  - Meaning: `enforce` or `exclude` for every target branch not listed above.
- Field: `public_ci_on_github`
  - Meaning: Optional boolean.
    `true`, together with an enabled `lifecycle` that names `required_workflows`, waives the author-report gate of a **public** target (reason `public repository`): its GitHub checks are the evidence and stay required, and Ready is never held through red CI.
    The review gate is unchanged, and the waiver never approves a deployment environment.
    A missing key, `false`, a lifecycle that is missing, disabled or names no required workflow, or a private target keeps the gate.
    Any other value fails closed.
    Only the trusted default-branch revision counts.
- Field: `one_review_authors`
  - Meaning: Optional.
    Two review comments are required.
    A missing file, a missing key, or an empty list keeps that requirement.
    Omitted, or `[]`, is that standard: Ready requires two review comments.
    A login in this array is the only exception, and only for the pull request opener: one review comment is then enough.
    Logins match case-insensitively and are stored lowercase.
    At most 64.
    Each is a GitHub login of 1–39 characters: letters, digits, and hyphens that are not leading, trailing, or doubled.
    Duplicates fail closed.
    The guard reads the list only from the trusted default-branch revision.
    An entry that exists only on the pull request head does not apply.

Rules enforced centrally by the Agent:

- Branch entries are exact, case-sensitive names (same 1–75 character limits as status contexts).
  There is no glob DSL.
- No duplicates within a list, and no overlap between `enforce` and `exclude`.
- Unknown JSON keys and duplicate JSON keys fail closed.
  The schema string must match exactly.
- The only built-in branch-name rule is exact `main` **when it is not the repository default branch**: that target is out of scope (nothing for A38 to check).
  When the default branch is `main`, `a38.enforce` / `a38.default` apply.
  Other names have no built-in meaning.
  The repository default branch is used to **locate** this file and to decide that `main` skip; it is never an implicit enforce by itself.
- Evaluation order: skip exact `main` only when it is not the default branch, else exact `enforce` match, else exact `exclude` match, else `a38.default`.
- When the entire file is missing on the trusted revision, legacy **enforce-all** applies for every in-scope target.
  Malformed configuration, HTTP 403, or any non-404 configuration API error fails closed and cannot exempt a PR.
  A contents error whose JSON message is exactly `Not Found` is that missing file, including when the text does not contain `HTTP 404` and including when a space sits around the colon.
  A longer message is not a missing file.
  A commit SHA that contains the hex digits 404 is not a missing file.
- The live PR's `base.repo.default_branch` metadata (never the head repository) is validated, resolved to an immutable commit via `GET /repos/{repo}/commits/{urlencoded_default_branch}` (lowercase 40- or 64-hex SHA), then the file is read from that revision in the **base** repository.
  Configuration from the PR head can never self-exempt.
  `one_review_authors` follows that same rule: two review comments are required unless the opener is already on the trusted default-branch list.
  A missing file, a missing key, or an empty list keeps two reviews required.
- Assessment JSON records `trusted_default_branch` and `config_revision` for audit.
  Closed PRs remain successful no-ops **before** any configuration lookup.

Excluded targets return `ok: true`, `status: not_applicable`, `closed: false`, with a reason from the configuration or the built-in exact-`main` rule.
The guard does not load A38 policy, author reports, migration approvals or provenance for those PRs, and does not publish comments.
It does delete a leftover approval comment: the separate `<!-- PR-GUARD:APPROVAL:v1 -->` comment, and a previous-guard comment that uses `<!-- PR-GUARD:A38:v1 -->` with the titles `Approval required` and `Freigabe nötig`.
It does not delete a `Draft instructions` comment.
It publishes only the stable `A38 / report (<target>)` success status with an explicit not-applicable description (to clear prior erroneous red statuses), deduplicated; that success is not a test-pass claim and does not touch another target context.
`--dry-run` writes nothing.
In-scope targets keep the full original report, policy and migration behaviour.

Edits to `.github/pr-guard.json` on an enforced PR (add, remove or change bytes versus the immutable base) are policy migrations: they need the same current-head maintainer approval as workflow or manifest changes.
A change counts only when the pull request itself makes it: the head differs from the base and from the merge base of base and head.
A file that only the base branch changed after the branch point does not need approval.
When GitHub reports no merge base, the guard compares with the base alone.
Even after approval, the proposed head configuration is **not** activated for the current PR; scope continues to come from the trusted default-branch revision until merge.
Base A38 mode, security rules and the pinned executable remain unchanged.

Before any publication and again immediately before a success status, the guard re-fetches the PR snapshot and the trusted configuration revision/content.
Changed target branch, default branch, config revision, config bytes, head, base, state, title or body reject the stale verdict and retry assessment.
Evidence or trusted-configuration races detected immediately before workflow approval or a lifecycle transition use the same bounded reassessment, but only while the side effects that follow publication (workflow and environment approvals, the CI authorization record, lifecycle records and transitions) have made no GitHub mutation yet.
The verdict status and report comments that the attempt published are published again by the retry, as for any publish race.
A race raised after a side effect approved a run or wrote a record fails closed without a retry, so no approval is lost from the report and no record is duplicated; the next event reassesses.
Event, explicit PR and all-open routes share this same central resolver.

### A38 manifest and workflows

By default, policy is `.github/a38.json` from the immutable **base SHA**.
Every workflow job at the head must be classified exactly once as required or explicitly excluded; classifications for absent jobs fail as well.
Matrix profiles must run every required variant.
The guard does not infer or execute matrix expressions.
Added, removed or changed workflow bytes require the explicit policy migration described below.
This includes `.github/workflows/a38-guard.yml`, also in an independently confirmed guard-docs change set (every path is a markdown file and/or exactly `.github/workflows/a38-guard.yml`): that waiver covers only the author report.
Unclassified jobs and invalid workflow YAML still fail.

Policy JSON uses the strict `a38/v1` schema.
Workflow YAML is safely loaded with duplicate-key detection, no aliases and bounded nesting.
Files are limited to 1 MiB and API responses to 16 MiB.
Unsupported YAML fails closed; use explicit mappings instead of aliases in adopted workflow files.
Missing or invalid policy is an error when the guard is installed or invoked, never a successful empty check.

## Approving a policy migration

A policy update must not authorize itself.
Another maintainer authorizes the proposed **head manifest as data** with a normal APPROVED GitHub review on the current head.
No special review text is required.
The review body is ignored.

On an open draft the guard always posts the welcome comment.
A workflow bytes change counts only when the pull request itself makes it: the head differs from the base and from the merge base of base and head.
When GitHub reports no merge base, the guard compares with the base alone.
When a workflow or policy change still needs this approval, it also posts a separate comment, `Approval required` / `Freigabe nötig`, marked `<!-- PR-GUARD:APPROVAL:v1 -->`.
That comment does not replace the welcome.
It stays while the approval is still required, including when the pull request is Ready.
When the approval is no longer required, the guard deletes the extra comment.
An excluded pull request deletes that comment and a previous comment that used the welcome marker with those same titles.
It does not delete a Draft instructions comment.

The review's GitHub `commit_id` must equal the current head.
The reviewer must differ from the PR author by numeric account ID and currently have write, maintain or admin permission on the target repository.
The permission response must confirm the same numeric identity.

Bot/app identities and non-collaborators are ineligible: their reviews neither authorize migrations nor invalidate ordinary reports.
A missing collaborator permission record (404) is ignored; authentication/authorization failures (401/403), other API errors and mismatched numeric identities remain errors.

For each reviewer, only reviews on the current head compete: the latest substantive submitted state among those reviews controls authorization.
A later review on an older commit does not replace a current-head approval or a current-head changes request.
Dismissed or superseded approvals on the current head do not count; ordinary comments and pending drafts do not change an approval.
A current-head changes request from an eligible maintainer blocks the migration exception.
A new head requires a new approval; a base-only move does not.

An authorized migration may introduce, remove or change workflows, and may also add, remove or change `.github/pr-guard.json`, but the complete current head inventory and author report still must satisfy the approved head policy.
Proposed pr-guard configuration is never used for scope until it is merged to the trusted default-branch revision.
The executable guard remains pinned and never runs head commands.
The **base policy's enforcement mode stays active** for this PR, even if the proposed mode is `observe`.
If no valid base policy exists, bootstrap requires a current-head approval under `enforce`; initial adoption cannot silently bypass reporting.

Publish the migration proposal draft first per the [pull request lifecycle](pull-request-lifecycle.md).
Measurement and verification against the still-active base policy may follow on that same signed commit; that run is proposal evidence, not Ready evidence.
Once a current-head approval exists, apply the canonical [evidence reuse after approval](a38.md#evidence-reuse-after-approval) rules.
An unchanged complete successful report can be revalidated and published with its original timestamps and results; approval alone does not require executing the tests again.
A complete new run is required when the reuse conditions are not met.
Always perform fresh local verification and the live join.
Bootstrap with a missing or invalid base policy likewise publishes the draft first under the lifecycle (full pre-push test gates are not a draft blocker), then requires a current-head approval and `enforce`; it must not invent a report or waive approval.

The bot identifies the active policy revision in its comment.
Download `.github/a38.json` from that exact revision before generating the report.
For ordinary PRs, this is the base; for approved migrations, it is the head.

## How fork GitHub Actions are meant to work

This is the intended sequence.
Ready for review is **not** a CI switch.
Labels such as `ci` / `ci:full` are repository-specific scope, not the A38 gate.

1. A pull request is opened (often from a fork, often as a draft).
2. GitHub may create `pull_request` workflow runs and **hold** them (`action_required`).
   That hold is not a test result and is not a red A38 report.
3. The author measures A38 on the current head and posts the report.
4. The **trusted** guard (pinned action, no PR checkout) validates that report.
5. The local report gate (an accepted report or an existing waiver) and the review rule that Ready uses, on an open enforce pull request, may **approve** those waiting **initial** `pull_request` runs of this pull request whose head SHA is the current head or the merge commit, whether or not the workflow path is listed in `workflow_approval.workflows`.
   Two review comments for this head are required.
   One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch.
   A missing file, a missing key, or an empty list keeps two reviews required.
   An entry that exists only on the pull request head does not count.
   A missing review record does not approve Ready.
6. The guard approves an initial held `pull_request` run of this pull request only when its head SHA is the current head or the merge commit.
   It never approves a run on a superseded commit of the branch, and it neither cancels nor reruns that run; the held-run drain removes it once it is older than one hour.
   It does not approve a run of a workflow while a newer run of that same path on any commit of the pull request is `queued`, `in_progress`, `waiting`, `requested`, or `pending`.
   Cancel remains forbidden.
   `workflow_approval.workflows` stays a required field when approval is enabled and does not choose which runs are approved.
7. Approval means GitHub may start those runs.
   It is not a green check.
   The jobs still have to finish.
8. A human merges.
   The merger does **not** click **Approve and run workflows**.
   While auto-merge of agent.dfx.swiss is on for the pull request ([ADR-695](platform/adr/695-auto-merge-per-task-and-pull-request.md)), the platform merges it instead, into an allowed base and only once the guard's status of the current head is `success` and every other condition of ADR-695 §3 holds;
   a person still merges the release pull requests into a production branch, pull requests from forks and every change of a protected path of ADR-695 §4, this guard included.

The guard does **not** approve on open, push, label, or Ready alone.
A review comment event also triggers this approval while a run is still held.
Missing, failed, observe-mode, excluded, closed, or same-repository PRs get no approval.
Changing the repository's fork-protection setting is not a fallback.

## Informational comment when a human starts workflows

When the latest run of a product workflow on the current head was started by a human User (re-run, `workflow_dispatch`, `repository_dispatch`, or a different triggering actor), the guard POSTs one informational EN/DE comment (`PR-GUARD:CI-MANUAL:v1`).
Bot or App retries do not count.
Visible sentences use `@login` when GitHub reports a User login, otherwise “an administrator” / “einem Administrator”.
That comment is one per current head and base; a later head or base POSTs a new comment and must not PATCH an older one.
It does not authorize auto-ready.
It is always-on for open in-scope PRs (no `pr-guard.json` flag; it does not require `workflow_approval.enabled`).
Assessment JSON includes `manual_workflows`.
`--dry-run` computes the comment without writing.
The guard's own workflow file `a38-guard.yml` is ignored.

## Optional fork workflow approval

A repository may opt in to bot-owned CI authorization in its trusted default-branch `.github/pr-guard.json`:

```json
"workflow_approval": {
  "enabled": true,
  "workflows": [".github/workflows/ci.yml", ".github/workflows/security.yml"]
}
```

This is an optional top-level object alongside `schema` and `a38`.
Omission disables the feature.
Both fields are required when present; `enabled` is a boolean, and `workflows` is a duplicate-free list of at most 64 exact workflow YAML paths (nonempty when enabled).
Globs and unknown fields fail closed.
The proposed PR-head config cannot activate approval.
`workflow_approval.workflows` stays a required field when approval is enabled and does not filter which runs are approved.
The token's `actions: write` permission belongs to the adopting repository, not to a global runner policy.

The bot approves an **initial** `pull_request` run waiting in `completed` / `action_required`, with `run_attempt: 1`, for this pull request on the fork repository and branch, regardless of `workflow_approval.workflows`, only when its head SHA is the current head or the merge commit (`pull.merge_commit_sha`).
An older copy on the same current head is approved when no newer run of that workflow is `queued`, `in_progress`, `waiting`, `requested`, or `pending`.
Cancel does not change `action_required`, and the guard does not cancel.
When an approval is recorded, the stored run_id for the path is the approved run, unless the newest run of that same path on the current head or the merge commit is strictly newer by (created_at, id) and is already completed with a conclusion other than action_required.
A hold that is not required, not allowlisted, and never started a job is ignored when choosing that newest run.
Then the stored run_id is that newest remaining run, which is the run auto-ready compares.
A newer queued, in-progress, or still action_required run is not stored in its place, even if an intermediate run of the path already succeeded. workflow_approvals and workflow:approve:<run-id> name the run that received POST /approve.
A newer run of the same path on any commit of the pull request that is `queued`, `in_progress`, `waiting`, `requested`, or `pending` leaves the held run for the next reconcile; approving it can cancel the newer one through `cancel-in-progress`.
A path that is not listed is still approved when it is an initial held `pull_request` run on the current head or the merge commit, and it is not cancelled.
`workflow_approval.workflows` stays required when approval is enabled and does not filter approval.
A run on a superseded commit of the pull request is never approved, never cancelled, and never rerun here; the held-run drain removes it once it is older than one hour.
Every CI-AUTH entry names a run whose head SHA is the current head or `pull.merge_commit_sha`, still one entry per workflow path.
Approval follows the local report gate (accepted report or an existing waiver) and the review rule that Ready uses, on an open enforce pull request.
Two review comments for this head are required.
One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch.
A missing file, a missing key, or an empty list keeps two reviews required.
An entry that exists only on the pull request head does not count.
A missing review record does not approve Ready.
Failed or incomplete local-report evidence, observe mode, excluded targets, closed PRs and same-repository PRs cannot trigger approval.
Existing migration authorization remains required for policy/workflow/config changes.

The branch-and-status listings for those in-flight states are deliberately limited to one page.
A full 100-run first page fails approval closed without reading page two; the `action_required` and head-SHA listings retain bounded pagination and make at most three inventory attempts, pausing one then two seconds, when a shifting inventory changes its count, repeats an ID, or reports a nonzero count with an empty first page.
A persistent empty first page still fails closed, including for a listing that otherwise permits a truncated prefix.

The fork workflow-approval path never calls a rerun, dispatch, merge, review-approval, environment-approval, `/cancel`, or `/force-cancel` endpoint.
Approval authorizes execution; it is not a test result or a Ready verdict.
Ready uses a narrower rule for a hold this reconcile does not approve.
While workflow approval is enabled, a hold that is not required, not allowlisted, and never started a job does not block Ready and does not hide an older same-head result of that workflow.
A hold that this reconcile approves is queued, and Ready waits until that run finishes when its SHA is the current head or the merge commit.
An older commit of the branch is not part of the Ready inventory.
A run whose head repository is not this pull request's head repository is not either.
A merge-commit run that does not name a head repository fails closed.
When this pull request does not name its fork, a merge-commit run that names a repository is excluded.
Ready reads check runs and commit statuses for the current head and for the merge commit when that SHA differs.
A check that is not success on either SHA blocks.
A success on one SHA does not hide a non-success of the same name on the other.
The newest remaining run is judged by the existing rule: success is green, and failure, timeout, cancellation after a job started, and a run that is still going are not.
Required workflows, allowlisted workflows, and the same hold while approval is disabled still block.

The run's PR association must match this pull request.
On the current head the linked head and base SHAs must match.
The merge commit is accepted when the linked branch and fork repository match.
A foreign, ambiguous, or head/base-mismatched pull-request link is not approved and does not stop the other approvals.
For private forks whose API association array is empty, the fork branch must identify exactly one open PR, and the run must not predate the PR or a later recorded target/lifecycle change.
An empty association that does not identify exactly one open pull request, incomplete pagination, API errors or denied permissions fail closed.
Head/base, merge commit, trusted config, the qualifying author report and maintainer authorization are refreshed before every POST.
The review comments are re-read and the review rule that Ready uses is re-evaluated last, immediately before that POST and before `--dry-run` returns; a failure raises `review completion changed before workflow approval`.
GitHub provides no atomic compare-and-approve operation; these checks minimize, but cannot eliminate, a change racing the final API call.

Enable `actions: write` in the trusted guard workflow (or equivalent Actions write access on a dedicated App token).
The guard uses GitHub's [approve-workflow-run endpoint](https://docs.github.com/en/rest/actions/workflow-runs#approve-a-workflow-run-for-a-fork-pull-request), accepts only its documented `201` success, and never retries that POST.
Insufficient permissions remain an explicit failure; changing the repository's fork protection setting is not a fallback.
`--dry-run` previews candidates without any writes, including audit comments.
Assessment JSON includes `workflow_approvals`; completed authorization also records `workflow:approve:<run-id>` in `writes`.

The first successful approve of a current-head or merge-commit run in a guard invocation POSTs a new visible EN/DE comment (`PR-GUARD:CI-AUTH:v1`).
Every approved run is a current-head or merge-commit run, so each one is recorded.
Further successful approvals in that same invocation PATCH that comment.
A later invocation POSTs a new comment; it must not PATCH an older one (GitHub PATCH does not move the comment in the timeline).
Ready/Draft still POST a new `PR-GUARD:LIFECYCLE:v1` comment per transition.
Approve comments are posted even when lifecycle is disabled.
Auto-ready uses the latest bot-owned AUTH record (highest comment id) on the current head/base when the guard authorized held runs.
When no bot-owned AUTH row exists and required CI is already green (nothing was held), auto-ready still performs leave-draft (`isDraft=false`).
A present but mismatched bot-owned AUTH row still blocks.

### Result comment when authorized runs finish

A later reconcile reads the latest bot-owned `PR-GUARD:CI-AUTH:v1` comment for the current head and base.
When every recorded run is completed with a conclusion of success, failure, cancelled, skipped, timed_out, neutral, startup_failure, or stale, the guard POSTs a new `PR-GUARD:CI-RESULT:v1` comment.
The recorded id can already be that finished newer run, so the result comment can be posted in the same reconcile that approved an older held copy on the current head.
It does not PATCH the authorization comment.
All success: EN `The recorded CI runs finished successfully.` DE `Die dokumentierten CI-Läufe sind erfolgreich abgeschlossen.` Any other finished conclusion: EN `The recorded CI runs finished; not every run succeeded.` DE `Die dokumentierten CI-Läufe sind abgeschlossen; nicht jeder Lauf war erfolgreich.` Details JSON lists `run_id`, `workflow`, `status`, and `conclusion`.
A still-running run, `action_required`, or an unreadable run produces no result comment.
The next reconcile tries again.
The same head, base, and `(run_id, conclusion)` multiset does not post a second comment.
A new authorization comment waits until that new set finishes, then posts another result comment.
`--dry-run` does not post.
Assessment JSON includes `ci_results`.
This follow-up runs even when lifecycle is disabled, because the authorization comment already does.

The trusted default-branch workflow and config must be installed before optional fork workflow approval is active.
A head-only proposal does not grant itself permissions or authorize its own runs.
Scheduled reconciliation catches runs created after the author report event.
A review comment event also triggers that reconcile.
After authorization, inspect the actual independent GitHub checks through completion, including blocked `action_required` workflow runs that may be absent from the PR check rollup.

## Optional held workflow-run drain

A repository may opt in with `"held_run_drain": {"enabled": true}` in the
trusted default-branch `.github/pr-guard.json`; omission disables the pass.
It
runs only after the per-pull-request work in the repository-wide scheduled
sweep.
A candidate is a `pull_request` run with `run_attempt: 1` still in
`completed` / `action_required`, whose valid 40- or 64-character hexadecimal head SHA
is neither the current head nor the merge commit of an open pull request whose
head branch and fork match the run's, whose
`head_repository.full_name` is a nonempty name
different from the base repository, whose creation time is at least one hour
old, and which is not protected at scan time.
A held run on a superseded commit
of an open pull request is therefore an ordinary candidate once it is older than
one hour; approval never releases it.
The reported candidate count is
this full superseded set before the never-started proof, including candidates
that the examined bound leaves unchecked.
The scan-time check reads all open pulls before the held-run listing and stays
the conservative first filter over every open pull's current head SHA and merge
commit SHA.
The final protection check validates
the candidate fork and branch, then uses a head-filtered query for only the open
pulls on that fork and branch: those are the pulls whose approval could release
the run.
Each result is re-read in full and, when its detail still names that
fork and branch, protects the run only when its current head SHA or merge commit
SHA matches the candidate.
A matching open pull whose
merge commit is still being computed protects the run.
A detail naming another
head is ignored.
A candidate with an invalid fork or branch name is never
deleted, and neither is a run with an empty head branch.
In the scan-time
check, a null merge SHA in the list is resolved with one single-pull read,
protecting both the listed and re-read head SHAs.
An unreadable or malformed matching open-pull head SHA fails the pass
closed; a deleted fork simply has no branch to match.
The drain reads no pull
commit list.
At the 1000-run
listing cap, the pass processes that capped window; it may omit candidates, but
never weakens protection.

The examined window of at most 40 candidates advances each half-hour slot, so
candidates that cannot be deleted do not block the rest while jobs reads stay
bounded.
Each pass is capped at 250 API requests after the three configuration
reads, excluding the client's own GET retries, and the cap is enforced before
each request and each pagination page.
When the cap is reached the pass ends
with `aborted: "budget"`, keeps any deletions already made, and never deletes a
run whose fresh check did not complete.
The result reports `requests`.
After
all protection reads, the pass re-reads the run and its jobs a final time.
It deletes, or plans in a dry run, only when the run is
still held, unchanged in SHA and branch, still belongs to a fork, and still has
no jobs.
A run or jobs 404 is skipped; any other jobs failure aborts the pass.
It deletes or plans at most 20 runs per sweep.
A denied delete aborts the drain
pass without changing the guard's exit code.
A rate limit on a delete or any
drain read stops the whole sweep with top-level `status: "rate_limited"` and
exit 0, or exit 1 when an earlier pull request in the same sweep failed (see
the rate-limit section).
Once a run has been deleted, a later failure ends the pass with
`aborted: "error"` and an `error` message while retaining the deleted ids; a
failure before the first deletion still fails the pass.
Deleting a
never-started hold is a distinct write class, not an exception to the rule that
the guard never cancels: cancel cannot clear `action_required` on a run that is
already `completed`, so only deletion shrinks the held-run listing.
The pass
never approves, cancels, reruns or dispatches a workflow.

## Optional environment deployment approval

A repository may separately opt in to approval of deployments waiting on one
GitHub environment in its trusted default-branch `.github/pr-guard.json`:

```json
"environment_approval": {
  "enabled": true,
  "environment": "pr-ci",
  "workflows": [".github/workflows/pr.yml"]
}
```

This optional top-level object is a sibling of `workflow_approval`, not a
replacement.
Omission disables it.
All three fields are required when present;
`enabled` is a boolean, `environment` is a nonempty string of at most 255
characters, and `workflows` follows the same bounded, duplicate-free exact-path
rules as fork workflow approval (nonempty when enabled).
Unknown fields fail
closed.
Configuration proposed only on the pull-request head cannot activate
the feature.

After a fresh A38 `pass` under `enforce`, the guard selects the latest matching
`pull_request` run for each allowlisted workflow on the current head, reads its
`pending_deployments`, and approves only pending items whose environment name
exactly equals the configured name.
It sends `A38 enforce pass` as the approval
comment.
Runs without a matching pending deployment are unchanged.
This applies
to fork, organization-member, and same-repository pull requests; unlike fork
workflow approval, it does not skip a same-repository head.
It does not require
`action_required`, `run_attempt: 1`, or a particular run status because a later
job may wait on an environment while the run is `in_progress`.

The guard rechecks the pull, trusted configuration, A38 assessment, author
report, migration approval, latest workflow run, run identity, and pending
deployment list immediately before each write.
It calls GitHub's GET and POST
`/repos/{repo}/actions/runs/{run_id}/pending_deployments` endpoints and accepts
only HTTP 200 from the POST.
It still never dispatches or reruns workflows,
merges, or submits pull-request review approvals, and this feature never calls
the fork workflow-run `/approve` or `/cancel` endpoints.

The token must belong to a required reviewer of the configured environment
and have Actions write.
`GITHUB_TOKEN` acts as `github-actions[bot]` and
cannot approve unless that bot is explicitly listed as an environment
reviewer.
A successful approval uses the
existing visible `PR-GUARD:CI-AUTH:v1` EN/DE audit comment; the first approval in
one guard invocation posts a new comment and later approvals in that invocation
update it.
Assessment JSON includes `environment_approvals`, and each successful
write adds `environment:approve:<run-id>` to `writes`.
`--dry-run` reports
`planned` approvals without POSTs or audit comments.
When those runs later finish, the guard posts `PR-GUARD:CI-RESULT:v1` as documented under "Result comment when authorized runs finish"; it does not patch the authorization comment.


## Optional continuous readiness

The same trusted repository configuration can enable CI and conflict monitoring:

```json
"lifecycle": {
  "enabled": true,
  "auto_ready": true,
  "required_workflows": [".github/workflows/ci.yml"],
  "ignored_workflows": [".github/workflows/pr-guard.yml"],
  "required_checks": {".github/workflows/ci.yml": ["Test"]},
  "conditional_workflows": [
    {
      "workflow": ".github/workflows/security.yml",
      "base_branches": ["release"],
      "labels_any": ["full-ci"]
    }
  ]
}
```

All fields except `conditional_workflows`, `required_checks` and `light_workflows` are required when `lifecycle` is
present.
`light_workflows` (optional, 1 to 16 unique workflow paths, none of them ignored) is read by the platform's CI
controller only, never by this guard: in a repository without the gate `ci-after-review-1.yml` it names the light
workflows the controller dispatches itself after the defect-free Review 1 comment of the current head
([ADR-902](platform/adr/902-no-ci-before-review-1.md), addendum of 2026-12-18).
The guard's schema refused this key before that addendum, so a repository adds it only once the platform with it runs.
Omission disables lifecycle writes.
`auto_ready` requires enabled
workflow approval and a nonempty required-workflow list.
Authorization rows
for ignored or otherwise absent workflows are skipped; they must not block
Ready after the live inventory dropped them.
Workflow paths are
exact, bounded and unique across these lists.
A conditional workflow is required
when its target branch **or** any listed PR label matches; branches and labels
are exact, case-sensitive strings.
Its condition must not be empty.
This is
repository configuration, including which CI is expected for release PRs.
`required_checks` maps required or conditional workflow paths to exact job check
names (including expanded matrix names).
A reusable-workflow check
`{caller} / {called}` satisfies a listed caller name when it starts with that
name plus ` / `.
When several check runs match one listed name, each distinct
matched name in that suite must finish successfully (latest run per name), so a
successful sibling cannot hide a skipped nested job.
When that workflow is
required, each listed check must actually finish successfully in its latest
check suite.
Use this for workflows whose setup job can succeed while the test jobs skip;
an overall workflow success must not hide a missing or skipped required test.
The only exceptions are: the PR file inventory is independently README-only
(exactly `README.md` or a path that ends with `/README.md`, case-sensitive,
fail-closed) **or** independently markdown-only (every path ends with `.md`,
case-sensitive, same fail-closed inventory rules) **or** independently
confirmed guard-docs (every path is a markdown file and/or exactly
`.github/workflows/a38-guard.yml`, same fail-closed inventory rules);
**or** a verified author A38 report on this head has a passing job whose
name matches that required check (so a draft that skips GitHub E2E by design
stays Ready-eligible when local E2E already passed).
Then a completed
required check may conclude `success`, `skipped`, or `neutral`.
Independently
confirmed README-only, markdown-only, and guard-docs inventories also accept
a listed required check that is missing from the latest workflow suite
(including nested E2E on another suite).
A38 coverage applies only to a
matching completed check.
`cancelled`, failed, and pending required checks
still block.
The guard does not trust a report's `readme_only` /
`markdown_only` flags or `not_applicable` results without independently listing
the pull request files.
There is no guard-docs report flag; confirmation is
inventory-only.

For **every open Ready PR targeting an A38-enforced branch**, confirmed merge
conflicts, CI that is missing, queued, waiting, running, or failed, a
missing or invalid review completion, a missing second review comment
(reason `second review comment missing`; one review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch; a missing file, a missing key, or an empty list keeps two reviews required; an entry that exists only on the pull request head does not count), or second-run defects that block the
merge (`blocks_merge` true with `defects` >= 1), cause a
Draft transition.
While workflow approval is enabled, a hold that is not
required, not allowlisted, and never started a job does not block Ready and
does not hide an older same-head result of that workflow.
A hold that this
reconcile approves is queued, and Ready waits until that run finishes when its SHA is the current head or the merge commit.
An older commit of the branch is not part of that inventory.
A run whose head repository is not this pull request's head repository is not either.
A merge-commit run that does not name a head repository fails closed.
When this pull request does not name its fork, a merge-commit run that names a repository is excluded.
Ready reads check runs and commit statuses for the current head and for the merge commit when that SHA differs.
A check that is not success on either SHA blocks.
A success on one SHA does not hide a non-success of the same name on the other.
The
newest remaining run is judged by the existing rule: success is green, and failure, timeout,
cancellation after a job started, and a run that is still going are not.
Required workflows, allowlisted workflows, and the same hold while approval is
disabled still block.
A write collaborator holds Ready through
missing or red CI only: the PR author currently has `write`/`maintain`/`admin`
on the target, or the latest human `ready_for_review` timeline actor does.
Confirmed merge conflicts, a missing or invalid review completion, a missing
second review comment (reason `second review comment missing`; one review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch; a missing file, a missing key, or an empty list keeps two reviews required; an entry that exists only on the pull request head does not count), and
second-run defects that block the merge (`blocks_merge` true with `defects` >= 1,
reason `Review defects block the merge`) always
return Ready to Draft, including while that
write hold would otherwise apply.
That hold skips auto-draft for CI only; it
does not waive policy, workflow inventory, or migration failures, and it does
not skip auto-ready when A38 is already a fresh enforce `pass`.
Restore after
an auto-draft requires GitHub `mergeable` true, no conflicts, a valid
review completion, the second review comment is not missing unless this pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch (a missing file, a missing key, or an empty list keeps two reviews required, and an entry that exists only on the pull request head does not count), and no second-run
block (CI may still be red).
That restore does not require `auto_ready`.

A human draft hold ends automatic Ready.
The newest `convert_to_draft` timeline event by a GitHub `User` whose numeric id is not the guard's own, when it is newer than the newest `User` `ready_for_review` event, is a hold.
A non-`User` ready event does not release it.
The guard's own draft events never hold.
While the hold is active and the pull is draft, lifecycle leaves it in draft (`action: unchanged`, reason `draft held by <login>`) and posts one `Draft held` / `Entwurf bleibt` comment per head/base/hold.
On a Ready pull the hold returns it to draft.
The hold ends when a person marks Ready after it (a newer `User` `ready_for_review`) or when the first-run review record selected for the current head names that head exactly (not a markdown-only ancestor) and was created strictly after the hold event.
A timeline that cannot be read, or a timeline entry that is not an object or does not name an event, is `draft hold unavailable`: a draft stays draft, and a Ready mutation is blocked; a Ready pull is not forced to draft.
When the newest draft/ready timeline event is a `ready_for_review` while the pull is draft, the state is `draft hold pending`: the timeline has not caught up, so the guard stays in draft on that run without a new hold comment and blocks a Ready mutation.

Lifecycle Draft/Ready writes run only on A38-enforced targets; excluded
bases (for example a develop→main release PR) are left untouched.
Missing
required workflows are not an empty green result.
Only completed, successful required workflows satisfy CI.
Optional workflows
that intentionally skip are not counted as successful required tests.
Pending
or failed independent check runs and commit statuses also block Ready.
A
skipped check whose GitHub name still contains an unevaluated `${{`
expression is a matrix placeholder (the job-level `if:` never ran), not a
test result, and does not block — including when that placeholder is nested
under a reusable-workflow prefix that `required_checks` matches.
Optional
skipped or neutral jobs that are not listed in `required_checks` do not
block.
The newest workflow run supersedes historical results.
While workflow
approval is enabled, a hold that is not required, not allowlisted, and never
started a job does not block Ready and does not hide an older same-head result
of that workflow.
A hold that this reconcile approves is queued, and Ready
waits until that run finishes when its SHA is the current head or the merge
commit.
An older commit of the branch is not part of that inventory.
A run whose head repository is not this pull request's head repository is not either.
A
merge-commit run that does not name a head repository fails closed.
When this pull request does not name its fork, a merge-commit run that names a repository is excluded.
Ready
reads check runs and commit statuses for the current head and for the merge
commit when that SHA differs.
A check that is not success on either SHA blocks.
A success on one SHA does not hide a non-success of the same name on the other.
The newest remaining run is judged by the
existing rule:
success is green, and failure, timeout, cancellation after a job started, and
a run that is still going are not.
Required workflows, allowlisted workflows,
and the same hold while approval is disabled still block.
Both workflow
inventories and checks are inspected, including approval-blocked
runs absent from GitHub's rollup.

Ignore only repository control workflows that are not product CI, particularly
the guard itself: otherwise its in-progress check would always prevent Ready.
Required, conditional and ignored workflow paths cannot overlap.
Conditional
jobs skipped inside a successful workflow do not make that workflow fail.

Automatic Ready requires all required CI green, GitHub `mergeable: true`, and a
fresh enforced A38 pass.
When this bot authorized held runs, the latest
bot-owned AUTH record on the current head/base must still name those latest
runs.
When no bot-owned AUTH row exists and required CI is already green
(nothing was held), auto-ready still performs leave-draft (`isDraft=false`).
A present but mismatched bot-owned AUTH row still blocks.
For an open draft while `auto_ready` is on, an unknown merge status is re-read up to three times after pauses of two, four and six seconds before CI and review eligibility are evaluated; a still-unknown result neither invents a conflict nor permits Ready.
The final pre-transition read uses the same wait when it is unknown.
This feature changes readiness only; it creates no
review approvals and never bypasses review requirements, branch protection or
human merge.
Auto-merge of agent.dfx.swiss (ADR-695) is no bypass either: it merges by default (owner decision of 2026-12-14) every linked pull request no person set `off` (the opt-out), only on a head whose Review 1 and Review 2 are clean and whose A38 verdict is `success`, and never a release pull request or a protected path.
In a repository whose guard is removed (`a38.guard_removed`) the A38 verdict is the gate's check run `agent/approval`: one that is posted must be `success`, and a missing one holds nothing there, because the hub checks Review 1 and Review 2 itself.

The first successful approve of a current-head or merge-commit run in a guard invocation POSTs a new visible
EN/DE comment (`PR-GUARD:CI-AUTH:v1`).
Every approved run is a current-head or merge-commit run, so each one is recorded.
Further successful approvals in that
same invocation PATCH that comment.
A later invocation POSTs a new comment;
it must not PATCH an older one (GitHub PATCH does not move the comment in the
timeline).
Ready/Draft still POST a new `PR-GUARD:LIFECYCLE:v1` comment per
transition.
Each Ready/Draft transition names the blockers that actually apply
(never an "or" between CI and merge conflicts); the full reason list remains in
collapsed details.
A durable intent is written before the mutation and updated
after success; the next scan repairs the comment if that update was interrupted.
Unchanged readiness creates no duplicate comment.
Convert-to-draft that GitHub
accepts without GraphQL errors but leaves `isDraft` false is not API denial: the
planned record is closed as applied Ready, readiness stays unchanged, and the
EN/DE comment says the Draft conversion did not take effect.
Approve comments
are posted even when lifecycle is disabled.
When those runs later finish, the
guard posts `PR-GUARD:CI-RESULT:v1` as documented under "Result comment when
authorized runs finish"; it does not patch the authorization comment.
Auto-ready
uses the latest bot-owned AUTH record (highest comment id) on the current
head/base when that row exists.
Only the authenticated bot's numeric user ID can supply these records.
When no
such row exists and required CI is green, auto-ready still performs
leave-draft (`isDraft=false`).
A present but mismatched bot-owned AUTH
row still blocks.
`--dry-run` still writes no audit comments.

The adopting workflow owns runner routing, `contents: write` for
`markPullRequestReadyForReview`, `actions` and `checks` read access,
`pull-requests`/`issues`/`statuses` write access, and `actions: write` for initial
workflow approval.
The guard authorizes waiting initial fork runs **before**
it mutates Ready or Draft, so a failed convert-to-draft cannot skip approval.
Serialize event-driven single-PR runs and all-open sweeps in workflow-level
concurrency groups with `cancel-in-progress: false`, so waiting runs collapse
before any job exists: one `pr` group per pull request, keyed by its number - its
comments, a manual run for it and every completed run whose `workflow_run.pull_requests`
names it (GitHub names there the open pull requests whose head branch is the run's,
whatever the event, so a light run the gate dispatched after Review 1 joins this group
as well, ADR-902) - and, only for a completed run that names no pull request, a
fallback group keyed by its head repository and branch, which stay the same across its
heads; and one repository-wide `sweep` group, so
PR events cannot starve all-open reconciliation.
In each `pr` group one run works
and at most one waits: GitHub replaces the waiting run by the newest, which reads
the pull request's state when it starts, so a burst of CI completions and
comments costs at most two runs per group instead of one each.
A guard run in progress is never cancelled
(`cancel-in-progress: false` protects only the run in progress); a newer run of the group replaces the one that
waits, and the newest run decides.
A run with nothing to do gets an
`idle` group of its own, so it never replaces a waiting run, and its job is
skipped, which takes no runner: every comment without the review or local-report marker (human comments and the
guard's own comments alike), every marker comment of a poster the guard does not accept, a cancelled or skipped run, a
`pull_request` run that did not end `success`, and every completed run that is neither a release pull request's nor a
dispatched light run's; a push run never starts the guard.
The CLI-side own-comment check remains defense in depth.
The `sweep` group is `schedule` or `workflow_dispatch` with `all_open`.
Sweep jobs may use a 45-minute timeout; event-driven single-PR jobs use 4 minutes, so that one waiting run and one running run of the same pull request stay under ten minutes.
Run trusted
`--all-open` reconciliation on a repository-configured schedule (the example: at minutes 17 and 47 of every
hour).
GitHub may delay scheduled execution; this is not a real-time SLA.
Privileged runs must never check out PR code.
Bot readiness must not be wired to
automatic test retries; with `GITHUB_TOKEN`, the bot's own readiness/comment
events do not trigger new workflow runs.
Other token integrations must ensure
their Ready handlers do not repeat already-requested CI.

Head/base, configuration, evidence and CI are refreshed before promotion.
GitHub does not offer an atomic CI-and-readiness transaction; subsequent changes
are corrected by the next reconciliation.
A head/base change returned by the
Ready mutation immediately restores Draft.
If that restore does not change
`isDraft`, the scan fails explicitly.
After GraphQL reports success, the guard
re-reads the REST `draft` field and fails closed if it is missing, non-boolean,
or still the old value; GraphQL HTTP 200 with matching `isDraft` is not enough
to record the transition as applied.
API denial fails explicitly and is
not a successful transition.
Neither this code nor its configuration is active
until the trusted installation is deployed.

## Review completion

The author must have a review declaration inside the `<!-- A38-REVIEW:v1 -->` markers whose head is the current head, or a commit after the pull request base that the current head still contains when every file changed between that commit and the current head ends with `.md`, created after the commit that declaration names.
An edit does not count; post a new comment.
The comment Ready reads contains exactly one full run, and that run is `conformity-a` with `logic-a`.
`conformity-b` with `logic-b` is a later separate comment.
The guard ignores it when choosing the review comment, but it can complete the review rule that held fork CI approval and Ready require.
Ready requires this second comment.
One review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch.
A missing file, a missing key, or an empty list keeps two reviews required.
An entry that exists only on the pull request head does not count.
A newer second-run comment does not hide an older valid first-run comment.
Choosing that comment ignores the second run.
The newest well-formed second-run comment that covers this head still returns a ready pull request to draft when its JSON boolean `blocks_merge` is true and `defects` is an integer >= 1.
The reason is `Review defects block the merge`.
A write hold does not keep Ready.
A newer well-formed second-run comment with `blocks_merge` false clears that.
A comment that does not parse, whose declaration or human record is invalid (including a missing prompt or a missing record), whose visible sentence does not match `blocks_merge`, whose pass-run titles do not name one shared non-empty model, or whose `blocks_merge` is not that boolean paired with a counted `defects`,
does not clear an older blocking comment and does not itself return the pull request to draft.
The guard does not judge that model name and does not keep a list of names.
Two review comments are required before Ready.
Absence of a well-formed second-run comment fails Ready with `second review comment missing`.
A blocking second run fails with `Review defects block the merge` and does not also report the second comment as missing.
A comment that is not a well-formed second-run signal leaves the second comment missing under that standard and does not clear an older blocking comment.
One review is enough only when the pull request opener is listed in `one_review_authors` on the trusted default-branch `.github/pr-guard.json`.
A missing file, a missing key, an empty list, and an entry that exists only on the pull request head all keep the two-review standard.
Posted before the first run, it still does not replace the first-run comment.
If the only review comment is the second run, the result is `review completion comment missing`.
The comment Ready reads is the first run.
A pass run there that does not name one shared non-empty model in both titles is `review title model missing`.
An `n_a` run names no model.
A comment that contains both full runs is neither comment.
The reason is `review runs must be separate comments`.
A newer both-runs comment does not displace an older valid first-run comment.
The first-run comment comes first: a local CI report counts only when its run started after the oldest valid first-run comment that names exactly that head ([Full suite after Review 1](a38.md#full-suite-after-review-1)).
The guard refuses a report whose run started before that comment (`local CI run started before the defect-free Review 1 comment of this head`) or that has no such comment (`local CI report needs the defect-free Review 1 comment of this head before its run`).
The second-run comment comes after the first exists; it may be posted before or after the local CI report.
A new head invalidates the local CI report.
A review declaration stays valid when its head is the current head, or a commit after the pull request base that the current head still contains, every file changed between that commit and the current head ends with `.md`, and the comment was created after that named commit.
The base commit itself, an older commit, an unrelated head, a diverged head, and an ancestor with a non-markdown change after it do not stay valid.
If the guard cannot read that ancestry or the change list, the declaration does not count.
A compare file list that is missing, malformed, or 300 entries long (GitHub's cap without a truncation flag) fails closed; an empty readable list counts as no changed files.
A stale first-run declaration fails with `review head <a> is not the current head <b>`, naming both short heads.
An unreadable second-run ancestry fails Ready with `review ancestry unavailable` for every opener, including one listed in one_review_authors.
It is not `second review comment missing`.
A stale second run does not set or clear a signal.
If no second run covers the head, unreadable ancestry is reported first, then the stale reason naming both heads, and only then `second review comment missing`; a one-review opener does not fail for a stale second run alone.
A declared head that is not this pull request gives `review head does not match the pull request (review head <12>, current head <12>)`, naming both heads.
An older well-formed second run on this head remains the signal.
The rendered one-run sentence `Two reviews are required.` means Ready needs both review comments.
It does not mean this comment contains both runs.
A comment that still says `The second run may be omitted.` stays readable; the guard checks the lane pair, not that tail.
A second-run comment's titles are `Second review with <model>` / `Zweiter Review mit <model>`.
`<model>` is the label of the model the review session ran with (`Claude Fable 5.2`), and it is the model named on every pass lane of that run (`Provider: Anthropic`, `Model: Claude Fable 5.2`, `Model number: claude-fable-5-2`), the same text in both languages; agent.dfx.swiss checks them against the model it recorded for a subagent session of the task ([KONZEPT E-80](platform/KONZEPT.md#e-80)).
A review comment names no vendor or model of AI anywhere but in these model fields, and there only the model its review session ran with (the platform refuses anything else, ADR-657 as amended by [KONZEPT E-80](platform/KONZEPT.md#e-80)); an older comment that names a review session in that slot stays readable.
An `n_a` run names no model, and its title stays `Second review` / `Zweiter Review`.
With no defects the only sentence under each title is `No defects.` / `Keine Mängel.`, and `blocks_merge` is false with `defects` 0.
`Nothing in this review blocks the merge.` and `Nichts aus diesem Review blockiert den Merge.` are not that text, including inside the details.
Defects that do not block the merge use one sentence, `There are defects that do not block the merge.` / `Es gibt Mängel, die den Merge nicht blockieren.`, with `blocks_merge` false and `defects` an integer >= 1.
Where [ADR-1153](platform/adr/1153-a-merge-never-waives-review-2-or-its-fixes.md) applies, such defects still keep the pull request from merging: a merge needs a Review 2 of the merged head with `defects` 0; the sentence and `blocks_merge` keep their meaning for Draft and Ready only.
The exception for `develop` of `DFXswiss/agent` is named in [Review records](a38.md#review-records), "Ready and the merge".
Defects that must be fixed use one sentence, `There are defects that must be fixed.` / `Es gibt Mängel, die behoben werden müssen.`,
with `blocks_merge` true and `defects` an integer >= 1.
`blocks_merge` is a JSON boolean on schema `a38-review/v2` and only on the second run.
The string `"true"` is not that boolean.
`true` with `defects` 0 is rejected (`review blocking defects must be counted`).
A missing key on that schema is `review blocks_merge missing`.
While the switch `finding_classes` is on, as on agent.dfx.swiss, a schema `a38-review/v2` second run names the integer `merge_blockers`, equal to `defects`, in place of `blocks_merge`, and the sentence of defects that do not block the merge is no longer given.
Then read `blocks_merge` true as `merge_blockers` >= 1 and false as `merge_blockers` 0 ([Review completion](a38.md#review-completion), [ADR-2294](platform/adr/2294-three-classes-of-finding-and-the-merge-condition.md)).
The two sentences `There are defects.` and `They do not block the merge.`, and `Es gibt Mängel.` and `Sie blockieren den Merge nicht.`, are not this text.
A mixed pair is not a declaration.
The pass-count lines `Second review after N review passes.` and `Zweiter Review nach N Review-Durchläufen.` are not the second-run text.
Worked comments are in [examples/a38-review-comments.md](../examples/a38-review-comments.md).
Every other pass run uses `First review with <model>` / `Erster Review mit <model>`, with that same `<model>`.
An `n_a` run names no model, and its title stays `First review` / `Erster Review`.
A title that is absent or names a different model is also `review visible text missing`.
The ready lines `Ready after N review passes.` and `Bereit nach N Review-Durchläufen.` belong only to the first run.
A second-run comment using the ready lines is not a valid declaration.
A run that includes only one of its two lanes is invalid.
Other issue comments, before or after it, do not remove a valid first-run comment.
Guard comments are ignored.
Another author cannot satisfy it.
When several of the author's first-run declarations qualify, the guard uses the newest one by `created_at` that is valid for this head.
`updated_at` is ignored.
An older valid first-run declaration still counts when a newer one is malformed, when a newer comment is only the second run, or when a newer comment contains both runs.
Markdown-only `n_a` follows the same one-run rule.
Both runs in one comment are invalid there too.
A valid `n_a` second-run comment is ignored by the selector the same way.
Waivers still skip the local report only, never either review comment.
`passes` stays an integer `>= 1`.
Placeholders stay as they are.
Inside the comment details, before the machine block, the author records for each included lane the provider, the model, the model number, the prompt that started that lane, and that lane's final result, plus every finding that was raised and then not counted because it was judged not relevant.
The guard reads lines that start with these labels, after optional emphasis marks: `Head:`, `Runs:`, `Lane `<id>`:`, `Provider:`, `Model:`, `Model number:`, `Result:`, `Prompt:`, `Final result:`, and `Set aside:`.
The lane id is `conformity-a`, `logic-a`, `conformity-b`, or `logic-b`.
The `Lane` lines appear in the same order as `lanes` in the machine block, and each of those lines appears before `Final result:`.
Each pass lane's prompt is a fenced block after that lane's `Lane` line and before `Final result:`.
When `REVIEW.md` exists at the base revision, the prompt contains this sentence, and may continue with further sentences: `Read CONTRIBUTING.md and REVIEW.md at the base revision. Review this pull request against those files and against the linked issue. Do not change any files.` A shaped prompt without that sentence is invalid.
The guard reason is `review prompt must check CONTRIBUTING.md and REVIEW.md read-only`.
A short, missing, or placeholder prompt stays `review prompt missing`.
That reason is not the reminder reason.
The reminder reason applies only to a shaped prompt that lacks the sentence.
The sentence is not required when the base commit can be read and that commit has no `REVIEW.md`; the previous prompt-shape check applies.
A contents 404 is that case only when the base commit itself can be read.
If the commit or the repository cannot be read, the lookup fails closed with `review rules unavailable`.
The sentence is a reminder.
It is not proof that a model ran, and text after it does not remove the task.
The review reads `CONTRIBUTING.md` and `REVIEW.md` at the base revision, so a pull request that changes those files does not replace them for the rest of its diff.
If nothing was set aside, the line is `Set aside: none.`.
A sentence that does not start with `Set aside:` does not count, and `none` is allowed only as that value.
Wording after the colon, the order of the labeled lines inside one lane, the fence tag, and a further sentence after the required prompt sentence do not matter.
A missing label, a placeholder such as `not recorded`, or a line that contradicts the declaration or the pull request invalidates the comment.
The guard does not prove which model ran.
A new declaration uses schema `a38-review/v2`: the original carries the provider, model, model number, prompt, and set-aside text, and the human lines must match it.
Schema `a38-review/v1` stays readable as the machine JSON.
It does not store those lane facts, and the human lines are still required.
A new local report uses schema `dfx-local-ci/v2` and carries the base, the policy, the path count, the markdown claim, and the omission.
Schema `dfx-local-ci/v1` stays readable as JSON.
A comment the guard accepts still needs the outcome lines and the timeout column, including when that JSON is schema `dfx-local-ci/v1`.
A report generated before those lines existed does not pass until a new comment is posted after the current head commit.The guard also reads review threads.
An open bot thread fails the gate.
An open human thread fails unless the latest marker line in that thread is `User-Entscheid:` and no later line is `User-Entscheid aufgehoben:`.
A thread whose author cannot be classified is treated as human.
Thread-query failures fail closed.
In enforce mode a failed review gate blocks auto-ready and returns an already-Ready pull request to Draft.
A write collaborator does not hold Ready through that failure.
It is the same class as a confirmed merge conflict.
Second-run defects are that failure when `blocks_merge` is true and `defects` is an integer >= 1.
Defects with `blocks_merge` false do not draft.
Observe mode does not draft because of this gate.
A draft that is not `hard_fail` publishes no new blocking `A38 / report` status when the declaration is missing and none exists, including a markdown-only or guard-docs draft that would otherwise post waiver success.
When the review completion is missing or invalid, a leftover success on that context is replaced with failure whose description starts with `review_fail:`.
The failure posted while the pull request is still Ready, before it returns to draft, uses the same prefix.
When the review completion is valid, an ordinary draft leaves a leftover success unchanged and success-clears a leftover `review_fail:` the same way as `hard_fail:`.
A leftover `hard_fail:` failure stays until the declaration is valid.
An ordinary `fail:` leftover is left unchanged.
Neither the omission nor the `review_fail:` replacement is a pass.

## Author report

The author processes the full local job list from a clean checkout of the exact head.
When every changed path ends with `.md` (case-sensitive) and the inventory is complete and trustworthy, the local suite is skipped entirely and no author report is required: the guard independently confirms the GitHub file list and waives the report gate with reason `markdown-only change set` (status pass, same author-report waiver path as write-ready).
When every changed path is a markdown file and/or exactly `.github/workflows/a38-guard.yml` (guard-docs) under the same fail-closed inventory rules, the local suite is likewise skipped without `markdown_only: true` and no author report is required: the guard waives the report gate with reason `guard-docs change set`.
A bytes change of that guard workflow file, like any other workflow path, still needs maintainer policy approval on the current head.
That full skip is distinct from optional policy `readme_only.omit_jobs`, which remains a subset omission for README.md-only change sets.
Authorized README-only subset omissions and markdown-only full omissions are recorded as `not_applicable` without executing those jobs.
Guard-docs full omissions use log text `omitted: guard-docs change set`.
Empty inventories, truncated lists, unknown statuses, renames involving a non-`.md` path other than `.github/workflows/a38-guard.yml`, more than 500 files, or API/git errors are not markdown-only or guard-docs.
That 500-file ceiling is only the waiver.
A complete pull-request file list longer than 500 and shorter than 3000 is still compared with the author report.
A list of 3000 files is treated as truncated and does not satisfy that comparison.
Keep the policy copy, report and logs outside the checkout:

```sh
agent a38 run --repo . --repository OWNER/NAME \
  --policy /tmp/a38-policy.json --base-sha BASE_COMMIT_SHA \
  --output /tmp/a38-report.md --logs-dir /tmp/a38-logs
```

`--repository` identifies the target repository, especially when the checkout origin is a fork.
Post the complete generated report as a PR comment using the **PR author's account**.
Preserve its JSON and markers.
The marker pair stays `<!-- DFX-LOCAL-CI:v1 -->`.
A newly written payload is schema `dfx-local-ci/v2` and carries the same outcome as the human lines.
Schema `dfx-local-ci/v1` stays readable as JSON.
The outcome lines in the next paragraph are still required for that comment, including the timeout column.
An older generated report without them does not pass until a new comment is posted after the current head commit.

For the private opt-in process, the checkout must be clean at the final repository-required signed commit before Ready measurement.
The draft may already exist under the [pull request lifecycle](pull-request-lifecycle.md).
When an author report is produced, run the active policy (executing non-omitted jobs; recording authorized README-only subset omissions and markdown-only full omissions as `not_applicable` with the `readme_only` / `markdown_only` flags) and locally verify it before recording `local_check_pass` evidence; that verified SHA must be on the open draft with no intervening commit after measurement.
Independently confirmed markdown-only or guard-docs change sets, and a public target whose trusted configuration sets `public_ci_on_github`, need no author report for the report gate.
Guard-docs Ready uses independent file inventory only; authors must not record or verify a guard-docs local report.
There is no guard-docs report flag; confirmation is inventory-only.
Any fix, amend, or rebase creates a new SHA and requires the complete run and verification again.
Execution roles follow the repository's orchestration rules; reviewers remain read-only.
Job adapter commands are catalogued in [A38 job adapters](a38-job-adapters.md), without duplicating their schemas here.

The author's report comments are ordered by `created_at` and numeric comment ID.
`updated_at` is ignored.
The newest comment that meets the report requirements and was created after the current head commit is authoritative.
A newer malformed or failed report leaves an older qualifying comment in place.
An edit does not make a comment newer; post a new comment instead.
Other authors' reports cannot satisfy the requirement.
Matching repository, head, visibility, full job set, names, commands, timeouts and successful measured results are mandatory, including for public repositories.
When the report is accepted, the guard also requires the outcome facts: head, recording time, base SHA, `.github/a38.json` at that base, the path count and whether every path ends in `.md` according to the guard's own file inventory, each job's result, exit code, and duration and timeout rounded up to whole seconds, and an omission reason when a result is `not_applicable`.
Equivalent wording is enough.
An omission reason is accepted only when it is true of that inventory.
A missing fact or a contradictory figure fails the report.
An inventory that cannot be read fails closed.
The guard does not execute the jobs and does not accept `Changed paths: unknown` in place of that inventory.

The selected report that meets those requirements still fails when its run did not start after the defect-free Review 1 comment of the head ([Full suite after Review 1](a38.md#full-suite-after-review-1)): the oldest first-run review comment of the author that the guard counts and that names exactly the current head (`a38_review.first_review_on_head_at`).
Its run started at the latest one second after its `recorded_at` minus its longest job duration; when that is before the comment's `created_at` the reason is `local CI run started before the defect-free Review 1 comment of this head; run the full suite again after that comment`,
and without such a comment it is `local CI report needs the defect-free Review 1 comment of this head before its run; run the full suite again after that comment` (`a38_guard.report_review_order_reason`).
The selection of the report does not change, so a comment change is still detected by its fingerprint.
A report waiver still applies, because then no report is needed.
In `observe` mode the guard does not check this order, because it depends on the review gate, which does not fail an `observe` assessment either.

**Author-report Ready waivers:** When the PR author is a GitHub `User` who currently has `write`, `maintain`, or `admin` on the target repository, or when a GitHub `User` with one of those roles is the latest `ready_for_review` timeline actor **or** the `ready_for_review` webhook sender, the author-report gate is waived and enforce status may succeed with an explicit waiver description.
Independently confirmed markdown-only change sets (every changed path ends with `.md`, fail-closed) also waive the author-report gate with reason `markdown-only change set`, reusing the same status-pass path so fork workflow approval and auto-ready can proceed without a local suite.
Independently confirmed guard-docs change sets (markdown files and/or `.github/workflows/a38-guard.yml`, fail-closed) waive the same report gate with reason `guard-docs change set`; a bytes change of `.github/workflows/a38-guard.yml`, like any other workflow path, still needs maintainer policy approval on the current head.
For a public target whose trusted `.github/pr-guard.json` sets `public_ci_on_github` (`pr_guard_config.public_ci_on_github`), the gate is waived with reason `public repository` on the same status-pass path, without the write hold: required CI still holds Ready, held fork runs are approved only after the review gate, and the waiver never approves a deployment environment.
Draft does not skip the Ready-actor path.
A valid passing author report still takes the normal “report accepted” path when present.
Only `User` actors can grant the write waiver (allowlist); bots and apps cannot, even with write/admin.
`MEMBER` / association is not write; 404 or denied permission lookups do not grant it; timeline pagination 401/403/404 yields no waiver and does not crash assessment.
Invalid policy, unclassified workflows, and pr-guard migration failures are not waived by write access or by markdown-only or guard-docs detection.
No-write authors who mark Ready without a valid report still fail and are still auto-drafted by lifecycle unless the markdown-only, guard-docs, or public-repository waiver applies.
Lifecycle does not override Ready back to Draft while the write hold applies for missing or red CI.
Confirmed merge conflicts, a missing or invalid review completion, a missing second review comment (reason `second review comment missing`; one review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch; a missing file, a missing key, or an empty list keeps two reviews required;
an entry that exists only on the pull request head does not count), and second-run defects that block the merge (`blocks_merge` true with `defects` >= 1, reason `Review defects block the merge`) always return the pull request to Draft, including while that write hold would otherwise apply.
It restores Ready after an auto-draft if the Ready actor still has write, GitHub `mergeable` is true, there are no conflicts, the review completion is valid, the second review comment is not missing unless this pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch (a missing file, a missing key, or an empty list keeps two reviews required,
and an entry that exists only on the pull request head does not count), and there is no second-run block.
**Author-report Ready waivers:** When the PR author is a GitHub `User` who currently has `write`, `maintain`, or `admin` on the target repository, or when a GitHub `User` with one of those roles is the latest `ready_for_review` timeline actor **or** the `ready_for_review` webhook sender (only when an external trusted event handler supplies a `pull_request` or `pull_request_target` payload;
the installed workflow receives pull request events through `workflow_run` without the sender and reads the Ready actor from the timeline), the author-report gate is waived and enforce status may succeed with an explicit waiver description.
Independently confirmed markdown-only change sets (every changed path ends with `.md`, fail-closed) also waive the author-report gate with reason `markdown-only change set`, reusing the same status-pass path so fork workflow approval and auto-ready can proceed without a local suite.
Independently confirmed guard-docs change sets (markdown files and/or `.github/workflows/a38-guard.yml`, fail-closed) waive the same report gate with reason `guard-docs change set`; a bytes change of `.github/workflows/a38-guard.yml`, like any other workflow path, still needs maintainer policy approval on the current head.
For a public target whose trusted `.github/pr-guard.json` sets `public_ci_on_github` (`pr_guard_config.public_ci_on_github`), the gate is waived with reason `public repository` on the same status-pass path, without the write hold: required CI still holds Ready, held fork runs are approved only after the review gate, and the waiver never approves a deployment environment.
Draft does not skip the Ready-actor path.
A valid passing author report still takes the normal “report accepted” path when present.
Only `User` actors can grant the write waiver (allowlist); bots and apps cannot, even with write/admin.
`MEMBER` / association is not write; 404 or denied permission lookups do not grant it; timeline pagination 401/403/404 yields no waiver and does not crash assessment.
Invalid policy, unclassified workflows, and pr-guard migration failures are not waived by write access or by markdown-only or guard-docs detection.
No-write authors who mark Ready without a valid report still fail and are still auto-drafted by lifecycle unless the markdown-only, guard-docs, or public-repository waiver applies.
Lifecycle does not override Ready back to Draft while the write hold applies for missing or red CI.
Confirmed merge conflicts, a missing or invalid review completion, a missing second review comment (reason `second review comment missing`; one review is enough only when the pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch; a missing file, a missing key, or an empty list keeps two reviews required;
an entry that exists only on the pull request head does not count), and second-run defects that block the merge (`blocks_merge` true with `defects` >= 1, reason `Review defects block the merge`) always return the pull request to Draft, including while that write hold would otherwise apply.
It restores Ready after an auto-draft if the Ready actor still has write, GitHub `mergeable` is true, there are no conflicts, the review completion is valid, the second review comment is not missing unless this pull request opener is listed in one_review_authors in the trusted .github/pr-guard.json on the default branch (a missing file, a missing key, or an empty list keeps two reviews required,
and an entry that exists only on the pull request head does not count), and there is no second-run block.

## Statuses and events

- Mode: `enforce`
  - Stable status context: `A38 / report (develop)` for target branch `develop`
  - Meaning: On a draft PR without `hard_fail` that is independently confirmed markdown-only (every changed path ends with `.md`, fail-closed): post enforce **success** (`pass: markdown-only change set; A38 report not required`) and keep the short `Draft instructions` greeting.
    Independently confirmed guard-docs drafts (markdown files and/or `.github/workflows/a38-guard.yml`, fail-closed, no `hard_fail`) post enforce **success** (`pass: guard-docs change set; A38 report not required`) and keep that same short greeting.
    A guard-docs draft that changes the bytes of `.github/workflows/a38-guard.yml` posts that success only after a maintainer approved the current head; until then it publishes no new status and gets the approval comment.
    Those successes are posted only when the review completion is valid.
    The waiver comment is only for a pull request that is not a draft.
    A missing or invalid review completion keeps the short draft greeting, publishes no new blocking status when none exists, replaces a leftover success with failure whose description starts with `review_fail:`, and leaves a leftover `hard_fail:` failure until the declaration is valid.
    The failure posted while the pull request is still Ready, before it returns to draft, uses the same prefix.
    That is not a pass.
    Other drafts publish no new blocking commit status when none exists.
    When the review completion is missing or invalid, a leftover success becomes failure whose description starts with `review_fail:`, and a leftover `hard_fail:` failure stays until the declaration is valid.
    When the review completion is valid, a leftover success stays and a leftover `review_fail:` is success-cleared the same way as `hard_fail:`.
    An ordinary `fail:` leftover is left unchanged.
    The guard does not post pending and does not invent a pass.
    See the `not_applicable` success-clear carve-out below, and the leftover success-clear when a prior `hard_fail:` or `review_fail:` failure remains on the same head (that leftover clear is for drafts that are not markdown-only or guard-docs, and only when the review completion is valid).
    Neither the omission nor the `review_fail:` replacement is a pass.
    The guard process exits 0 so `dfx pr guard` is not red merely for a missing draft report.
    An author report is still required before Ready **unless** a report waiver applies: write collaborator (author is a GitHub `User` with `write`/`maintain`/`admin` on the target), independently confirmed markdown-only, independently confirmed guard-docs, or the public-repository waiver (`public_ci_on_github` on a public target).
    Markdown-only and guard-docs do not hold Ready through red CI.
    Once Ready (`draft=false`): success for a valid author report, or for a report waiver; otherwise failure.
    Non-`User` actors, association strings, denied/404 permission lookups, and timeline 401/403/404 do not grant the write waiver.
    Policy/workflow/migration failures are never waived.
    Separately, tool-attribution in the PR title, PR body, or a commit (`generated-with` banner, AI `Co-Authored-By` trailer, AI session header, AI author identity) sets `hard_fail` and exits 1 even on draft; an unscannable or missing commit message is fail-closed the same way.
    On `hard_fail` the blocking `A38 / report (<target>)` status is posted as `failure` on the PR head even on draft.
- Mode: `observe`
  - Stable status context: `A38 / report (observe: develop)`
  - Meaning: Advisory status only; do not require this context for merging.
    Unchanged on drafts.
    Tool-attribution, missing or invalid [attribution patterns](#attribution-patterns), and unscannable/missing commit-message `hard_fail` still exit 1.

Configured `not_applicable` exclusions still publish success on the target enforce context to clear a wrong prior status, including on drafts; that success is not a test-pass claim.

Contexts use the **target branch name**, not the moving base SHA.
Thus branch protection can require a stable name while a head targeting different branches gets distinct contexts.
Supported branch names are bounded to 75 ASCII letters/digits, dots, underscores, hyphens and slashes; unsupported names fail closed.
The exact base SHA remains in the comment.
Policy-migration approval is bound to the current head only; a base-only move does not require a new approval.

After exercising missing, valid, failed, edited, deleted and stale reports, configure branch protection to require the enforced context for each target branch.
For `develop` and `staging` no context is required, and no rule of any branch requires one without a bypass for the owner, because GitHub never holds the owner's merge by hand ([ADR-1921, amendment](platform/adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)).
The JSON verdict remains false for an invalid report even in advisory mode.
This gate does not remove other required checks or human merge rules (where agent.dfx.swiss merges by default, ADR-695 with the owner decision of 2026-12-14 - a linked pull request no person set `off` -, the platform's merge under its §3 conditions takes the place of the human merge; release pull requests into a production branch and protected paths stay with a person).
[The A38 method](a38.md#ready-and-who-merges) names who merges the release pull request into `staging`.

The local-code-gate equivalence is a private-only opt-in: the target must actually be private and its trusted base must contain a valid A38 manifest.
Public adopters and repositories without that private opt-in keep their existing cumulative GitHub CI expectations.
Independently required GitHub-only checks always remain gates, and the guard cannot bypass technical GitHub merge restrictions.

Immediately before Ready in the private opt-in path, run a separate live `agent pr-guard --repo OWNER/NAME --pr N --dry-run --json` with the token in `GH_TOKEN` or `GITHUB_TOKEN`.
Validate `ok: true`, `status: "pass"`, `closed: false`, `private: true`, `dry_run: true`, the exact target `repo` and `pr`, refreshed current `head` and `base`, and the expected active `policy_revision`.
Exit zero or `state: "success"` alone is insufficient.
API/configuration failure, malformed or stale output, or a missing field blocks.
Repeat after changes to head, base, title, body, the latest author comment, or approval.

In base `enforce` mode, the actual stable `A38 / report (<target-branch>)` context must be successful on the current head.
The observe context is advisory, but the live-valid author report still supplies private code-gate equivalence.
Neither mode removes independent review, human merge, required GitHub-only checks, or platform merge controls; under the auto-merge of agent.dfx.swiss (ADR-695, by default since 2026-12-14, `off` the opt-out) the human merge of an allowed base is the platform's merge, which requires the guard's status `success` on the current head.

Supported events:

- Pull request events (opened, reopened, synchronize, edited, ready_for_review) of a release pull request through the completion of the event signal `a38 pr event` (`workflow_run`, below); an ordinary pull request has no signal run (ADR-902) and reaches the guard through its review comments, its dispatched light runs and the schedule.
  The installed workflow does not use `pull_request_target`: GitHub restricts that trigger on public repositories, and it would start every `pull_request_target` workflow of the repository with a write token in pull-request context.
  The signal workflow ([example](../examples/a38-pr-event.yml)) runs on `pull_request` with `permissions: {}`, checks out nothing and runs no pull-request code; the guard then runs from the trusted default branch with its write token.
  A pull request from a fork gets no signal run (its job is skipped), and GitHub starts no `pull_request` workflow at all while a pull request has a merge conflict; in both cases the scheduled reconciliation (twice an hour in the example) and every review or local-report comment of an accepted poster reach the guard.
  A `ready_for_review` click reaches the guard without the webhook sender; the write waiver reads the Ready actor from the timeline.
- The CLI still accepts `pull_request_target` and `pull_request` payloads from an external trusted event handler.
- `issue_comment`: created, edited, deleted, for PRs only.
- Scheduled all-open reconciliation on the trusted default branch; cadence is repository configuration.
- `workflow_dispatch`: an explicit repository and PR number, or `all_open=true` reconciliation.
- `workflow_run`: completed.
  The installed workflow lists the event signal `a38 pr event` and, next to it, the light workflows the repository's gate dispatches after Review 1 (ADR-902), never a heavy suite and never this guard workflow, so the guard runs once per successful run of a listed workflow on a release pull request (the signal and each light workflow) and once per completed dispatched light run,
  not for every CI run; it takes a `pull_request` run only when it ended `success`, the schedule (`17,47 * * * *`) reconciles every other case, such as a failed release run, and comments and a manual run start the guard at once.
  The guard asks the API which open pull requests have the run's head branch or contain `head_sha`.
  `workflow_run.pull_requests` is not authoritative.
  The head is not checked out.
  No open pull request is a successful no-op.
  `check_run` and `check_suite` are not used because GitHub does not start a workflow from a check Actions itself created.

Issue-only events are ignored.
The example workflow puts every comment without the review or local-report marker - the guard's own `<!-- PR-GUARD:` comments and human comments alike - and every marker comment of a poster it does not accept into an `idle` concurrency group of its own and skips its job, so it never replaces a waiting run, while the CLI also ignores the guard's own comments as defense in depth.
A marker comment of an accepted poster is not skipped.
The installed workflow deliberately has no `pull_request_review` trigger because that event loads workflow code from PR context.
After approving or dismissing a policy review, dispatch the default-branch workflow for immediate reassessment.
Do not post a separate comment such as `A38 recheck`.
Further comments do not invalidate a declaration that is already valid for the current head.
Scheduled reconciliation catches other review and base changes.
The CLI can consume submitted/edited/dismissed review events supplied by an external trusted event handler, but never grant elevated credentials to PR-context workflow code.
Never check out the PR head in a privileged bot job.

## Publication and failures

Closed PRs return `status: closed` and process exit zero without reading policy, pr-guard configuration or publishing comments/statuses, including when a PR closes during an all-open scan.
Ignored events and empty all-open scans are also successful no-ops.

On an open **draft** in `enforce` mode the guard still publishes or updates its educational comment.
Independently confirmed markdown-only drafts (every changed path ends with `.md`, fail-closed, no `hard_fail`) and independently confirmed guard-docs drafts (markdown files and/or `.github/workflows/a38-guard.yml`, fail-closed, no `hard_fail`) keep that same short greeting when the review completion is valid.
The Ready waiver comment is only for a pull request that is not a draft.
On that Ready comment, a markdown-only change set says the author local-CI report is not required because every changed path is a markdown file, and the details block records that the report is optional for this markdown-only waiver.
A guard-docs change set says the author local-CI report is not required because the change set is markdown files and/or `.github/workflows/a38-guard.yml`, and the details block records that the report is optional for this guard-docs waiver.
When the review completion is valid, those drafts still post enforce **success** (`pass: markdown-only change set; A38 report not required` or `pass: guard-docs change set; A38 report not required`) on `A38 / report (<target>)` so fork workflow approval and auto-ready are not deadlocked on Ready.
A guard-docs draft that changes the bytes of `.github/workflows/a38-guard.yml` posts that success only after a maintainer approved the current head; until then it publishes no new status and gets the approval comment.
When it is missing or invalid, those drafts keep the short greeting, including in observe mode, omit a new blocking status when none exists, and replace a leftover success on that context with failure whose description starts with `review_fail:`.
The failure posted while the pull request is still Ready, before it returns to draft, uses the same prefix.
Observe still does not fail the assessment or return the pull request to Draft.
A leftover `hard_fail:` failure stays until the review completion is valid.
An ordinary `fail:` leftover is left unchanged.
Other drafts keep a short greeting: the first line after `EN:` is `Draft instructions` and the first line after `DE:` is `Entwurf-Hinweise`; the only sentence after the title asks the author to follow the steps in the rules, linking the rules name to `standard_url` plus `#what-you-must-do` (not a raw URL), and to leave the pull request in draft.
It says: `Please follow the steps in the [A38 quality rules](standard_url#what-you-must-do) and leave this pull request in draft.` The German sentence is: `Bitte folge den Schritten in den [A38-Qualitätsregeln](standard_url#what-you-must-do) und lass diesen Pull Request im Draft.` No job list, no problems, no run command, no tool-attribution lecture, and no details block.
Current problems and run instructions appear in the comment once the pull request is Ready (`draft=false`).
An open draft keeps the short greeting, including a markdown-only or guard-docs draft.
On a non-`hard_fail` draft the guard writes the blocking `A38 / report (<target>)` commit status only to post docs-waiver success when the review completion is valid, or to replace a leftover success with failure whose description starts with `review_fail:` when the review completion is missing or invalid.
When no status exists, it writes nothing.
It does not post an invalidating `error` status on a draft.
Configured `not_applicable` exclusions may still write success on that context only to clear a wrong prior status; that is not a test-pass claim.
Process exit is 0 so `dfx pr guard` is not red merely because a draft lacks an author report.
Ready (`draft=false`) publishes success for valid author-report evidence or for a report waiver (write collaborator, independently confirmed markdown-only, independently confirmed guard-docs, or the public-repository waiver (`public_ci_on_github` on a public target)); missing or invalid evidence without a waiver is failure.
Markdown-only and guard-docs do not hold Ready through red CI.
Independently, the guard scans the live PR title, PR body, and every PR commit message plus author/committer identity (not the diff, not comments).
A truncated GitHub pull-commits list (the endpoint caps at 250) is fail-closed.
A `generated-with` banner, AI `Co-Authored-By` trailer, AI session header, or AI author identity fails the assessment with `hard_fail`; an unscannable or missing commit message is fail-closed the same way (`hard_fail`, exit 1 even on draft/observe).
`dfx pr guard` then exits 1 even on a draft and even in observe mode.
On Ready the comment tells authors to remove attribution markers, supply a non-empty commit message, or both.
On `hard_fail` the guard posts `failure` on that context against the PR head even on a draft, so the pull request Checks box is red.
The draft exemption (no new blocking status when none exists, exit 0) applies when there is no `hard_fail` and the draft is not a markdown-only or guard-docs waiver with a valid review completion.
When the review completion is missing or invalid, every non-hard-fail draft, including markdown-only and guard-docs, publishes no new status when none exists and replaces a leftover success with failure whose description starts with `review_fail:`.
If a prior `hard_fail` left `failure` whose description starts with `hard_fail:` and the next draft reconcile is no longer `hard_fail` and the review completion is valid, the guard writes success on that context only to clear the stale red for drafts that are not markdown-only or guard-docs; that is not a test-pass claim.
A leftover `review_fail:` is success-cleared the same way.
A missing or invalid review completion leaves that `hard_fail:` failure in place.
An ordinary `fail:` leftover is left unchanged.
Other enforce failures on the same head stay.
Neither the omission nor the `review_fail:` replacement is a pass.

The assessment comment puts `EN:` and `DE:` on their own lines.
The title is the next line, then the thanks sentence.
Observe mode always uses `A38 observe` / `A38 Hinweis`, even when status is pass or fail, and still prefixes the thanks sentence with `Observe mode (advisory, not branch-required). ` / `Observe-Modus (Hinweis, nicht branch-pflichtig). `.
Otherwise the title is `A38 pass` / `A38 bestanden`, `A38 fail` / `A38 nicht bestanden`, `A38 invalid policy` / `A38 ungültige Policy`, `A38 not configured` / `A38 nicht konfiguriert`, `A38 not applicable` / `A38 nicht anwendbar`, or `A38 {status}` / `A38 {status}` with the status token unchanged.

The bot marker is `<!-- PR-GUARD:A38:v1 -->`.
Only comments owned by the numeric acting user may be updated.
`/user` resolves normal tokens; fallback to the verified official Actions bot is allowed only when `GITHUB_ACTIONS=true`.
Failed authentication outside Actions does not impersonate that bot.
Existing identical comments/statuses are not reposted.
Optional `actor_app_slug` (`A38_ACTOR_APP_SLUG`) names the acting GitHub App.
When it is set, the identity comes from that slug's `<slug>[bot]` user, or from `GET /user` when that call returns a user.
The configured slug does not fall through to the official Actions bot.
When it is unset or empty, `/user` and the `GITHUB_ACTIONS=true` fallback above are unchanged.
The author id echoed by the guard's own first comment write is a first-write fail-fast, not proof that the token belongs to the configured app.
It catches a slug that does not match the token's app on first contact and fails closed when it does.
It is not a guarantee: no single write happens on every run, so a run that only updates or leaves a comment unchanged never reaches it, and a PATCH response echoes the comment's original author, not the account that performed the edit, so the same check on an update path would detect nothing.
There is still exactly one numeric acting user.
On the first run after an adopter switches tokens the guard posts a new comment instead of editing the comment authored by the previous identity, once per open pull request.

Before publication, the guard re-fetches head/base/branch/state/title/body, the trusted pr-guard configuration revision and bytes, the qualifying author report and any active migration approval.
It checks again immediately before a success status and reassesses if evidence changed.
GitHub offers no atomic transaction across comments, reviews and statuses: an edit after the final read is corrected by the next event or scheduled reconciliation.

API or assessment errors terminate with failure, except a rate limit, which exits 0 (exit 1 when the run already failed: an earlier pull request in the same sweep or multi-PR event failed, or the current one had a failing verdict that the limit kept from being published) and does not post that invalidation status.
If the head is known and status writes remain available, the guard posts an `error` status to invalidate prior success.
If GitHub denies or cannot perform that write, including when that write hits a rate limit, the CLI explicitly reports that invalidation failed (with the lift time for a limit) and still exits 1 with the original error.
A sweep that later stops at that same limit also exits 1, because the pull request failed; an old remote status may remain until a successful reconcile.
Treat the failed guard run as an operational failure and rerun before merging.
No implementation can invalidate remote state during a complete API outage.

An all-open scan orders open pull requests by most recently updated first, isolates errors per PR, and ordinarily continues reconciling later PRs before returning aggregate failure.
Isolation covers any per-PR exception, including workflow-approval GuardError (fork workflow run cannot be uniquely associated with this pull request), not only inaccessible PRs.
Its JSON includes an error entry for each failed PR, so one inaccessible PR cannot prevent other statuses from being refreshed.
Before each pull request it also stops successfully when the latest valid pool headers show less than 30 percent of the limit remaining, records that pull request and every later number in `budget_stop.skipped`, and skips the held-run drain; an earlier pull-request failure still keeps exit 1.
Missing or invalid pool headers never cause this budget stop.
A rate limit is not one of those per-PR failures: the sweep stops, later pull requests are not processed, and the process exits 0, or 1 when an earlier pull request in the sweep failed or the current one had a failing verdict that the limit kept from being published.
See [API cost and rate limits](#api-cost-and-rate-limits).

The issue timeline for the Ready actor is walked newest-first and stops at the newest GitHub `User` `ready_for_review` event, so old PRs do not download thousands of older timeline events.
The composite action runs the guard unbuffered; `--all-open` prints per-PR progress on stderr so GitHub Actions logs update during a long sweep.

HTTP is restricted to `https://api.github.com`, redirects are refused, and safe GET retries are bounded.
Comment/review pagination is complete up to its explicit 2000-item limit, with cycle/page limits; exceeding a bound fails instead of accepting partial evidence.

## API cost and rate limits

Every invocation prints one stderr line when it finishes, including `--help`, an argparse error, a run that ends with `GuardError` or a rate limit, a single pull request, an event, and an `--all-open` sweep.
An invocation that made no measured requests reports zero:

```
a38-guard: api cost requests=12 families=actions/runs:1,git/trees:2,issues:3,pulls:4,statuses:2 pool_first=x-ratelimit-used=10,x-ratelimit-remaining=4990,x-ratelimit-limit=5000,x-ratelimit-reset=1700000000 pool_last=x-ratelimit-used=22,x-ratelimit-remaining=4978,x-ratelimit-limit=5000,x-ratelimit-reset=1700000000
```

`requests` is the number of HTTP calls this run made.
Safe GET retries count.
An immutable cache hit does not.
GET responses for file contents at a commit SHA, trees, and blobs are served once per run; a commit by SHA is served once per run when the answer is that commit.
A cache hit is not a request.
Workflow file contents are read in batched GraphQL queries and used only when their git blob hash matches; otherwise they are read through the REST blob endpoint.
A primary limit on the GraphQL pool (`x-ratelimit-resource: graphql`) during these workflow blob reads falls back to the REST blob endpoint and the run continues.
A secondary limit on a GraphQL read, or a primary limit without a non-core `x-ratelimit-resource`, stops the run like any other limit.
`families` counts those calls by endpoint family (`pulls`, `issues`, `commits`, `git/trees`, `actions/runs`, `statuses`, and the same kind of name for any other path).
`pool_first` and `pool_last` are the `x-ratelimit-used`, `x-ratelimit-remaining`, `x-ratelimit-limit`, and `x-ratelimit-reset` values on the first and the last REST core response; responses from another pool, such as GraphQL, are ignored.
A header that was absent is omitted.
If none of the four were present, the field is `-`.

The all-open sweep reserves 30 percent of a valid reported pool for event-driven work.
It checks `pool_last`, the last REST core response, before each pull request and again before the held-run drain.
When the remaining count falls below that reserve, it stops before the next operation, reports any skipped pull request numbers in `budget_stop`, and does not run the held-run drain; this planned stop is not itself a failure.

A response of 429, or a 403 that is a rate limit (`x-ratelimit-remaining: 0`, a `retry-after` header, or a message that contains `rate limit`), is not an authorisation failure.
The client raises `RateLimitError`, a `GuardError` that carries the time the limit lifts.
A primary limit (`x-ratelimit-remaining: 0`) uses `x-ratelimit-reset` (epoch seconds) when it holds a valid time, otherwise `retry-after` (whole seconds from now).
A secondary limit prefers `retry-after`, even when `x-ratelimit-reset` is also present, and uses the reset only when there is no valid retry-after value.
A primary limit on the REST core pool, or without an `x-ratelimit-resource` header, is not retried: the reset can be up to an hour away, and the run makes no further requests.
A secondary limit (`retry-after`, or a 429 or rate-limit message that has not exhausted the pool) keeps the existing short bounded GET retry.
If it is still limited after that, the run stops the same way.

When a valid reset or retry time is available, the run logs a stderr line containing `rate limited until HH:MM UTC` and includes that time in `retry_at`.
Without a valid time header it logs `rate limited` and prints result JSON with `"status": "rate_limited"` and `"retry_at": null`.
The process exits 0.
The limit itself is not a failure, but it does not hide one: when an earlier pull request in the same sweep or multi-PR event failed, or the current pull request already had a failing verdict that the limit kept from being published, the run still exits 1.
An authorisation 401 or 403 still exits 1 with `GitHub API denied (...)`.
In an all-open sweep the remaining pull requests are not processed and the held-run drain does not start.
A rate limit anywhere in the held-run drain ends the sweep with the same top-level status and retry time; the exit code is 1 when an earlier pull request in the sweep failed, otherwise 0.
The next scheduled sweep (minutes 17 and 47) or any later event reconciles the pull request again after the reset.
No manual workflow run is required.

Before acceptance has been earned, a rate-limited run does not mark Ready (`markPullRequestReadyForReview`), approve held fork runs, post a `success` status, or post a comment that implies acceptance.
It does not send another request to report the limit on the pull request; the stderr line is the record.

GitHub writes are not transactional.
If the run has already legitimately published its acceptance comment and `success` status and only a later held-fork-run approval or Ready step hits the limit, those completed writes remain earned and the run still ends as `rate_limited` with exit 0 (exit 1 when an earlier pull request in the same sweep or multi-PR event failed).
The result JSON `completed` object lists the writes recorded before the limit in `completed.writes`, including a single approval inside a step that the limit then cut short.
A limit while the held-run drain reads its configuration (the repository, the default-branch commit and the pr-guard file) leaves `completed` unset.
A limit anywhere later in the drain pass adds `completed.held_run_drain`, whose `deleted` lists the runs actually deleted before the limit, possibly none.
The per-step result fields (`workflow_approvals`, `environment_approvals`, `ci_results`, `manual_workflows`, `lifecycle`) hold only steps that ran to the end; a step cut short by the limit leaves its field empty, and `writes` is the record of what it did.
It never lists or performs a step that had not been earned.
The next sweep or event resumes reconciliation and completes the remaining Ready work and any approval still pending.
One gap is not closed by that: if the limit, like any other error, hits after a fork run was approved but before its approval record comment was written, the run is no longer held, so no later sweep writes that record.

## When a pull request stays in draft

Read what the guard recorded before inferring a blocker from queue states or check colours:

- `agent pr-guard --repo OWNER/NAME --pr N --dry-run --json` assesses the current state without writing.
  `reasons` lists the A38 problems, `review_reasons` the review-completion problems, and `lifecycle` the planned `action` with its `reasons`.
  A pull request that stays draft with green checks and an accepted report usually has a non-empty `review_reasons` or a lifecycle reason.
- Guard comments are records of earlier runs and count only when their head and base are the current ones.
  A `PR-GUARD:LIFECYCLE:v1` comment is written only for a transition or a held state, so a draft that never left draft usually has none; when it exists, it names the blockers and its collapsed details hold the full reason list.
  The newest `PR-GUARD:CI-AUTH:v1` comment names the head, base and runs it authorized; one for an older head or base does not authorize the current runs.

Reasons that need a change on the branch rather than an approval:

- `policy classifies workflow jobs absent from the current head`: the base policy names a workflow job the head does not have, usually because the branch is behind its base.
  Bring the branch up to date with its base.
  Do not clear it with a maintainer approval: an approval makes the head's outdated `.github/a38.json` the active policy and also lets the pull request's workflow and `.github/pr-guard.json` changes through ([Approving a policy migration](#approving-a-policy-migration)).

To reassess one pull request now, dispatch the default-branch workflow once with the input `pr`, for example `gh workflow run a38-guard.yml --repo OWNER/NAME -f pr=N`.
That needs Actions write access on the target repository.
A review approval starts no guard run and the schedule may run late; do not post a recheck comment instead (see [Statuses and events](#statuses-and-events)).

Finding the runs: every guard run (`workflow_run`, `issue_comment`, `workflow_dispatch`, `schedule`) executes on the default branch and carries its SHA; the event signal `a38 pr event` and the light workflows run on the pull request's head or merge commit, the guard never.
List `actions/workflows/a38-guard.yml/runs` by `event` or time, not filtered by the pull request's `head_sha`.
Guard runs add no check run to the pull request head; the guard's result on the head is its `A38 / report` commit status.
A red `dfx pr guard` check that an older installation's failed `pull_request_target` run left on a head stays until that run is re-run; the status is what counts.

## CLI

```sh
agent pr-guard --repo OWNER/NAME --pr N --dry-run
agent pr-guard --repo OWNER/NAME --pr N
python -m agent_cli.a38_guard reconcile --event-file PATH --event-name NAME
python -m agent_cli.a38_guard reconcile --repo OWNER/NAME --all-open
python -m agent_cli.a38_guard publish --repo OWNER/NAME --pr N --assessment-file FILE
```

Event flags default to `GITHUB_EVENT_PATH` and `GITHUB_EVENT_NAME`.
`--dry-run` performs reads and prints prospective JSON without mutations.
`publish` re-assesses live evidence rather than trusting a previously saved verdict.
Ordinary event runs publish using the configured token.
Every run reads the [attribution patterns](#attribution-patterns) from `A38_ATTRIBUTION_PATTERNS`.
