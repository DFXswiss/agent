# ADR-1259: Sessions start allowed workflows on their pull request's branch

Status: Accepted (2026-12-15); amended 2026-12-31 (the entry of `DFXswiss/app` for its visual baselines is gone, section 2)

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54)
- Deviates from DESIGN.md: no
- Summary: The new operation `github.workflow_dispatch` (class `write`) starts a GitHub Actions workflow on the head branch of an open pull request of the session's own task: only one of the allowlist in its contract (`contracts/workflow-dispatch.json`), never one whose name holds deploy, release, prd, prod, production or publish, never on develop, staging, main, master, a refs/ name or a SHA.

(Numbered after its pull request, `adr/README.md`.)

## Context

Since [ADR-552](552-tests-of-public-repositories-run-on-github-actions.md) a public repository's tests run only on GitHub's runners, and the platform refuses `test.run` for it.
Since the addendum of ADR-552 of 2026-12-23 the platform no longer refuses it.
Some artefacts of a pull request only a workflow of its repository produces: the visual baselines of `DFXswiss/app` (`.github/workflows/visual-update.yml`) and the Flutter goldens of `RealUnitCH/app` (`.github/workflows/golden-regenerate.yaml`).
A session had no way to start such a workflow: task 01a276e6 (`DFXswiss/app#2023`) needed new visual baselines, and the orchestrator dispatched run 49433518364 by hand.
`github.rerun` re-runs an existing run only, and a workflow with the trigger `workflow_dispatch` alone never has one.

This is a bug fix: the platform promised sessions the checks and artefacts of a public repository on GitHub, and one kind of them was out of reach.
It has no feature switch; which workflows a session may start is part of the operation's reviewed contract.

## Decision

### 1. The operation

`github.workflow_dispatch` (class `write`, `contracts/changes/ADR-1259.md`, 03-api.md section 9) takes `repo`, `workflow` (the file name below `.github/workflows/`, no path), `ref` (a branch), optional `inputs` (at most 10 names, each with a text of at most 1000 characters) and optional `github_identity`.
It is built like `github.rerun` of ADR-552: the GitHub identity the task's GitHub operations resolve (KOR-47), the audit row of every operation, the write lane of the GitHub budget (ADR-1051), the App permissions `actions: write`, `contents: read` and `pull_requests: read` (ADR-681 section 2).

### 2. The allowlist, the hard deny and the ref rules are the operation's contract (`contracts/workflow-dispatch.json`)

They need no GitHub and refuse before the pre-check reads anything, each with `params_invalid` and the pointer of the field (the parameters as a whole for a pair that is no entry):

1. `ref` (`$defs/ref`, `not`) is never `develop`, `staging`, `main` or `master` in any case, never a name GitHub or git could read as another ref (`refs/...`, `heads/...`, `tags/...`, `remotes/...`, in any case) and never a text that reads as a commit SHA (7 to 64 hex digits), even where a branch of that name exists.
   A protected branch of the workgroup settings is `branch_protected`, as for a push.
2. The hard deny (`$defs/workflow`, `not`): a workflow whose file name holds `deploy`, `release`, `prd`, `prod`, `production` or `publish`, in any case, is never started.
   It is an assertion of its own next to the allowlist, so no entry lifts it; a test keeps every entry passing it.
3. The allowlist (`$defs/allowed`, one `anyOf` entry per pair): the repository (a pattern of owner/name in any case) and the workflow's file name (a `const`, exactly) must be the pair of an entry.
   Its first entries were `DFXswiss/app` with `visual-update.yml` and `RealUnitCH/app` with `golden-regenerate.yaml`; the second one is left.
   Amendment of 2026-12-31: `DFXswiss/app` removed `visual-update.yml` (`DFXswiss/app#2705`), so its entry left this list and the hub's (`agent_hub.workflowruns.catalog`).
   The app makes its visual baselines with its own script `scripts/visual/render.mjs`, outside the CI, because heavy work never starts in the CI, not by hand either ([ADR-4554](4554-no-workflow-runs-a-heavy-suite.md)).
   A session runs that script only when its change alters what the images show or one of them is missing, after a clean Review 1 and green light checks, for the specs concerned alone and as a `test.run`; the new images need a new Review 1, or the visual review of [ADR-1525](1525-visual-review-of-screenshot-baselines-keeps-the-code-reviews.md) (harness topic `run-order`).
   A baseline that is not committed yet is no defect of that Review 1, and a light check that is red only because of it does not hold the script: the lint job of `DFXswiss/app` fails until every catalogued wallet state has its image or a reason why it is unreachable.
   Where missing images are the whole change, no file stands for a review yet: there the script runs first.
   Its `staging` and `main` may hold the file until the next release; the platform offers no start there either, since the list names no branch.
   Runs and requests from before stay readable in the hub: it shows them with the workflow's name, and a run without a kind.
   None of them is run again, not by a session's `github.rerun` either ([ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md), amendment of 2026-12-31), and a request that still waited is refused `not_permitted` without a call to GitHub.
   [ADR-1478](1478-coordinator-light-checks-on-push.md) adds the light checks of the CI gate (`$defs/light`), which check H4c admits only for a task in the working mode `coordinator` (the fact `light`).

`ops/objects.json#/$defs/params_github_workflow_dispatch` applies `workflow-dispatch.json#/$defs/params`, so the rules are part of the parameters' schema and every party validates the same reviewed text.
The guest refuses a request locally with the contracts its golden bundles (`request_operation`).
The runner repeats the check with a byte copy of the file that it ships as package data (`src/agent_runner/operations/contracts/workflow-dispatch.json`, a test keeps it equal) and the guest's own validator (`agent_runner/operations/contract.py`).
The contracts' keyword subset gains `not` (one schema object) for this; the guest's validator, both harnesses and `contracts/README.md` take it.

Why (decision of the coordinator, 2026-12-15, after Review 2 of pull request 1259): a list that admits or refuses is a decision, and a device decides nothing the hub can decide (rule E-76, [ADR-820](820-a-device-decides-nothing.md)); first they were a constant of the runner (`dispatch_policy.py`), which Review 2 refused.
The hub cannot decide them either: it never sees repository, workflow or branch names (zero-knowledge hub, ADR-003).
A contract is neither: it is reviewed data that every party validates alike, like the form of every other parameter, and no rule of the runner's code names a repository, a workflow or a branch.
An entry is added by a reviewed change of `contracts/workflow-dispatch.json` with its byte copy and tests and a guest contract change, so the guests learn it with their next golden (`docs/platform/runbooks/operator-github.md`, "Workflows sessions may start").

### 3. The pre-check (`agent_runner/github/dispatch.py`)

1. `ref` must be the head branch of an **open** pull request of the session's own task in `repo`.
   The **hub** decides this, from its own links of the task (`hub.pr_link`: the pull requests the task's `github.create_pull_request` operations registered, on any device, and those a person linked), never from a device's operation records (rule E-76, [ADR-820](820-a-device-decides-nothing.md)).
   Review 2 of pull request 1259 found the device-side lookup, which the base keeps for `github.rerun` as item GA-02.
   Since [ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md) the hub decides a re-run of any other run (check H4d), and an admin re-runs any run of a repository the hub does not coordinate.
   The hub never sees the parameters and does not read GitHub, so the device reads the facts: the open pull requests whose head is the branch `ref` of the repository itself (`GET /repos/{r}/pulls?head=<owner>:<ref>&state=open`; a closed one, a fork's branch and another branch name are not among them).
   It names them in the registration as `dispatch_pull` `{epoch, tags}`: the link tag of each (`crypto.pr_link_tag` of repository and number under the workgroup's current epoch, the tag the link was registered with), at most 20, none for a branch without a pull request.
   Check H4c of the registration (`agent_hub/operations/dispatch.py`) refuses a dispatch none of whose tags is a link of the task under that epoch with `rights_denied` - another task's pull request, a closed one, a fork's branch and a branch without a pull request alike, the session reading the sentence that names the rule -, and one without `dispatch_pull` with `params_invalid` (fail closed).
   An accepted dispatch answers the tag the hub matched (`dispatch_pull` `{tag}`), also on a repetition; the executor carries out only a dispatch whose answer names one of the tags its registration reported, and fails it `upstream_error` with `decision_missing` otherwise - also towards a hub before `limits.api` 4, which gets no facts and names no tag.
   The device never falls back on its own records or a default.
   The pull requests' head commit is the dispatch's `head_sha` (heads that differ mean the branch moved while it was read: `rights_denied`); without a pull request the device reads nothing more, a branch that does not exist is `not_found`.
   A link registered under an earlier epoch does not match, as for `milestone.link_pr` (ADR-1049 section 8).
   Rule E-87 ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)): the hub decides with one statement per registration, reused for the refusal and the answer, that probes the primary key of `hub.pr_link` once per given tag (workgroup, epoch and tag in the index condition), so it does not grow with the links of the workgroup.
   `tests/platform/hub/operations/test_dispatch_volume.py` checks that plan and the decision of each kind of registration in every test run, and its test marked `timing` measures the statement and every single registration at the hub as ADR-1191 section 2 does, at one million links with 100 000 in the registering workgroup (figures in the pull request).
   The allowlist, the hard deny and the ref rules (section 2) are the operation's contract, which the hub need not read: it never sees the repository, workflow or branch names (zero-knowledge hub, ADR-003).
2. The workflow file must exist on that commit (`not_found` otherwise) and name the trigger `workflow_dispatch` outside a comment (`rights_denied` otherwise).
3. The workflow file on the head must be one the repository's default branch held as its own state (amendment of 2026-12-21, below): the branch did not change it since its merge base with the default branch (`default_branch` of the pull request's base repository), and that merge base's file is the default branch's current one or the merge base lies on the default branch's first-parent chain.
   The device only reads this fact and names it in the registration (`dispatch_pull.workflow`: `same` for such a file, `new` when the branch added it, `changed` for any other change and for a merge base off the first-parent chain); the **hub** decides on it in check H4c, before it matches the tags (rule E-76, Review 1 of pull request 1259).
   It refuses `changed` and `new` with `rights_denied` and answers the reason (`dispatch_pull: {refused: workflow_changed | workflow_new}`, `not_own` for a branch of no pull request of the task), and a missing or unknown value with `params_invalid` (fail closed).
   The session reads the sentence of the reason: a file the branch added "The branch added the workflow file, which <default branch> does not have; a person dispatches a new workflow.",
   a file the branch changed, or one of a commit the default branch never held, "The workflow file on the branch is no state <default branch> held: the branch changed it, or left <default branch> at a commit of a branch merged into it; merge <default branch> into the branch, or a person dispatches a changed workflow."
   The hub sees no name: the fact is one of three words.
   The pull request's base never counts: it may be another feature branch that changed the workflow, and a pull request stacked on it would pass a comparison with its base (decision of the coordinator, 2026-12-15, after Review 1).
   Decision of the coordinator (2026-12-15): the allowlist names a file, not its content, so without this check a session could rewrite `visual-update.yml` on its own branch and run its own code with the repository's secrets.
   What the check protects is the workflow YAML: its steps, its permissions and the secrets it exposes are those of a state the default branch held after review (amendment of 2026-12-21).
   The dispatched workflows run the branch's own code by design (they build and test it to produce baselines and goldens), and that code can use what the default branch's YAML exposes to it.

   Amendment of 2026-12-21 (task 01a29973, live test of [ADR-1478](1478-coordinator-light-checks-on-push.md)): the comparison with the default branch's tip alone refused every dispatch once develop changed an allowed workflow after the branch left it, although the branch changed none.
   It happened on pull request 1899 and on pull request 1880 from head `a068b9d` on, whose light checks of the coordinator then started only through the Review 1 comment.
   So the fact is now read in two steps instead of from the file on the default branch's tip.
   First the branch's own change: GitHub's comparison `GET /compare/refs/heads/<default branch>...<head>` lists the files the head changed since the merge base, and the workflow file among them is `new` (status `added` or `copied`) or `changed` (any other status, also as the former name of a rename).
   Not listed, or listed only as the source of a copy, the head runs the merge base's file.
   Then whether the default branch held that file (Review 2 of pull request 1949): the merge base of a branch cut from a commit of another branch that was merged with a merge commit is that commit, a state the default branch never held, whose workflow may have been changed and restored before the merge.
   The comparison in the other direction, `GET /compare/<head>...refs/heads/<default branch>`, lists what the default branch did since the same merge base.
   The file not among its files is the default branch's current file, `same`; otherwise the first parents of its listed commits must lead from the tip to the merge base, `same`, and a merge base off that chain is `changed`.
   A comparison without a merge base, with another merge base, without a file or commit list, with a commit count that does not match the list, without a unique tip or with a first-parent chain that cycles fails `invalid_response`; none of these becomes a fact.
   300 files of the branch, which GitHub may have cut, fail `size_exceeded`, as do more than 100 commits of the default branch to walk (the sentence says to merge the default branch); no common history fails `not_found`.
   Rule [E-93](../KONZEPT.md#e-93): the pre-check's reads at GitHub are a gap of [KONZEPT part D](../KONZEPT.md#d-offen) (line "E-93"); this change adds none.
   The default branch is taken from the base repository the pull request list already names, so `GET /repos/{r}` is no longer read, and the read of the file on the tip is gone: at most four reads before and after, three for a workflow the branch changed.
   Decision of the task's instruction (task 01a29973, 2026-12-21, under the owner's goal of that day): refuse only when the branch itself changed a workflow file relative to its merge base, and keep the intent that no workflow the branch altered is dispatched.
   Its risk, named here: a head that passes runs YAML the default branch held after review but may have replaced since, also with narrower permissions; a branch cut from an old commit of the default branch runs that commit's YAML with today's secrets.
   The allowlist, the hard deny and the ref rules still apply to it, and merging the default branch into the branch brings the YAML up to date.
   The walk assumes that every commit on the default branch's first-parent chain was a state of the default branch, which holds where commits reach it only by a merge commit or a squash, as the hub merges into `develop` of DFXswiss/agent (`METHODS` of `agent_hub.automerge.conditions`).
   Remaining risk, named here (Review 2 of pull request 1949, at `c7dd897`): a rebase merge, a fast-forward or a direct push of several commits puts commits on that chain the default branch never pointed at, and a branch cut from such a commit whose workflow a later commit of the same series restored runs the unrestored YAML.
   The comparisons cannot tell such a commit from a squash commit without another GitHub read, which rule E-93 forbids; the repositories of the allowlist keep their protected default branches free of direct pushes, and a repository that allows rebase merges carries this risk until the hub keeps the merge method of the default branch's commits among its facts.

The dedupe fields are `repo`, `workflow`, `ref`, `head_sha` and `inputs` for 10 minutes: the same workflow on the same head with the same inputs is started once in that window, a new head or other inputs start it again.
`inputs` is the SHA-256 (hex) of the body JSON of the inputs (sorted keys, no whitespace, UTF-8), of `{}` when they are left out.
Decision of the coordinator (2026-12-15): the inputs belong to the dedupe fields, because a dispatch with other inputs is another request, while an exact repetition stays a duplicate.

### 4. The dispatch and its run

A dispatch names a branch, and GitHub runs the branch's tip, while the pre-check read the workflow file at the head commit; a push in between (also during a wait for the GitHub quota before the executor runs) would run a file nobody checked.
The executor therefore holds the checked head (decision of the coordinator, 2026-12-15, after Review 1):

1. Right before the dispatch it reads the branch's tip (`GET /git/ref/heads/{ref}`); a tip other than the checked `head_sha`, or a branch that is gone, is `rights_denied` with "The branch moved after the check (its tip is no longer the head that was checked); ask again." and nothing is started.
2. It posts `POST /repos/{owner}/{repo}/actions/workflows/{workflow}/dispatches` with `ref` as the full ref `refs/heads/<ref>`, `inputs` and `return_run_details: true`.
   A bare name GitHub resolves as git does, a tag of the same name before the branch, so every branch name the device sends to GitHub is the full ref, and the contract refuses a `ref` that starts with `refs/`, `heads/`, `tags/` or `remotes/` in any case (Review 1 of pull request 1259).
3. When GitHub names the run, the executor reads it (`GET /actions/runs/{id}`); a run of another head (a push in the moment between steps 1 and 2), or one whose head cannot be read, is cancelled (`POST /actions/runs/{id}/cancel`, covered by `actions` write).
   The operation then fails `rights_denied` with a sentence that names the run; when the cancel fails too, the sentence names the run's URL to cancel it by hand.
   Amended on 2026-12-23: GitHub answers the dispatch before every replica lists the run, so the one read may find no run (`404`) or one that names no head yet.
   In the evidence run of DFXswiss/agent#2149 (2026-12-22, 22:57Z) a run on the checked head was refused as one on "an unreadable head" and kept running to its success ([ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md), addendum of 2026-12-23).
   Such a run is no longer refused or cancelled, and the device reads it no second time (no retry schedule of the device, [E-76](../KONZEPT.md#e-76); no further GitHub read, [E-93](../KONZEPT.md#e-93)).
   The operation succeeds with the run and names in `note` that its head was not confirmed; the hub judges the run's head from the runs and checks of the head it synchronizes, like every check of the head.
   A run that names another head is cancelled and refused as before.
   For a run kept unconfirmed only step 1 holds the head, as after a `204`: a push in the moment between steps 1 and 2 is not caught by the device.

GitHub answers the run's ID and URL since 2026-02-19; an answer without them (`204`) leaves `run_id` `null` with a `note` and the workflow's page as `html_url`.
Then only step 1 holds the head: a push in the short window between the read of the tip and the dispatch is not caught, which only an older GitHub Enterprise Server that answers `204` leaves open.
Decision of the coordinator (2026-12-15): no bounded search for the run after a `204`, because github.com names the run and only an older GitHub Enterprise Server answers `204`; there the session finds the run with `github.get_checks` on `head_sha`, as the note says.
GitHub's refusal of the dispatch (`403` that is no access refusal, `409`, `422`, for example an input the workflow does not declare) is `rights_denied`; an access refusal keeps its next step.
The result is `{run_id, html_url, workflow, ref, head_sha, note?}`.

The run's status and conclusion need no new type: `github.get_job_logs` with `run_id` returns the run with `status`, `conclusion`, `head_sha` and `html_url`, and `github.get_checks` with `head_sha` waits for the checks of the head.

### 5. Rights

The type has the class `write`, like `github.rerun`: the role `development` allows it, `read_only`, `review`, `merge`, `security` and the analysis do not.
The coordinating writes of an orchestrator session (ADR-1012 section 2) do not name it, and the hosted orchestrator (ADR-912) does not get it either.
Decision of the coordinator (2026-12-15), least privilege: a dispatch runs code, and an orchestrator does no work itself but captures tasks, so only the development role dispatches.

An agent-parity entry (`docs/platform/agent-parity.md`) is not needed: that list pairs web actions with agent-tool commands, and this is an operation of a session (decision of the coordinator, 2026-12-15).

## Consequences

- A session produces goldens on its own pull request's branch without a person; the workflow commits them as the repository's workflow does.
  Visual baselines it makes with the repository's script in a test VM (amendment of 2026-12-31, section 2).
- Whether a branch belongs to the task is decided once, by the hub, from its links of the task: a session that moved devices gets the same answer, and no device's records admit a dispatch.
  The registration carries the link tags of the branch's open pull requests in plaintext, which tell the hub no repository, number or branch name.
- A workflow that is not on the allowlist is refused (`params_invalid`) with the sentence that names the contract; a person adds an entry with a reviewed contract change, and the sessions' rules say the same.
- No deploy, release or production workflow and no run on a release branch can be started through the platform, also not by an allowlist entry added by mistake.
  Amended on 2026-12-26 (#2810): no run on a release branch holds for this operation, that is for sessions.
  The hub starts and re-runs the workflows of its own reviewed list also on develop, staging and main, for a user's local agent and hosted orchestrator alike (`contracts/changes/WORKFLOW-RUNS.md`).
  The deny of deploy, release and production workflows holds there as well, as an assertion of its own.
  On the branch of a pull request the hub does not compare the workflow file with the default branch as section 3 does for a session.
  It requires the clean Review 1 of exactly the head it keeps instead, for every workflow, for a start and a re-run, at the request and again right before the call.
  The review counts only while the hub's pull reader and its mirror of GitHub's deliveries name the same open pull request at the same head and both are current; otherwise the request is refused (`not_the_head`, `no_open_pull`, `head_unknown`).
  A delivered push of the branch to another commit holds the branch from its arrival, before either of the two names the new head (`head_unknown`).
  Only a read of GitHub by the pull reader that began more than five minutes after the push arrived and still names the reviewed head frees it.
  GitHub may show the old head for a while after a push, and the push itself queues a read at once, so an earlier read says nothing about the push; [ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) allows the same five minutes.
  A branch pushed back to its reviewed head therefore waits those five minutes and the next read.
  So a workflow file is never started on a head the hub already knows to be unreviewed.
  This is no guarantee that GitHub runs exactly the reviewed commit: the call names the branch, and GitHub takes its tip.
  Two limits remain: a push the hub cannot know yet at the last check, because its delivery has not arrived, or was lost and no read has shown the reader the new head yet, and a push between that check and GitHub's answer; either runs at its own, unreviewed commit.
  Whoever pushes to the branch may write the repository, and with that right start the workflow without the hub.
  That last check is one for everything: once the hub holds its token, right before the call, it judges the claimed request again exactly as at its claim.
  It covers the user's right, the repository and its ID at GitHub, the pull request with its base, head, review and lead, the slot of the branch without the request itself, and the exact attempt a re-run was asked for.
  What no longer applies ends the request `refused` with the reason of that judgement, and nothing is sent.
  It reads the hub's own tables only, so it cannot see a change between the check and GitHub's answer: a right withdrawn, a lead taken, a run started or a run repeated in that moment does not stop the call.
  Nor can it see what GitHub knows and the hub does not yet: a run a person started or repeated there, whose delivery has not reached the hub or waits for its projection (up to 10 seconds).
  The heavy workflows' own concurrency group then still lets one job run at a time.
  A re-run of a run that goes on again GitHub refuses itself; one whose newer attempt has ended by then runs once more.
- The rules are one reviewed text that the guest and the runner validate alike; a device holds no list of its own, and a guest learns a new entry with the golden that bundles it (until then it refuses the pair locally).
- A session runs an allowed workflow only as the repository's default branch held its YAML as its own state: a pull request that changes an allowed workflow, or adds one - also through a branch it is stacked on - has it dispatched by a person until the change reaches the default branch.
  A change of the default branch after the branch left it refuses nothing, while a branch cut from a commit of a merged branch is refused until it merges the default branch (amendment of 2026-12-21).
- A run the platform reports as started ran on exactly the checked head (`head_sha` of the result): a branch that moved after the check is refused before the dispatch, and a run of another head is cancelled and the operation fails.
  On a GitHub that answers `204` the run is not read back, so only the refusal before the dispatch holds.
- The branch's own code runs in the dispatched workflow by design; the check keeps the workflow's steps, permissions and exposed secrets those of a state the default branch held.
- An older guest refuses the type locally (`unknown_type`) until it bundles the contract change `ADR-1259-workflow-dispatch`, as with `github.rerun` of ADR-552.
