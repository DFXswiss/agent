# ADR-113: Which GitHub account writes – always the person's own in the private organization, optionally a company account in workgroups

Status: Accepted (2026-12-01); amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05): the company
account of a team organization is a GitHub App owned by its GitHub organization, acting as `<slug>[bot]`; a person's
user token is no longer a company account (those records were removed on 2026-12-05), GitHub signs the App's commits
instead of a key of the record (sections 2 and 3), and the guard's `company_accounts` accepts bot logins (section 5);
amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05, [E-72](../KONZEPT.md#e-72) point
1B): "the person who gave the instruction" whose own account acts (sections 1 and 3) is the task owner, whose own
account acts only where released to the workgroup; the person of the turn is named as `Co-authored-by` and in the
audit only, and a typed turn or a turn without one known person names the task owner as co-author.
Amended before that by [ADR-628](628-github-identity-of-the-task-owner.md) (2026-12-04): "the person" whose own account writes is the task owner, not the person who gave the instruction; the co-author line still names the person who gave the instruction.

- [KONZEPT](../KONZEPT.md): [A15](../KONZEPT.md#a-15), [Idee 37](../KONZEPT.md#k-idee-37), [E-05](../KONZEPT.md#e-05), [E-04](../KONZEPT.md#e-04), [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: Which GitHub account writes: in a private organization every GitHub write uses the own connection of the task owner (ADR-628; before: of the person who gave the instruction), never a company or the operator's account;
  in a team organization an admin enables a company account per workgroup, tasks there may choose it (the workgroup may make it its default), and then the company account is author and committer, signs with its own key, opens the pull request and names the person as `Co-authored-by` when that person has an own GitHub account (without one the commit goes on without the trailer);
  the guard can require that trailer for listed company accounts

Builds on [ADR-053](053-operator-github-account.md) (the operator's account), [ADR-070](070-personal-connections-follow-the-instruction.md)
(a personal connection follows the person who gave the instruction) and [ADR-078](078-github-identities.md) (GitHub
identities, company accounts, choices and `github_default` per scope, author, committer, co-authors and the own signing
key).
Nothing of these is rebuilt; this decision narrows where a company account may act and makes the platform write
the co-author line of the person when one does (whenever the person has an own GitHub account to name).

## Context
The owner's wish of 2026-12-01, verbatim:

> „wenn agent.dfx.swiss über die private orga einen github commit oder pr macht, dann soll es immer der github account
> des users sein. wenn ein commit im workspace gemacht wird, dann soll es optional die möglichkeit geben dies mit einem
> unternehmeskonto zu machen, also pr wird dann in unserem fall von dfx eröffnet nicht von taprootfreak und der commit
> wird dann von dfx committet und taprootfreak ist nur co-autor“

What ADR-078 left open:
- In every organization a company account of the organization, the organization's or the workgroup's default and, as
  the last step, the operator's account could act – also in a private organization.
- A company account was usable in every workgroup of its organization; the organization could not keep it to some.
- A commit of a company account named the person only when the session listed `co_authors`; nothing required it.

## Decision

### 1. The private organization: always the person's own account
In a private organization (the `private` flag of its verified genesis; the hub's `org.private`) every `github.*`
write – commit, push, pull request, comment and every other type – acts with the own GitHub connection of the task
owner (ADR-628; until then of the person who gave the instruction, the acting user of ADR-070).
A company account, a
default and the operator's account are never chosen there and never a fallback:
- the runner's rule `identity.usable` answers nothing but `own` for a task of a private organization; the resolution
  of ADR-078 section 3 therefore skips every default and step 7, and an explicit choice of another record is
  `identity_forbidden`;
- without the owner's connection the operation waits for it (`github_not_connected`, held, E-05) – the existing card
  asks exactly the task owner (ADR-628);
- the hub refuses a company record as task choice, workgroup or organization default and enablement in a private
  organization (`403 identity_forbidden`) and denies the registration of an operation that names a company record for
  a task of a private organization (H2a, `rights_denied`), so an older runner cannot act with one there either.
  An organization whose verified log the runner has not loaded counts as private (fail closed).

> **Amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05, [E-72](../KONZEPT.md#e-72)
> point 1B):** the own connection that acts is the task owner's, and only while the owner released it to the
> workgroup (`use.wgs`); without it every GitHub step of a private organization is refused with that remedy, whoever
> instructs.
> The person of the turn is named in the audit only.

### 2. Team organization: a company account per workgroup
- **Where it lives.**
  A company account is the `github` credential record of the organization of ADR-078 section 1:
  sealed under a fresh epoch of the organization's `cred` key for the organization's devices only (KM-35), written
  only by an admin, readable by no browser and by no member – the admin who stores a version sees its body once.
- **Enablement.**
  An admin of the organization enables a company account for workgroups of that organization
  (`PUT /v1/github-identities/{id}/workgroups {wg_ids}`, the complete list; `github.enablement` audit; agent tool
  `github enable`; the web's company accounts screen).
  Only there may a task choose it, a workgroup make it its default
  and the organization's default act.
  Taking a workgroup off the list removes that workgroup's default when it names
  the account.
  Hub table `github_enablement (identity_id, wg_id)`; the device state carries `github_enablement` for the
  workgroups the device is assigned to; the runner keeps the last answer (a restart without the hub never acts with
  another account) and, while a hub has never sent the field, keeps the rule of ADR-078.
- **Default stays the person's own account.**
  Without a choice and without a default enabled for the workgroup, the
  person's own primary account acts (ADR-078 step 6).
  The workgroup may set an enabled company account as its default;
  the organization's default applies only in the workgroups it is enabled for.
- **Choice at task creation.**
  The web and the agent tool offer the own accounts and the company accounts enabled for
  the task's workgroup; the hub checks the same (`403 identity_forbidden`).
- **Who may use it.**
  Members of the organization in the enabled workgroups – as before, a member who may write in
  the workgroup; the runner checks membership from the verified log at every operation.
- **The operator's account** (ADR-053, ADR-078 section 7) stays the last fallback in team organizations (E-06); it is
  never used in a private organization.
  Used as that fallback – a record holding the operator's token that the task
  may use only as the operator's account, not as a company account enabled for its workgroup – it is no company
  account in the sense of section 3: it acts only for a person without an own GitHub account, who therefore cannot be
  named as co-author, so its commits follow ADR-078 as before.
  Where the operator's organization is the task's own and
  the record is enabled for the workgroup, it is that organization's company account and section 3 applies.
- **Migration.**
  Every company record a workgroup default, an organization default or a task choice names today is
  enabled for the workgroups it applies to, so these setups act as before.
  A company record named only per operation
  (`github_identity` of an operation or of `subagent.request`) is not enabled by the migration (the hub does not keep
  those choices); an admin enables it for the workgroup.

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** the company account of a team
> organization is a GitHub App owned by its GitHub organization (`agent-platform github connect --org <org> --app-id
> <id> --private-key <file>`), not the token of a person's GitHub user account; the records of that kind were removed
> on 2026-12-05.
> The web's company accounts screen registers none (it names the agent-tool command and the setup
> guide), and `github connect --org` without `--app-id` stores only the operator's account and refuses any other token
> (`github_app_refused`, reason `token_company`).
> Enablement and defaults stay as above; in a workgroup where the App is enabled and the default, every
> `github.*` type acts as `<slug>[bot]`, and a default that cannot be read holds the operation instead of falling back
> to the person's own account.
> Setup: `docs/github-app-company-identity.md`.

### 3. A commit of a company account
When the author or the committer of `github.commit` is a company record:
- author and committer are that same record (`identity_forbidden` otherwise) – the commit carries the account's login
  and its `<id>+<login>@users.noreply.github.com` address;
- it is signed with a key of the account (the SSH signing key of ADR-078 section 5, created at the connect with
  `signing_key: true`) – the record's own or, with FIX-02, that of another record of the same GitHub account the
  person may use; `signing: "none"` is `identity_forbidden`, an account without any key `identity_unavailable` –
  the admin connects it again with a signing key;
- the person who gave the instruction is the first `Co-authored-by: <login> <noreply address>` trailer, once, with
  the login of that person's own primary identity (never a copy of the operator's account).
  A person without such an
  identity - none, only a copy of the operator's account, or one of the same GitHub account as the company account -
  gets no trailer, and the commit goes on: the commit is the company account's either way, and a missing own account
  of one person must never block every task of a company account (amended after Release 45, where this rule refused
  all company commits of the operator's organization).
  Once the person connects an own account, the trailer names it.
  Further co-authors of the task follow as in ADR-078;
- the pull request of the task is opened by the same company account: every `github.*` type acts with the resolved
  identity, so push, pull request and comments are the company account's as well.
  The rule "exactly one person per instruction" (ADR-070) is unchanged: the acting user is the verified author of the
  turn's prompt, the co-author is that person.

> **Amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05, [E-72](../KONZEPT.md#e-72)):**
> the acting user decides no account any more; it is named as the first co-author and in the audit only.
> A turn
> typed into the window (whose writer is only a guess) and a turn without one known person name the task owner as the
> first co-author instead, so such a commit still carries the human trailer that section 5 lets a repository require.

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** for a GitHub App record the commit is
> created without author, committer and signature, so GitHub signs it and names the bot (`<slug>[bot] <<bot
> id>+<slug>[bot]@users.noreply.github.com>`) as author and committer; the record holds no signing key, and
> `signing: "none"` stays `identity_forbidden`.
> The trailer of the person and everything else of this section stay.

### 4. Audit
Every `operation.*` audit row already names the identity that acted (`github_identity`) and the person it acted for
(`triggered_by`, `on_behalf_of`, ADR-078 section 6, ADR-095); the operation rows carry both, so the web shows
"as <account>, triggered by <person>".
The enablement adds `github.enablement` (target the record; how many
workgroups, added, removed).

### 5. Guard and A38
The platform writes the co-author trailer itself; free text in the message still may not name an author
(`params_invalid`, ADR-078 section 4), and no trailer may name a tool or model (A38 attribution patterns).
The guard
gains the optional key `company_accounts` (GitHub logins) in the trusted `.github/pr-guard.json`: a pull-request
commit whose GitHub author or committer is a listed login must carry a `Co-Authored-By` trailer of a human – not a
configured tool or noreply address and not a company account itself – else `hard_fail` ("company account commit
without a human co-author").
Without the key nothing changes.
Since the runner no longer refuses a company commit of a
person without an own account (section 3), a repository that lists the account there is where the trailer stays
required: such a commit is made, and the guard fails it visibly on the pull request until the person connects an own
account and the commit is made again.
The runner does not read the repository's guard configuration.

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** `company_accounts` also accepts the bot
> login of a GitHub App (`<slug>[bot]`, case ignored).
> A commit whose GitHub author or committer is such a listed login
> needs the human trailer as above, and a bot is never that human: a trailer whose name or noreply address names a
> `[bot]` login does not count, listed or not.

### 6. Web
The company accounts screen of the organization shows per account the enabled workgroups and lets admins choose them;
in a private organization it says that every GitHub action uses the person's own account.
The workgroup's default
offers only enabled accounts.
The composer and the task show which account acts ("Automatic" names the account that
applies) and, for a company account, that it commits, signs and opens pull requests with the person as co-author.
The pull-request list shows which GitHub account opened each pull request (`opened_by` of `github.pull_status`).
Superseded in part by ADR-1316 (2026-12-15, work package P2): the device request `github.pull_status` is removed; `opened_by` is the `author` of the hub's row of the pull request ([ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)).
German and English.

## Consequences
- In a private organization a person without an own GitHub connection can no longer write through the operator's
  account; the operation asks that person to connect (E-05).
- A company record that a workgroup used only by naming it per operation, without a default or task choice, is
  `identity_forbidden` there until an admin enables it for the workgroup.
- A company account without a signing key can no longer commit; reconnecting it with `signing_key: true` creates and
  registers the key (it needs `write:ssh_signing_key`).
  (Since ADR-681 a company account is a GitHub App, which needs
  no signing key.)
- The key of a company account has the reach of its token: the organization's devices and, once, the storing admin.
  A device that leaves the organization may have read both; revoke them at GitHub (ADR-078).
  (For a GitHub App record
  this is the App's private key; revoke it in the App's settings, ADR-681.)
- Roll-out: the hub first (migration, endpoints, device state), then runners (`github.enablement` feature); the hub
  refuses a non-empty enablement while a device of the organization has not announced it (`409 peer_outdated`).
- Old browsers ignore `enablement`; they may offer a company account the hub then refuses with `identity_forbidden`.

## Alternatives considered
- A company account per organization without enablement: the owner wants it optional per workgroup.
- The person as author and the company account as committer: the owner wants the company account to commit and the
  person to be only a co-author.
- A GitHub-signed commit (`createCommitOnBranch`): no author choice (ADR-078 pre-study).
- Keeping the operator's account as fallback in private organizations: contradicts "immer der github account des
  users".
