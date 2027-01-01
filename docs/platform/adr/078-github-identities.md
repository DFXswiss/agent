# ADR-078: GitHub identities – several accounts, choice per operation, session and task, defaults per organization and workgroup, author, committer, signature and co-authors

Status: Accepted (2026-11-24); amended by [ADR-113](113-github-account-private-org-and-company.md) (2026-12-01): in a
private organization only the own record of the person who gave the instruction acts (no company record, no default,
no operator's account); in a team organization a company record acts only in the workgroups an admin enabled it for;
a commit of a company record has it as author and committer, is signed with its key and names that person as
`Co-authored-by`; amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05): a company record may hold a
GitHub App of the organization instead of a token, it acts as `<slug>[bot]` with short-lived installation tokens, and
its commits carry no author, committer or own signature, so that GitHub signs them (sections 1, 4, 5 and the
addendum); amended by [ADR-636](636-the-agent-acts-as-the-agent-of-its-task.md) (2026-12-05,
[E-72](../KONZEPT.md#e-72) point 1B): the human H of section 2 is the task owner, whose own records act only while
released to the workgroup.
Amended before that by [ADR-628](628-github-identity-of-the-task-owner.md) (2026-12-04): the human H of section 2 is the task owner, not the person who gave the instruction; another person's own record is never used.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §7: the operator's token file is replaced by a GitHub identity record of the operator; and the device that opens identity records, holds their signing keys and signs commits is the central executor for sessions on platform devices, never a runner device of the platform (ADR-538 §2, §4, P4;
devices of an organization keep this decision until D-538-1).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): an identity decides who acts, never whether the task may; every identity is bound to the repositories assigned to the workgroup, in place of the optional list.

- [KONZEPT](../KONZEPT.md): [Idee 31](../KONZEPT.md#k-idee-31), [Idee 37](../KONZEPT.md#k-idee-37), [Idee 42](../KONZEPT.md#k-idee-42), [§16 Punkt 7](../KONZEPT.md#k-16-b7)
- Deviates from DESIGN.md: yes (as ADR-015)
- Summary: GitHub identities: several accounts per user, company accounts readable by the organization's devices only, choice per operation, session and task, defaults per organization and workgroup, separate author, committer, co-authors and own SSH signing key; the operator's account becomes a company account

## Context
- [Idee 37](../KONZEPT.md#k-idee-37): a connected GitHub account can be chosen for a pull request; defaults per
  organization and workgroup; commits can carry the company identity, individual employees or several contributors;
  author, committer, signature and co-authors are distinct; the actual trigger stays traceable.
  [Idee 31](../KONZEPT.md#k-idee-31) and [Idee 42](../KONZEPT.md#k-idee-42): main agents and subagents may use
  different identities. [§16 Punkt 7](../KONZEPT.md#k-16-b7) lists GitHub identities as still to be checked.
- Rules: [E-06](../KONZEPT.md#e-06) (approved users work with the operator's account at once – stays the default),
  [E-05](../KONZEPT.md#e-05) (a missing connection is requested, not explained), [E-11](../KONZEPT.md#e-11) (nothing
  must be approved first), [E-04](../KONZEPT.md#e-04) (everything also without a browser),
  [A15](../KONZEPT.md#a-15) (GitHub actions only with identities the instructing human may use).
- Built before: one `github` credential per user (`hub.credential UNIQUE (owner_id, kind)`), every operation uses the
  task owner's credential ([ADR-015](015-github-app-device-flow-rest-only.md)), the operator's token is copied into
  the credential of every approved user ([ADR-053](053-operator-github-account.md)), and `github.commit` sends only
  `message`, `tree` and `parents`, so GitHub sets author and committer from the token and nothing is signed.

## Pre-study: what GitHub does with commits made through the API (stage a)
From GitHub's public documentation (REST "Git database / commits", "About commit signature verification", GraphQL
"commits", REST "SSH signing keys" and "GPG keys"; read 2026-11-24) and the GitHub double:

1. **No GitHub signature for REST commits made with a user token.**
   GitHub signs commits made in its web interface,
   commits of the GraphQL mutation `createCommitOnBranch` ("automatically signed by GitHub … marked as verified") and
   bot commits of a GitHub App, the latter only "if the request … contains no custom author information, custom
   committer information, and no custom signature information".
   A REST commit (`POST /repos/{r}/git/commits`) with an
   OAuth, App user or personal token and no `signature` is `verification.reason = "unsigned"`.
   `createCommitOnBranch`
   "does not support specifying the author or committer" – a GitHub signature and a chosen author exclude each other.
   (ADR-681 uses exactly the App case: a REST commit with an App's installation token and no author, committer or
   signature, which GitHub signs as the bot.)
2. **Author and committer are free fields of the REST call.**
   `author {name, email, date?}` defaults to the
   authenticated user, `committer` to the author.
   GitHub stores any values; it links a commit to an account by the
   email address (the account's verified addresses, including its `<id>+<login>@users.noreply.github.com` address).
   `Co-authored-by:` trailers in the message are GitHub's way to name further authors (GraphQL `Commit.authors`:
   "based on the git author and the Co-authored-by message trailer").
3. **An own signature travels in the `signature` field** ("added to the gpgsig header of the created commit", computed
   over the commit object exactly as it is written – tree, parents, author and committer lines with dates, empty line,
   message).
   The REST page documents an ASCII-armoured PGP signature; GitHub verifies SSH signatures of commits too
   (signing keys of type SSH) and lists `unknown_signature_type` as a reason, so whether the REST field takes an SSH
   signature is the one point only the real service can prove.
   It shows `verified: true` when the key is a signing key
   of the account whose verified email is the committer email.
   Registering a key: `POST /user/ssh_signing_keys`
   (classic scope `write:ssh_signing_key`) or `POST /user/gpg_keys` (`write:gpg_key`); neither the App of ADR-015
   nor a token with only `repo` has these scopes.

The proof against the real service is the script `scripts/probes/probe_github_identity.py` (run by the operator after the
merge in a test repository; this package uses no real account): it creates commits (a) without signature, (b) with
author ≠ committer and two `Co-authored-by` trailers, (c) with an SSH signature of a key it registers and deletes
again, and prints GitHub's `verification`, the attribution of each and whether GitHub's commit ID equals the one the
runner computes for the signed object (the byte-exact form of the signed commit).

## Decision

### 1. An identity is a `github` credential record
- A **GitHub identity** is one `github` credential record (04-crypto §4.4), named by its record ID.
  An owner may hold
  several (`UNIQUE (owner_id, kind)` stays for every other kind).
  The owner is a **user** (a personal account) or an
  **organization** (a company account, e.g. the operator's).
  The hub sees what it saw before – ID, owner, kind,
  version, epoch, times – plus which record is a user's primary one; never a login or token.
- **Primary record.**
  Each user has at most one primary `github` record (`credential.is_primary`).
  The migration
  marks every existing record primary, so nothing changes for anybody.
  A user's first record becomes primary; another
  one only when the user says so (`PUT /v1/github-identities/{id}/primary`).
  Deleting the primary record promotes
  none.
  Every endpoint of before (`/v1/me/credentials/{kind}`, `/v1/device/credentials/{owner}/{kind}`, the rotation)
  addresses the primary record only, so an old browser or runner keeps working with exactly the account it knew;
  after its deletion they answer `404` as after a disconnect.
  Further accounts and company accounts live behind
  `/v1/github-identities/{id}` and `/v1/device/github-identities/{id}` (03-api §4.8).
- **Company accounts** live in the `cred` scope of their **organization** (`scope_id` = the organization; format
  unchanged, `k_cred = HKDF(CK_e, salt, P‖"credential")` with the organization's credential key): its readers are
  **devices only** – every active device that is a member of the organization and assigned to one of its workgroups
  (key model KM-35: never every member, and not one user's `CK`, which would not survive that user).
  They are
  **authored only by an admin** of the organization (browser or agent tool; since [ADR-432](432-any-number-of-orchestrators.md) a new pairing replaces no agent, so a record stops being usable only when its author is revoked explicitly: Contradicts [E-50](../KONZEPT.md#e-50) (everything stored centrally) in that case, open in [KONZEPT part D](../KONZEPT.md#d-offen)).
  An admin writes each version under a
  **fresh epoch**: it creates the key, wraps it for every reader device, seals the record and forgets the key, so it
  cannot read the record back; the hub stores epoch, wraps and record in one transaction (`PUT
  /v1/github-identities/{id}` with `key {epoch, wraps}`).
  Devices holding an epoch wrap it to devices assigned later
  (catch-up, 04-crypto §5.11).
  A device that stops being a reader keeps what it already held, as for every key; each
  later version uses a new epoch it does not get.
  A `github.connect` for an organization (`org_id` in the plaintext
  of the request, accepted from admins only) runs on the device as for a user, but the device stores nothing: its
  final answer – end-to-end encrypted to the requesting admin – carries the credential body, which the admin's client
  seals as above.
  Readers accept a company record only when its author is an active admin of the organization in the
  verified log.
  Browsers see company accounts by metadata only (record ID, organization, times).
- **Reconnecting updates the record** (same ID, version + 1): a `github.connect` may name the record to fill
  (`identity_id`, the "reconnect" of a listed account); without it the device updates the primary record when it holds
  the same GitHub account, creates the primary record when there is none and otherwise adds a record.
  For a company
  account the admin's client does the same with the organization's records.
- Body (`contracts/credentials/github.json`, additive): `name` (display name, optional), `source` adds `operator`,
  `signing_key {alg:"ssh-ed25519", seed, public, github_key_id?}` (optional, §5).

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** a company record may hold a GitHub App
> owned by the organization's GitHub organization instead of a token (`source:"app"`, `login` `<slug>[bot]`, `app
> {app_id, client_id?, slug, private_key, installations}`, no `token`, no `signing_key`).
> It is sealed and written
> exactly as above; the hub additionally learns `app {app_id, slug}`.
> A person's own record never holds that form.
> An admin registers it only with the agent tool (`github connect --org <org> --app-id <id> --private-key <file>`); the
> browser connects no company account.
> A `github.connect` for an organization (the device-flow or token way above)
> stores only the operator's account of section 7 (`source:"operator"`); any other token is refused
> (`github_app_refused`, reason `token_company`) and nothing is stored, so a person's token is never a company account.
> The device itself ends a `github.connect` whose `org_id` is not the operator's organization with `flow_unavailable`,
> right after the admin check and before any call to GitHub, so the flow "as for a user" above runs only for the
> operator's organization.
- **Rotation of a user's `CK`.**
  The rotation must contain the primary records as before; non-primary `github`
  records that an old browser does not know may be left out and keep their epoch, and a current client re-seals them
  under the new epoch at once (rewrap job).
  A removed device can thus read such a record until it is re-sealed –
  the same window as for every record that was readable before the rotation.

### 2. Who may use an identity
For an operation of a task in organization O, an identity is **usable by** the acting human H when it is
- H's own (owner = H), or
- a company account of O (H is an active member of O, verified log), or
- the operator's account (§7), when H is an active member of the operator's organization.

Never another person's personal account and never the account of an organization other than O or the operator's.
The **acting human** H is the acting user of [ADR-070](070-personal-connections-follow-the-instruction.md): the
verified author of the prompt that started the session's current turn, stamped on the operation when it is received
(a child session takes the acting user of its request).
Without an acting user the operation uses no identity at all
and is rejected with `github_not_connected` (ADR-070); it never falls back to the task owner.
`credentials/acting.py`
stays the only module that opens a personal record for an operation.
The runner decides from its verified logs; the
hub checks the same rule leniently where it stores a choice (`identity_forbidden`).

### 3. Choice and defaults
For each `github.*` operation the runner takes the first of:

1. the operation's parameter `github_identity`;
2. the session's identity (set by `subagent.request` with `github_identity`; a subagent without one inherits its
   parent's at creation);
3. the task's identity (chosen at creation or changed later by a writer of the workgroup);
4. the workgroup's default, 5. the organization's default (company accounts of that organization only);
6. H's own primary identity;
7. the operator's account (§7).

An explicit choice (1–3) that H may not use is rejected (`identity_forbidden`, not held); one whose record is gone or
does not open is `github_not_connected` and held like a missing connection (ADR-066), and so is a default whose
record cannot be opened yet (for example before the device received the key's epoch): reconnecting the account
restores the same record ID (§1), or a writer changes the task's choice.
A default that H may not use is skipped.
The
hub deletes defaults together with their record (since rule [E-66](../KONZEPT.md#e-66) the live rows go, and the
record's metadata, its defaults and enablements stay in `hub.row_history`, never the sealed `ct`).
Without any usable identity the operation is held for the
connection as before (E-05) - on a device that may receive H's credential key (a `cred` reader of H in the verified
logs, judged again after bringing the logs up to the hub's heads); on any other device H's connection can never
arrive, and the operation is rejected at once with `identity_unavailable`, naming the causes and their repairs
(ADR-082 §9.1, 2026-12-02).

Choices and defaults are hub columns (`task.github_identity`, `session.github_identity`, `github_default (scope,
scope_id)`), set through `POST /v1/tasks`, `PUT /v1/tasks/{task}/github-identity` (writers of the workgroup),
`PUT /v1/github-defaults/org/{org}` (org admins) and `PUT /v1/github-defaults/wg/{wg}` (org admins and writers of the
workgroup).
The desired state of a device carries them (`sessions[].github_identity`, `.task_github_identity`,
`github_defaults`); the runner keeps the last answer in its store, so a restart without the hub never falls back to
another account.
A new operation type `github.list_identities` tells the session which identities H may use, which one
applies now and which humans may be co-authors.

**Old runners.**
A runner announces the feature `github.identities` (ADR-060 decision 6).
The hub refuses to store a
task or session choice or a default (`409 peer_outdated`) while an active device assigned to the organization has
not announced it, and denies the registration of a `github.*` operation without `github_identity` (an old runner) with
`rights_denied` when a choice or default applies to it.
An old runner therefore never acts with another account than
the one chosen.

### 4. Commit identity
`github.commit` takes `author`, `committer` (identity IDs, never free text) and `co_authors` (user IDs):
- `committer` defaults to the acting identity of §3, `author` to the committer; each must be usable by H (§2).
  The
  commit carries the account's login and its `<id>+<login>@users.noreply.github.com` address, so GitHub attributes it
  to the account.
  Dates are set by the runner (UTC, seconds).
- `co_authors` are humans only: the humans who gave the task's delivered prompts (the task owner included).
  Each is
  written as `Co-authored-by: <login> <noreply address>` of that human's own primary identity; a human without one, or
  whose primary record is a copy of the operator's account (`source:"operator"`, or on a platform device the
  operator's GitHub account ID), is `identity_unavailable`.
- A message with a trailer-like line `co-authored-by:`, `signed-off-by:` or `committed-by:` (any case, leading spaces
  allowed) is `params_invalid` (pointer `/params/message`): no free text, tool or model name can become an author or
  co-author (the repositories' rule "no AI attribution").
- `signing`: `none` or `key` (default: `key` when the committer identity holds a signing key, else `none`).
  GitHub
  signatures are not offered: REST commits are never signed by GitHub (pre-study 1).

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** GitHub signatures are offered for one
> case: a commit whose committer is a GitHub App record is created with the installation token and without `author`,
> `committer` and `signature`, so GitHub signs it as `<slug>[bot]` (author and committer are the bot, `<bot
> id>+<slug>[bot]@users.noreply.github.com`); `signing:"none"` is `identity_forbidden` for it.
> The acting person is the
> first `Co-authored-by` trailer as in ADR-113 section 3.
> For every other record the sentence above stays: a REST
> commit of a user token is never signed by GitHub.

### 5. Own signing key per identity
`github.connect` takes `signing_key: true`: after the account is checked the device creates an Ed25519 key, registers
it with `POST /user/ssh_signing_keys` and puts it into the record (`signing:"registered"`); without the scope GitHub
refuses and the record is stored without a key (`signing:"scope_missing"`).
A commit with `signing:"key"` is signed in
the SSH signature format (namespace `git`, SHA-512) over the commit object the runner builds; GitHub's answer
`verification` is passed on.
Whoever can open the record can read the key – the same reach as the token: the owner and
its eligible devices for a personal account, the organization's devices (and, once, the admin who stores it) for a
company account.
A key in the operator's account is only created
when an admin of its organization asks for it (question F4 of the owner).

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** a GitHub App record holds no signing key;
> GitHub signs its commits (section 4 note).
> Its private key reaches what the App's installations reach, and an admin
> revokes it at GitHub (the App's settings, "Private keys").

### 6. Traceability
The registration of every operation carries `triggered_by` (H) and, for GitHub types, `github_identity` (the acting
identity).
The hub stores both on the operation, writes them into its audit and returns them with the task's
operations, so the task shows "PR #12 as <login>, triggered by <human>" (the web resolves the login from the records it
can open).
Commit author, committer and co-authors are in the sealed parameters of the operation.
KOR-52 shows the
identity of each main agent from the same fields.

### 7. The operator's account becomes an organization's account
On a platform device `OPERATOR_GITHUB_ORG` (with `OPERATOR_GITHUB_TOKEN_FILE`) names the organization that owns the
operator's account.
A `github.connect` of an admin of that organization for it answers with the operator's token
as that organization's credential body (`source:"operator"`), which the admin's client seals and stores; its members use it without being
listed (step 7 of §3, E-06), on every device of that organization – also for their tasks in other organizations,
as long as the device that runs them is assigned in the operator's organization (otherwise it cannot open the record
and the operation is held for a connection; a root-signed list of platform devices for other organizations is
KOR-49's).
`OPERATOR_GITHUB_USERS` stays the setting for users outside
that organization until the owner decides F2; their copies are now stored with `source:"operator"`, and the runner
audits every change of the list (`runner.operator_github_users`).

## Consequences
- A company account is readable by the devices of its organization only; the admin who stores a version sees its body
  once.
  The boundaries are the formal checks, the optional repository list, the audit and the usage rules of §2.
  A
  device that left the organization may have read the token: revoke or replace it at GitHub.
- The hub additionally sees organizations as credential owners, the number of GitHub records per owner, the primary
  mark, which record a task, session, default and operation uses, and who triggered an operation (04-crypto §7).
  A
  hub that swaps a choice can only pick another identity that H may use (the runner enforces §2); the attribution
  would be wrong, never the rights.
- Roll-out: hub, runners, goldens, web and agent tool.
  The hub accepts registrations and requests without the new
  fields; choices and defaults wait for the runners (§3).
  Copies of the operator's token made before this package on
  other devices than the platform device are not recognised as such (they stay the user's own account, as today).
- A personal account is never a default; a workgroup or organization that wants a shared account connects one for
  the organization.
- Signing needs a scope that tokens of the GitHub App do not have; commits stay unsigned unless the account's
  connection has `write:ssh_signing_key`.
  (The App of this sentence is the device-flow App of ADR-015 acting for a
  user; a company account's own GitHub App, ADR-681, needs no such scope, because GitHub signs its commits.)

## Alternatives considered
- One identity per user plus an "org flag": cannot model several accounts per person or a company account that no
  member owns.
- Login in plaintext at the hub for defaults: unnecessary (record IDs suffice) and would widen what the hub sees.
- GitHub-signed commits through `createCommitOnBranch`: no author or committer choice, and a second commit path
  that also moves the branch (no separate push operation).
- A personal account as workgroup default: would let other members act as that person (A15).

## Deviation from DESIGN.md
None beyond [ADR-015](015-github-app-device-flow-rest-only.md) (`docs/github-accounts.md` knew several named
accounts with signing keys on the operator's machine; here they are platform records).

## Addendum (2026-12-02, FIX-03): a commit is signed or refused

Section 4 `signing` changes: the default is `key`, and a commit for which no key of the committer's GitHub account is
usable (its own, or another record's of the same account, FIX-02) is refused `identity_unavailable` instead of
being left unsigned.
`none` is honoured only while the workgroup setting `unsigned_commits` allows it (default
false), else `identity_forbidden`; both refusals name the identity to use (or, for a committer whose commits are
signed, to commit without `none`).
Section 3 gains one resolution step after the defaults, only for the writes of a
task's branch (`github.commit`, `github.push`, `github.rebase`, `github.create_branch`, `github.create_pull_request`,
`github.merge_base`; not the branch keeper's round, gone since ADR-1316 P9a): when the human's primary record does not sign, an identity
the human may act with that holds a key and may write the repository itself is taken (one that writes only through
its fork, HOT-33, is named by the refusals but never taken by itself).
Every other type keeps the order of section 3.
The push names GitHub's verification of each new commit, and
`github.list_commits` lists it per commit of a pull request.
Decisions:
[decisions/FIX-03.md](../decisions/FIX-03.md).

> **Amended by [ADR-681](681-github-app-company-identity.md) (2026-12-05):** a commit of a GitHub App record counts
> as signed (GitHub signs it, `signing` `"github"` in the pre-check data), and the resolution step above may take an
> App record the human may act with whose installation may write the repository (`contents: write`).

## Addendum (2026-12-24, #2596): one identity per prepared merge

`github.merge_base` reads the head of the pull request where it is, while a commit and its push go where the acting identity writes: for an identity that may only read the repository that is its fork (HOT-33).
For a pull request whose head is a branch of the repository itself, such an identity prepared the merge at the head in the repository and committed against the branch of the same name in its fork, so every merge commit was refused `merge_outdated`.
Section 3 therefore changes in three points:

1. `github.merge_base` of such a pull request needs an identity that writes the repository itself.
   When the resolved identity is H's own primary one or the operator's account and may only read the repository, the runner takes the identity of the FIX-03 step above that writes the repository itself.
   An explicit choice or a default is never replaced: the operation is refused `repo_read_only` before the workspace changes, and the message names the identity to pass as `github_identity`.
   Without such an identity it is `repo_read_only` too, and the message names what a person can grant.
2. `github.commit` with `merge: true` and the `github.push` of that merge commit act with the identity the session's preparation was made with, right after their own parameter `github_identity` and before the session's and the task's choice and the defaults, while H may still use it and it opens; otherwise the order of section 3 goes on.
   The preparation is that of a `github.merge_base` whose identity was chosen by the same rules, so no identity acts here that H could not have named.
3. The merge commit of a head in the repository itself and its `github.push` never go to a fork.
   The preparation's identity does not act when it was taken back or another one is named as `github_identity`.
   For the push the session may also have no preparation of the commit: it moved to another device or checked out again after the commit, or another session of the task made it.
   When the resolved identity may then only read the repository, the operation takes the identity that writes it, or is refused `repo_read_only`, by the rules of point 1 and before a fork is looked for or created.
   Where the pushed commit was made is read from the signed result of its `github.commit`, on whichever device it ran.

A pull request whose head is on the task's own branch of the identity's fork is prepared, committed and pushed in the fork as before.

## Addendum (2026-12-31): the repository before a fork

A pull request from a fork gets no light checks from the hub, so its heavy runs stay refused and the hub does not merge it.
The step of the addendum of 2026-12-02 looks for an identity that writes the repository only when the human's primary record does not sign.
A primary record that signs and may only read the repository therefore wrote through its fork (HOT-33), although another identity of H could write the repository itself.

For `github.create_branch`, `github.commit`, `github.push` and `github.create_pull_request` section 3 therefore changes as point 1 of the addendum of 2026-12-24 did for a prepared merge:

1. When the resolved identity is H's own primary one or the operator's account and may only read the repository, the runner asks the hub and acts with the company record the hub names ([decisions/HOT-33.md](../decisions/HOT-33.md), point 16).
2. An explicit choice or a default is never replaced: where the hub names such an identity, the operation is refused `repo_read_only`, and the message names it as the `github_identity` to pass.
3. Where none exists, the way through the fork stays, and the result says what will not run for the branch.
4. A branch the task already has in its fork stays there ([decisions/HOT-33.md](../decisions/HOT-33.md), point 12).
5. Points 1 and 2 also hold when `github.update_pull_request` or the state change of `github.update_issue` changes a pull request a GitHub App of the workgroup opened: the hub names exactly that App ([decisions/HOT-33.md](../decisions/HOT-33.md), point 15).

Who instructs the task plays no part: H is the task owner (ADR-636).
No identity acts here that H could not have named.

## Change note (2026-12-04, rule E-58): the hub serves what a task may choose

Which identities a task of a workgroup may choose (section 2's task choice, ADR-113's enablement and private
organization) and which one "Automatic" acts with (section 3, steps 4 and 5) were computed by the web client from the
list's defaults and enablement.
Following the owner's rule E-58 (a business figure, state or rule is computed once,
by the hub), `GET /v1/me/github-identities` serves them per workgroup the caller has access to (`choices:
[{wg_id, usable, automatic}]`, `agent_hub.github.identities._choices` with the same rule as `usable_by`); the web
client and the agent tool show them and compute neither.
The clients keep only their checks of what they verified
themselves: an own record that opens, a company record whose newest version no revoked agent wrote (ADR-082 §9.14) and
a team organization by the verified log.
The runner's strict rule (section 2) is unchanged.
