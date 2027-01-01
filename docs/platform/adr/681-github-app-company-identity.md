# ADR-681: A GitHub App is the company identity of a team organization

Status: Accepted (2026-12-05); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05,
[E-72](../KONZEPT.md#e-72)): the person whose own account and defaults count (sections 3 and 4) is the task owner,
whose own account acts only where released to the workgroup; the acting person of a commit's trailer is the person of
the turn, the task owner for a typed turn or a turn without one known person, and the keeper's App merge commit names
the task owner.
Amended by [ADR-1052](1052-one-read-token-per-installation-and-repository.md) (2026-12-12): section
2 narrows each token to the permissions of its operation type for what the operation writes; every read of a client
for one repository (`GET`, GraphQL query, download) goes with one read token of the installation and repository that
holds every repository permission an operation type reads with, at `read` and narrowed to what the installation
grants, never a write, organization or `actions_variables` permission; a type that asks for more
(`github.approval_gate`) reads with its own token.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): for sessions on platform devices the central executor, not the runner, holds the App's private key and mints the installation tokens (§4, P4), and the organization's `cred` scope is rotated at the strip (§5, P6); on devices of an organization the runner keeps doing it until D-538-1 (§6).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper's merge (`github.keeper_merge`) and its watch of a pull request from a fork are gone; no platform commit is made on a task branch.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [A15](../KONZEPT.md#a-15), [Idee 37](../KONZEPT.md#k-idee-37), [E-05](../KONZEPT.md#e-05)
- Deviates from DESIGN.md: no
- Summary: A team organization registers a GitHub App owned by its GitHub organization as its company identity; the record holds the App ID and private key, sealed for the organization's devices only;
  the runner mints short-lived installation tokens per repository and operation, every `github.*` type of an enabled workgroup acts as `<slug>[bot]`, commits are made without author, committer and signature so that GitHub signs them, and the acting person is the `Co-authored-by` trailer.
  Amends ADR-027, ADR-078, ADR-082 §9.14, ADR-084, ADR-113 and ADR-352 and decides the App part of ADR-370 section 6.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-05, verbatim:

> „Also ein Workspace, wie zum Beispiel DFX, braucht eine eigene GitHub-Entität.
> Und alle GitHub-Sachen gehen
> grundsätzlich über diese GitHub-Entität, nicht über meinen.
> Das wäre falsch, wenn es über meinen gegangen wäre."

After a comparison of a machine user account with a GitHub App the owner chose the GitHub App ("ja").
A machine or
user account - also an existing admin account - is not the solution.

Until 2026-12-05 the company account of a team organization (ADR-078 section 1, ADR-113 section 2) was the token of a
person's GitHub user account: every device of the organization held a long-lived token of a person that also reached
that person's private repositories.
Those company records were removed on 2026-12-05.
ADR-370 section 6 had proposed
installation tokens of a GitHub App for reads only; this decision takes the App for every `github.*` type.

What GitHub documents (REST "Apps", "Authenticating as a GitHub App installation", "Git database / commits", "About
commit signature verification"; read 2026-12-05):

1. An App authenticates with a JWT (RS256, signed with its private key, `iss` the App's client ID or App ID, at most
   10 minutes) and exchanges it for an **installation access token** (`POST /app/installations/{id}/access_tokens`)
   that expires after one hour.
   The request may narrow the token to named `repositories` and to a subset of the
   installation's `permissions`.
   `GET /repos/{owner}/{repo}/installation` (JWT) names the installation of a repository.
2. Requests with an installation token act as the App's bot user `<slug>[bot]` (account type `Bot`): pull requests,
   comments and reviews are the bot's. An installation token has no `/user` (`403 Resource not accessible by
   integration`).
3. GitHub signs a commit an App creates through the API ("signed by GitHub", `verification.verified` true) only "if the
   request … contains no custom author information, custom committer information, and no custom signature
   information".
   Author and committer are then the bot, `<slug>[bot] <<bot id>+<slug>[bot]@users.noreply.github.com>`.
   `Co-authored-by` trailers in the message stay as written.

Point 3 for the REST commit endpoint with an installation token is what only the real service can prove; the probe
`scripts/probes/probe_github_app.py` (section 8) checks it.

## Decision

### 1. The company-account kind "GitHub App"
A company account (a `github` credential record owned by an organization, ADR-078 section 1) may hold a GitHub App
instead of a token.
Its body (`contracts/credentials/github.json`, second form) is:

- `source: "app"`, `login` `<slug>[bot]`, `user_id` the bot user's account ID, `created_at`, `scopes` `[]`;
- `app {app_id, client_id?, slug, private_key, installations[{id, account}]}`: the App ID, the client ID (the JWT's
  `iss` when present, else the App ID), the slug, the private key (RSA, PEM) and optionally installation IDs per GitHub
  account (an installation not listed is looked up per repository, point 1);
- no `token` and no `signing_key`: the record holds no long-lived token, and GitHub signs (section 4).

It is stored like every company record (ADR-078 section 1, KM-35, [E-50](../KONZEPT.md#e-50)): sealed under a fresh
epoch of the organization's `cred` key for the organization's devices only, written only by an admin of the
organization, readable by no browser and no member; the admin who stores a version sees the body once - the key file
the admin already holds.
Neither the key nor a JWT or an installation token is printed, logged or stored anywhere else.
A person's own record (owner a user) never holds the App form: such a record does not open for an operation.

The hub learns only the public part, `app {app_id, slug}` (the App's public page is `github.com/apps/<slug>`), next to
the metadata it already keeps (hub table `github_app`, written with the record's `PUT` by the admin, removed with the
record), so the CLI and the web can name the kind and the slug of a company account they cannot open.
A person's login
stays unknown to the hub (ADR-078 section 1).

### 2. Short-lived tokens
The runner mints the tokens (`agent_runner.github.app`, the JWT code of `agent_runner.ci.github` moved there and used by
both):
- the JWT for at most 10 minutes (60 s back for clock skew), the installation token per **(installation, repository,
  permission set)**, narrowed to the operation's repository and to exactly the permissions of the endpoints its path
  calls, pre-check included, as GitHub's "Permissions required for GitHub Apps" lists them (`metadata` read for every
  token; git refs, commits, trees, blobs, compare, contents, tarball and upload-pack `contents`; `GET /pulls/{n}`,
  the list of pull requests, their files, commits and reviews `pull_requests`; issues `issues`, an issue route on a
  pull request's number `pull_requests`; check runs `checks`; the combined status `statuses`).
  The table follows what
  GitHub enforces on a **private** repository: a public one answers every read to any token, so a read permission
  missing from the table shows only there.
  GitHub's list names `contents` as an alternative for `GET /pulls/{n}`, but
  GitHub refused that read to a token with `contents` alone on a private repository of a second organization, where
  `github.merge_base` failed while the App pushed and opened pull requests (PR #1002):
  `github.create_branch`, `github.commit`, `github.push`, `github.rebase`: `contents` write;
  `github.merge_base`: `contents` write and `pull_requests` read (it reads the pull request first);
  the keeper's merge (`github.keeper_merge`): `contents` write and `pull_requests` read (the open pull requests of
  the base for an ID series);
  `github.merge`: `contents` write and `pull_requests` read (the pull request), and what its gates read: `pull_requests` for separate duties, verdicts and GitHub
  approvals, `checks` and `statuses` for green checks and agent CI's gate (from the workgroup's settings); the
  migration check of a base that declares series reads the pull request's files with that `pull_requests` read
  (ADR-855);
  `github.create_pull_request`, `github.update_pull_request`: `pull_requests` write (labels through `PATCH
  /issues/{n}` of a pull request, which GitHub accepts with it), with a `body` also `contents` read (the comment
  gate reads `CONTRIBUTING.md`), with `draft` also `contents` write (GitHub refuses the GraphQL mutations
  `markPullRequestReadyForReview` and `convertPullRequestToDraft` to an installation token without it, `FORBIDDEN`);
  `github.comment`: `issues` write and `pull_requests` write - GitHub decides `POST /issues/{n}/comments` by `issues`
  when the number is an issue and by `pull_requests` when it is a pull request, and refuses `issues` alone there;
  which one a number is would need a read before the token (`GET /issues/{n}`, with a permission of its own) and a
  second mint for every comment, so both are asked and the token stays limited to the one repository; an A38 review
  comment (`text_rules.kind`) is counted only on a pull request, so it asks `pull_requests` write and `contents`
  read, without `issues` (the A38 guard's commits, compare, `REVIEW.md` and the pull request's files);
  `github.create_issue`: `issues` write; `github.update_issue`: `issues` write and `pull_requests` write, as a
  comment (it closes or reopens a pull request's number with `state` alone, GitHub decides that by `pull_requests`);
  `github.list_issues`: `issues` read; `github.get_issue`: `issues` read and `pull_requests` read (a pull request's
  number); `github.get_pull_request`, `github.list_pull_requests`, `github.list_reviews`, `github.list_commits`:
  `pull_requests` read, a brief `github.get_pull_request` also `checks` and `statuses` read; `github.get_checks`:
  `checks` and `statuses` read; `github.get_job_logs`: `actions` read, for a pull request `number` also
  `pull_requests` read and for a `ref` also `contents` read (the head commit whose runs it lists; ADR-552);
  `github.rerun`: `actions` write and `pull_requests` read (the run, the task's pull requests, the re-run);
  `github.workflow_dispatch`: `actions` write, `contents` read and `pull_requests` read (the task's pull requests,
  the workflow file on the head, the comparisons with the default branch, the branch's tip, the dispatch, its run and a cancel; ADR-1259);
  `github.checkout`, `github.bundle`: `contents` read; the background readers: the pull
  status with its migration check `contents` and `pull_requests` read, the outcomes
  `pull_requests` read (the moved-target check read so too until ADR-1316 P9b; the hub runs it now,
  `agent_hub.movedtarget`), the keeper's watch of a pull request from a fork and the conflict watch `contents` and
  `pull_requests` read, an upstream's tip `contents` read; any
  other type, and a token without repository (`github.list_repositories` reads `GET /installation/repositories`):
  `metadata` read alone.
  A test drives every type and variant through the GitHub double with each permission left
  out once (it must fail or be refused; for `github.comment` on an issue or on a pull request) and with the whole
  set (it must succeed).
  Commit statuses are never written.
  Workflow files:
  `workflows` write for every ref move of the App that brings a change below `.github/workflows/` - a push, a new
  branch, `github.merge`, the forced move of `github.rebase` and the keeper's merge, decided from the commits between
  the ref's old and new tip -, for every push, new branch and forced move whose new tip holds a file there that the
  default branch does not hold with the same content (addendum "A branch behind the default branch's workflows"),
  and for every tree the App writes with an entry below `.github/workflows/`: a
  `github.commit` whose tree entries reach there and each replayed tree of `github.rebase` that does (GitHub refuses
  `POST /git/trees` with such an entry to a token without it, `403 Resource not accessible by integration`); never
  for a commit or tree whose entries stay outside nor for anything else.
  A `403 Resource not accessible by integration`
  of an App token is a missing permission, not a missing installation: it ends `upstream_error` with a sentence that
  names what the token lacks of what the operation asked for (the installation does not grant it), or says that the
  operation asked too few - in the repository check, in every later read of a pre-check (`reach.forbidden`, also
  `access.client` and the merge's gates) and in every executor alike; a keeper merge that needs it while the installation does not grant it writes nothing and
  leaves the merge to the session.
  Tokens are kept in the daemon's memory only and renewed 5 minutes before they
  expire;
- the installation of the repository's owner from the record's `installations`, else `GET /repos/{repo}/installation`;
  a repository the App is not installed on is `repo_not_accessible` with the next step "install the App on the
  repository", and only GitHub's `404` of that lookup says so, also after a refused token (amendment of 2026-12-31)
  and after a `404` of the repository itself with a token GitHub minted for it (amendment of 2027-01-01);
- every client of the record keeps the rate gate of its installation (`installation:<id>`, HOT-52);
- the identity check of ADR-078 section 4 is `GET /app` with the JWT naming the record's `app_id` (instead of `GET
  /user`), once per record version.

### 3. Default of the organization
An admin enables the App for workgroups (`github enable`, ADR-113 section 2) and makes it the workgroup's or the
organization's default (`github default set`).
In those workgroups every `github.*` type of a task - reads, branch,
commit, push, pull request, comments, reviews, merge base, rebase, status, the A38 review comment - acts as the App:
the default is resolved before the task owner's own account (ADR-078 section 3 steps 4-5; the human H is the task
owner since ADR-636), and a default the task owner may use that cannot be read holds the operation, never falling back
to a person's account.
Only an explicit choice of the task, session or operation (steps 1-3) that the task owner may
use acts otherwise.
A private organization never uses it: the
hub refuses storing the App form, its enablement and a default there (`403 identity_forbidden`), and the runner's
`usable` answers only `own` (ADR-113 section 1 unchanged).

Roll-out: runners announce the feature `github.app`; the hub refuses storing the App form for an organization while an
active device of the organization has not announced it (`409 peer_outdated`), so an old runner never holds a record it
cannot use.

### 4. Commits of the App
A `github.commit` whose committer is an App record:
- author and committer are that record (`identity_forbidden` otherwise, as for every company account, ADR-113 section
  3); `signing:"none"` is `identity_forbidden` (GitHub signs every such commit);
- the commit is created through `POST /repos/{repo}/git/commits` with the installation token and **without** `author`,
  `committer` and `signature`, so GitHub signs it as the bot; the result passes GitHub's `verification` on as before;
- the person of the turn (the task owner for a typed turn or a turn without one known person, ADR-636) is the first
  `Co-authored-by` trailer with the login of that person's own primary identity, as in ADR-113 section 3 - none when
  the person has none, and the commit goes on.
  Further co-authors as in ADR-078.

**FIX-03 ("signed or refused")** counts a commit of an App record as signed: the App record is a signer of its
commits, `signing` is `"github"` in the pre-check data, and the resolution's preference for a signing identity
(ADR-078 addendum) may take an App record the person may act with whose installation may write the repository
(`contents: write` in the installation's permissions).

### 5. Pull requests, comments, A38
Pull requests, reviews and comments are created with the installation token, so GitHub names `<slug>[bot]` as their
author; `opened_by` of `github.pull_status` shows the bot login.
Superseded in part by ADR-1316 (2026-12-15, work package P2): the device request `github.pull_status` is removed;
`opened_by` is the `author` of the hub's row of the pull request (ADR-1137), which names the bot login as well.
The A38 check of a review comment takes the poster's
account ID from the record (`user_id`, the bot) instead of `GET /user`, which an installation token cannot read.
The
guard's `company_accounts` (`.github/pr-guard.json`, ADR-113 section 5) accepts bot logins (`<slug>[bot]`), and a
commit whose GitHub author or committer is such a listed login needs the human `Co-Authored-By` trailer as before; the
bot is never counted as that human.

### 6. CLI, web, audit
- `agent-platform github connect --org <org> --app-id <id> --private-key <file> [--client-id <id>] [--installation
  <id> ...] [--identity <record>]` (admins): the tool reads the key, asks GitHub with the JWT for the App (`GET /app`:
  ID, slug, owner - an App owned by a user account is refused), the bot user (`GET /users/<slug>[bot]`) and its
  installations, and seals and stores the body as a company record with `app {app_id, slug}`; it prints the record ID,
  slug and installations, never the key or a token.
- `github accounts` lists such a record as `company` with `kind: "github_app"`, `slug`, `app_id` and its enabled
  workgroups; the web's company accounts screen shows the same (German and English).
- Audit: unchanged - every operation names the identity that acted (`github_identity`) and the person who triggered it
  (`triggered_by`); the web and `task operations` name an App identity by its slug.

### 7. What changes for ADR-027, ADR-078, ADR-082, ADR-084, ADR-113, ADR-352 and ADR-370
- ADR-027 section 1 (commits): a commit of a GitHub App record carries no SSH signature of its own; GitHub signs it.
- ADR-084 section 4 (identity and attribution of the merge commit): with a GitHub App record the merge commit carries no
  author, committer or own signature; GitHub signs it as `<slug>[bot]` with the person of the turn as
  `Co-authored-by` (the task owner for a typed turn or a turn without one known person, ADR-636).
- ADR-352 amendment "Signed": the keeper's merge commit of a GitHub App record carries no author, committer or
  signature (GitHub signs it as `<slug>[bot]`, the task owner is `Co-authored-by`) and needs no signing key; a merge
  that brings a change below `.github/workflows/` the installation lacks `workflows` for writes nothing and ends
  `behind` with the path `.github/workflows/` and the notice `NO_WORKFLOWS`.
- ADR-082 §9.14 (company GitHub accounts): the `next` of a GitHub App record a revoked agent wrote is `github connect
  --org <org> --app-id <app_id> --private-key <file> --identity <record>`; `--org --identity` alone applies only to the
  operator's account; the web shows that agent-tool command instead of a reconnect.
- ADR-078 section 1: a company record may hold the App form; section 4/5: an App commit carries no author, committer or
  own signature; addendum FIX-03: an App commit counts as signed.
  Section 1 (`github.connect` for an organization): a
  device ends a `github.connect` whose `org_id` is not the operator's organization with `flow_unavailable`, right after
  the admin check and before any call to GitHub; the flow "as for a user" runs only for the operator's organization.
- ADR-113 section 2: the company account of a team organization is a GitHub App; a person's user token as company
  account is no longer the way (the records of that kind were removed on 2026-12-05): the web no longer offers to
  connect a token as a company account, and `github connect --org` without `--app-id` stores only the operator's
  account of ADR-078 section 7 (`source:"operator"`) and refuses any other token (`github_app_refused`), storing
  nothing.
  The device refuses first: a `github.connect` with an `org_id` that is not the operator's organization
  (`operator.for_org`) ends `flow_unavailable` right after the admin check, before any call to GitHub - no device
  code, no token minted or checked, no signing key registered, nothing remembered for revocation - and the agent tool
  reports it as `github_app_refused` (`token_company`); the tool's check of the body stays for an older device that
  still runs the flow.
  Section 3: for an App the signature is GitHub's, not a key of the record.
- ADR-370 section 6: the App part is decided - for every type, not only reads, and per organization (its own App), not
  one platform App.

### 8. What only the real service proves
The GitHub double (`agent_doubles.github`) serves the App JWT, installation tokens narrowed to repositories and
permissions, `GET /app`, `GET /repos/{repo}/installation`, bot-signed commits and pull requests opened by the bot, and
the tests prove the runner against it.
The probe `scripts/probes/probe_github_app.py` (run by an admin after the merge
with a test App on a test repository) shows what only GitHub can: that a REST commit with an installation token and no
author, committer or signature is `verified` with reason `valid` and attributed to `<slug>[bot]`; that the same commit
with an author is `unsigned`; that a `Co-authored-by` trailer is kept and names the person; that a narrowed token is
refused for another repository; that `GET /user` with an installation token is refused; that a pull request opened
with it is the bot's; and that a comment and an issue update on that pull request's number are refused with `issues`
write alone and accepted with `pull_requests` write (section 2).

## Consequences
- No device holds a person's long-lived token for a company account; a leaked device holds the App key of its
  organization, which an admin revokes at GitHub (the App's settings, "Private keys") and replaces with `github
  connect --app-id ... --identity <record>`.
- Installation tokens have their own rate limit per installation; the person's quota is no longer spent on company
  work.
- A repository the App is not installed on cannot be written as the company; the operation names the installation as
  the next step.
- The setup guide is `docs/github-app-company-identity.md`.

## Alternatives considered
- A machine user account: a user account with a long-lived token, rejected by the owner.
- One platform App for every organization (ADR-370 section 6): the organization would not own its identity.
- `createCommitOnBranch` (GraphQL): also GitHub-signed, but a second commit path that moves the branch itself.

## Addendum of 2026-12-24: a branch behind the default branch's workflows
Until now the token of a ref move asked for `workflows` only for a change between the ref's old and new tip.
GitHub also compares the new tip's files below `.github/workflows/` with the default branch's.
It refuses the move without `workflows: write` when the new tip holds a file there that the default branch does not hold with the same content.
So once the default branch changed a workflow, every push to a branch from before that change was refused with `403 Resource not accessible by integration`, also a push of one commit that changes no workflow.
A new branch at an older commit of the default branch's own history was refused the same way.
GitHub names the rule in its description of `POST /repos/{owner}/{repo}/releases` ("adds or modifies any file under .github/workflows/ relative to the repository's default branch").

`push.workflows_between` therefore also compares the two lists of `.github/workflows` (`GET /repos/{repo}/contents/.github/workflows` at the new tip and at the default branch) when the move itself brings no change there.
It holds for `github.push`, `github.create_branch` and the forced move of `github.rebase`.
A file only the default branch holds asks for nothing, as GitHub's description says; that case was not tried against GitHub.
Every other ref move keeps its token without `workflows`.
The App and its installation do not change: the installation grants `workflows` already.
