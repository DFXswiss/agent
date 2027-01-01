# The operator's GitHub account on a platform device

**Central procedure (rule [E-62](../KONZEPT.md#e-62), [ADR-538](../adr/538-a-runner-is-only-hardware.md)).**
The
operator's GitHub token does not belong on a runner device.
Its place is the platform: the operator connects the
account once as a GitHub identity – with an existing token ([ADR-065](../adr/065-github-existing-token.md)) or the
device flow – as the operator's own record, or as a company record of the operator organization
([ADR-078](../adr/078-github-identities.md)).
The record is sealed and every operation with it runs in the central
executor.
No token file and no setting exists on any device.

> **Set this up on no further device** (rule [E-78](../KONZEPT.md#e-78), 2026-12-11): the steps only keep the devices
> already in service running until the central path replaces them.

Everything below is the **legacy path** of the devices installed before the strip of ADR-538 (a device installed from
the release of step P6 on refuses it); until the central executor runs GitHub operations (ADR-538 P4) it stays as it
is.
Remove it with [runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device).

The operator connects GitHub at once with a token of the operator's own GitHub account: "Connect GitHub" in the
settings answers "Connected as …" (the account's login) without a device code (ADR-053, 05-runner.md §11.4).
Every
other user keeps the device flow of the GitHub App (ADR-015) or an existing token of their own (ADR-065).
Only
platform devices accept the settings; an org device refuses to start with `config_invalid OPERATOR_GITHUB_TOKEN_FILE`.

**Exactly one user: the operator.**
A personal connection is never shared (ADR-070).
`OPERATOR_GITHUB_USERS` names
one user; with more the runner does not start and `agent-runner doctor` reports
`config_invalid name=OPERATOR_GITHUB_USERS:one_user_only`.
The connection is stored like every GitHub connection,
sealed for the user, and operations use it only in that user's own tasks, whoever writes in them; it needs no
release, because it is the operator's account and no personal connection of the user (ADR-053, ADR-636).
A task of
another owner never acts with it, and a writer's own connection never acts in the operator's tasks: a task acts with
its owner's records (KONZEPT E-72).
Revoking the token at GitHub is the only way to take back a token that was stored
for someone else before.

The token reaches as far as the account.
Use a dedicated account for AI work with access to the needed repositories
only, and a token with the rights the operations need (classic token: scope `repo`; fine-grained token: contents,
pull requests, issues and actions read/write, metadata read on the selected repositories; actions for the job logs,
re-runs and workflow starts of `github.get_job_logs`, `github.rerun` and `github.workflow_dispatch`).
A commit that changes
`.github/workflows/` can only be pushed with the scope `workflow` (fine-grained: "Workflows" read/write); without it
such a push fails at GitHub.
Granting it lets agents change CI: decide per account.
A fine-grained token reaches only
repositories of the account's owner or its organizations, not repositories where the account is only a collaborator
(use a classic token for those).
Without a list in the workgroup settings every repository the account reaches
is allowed (ADR-054); a list set by the workgroup's admins limits every operation to exactly its repositories.

## 1. Set up

As the runner account (the account the LaunchDaemon runs as):

```bash
umask 077
install -d -m 0700 "$HOME/operator-github"
read -rs TOKEN                           # paste the token; it stays out of the shell history
tmp=$(mktemp "$HOME/operator-github/.token.XXXXXX")
printf '%s\n' "$TOKEN" > "$tmp"           # one line: the token; nothing else in the file
unset TOKEN
mv -f "$tmp" "$HOME/operator-github/github.token"
```

The file must be a regular file (no symlink), owned by the runner account, mode 0600 or stricter, with exactly one
line, in a directory owned by the runner account that nobody else may write (0700 as above).
As the administrator, install the service again with all previous `AGENT_RUNNER_*` settings plus:

```bash
AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE=<home of the runner account>/operator-github/github.token
AGENT_RUNNER_OPERATOR_GITHUB_USERS=<the operator's user id>
```

(see [runner-installation.md](runner-installation.md): changing a setting means installing the service again).
Both
settings are needed together.
The user ID is the UUID of the operator's platform account; one ID only.

Check as the runner account: `agent-runner doctor` shows `operator_github ok usable`.
After a connect the daemon log
shows `github_connect done request_id=… source=operator`; the token, the account and the users are never logged.

## 2. Replace the token

Write the new token to a temporary file in the same directory and rename it over the old one (step 1, `mktemp` and
`mv -f`); never edit the file in place.
The runner reads the file at every connect, so no restart is needed.
Connections made before keep the token they stored: affected users disconnect ("Disconnect" in the settings) and
press "Connect GitHub" to take the new token.
Revoke the old token at GitHub afterwards; connections still holding it then end
operations with `github_not_connected` until the user connects again.

## 3. Change the user, withdraw earlier approvals

Only one user is accepted.
A configuration from before ADR-070 that names several users stops the runner at its
start (`config_invalid name=OPERATOR_GITHUB_USERS:one_user_only`): set the operator's user ID alone and install the
service again.
Every other user that connected through the operator's token before still holds a copy of it: **revoke
the token at GitHub and place a new one** (section 2); those users then connect their own accounts.
Changing
`AGENT_RUNNER_OPERATOR_GITHUB_USERS` and installing the service again stops new connects
through the operator's token; that user's next connect uses the device flow (which needs a GitHub App).
An existing
connection of the withdrawn user stays until the user disconnects ("Disconnect" in the settings) or the operator
revokes the token at GitHub; a withdrawn user may also have read the token (see above).
To end every connection at
once, revoke the token at GitHub, place a new one and let the operator connect again.
The hint after
"Disconnect" in the settings points to the GitHub App authorization; for the operator's token it does not apply -
only the operator revokes it.

## 4. Faults

- Sign: "Connect GitHub" fails with "A credential the device needs is missing."; doctor `operator_github warn <reason>`; log `operator_github file_unusable reason=<reason>`
  - Cause and fix: `missing`: no file (or no directory) at the path; `directory`: the directory is not the runner account's or others may write it (`chmod 700`); `not_regular`: a directory or symlink; `owner`: not owned by the runner account; `mode`: rights for group or others (`chmod 600`); `unreadable`: cannot be opened; `format`: not exactly one line with the token.
    Fix the file as in step 1; the reason is logged once until it changes
- Sign: "Connect GitHub" fails with "The service refused the request"; log `github_connect failed … source=operator step=user kind=unauthorized status=401`
  - Cause and fix: GitHub refuses the token (revoked, expired or wrong): place a valid token (step 2)
- Sign: The repository list is empty or misses a repository
  - Cause and fix: the account has no access to it at GitHub; give the account access, then list again
- Sign: A push of a commit that changes `.github/workflows/` fails
  - Cause and fix: the token lacks the scope `workflow` (see above)
- Sign: An operation ends `repo_not_allowed`
  - Cause and fix: the workgroup limits its repositories and this one is not on the list: add it, or clear the list to allow every repository of the connection

Counters (08-monitoring.md §3): `agent_runner_operator_github_connects_total` and
`agent_runner_operator_github_connect_failures_total`.

## 5. Workflows sessions may start

This section holds for every GitHub identity, not only the operator's account ([ADR-1259](../adr/1259-sessions-start-allowed-workflows.md)).
A session starts a GitHub Actions workflow with `github.workflow_dispatch` only when the pair of repository and workflow is an entry of the allowlist in the operation's contract.
The allowlist is `$defs/allowed` of `contracts/workflow-dispatch.json`: one `anyOf` entry per pair, the repository as a pattern of `owner/name` in any case (`^[Rr][Ee][Aa][Ll][Uu][Nn][Ii][Tt][Cc][Hh]/[Aa][Pp][Pp]$`) and the workflow's file name below `.github/workflows/` as a `const`, written exactly as in the repository.
It holds `RealUnitCH/app` with `golden-regenerate.yaml`.
`DFXswiss/app` has no such entry since 2026-12-31: its script `scripts/visual/render.mjs` makes the visual baselines outside the CI.
It also holds the light checks of the CI gate of ADR-902 (`$defs/light`, [ADR-1478](../adr/1478-coordinator-light-checks-on-push.md)): `DFXswiss/agent` with `platform-pr-check.yml` and `platform-static.yml`, `DFXswiss/app` with `pr.yml`.
The hub admits a light check only for a task in the working mode `coordinator` while its switch `coordinator_light_on_push` is on (check H4c, the fact `dispatch_pull.light`); every other session gets the refusal "The light checks start only after Review 1 (ADR-902)", and the gate starts them after Review 1.
A light workflow is added to `$defs/light` (which the allowlist takes as a whole), to `agent_hub.coordinator.light.LIGHT` and to the gate of its repository together.
No setting, no device file, no constant of the runner and no web page changes it: the guest refuses a request against the contracts its golden bundles, and the runner against its byte copy of the file (`src/agent_runner/operations/contracts/workflow-dispatch.json`).

To add an entry:

1. Check that the workflow produces an artefact of a pull request on its own branch (goldens) and never deploys, releases or publishes anything.
2. Open a pull request against `develop` that
   - adds an entry to `$defs/allowed` of `contracts/workflow-dispatch.json` (copy an entry: `description`, the repository's pattern, the workflow's `const`; `ref`, `inputs` and `github_identity` stay `{}`);
   - copies the file byte for byte to `src/agent_runner/operations/contracts/workflow-dispatch.json`;
   - names the pair in `test_the_allowlist_names_the_goldens_of_the_app_alone` and the count in `test_no_entry_of_the_allowlist_falls_under_the_hard_deny` (`tests/platform/runner/github/test_workflow_dispatch.py`);
   - records a guest contract change (`python scripts/guest_version.py --record <NAME> --summary "<one sentence>"`, `contracts/README.md`) with a note in `contracts/changes/`.
3. The entry takes effect once both sides hold it: on a device when the release that holds it runs there, and in a session's VM with the golden that bundles it; until then the side without it refuses the pair (`params_invalid`).

When a repository removes a workflow, remove its entry from the contract, its byte copy and `agent_hub.workflowruns.catalog`.
A removal needs no guest contract change (step 2, last point): a guest that still knows the pair only passes a request on that another side refuses.
The hub keeps showing the past runs and requests, without a kind and without a start.
Until every part is updated, two mixed versions exist:

- A hub before the removal with a newer runner: the hub still offers its own start of the workflow to a user, and the start fails at GitHub on a branch without the file.
  A session's request is refused by the runner's copy of the contract.
- A hub after the removal with an older guest and an older runner: both still take the pair, and the hub cannot refuse it, because the registration of a dispatch names no workflow file (check H4c).
  So a session can start the workflow on a branch that still has the file, until the device runs the newer runner.

A workflow that did heavy work also joins `HEAVY` of `agent_hub.workflowruns.catalog`: then no session runs an old run of it again ([ADR-3800](../adr/3800-re-run-of-workflow-runs-in-every-repository.md), amendment of 2026-12-31).

A workflow whose file name holds `deploy`, `release`, `prd`, `prod`, `production` or `publish` is refused whatever the allowlist says (`$defs/workflow` of the contract, an assertion of its own that no entry lifts); rename such a workflow instead of adding it.
So is a dispatch on `develop`, `staging`, `main`, `master` (any case), a name that starts with `refs/`, `heads/`, `tags/` or `remotes/` (any case) or a SHA (`$defs/ref`).
The device sends the branch to GitHub as `refs/heads/<branch>`, so a tag of the same name is never run.
A dispatch is also refused while the workflow file on the pull request's head is no file the repository's default branch held as its own state: the branch changed or added it since their merge base, or it left the default branch at a commit of a branch merged into it (ADR-1259 amendment of 2026-12-21).
A branch that changes 300 files or more, that shares no history with the default branch, or whose default branch moved more than 100 commits since and changed the workflow or too many files to tell, is refused as well, because the comparisons cannot tell; merging the default branch into the branch helps in the last case.
A session never runs a workflow YAML that was changed outside the default branch, also not through a pull request stacked on another branch, and a change of the default branch after the branch left it refuses nothing.
The device reads that fact and names it in the registration (`dispatch_pull.workflow`); the hub refuses `changed` and `new` (check H4c) and answers the reason, so the device refuses nothing by it.
The check protects the YAML (steps, permissions, exposed secrets); the dispatched workflow runs the branch's own code by design, which can use what the default branch's YAML exposes.
Whether the branch belongs to an open pull request of the session's task is decided by the hub from its own links of the task (`hub.pr_link`; check H4c, `src/agent_hub/operations/dispatch.py`), never by a device's records: the device names the link tags of the branch's open pull requests in the registration, and the hub answers the tag it matched.
The run is held to the checked head: a branch that moved after the check is refused before the dispatch, and a run GitHub started on another head is cancelled (on a GitHub Enterprise Server that answers `204`, only the refusal before the dispatch holds).
The identity needs Actions read and write and Contents read on the repository (a GitHub App: the repository permissions Actions and Contents, `docs/github-app-company-identity.md`).

- Sign: `github.workflow_dispatch` is refused `params_invalid` with "The parameters do not match the contract of github.workflow_dispatch (contracts/workflow-dispatch.json)"
  - Cause and fix: the pointer names the field: `/params` alone (with `repo` or `workflow`) - no entry for the pair: add one as above, or let a person start the workflow by hand; `/params/workflow` - the hard deny: rename the workflow; `/params/ref` - a release branch, a `refs/`, `heads/`, `tags/` or `remotes/` name or a SHA: name the pull request's head branch
- Sign: it is refused with "The workflow does not declare the trigger workflow_dispatch on the head of the branch"
  - Cause and fix: the workflow file on the pull request's head has no `workflow_dispatch` trigger: add it to the workflow in the repository
- Sign: it is refused with "The workflow file on the branch is no state <default branch> held" or "The branch added the workflow file, which <default branch> does not have"
  - Cause and fix: the hub refused the fact the device reported (reason `workflow_changed` or `workflow_new`): the pull request (or a branch it is stacked on) changes or adds the workflow: a person starts it by hand, or the session dispatches it once the change has reached the default branch
  - Cause and fix: the branch changed nothing but left the default branch at a commit of a branch merged into it (reason `workflow_changed`): merge the default branch into the branch and ask again
- Sign: it is refused with "The default branch moved more than 100 commits since the branch left it"
  - Cause and fix: the comparisons cannot tell whether the branch left the default branch at a state it held: merge the default branch into the branch and ask again
- Sign: it is refused with "The branch is not the head branch of an open pull request of this task in this repository"
  - Cause and fix: the hub has no link of the task for an open pull request of that branch: the pull request belongs to another task, is closed, comes from a fork, or its link is not registered yet (`POST /v1/device/pr-links` after `github.create_pull_request`, or a person links it to the task); a link registered under an earlier workgroup epoch does not match either
- Sign: it fails with "decision_missing: the hub's answer named no pull request of this task for the branch"
  - Cause and fix: the hub decided nothing for the dispatch - it runs before `limits.api` 4 (update the hub), or the link was removed between the registration and a repetition; nothing was started, ask again
- Sign: it fails with "GitHub started run <id> on <head> instead of the checked head, and cancelling it failed"
  - Cause and fix: a push reached the branch while the workflow was being started and the platform could not cancel the run: cancel it at the URL the sentence names
