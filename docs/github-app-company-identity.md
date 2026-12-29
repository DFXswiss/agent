# GitHub App as company identity

A team organization on agent.dfx.swiss acts at GitHub through its own GitHub App, not through the account of one of
its people ([ADR-681](platform/adr/681-github-app-company-identity.md)). In the workgroups where an admin enables the
App and makes it the default, every GitHub step of a task - reads, branches, commits, pushes, pull requests, comments,
reviews - acts as the App's bot user `<slug>[bot]`. GitHub signs the App's commits, and the person who gave the
instruction is named in a `Co-authored-by` trailer - the task owner for a turn typed into the window and for the
platform's own merge commits ([ADR-636](platform/adr/636-the-agent-acts-as-the-agent-of-its-task.md)).

> Target of [ADR-538](platform/adr/538-a-runner-is-only-hardware.md) (rule E-62): for sessions on platform devices the
> central executor of the platform holds the App's private key and mints the installation tokens, never a runner
> device; "the runner" and "the organization's devices" below describe the state built today (from P6 the platform
> devices among the readers of the key are the central executors only).

This guide is for an admin of the organization on agent.dfx.swiss who is also an owner of the GitHub organization (or
one of its GitHub App managers). The examples use placeholders: `example-org` for the GitHub organization,
`example-agent` for the App's slug, `<org_id>`, `<wg_id>` and `<identity_id>` for IDs of the platform.

A private organization on agent.dfx.swiss never uses a company identity: every GitHub step there acts with the own
account of the task owner, where the owner released it to the workgroup
([ADR-113](platform/adr/113-github-account-private-org-and-company.md) section 1,
[ADR-636](platform/adr/636-the-agent-acts-as-the-agent-of-its-task.md)). The hub refuses the App there
(`identity_forbidden`).

## 1. Create the App at GitHub

Create the App under the GitHub **organization**, not under a user account: GitHub organization → Settings →
Developer settings → GitHub Apps → New GitHub App. The platform refuses an App owned by a user account.

| Field | Value |
|---|---|
| GitHub App name | the name tasks appear under, for example `example-agent`; GitHub derives the slug from it and the bot user is `example-agent[bot]` |
| Homepage URL | any page of the organization |
| Callback URL, "Request user authorization (OAuth) during installation", device flow | leave empty and off: the App never acts for a user |
| Webhook | switch **Active** off; the platform needs no webhook |
| Where can this GitHub App be installed? | **Only on this account** |

**Repository permissions** - only these:

| Permission | Access | Why |
|---|---|---|
| Metadata | Read-only | mandatory for every App |
| Contents | Read and write | write: branches, commits, pushes, merges, rebases, merge bases; read: checkouts, bundles, the `CONTRIBUTING.md` of a pull request's body and what the A38 guard reads for a review comment (commits, compare, `REVIEW.md`) |
| Pull requests | Read and write | write: opening and updating pull requests (also their labels), comments on a pull request (GitHub decides these by Pull requests, not Issues); read: pull requests, their files, commits and reviews (also the merge rules' commits and approvals) |
| Issues | Read and write | write: opening and updating issues, comments on an issue; read: issues and their comments |
| Checks | Read-only | the check runs of a commit: `github.get_checks`, the `brief` answer of `github.get_pull_request` and the gates of `github.merge` (green checks, agent CI) |
| Commit statuses | Read-only | the combined status of a commit, for the same three; no task posts commit statuses |
| Actions | Read and write | read: the runs, jobs and logs of failed jobs (`github.get_job_logs`); write: re-running a run of a task's own pull request or, outside the repositories the hub coordinates, of another branch (`github.rerun`, ADR-3800), the re-run an admin orders (`workflow-run rerun`) and starting an allowed workflow on its branch (`github.workflow_dispatch`, ADR-1259) |
| Workflows | Read and write | when the repositories have workflow files that change on the base or in tasks (see below) |

The App needs these permissions. The runner mints two tokens for an operation on a repository, each narrowed to that
one repository and to what the installation grants: the operation's own token, which holds only what its operation
calls (for example a commit Contents write, a listing of the App's repositories Metadata alone) and does every write,
and the repository's read token (ADR-1052), which every operation on the repository shares for its reads - every
repository permission above at read (not Workflows, not Actions variables, no organization permission), writing
nothing. `github.approval_gate` and an operation without a repository read with their own token. An App without Checks and Commit statuses read cannot read
the checks of a private repository, its brief pull request answers carry no checks, and `github.merge` fails where the
workgroup requires green checks or agent CI gates the merge. An App without Actions read cannot read job logs
(`github.get_job_logs`), one without Actions write cannot re-run (`github.rerun`) or start a workflow
(`github.workflow_dispatch`); they answer `repo_not_accessible`
with the access step of ADR-077.

The runner asks for Workflows write for every move of a branch by the App that brings a change under
`.github/workflows/`, compared between the branch's old and new tip: a push, a new branch, `github.merge`, the forced
move of `github.rebase` and the platform's merge of the base into a pull request's branch. It never asks for it for a
commit (GitHub checks it when the branch moves, not when the commit is written) nor for any other operation. Grant
Workflows read and write when the repositories have workflow files that change on the base or in tasks: otherwise
GitHub refuses those pushes, new branches, merges and rebases, and the platform leaves the merge of the base into a
pull request's branch to the task.

**Organization permissions** and **Account permissions**: none. Subscribe to no events.

Create the App, then note its **App ID** (and, optionally, its **Client ID**) from the App's General page.

## 2. Generate a private key

On the App's General page, "Private keys" → **Generate a private key**. GitHub downloads a `.pem` file once. Keep it
only until you registered it on the platform (section 4), then delete the file: the platform holds the key sealed for
the organization's devices, and neither a browser nor a member can read it back.

## 3. Install the App on selected repositories

App page → **Install App** → the GitHub organization → **Only select repositories** → choose the repositories tasks
may work on. Do not choose "All repositories" unless every repository of the organization is meant for tasks. The
platform narrows each token to the one repository anyway (the operation's token to the permissions of the operation,
the read token to read permissions, section 1); the installation decides
which repositories the App can reach at all.

A repository the App is not installed on cannot be written as the company: such an operation is refused
`repo_not_accessible`, and its next step is to install the App on that repository.

The installation ID is the number at the end of the installation's settings URL
(`https://github.com/organizations/example-org/settings/installations/<id>`). You may pass it at registration; without
it the platform looks the installation up per repository.

## 4. Register the App on the platform

With the agent tool, as an admin of the organization:

```sh
agent-platform github connect --org <org_id> --app-id <app_id> --private-key ./example-agent.private-key.pem
# optional: --client-id <client_id> (used as the JWT issuer), --installation <installation_id> (repeatable)
```

The tool reads the key file, asks GitHub with a short-lived JWT for the App (ID, slug, owner), its bot user and its
installations, seals the record for the organization's devices and stores it as a company account. It prints the
record ID (`<identity_id>`), the slug and the installations - never the key or a token. The hub learns only the App ID
and the slug.

The agent tool is the only way to register it: the web's company accounts screen shows the command and this guide but
connects nothing, and a person's token is never a company account - `github connect --org` without `--app-id` stores
only the operator's account and refuses any other token (`github_app_refused`, reason `token_company`). For an
organization that is not the operator's the device refuses such a request before it asks GitHub anything: no sign-in
code, no token, no signing key.

The organization's devices must run a runner version that knows GitHub Apps: while one active device of the
organization has not announced the feature `github.app`, the hub refuses the record (`peer_outdated`). Update that
device and run the command again.

```sh
agent-platform github accounts
```

lists the record as `company` with `kind: "github_app"`, its `slug`, `app_id` and the workgroups it is enabled for.
The web shows the same on the organization's company accounts screen.

## 5. Enable it and make it the default

```sh
agent-platform github enable --identity <identity_id> --wg <wg_id>          # the complete list of workgroups; --none: none
agent-platform github default set --org <org_id> --identity <identity_id>   # or --wg <wg_id>; --none clears it
```

In an enabled workgroup whose default (its own, or the organization's) is the App, every `github.*` operation of a task
acts as the App. A default that a device cannot open yet holds the operation; it never falls back to a person's account.
Only an explicit choice of the task, session or operation acts otherwise.

## 6. Check it

1. In a task of an enabled workgroup, request `github.list_identities`: the App is listed, applies now, and its
   `signing` is true.
2. Let the task commit and push a test change to a branch of an installed repository: at GitHub the commit shows
   **Verified**, author and committer are `example-agent[bot]`, and the trailer names the person who gave the
   instruction, or the task owner for a turn typed into the window (when that person has an own GitHub account
   connected on the platform).
3. The pull request of the task is opened by `example-agent[bot]`.

A repository that runs the A38 guard lists the bot login in `company_accounts` of its trusted `.github/pr-guard.json`
on the default branch (for example `"company_accounts": ["example-agent[bot]"]`); the guard then requires a human
`Co-Authored-By` trailer on every commit of the bot, and never counts a bot as that human
([A38 guard](a38-guard.md#company-accounts-need-a-human-co-author)).

## 7. Rotate the key

1. At GitHub, App page → "Private keys" → **Generate a private key** (the old one keeps working meanwhile).
2. Register the new key on the same record:

   ```sh
   agent-platform github connect --org <org_id> --app-id <app_id> --private-key ./new.private-key.pem --identity <identity_id>
   ```

3. At GitHub, delete the old key. Delete the new key file.

Do the same at once when a device of the organization may have leaked its key: the old key stops working the moment it
is deleted at GitHub.

## 8. Remove it

```sh
agent-platform github remove --identity <identity_id>
```

removes the record, its enablement and every default that names it; tasks of those workgroups act with the task owner's
own account again, where the owner released it to the workgroup. At GitHub, uninstall the App (organization → Settings → GitHub Apps → Configure → Uninstall) or delete it
(App page → Advanced → Delete GitHub App).

## 9. Probe against the real service

What only GitHub can show is checked by `scripts/probes/probe_github_app.py`, run by an admin after the merge, never in
CI: with a **test App** installed on a **test repository** (not a production repository and not the organization's
company App; the test App needs the repository permissions Contents, Pull requests and Issues, each read and write)
it makes a REST commit with an installation token and no author, committer or signature and prints
GitHub's verification (expected `verified`, reason `valid`, attributed to `<slug>[bot]`), the same commit with an
author (expected `unsigned`), whether a `Co-authored-by` trailer is kept, that a token narrowed to the test repository is
refused for another repository, that `GET /user` with an installation token is refused, that a pull request opened
with it is the bot's, and that a comment and an issue update on that pull request's number are refused with a token of
Issues write alone and accepted with one of Pull requests write (why `github.comment` asks both). Its usage and options are in the script's `--help`; it prints no key and no token.
