# ADR-849: A session asks a person for a deploy approval by link – the person confirms on agent.dfx.swiss with a dedicated approval passkey, whose WebAuthn assertion the deploy target verifies itself as an OpenSSH signature

Status: Proposed (2026-12-09); the owner decided Q1, Q2 and Q3 on 2026-12-12 (section 8).
The mailbox, the request
format and the gate rules come from the general two-key deploy gate, which is designed outside this repository and is
itself not built yet (section 6).
Amends [ADR-076](076-situation-view-and-attention-categories.md) §2 (rule 3a and the
follow-up prompt), §5, §7 and §8 for the type `deploy.approval_request` (section 3).
Does not change the amendment of
2026-12-12 of [ADR-758](758-three-environments-each-follows-its-branch.md) for this platform's own production
(section 2, "This platform's own production").

- [KONZEPT](../KONZEPT.md): [§5](../KONZEPT.md#k-5), [§10 Punkt 3](../KONZEPT.md#k-10-b3), [E-05](../KONZEPT.md#e-05), [E-11](../KONZEPT.md#e-11), [E-31](../KONZEPT.md#e-31), [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: A session that needs a deploy approved requests `deploy.approval_request` for a request of the target's approval mailbox (an untrusted Git repository the target reads); the central executor parses the request text, checks the commit on the environment's branch, reads the status the target signed and stores a sealed request;
  the person gets a link, sees every detail and the exact text on agent.dfx.swiss and confirms with a dedicated approval passkey (ES256, user verification); the WebAuthn challenge is the OpenSSH SSHSIG signed-data blob, so the assertion is a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature that the target verifies with `ssh-keygen -Y verify` against its own allowed-signers list;
  `deploy.approval_deliver` only places that signature into the mailbox, like any other approver; the target fetches code and approvals itself and deploys once two valid approvals by two distinct keys of its list exist, whatever their kind or origin; the platform holds no credential and no access to any target (Q3);
  two platform passkeys alone may approve a deploy, which leaves the residual of section 2 that the owner accepted and the team answers by the keys it lists

## Context
- The owner asked for it: a session that needs a deploy approved sends its person a link; the person opens it on
  agent.dfx.swiss, sees every detail and confirms with the passkey they have on the platform.
  No terminal, no SSH key
  and no Cloudflare login on the person's side; the deploy then runs without manual steps.
- **The deploy target decides alone.**
  The owner's rule for every deploy (2026-12-12): the deployment happens on the
  receiving device, and that device alone checks whether the approvals are there.
  The general two-key deploy gate,
  designed outside this repository for the deploys of DEV, STG and production, describes it; this decision follows it
  where it touches the same thing (section 6) and names no target-specific value:
  - A **gate** on the target, a fixed program owned by root, is the only thing that starts a deploy.
    Its
    allowed-signers list lives only on the target, owned by root, changed only by an operator there; nothing from
    outside - GitHub, a registry, the platform or any other remote system - can change it, override the check or switch
    it off.
  - The target **fetches everything itself**: the code read-only from GitHub, and the requests and approval signatures
    from an **approval mailbox**, a Git repository that nobody has to trust.
    A manipulated mailbox can withhold or delete
    requests and signatures, never forge one.
  - A **request** is a fixed text that names repository, environment, target, commit, artifact, issue time, expiry and a
    nonce; an **approval** is an OpenSSH signature (`ssh-keygen -Y sign`, namespace `dfx-deploy-<environment>`) over
    exactly that text.
  - The gate deploys once **two valid approvals by two distinct keys** of its list exist; every key counts the same,
    whatever its kind, its origin or its person (owner decisions Q2, section 8).
  - Only persons approve.
    Automation never approves.
- **Why the platform must not be able to approve.**
  Everything of a session, its work VM and the central executor of
  [ADR-538](538-a-runner-is-only-hardware.md) is automation.
  Moreover the hub itself may run on a target whose deploys
  are approved this way, so an approval the hub could produce would protect nothing.
  An approval therefore has to be
  made by a key that only the person's authenticator holds, and be checked by the target, not by the platform.
- **Approval rule.**
  [E-11](../KONZEPT.md#e-11) and [ADR-079](079-no-approval-as-precondition.md) forbid approvals the
  platform invents as a precondition.
  This is not one: the target demands it, and it protects third parties (the
  services the target runs); the platform makes the existing approval reachable without a terminal.
- **Built before.**
  Passkeys of the account with WebAuthn on the platform's RP ID (`GET /v1/config` `rp_id`,
  `origin`) and the passkey error codes of 03-api.md §11 ([ADR-006](006-passkey-prf-key-management.md) for the PRF key
  management, which this decision does not use); the operation `human.approval` with the attention category
  `needs_decision/approval` and its notification (ADR-076); records sealed under the owner's `CK`, released to
  workgroups and used by every turn of the owner's tasks ([ADR-110](110-dfx-debug-queries-by-the-platform.md) §3 as
  amended by ADR-636);
  signed commits with the owner's GitHub identity (`github.commit`); every credential function in the central executor
  ([ADR-538](538-a-runner-is-only-hardware.md)).
- **Verified on 2026-12-08** with OpenSSH 10.3 (`ssh-keygen -Y verify`), a software P-256 key standing in for the
  authenticator:
  - A passkey with ES256 maps to an OpenSSH public key of type `sk-ecdsa-sha2-nistp256@openssh.com` whose `application`
    string is the WebAuthn RP ID.
  - The WebAuthn challenge is the exact SSHSIG signed-data blob:
    `"SSHSIG" || string(namespace) || string("") || string("sha512") || string(SHA512(message))`.
  - The assertion is wrapped as an SSHSIG armored signature whose inner signature has the type
    `webauthn-sk-ecdsa-sha2-nistp256@openssh.com`:
    `string(type) || string(mpint r || mpint s) || byte(flags) || uint32(counter) || string(origin) ||
    string(clientDataJSON) || string(extensions = "")`.
  - `ssh-keygen -Y find-principals` and `-Y verify` accept it unchanged; a different commit in the message fails.
  - The allowed-signers option `verify-required` is not accepted there, so user verification (flag `0x04`) and the
    origin have to be checked by the target's own gate from the signature fields; both are covered by the signature.
  - The assertion must not request extensions (no PRF in this ceremony): authenticator extension data would change the
    signed bytes.

## Decision

### 1. The approval is a WebAuthn assertion that the target verifies itself
- The person's **approval passkey** (section 5) is an ES256 credential on the platform's RP ID.
  Its public key, written
  as `sk-ecdsa-sha2-nistp256@openssh.com` with `application` = the RP ID, is a line of the target's allowed-signers
  list when the target's operators install it there by hand.
- To approve, the person's browser runs one WebAuthn `get` ceremony whose `challenge` is the SSHSIG signed-data blob of
  the request text in the namespace `dfx-deploy-<environment>` (section 3), with `allowCredentials` naming only the
  person's approval credential, `userVerification: "required"` and **no extensions**.
  The browser computes the blob
  itself from the text it shows on the page, so the shown text and the signed text come from the same bytes in the
  client.
- The browser wraps the assertion without changing a byte: `r` and `s` from the DER signature as `mpint`, the flags and
  the counter from `authenticatorData`, the page's origin, the `clientDataJSON` exactly as the browser produced it and
  empty extensions, inside an armored SSHSIG (version 1, the public key blob, the namespace, empty reserved, `sha512`).
  An assertion whose `authenticatorData` carries the extension flag (`0x80`), lacks user presence (`0x01`) or user
  verification (`0x04`), or names another RP ID hash is refused in the browser and again by the executor before
  anything is placed into the mailbox (section 3).
- OpenSSH checks the `clientDataJSON` itself: it must begin with the WebAuthn type `webauthn.get`, the challenge
  (base64url of the signed-data blob) and the origin of the signature, in that order, as the browsers produce it (the
  WebAuthn "limited verification" form).
  The executor checks the same, so a browser that writes another form fails with
  a clear text on the platform instead of a refusal on the target.
- **What the platform can and cannot do.**
  The private key never leaves the authenticator.
  For a key that was enrolled
  honestly, the hub, the central executor, the runner devices and every session can carry, store and place an
  approval, never make one: without the authenticator and the person's gesture no signature exists, and the target
  accepts only what verifies against its own allowed-signers list.
  Two residuals remain, both stated in section 2: the
  page that the platform serves at approval, and the page that shows the key at enrollment.
- **Rejected:** an SSH approval key sealed under the passkey's PRF output ([ADR-006](006-passkey-prf-key-management.md))
  and opened in the browser to sign with `ssh-keygen`'s format.
  The key would exist in the memory of a page the platform
  serves, so a compromised hub could serve a page that takes it, and from then on approve anything without the person.
  With the assertion the worst a compromised page gets is one signature per gesture of the person (section 2).

### 2. Blind signing and enrollment: the limits, stated openly
The gate's rule is the owner's (Q2, section 8): a deploy needs two valid approvals by **two distinct keys** of the
target's allowed-signers list, and every key counts the same, whatever its kind (approval passkey or device key), its
origin or its person.
There is no cap on passkey approvals, no requirement of two distinct persons and no requirement
of hardware keys in the gate; two platform passkeys alone may approve a deploy.
Which keys a target lists is the
responsibility of the team that runs it (owner, 2026-12-12: „es liegt in der verantwortung des teams die schlüssel die
whitelistet werden korrek und sinnvoll zu wählen“).
This section says plainly what that rule leaves open when the
platform is compromised; the owner accepted these residuals, and this decision adds no limit of its own to the gate.

**Blind signing.**
The page that shows the details and the challenge it passes to the authenticator both come from the
platform.
A compromised hub (or a compromised web client release) could show one request and have another one signed,
or pass an approval challenge off as a sign-in.
The authenticator shows the person no content, only which credential
is used.
What the platform does:

- **A dedicated approval passkey** (section 5): a credential of its own, named for its purpose, never used to sign in
  and never with PRF.
  A sign-in credential produces nothing a target accepts, because it is in no allowed-signers
  list.
  The approval credential is discoverable, so the sign-in's chooser (empty `allowCredentials`,
  `POST /v1/passkeys/login/begin` of 03-api.md) lists it among the person's entries, and the hub refuses it there.
  What
  marks an approval is a prompt that offers **only** the approval credential (`allowCredentials` naming only it,
  section 1), not a prompt that names it.
  A compromised hub can still serve a sign-in whose challenge is an approval
  blob: when the person picks the approval entry there, that gesture is an approval without the approval page.
  The
  settings section of section 5 tells the person never to pick that entry at sign-in; nothing else limits this case.
- **Every line of the request text** is on the page, above the confirm button - environment, target, the full commit
  SHA, artifact, issue time, expiry and nonce - next to the deployed commit and the compare; nothing is abbreviated.
- **The commit must be on the environment's branch**, checked by the executor against GitHub before anything is shown
  (section 3) and again by the gate, which fetches that branch itself (T5).
  A compromised platform can therefore only
  get a commit deployed that is on that branch of GitHub.
  The platform also acts with the owner's GitHub identity, so
  this bound rests on the branch protection of the code repository (no direct push to the environment's branch).

What this leaves open: a compromised platform that gets one gesture from each of two persons with approval passkeys
(or two gestures of one person with two listed keys, for example when the line of a replaced approval passkey was not
removed) has two approvals of two distinct keys for a request of its
choice, and the gate deploys it, although no approver device outside the platform ever showed it.
The request can be
for any commit on the environment's branch, including an older one: the gate takes a rollback as a new request (T8),
and the page that would show it as one is the platform's. Each gesture still gives at most one signature.

**The enrollment residual.**
The allowed-signers line and its fingerprint (section 5) are shown by a page the hub
serves.
A compromised hub at enrollment can show the line of a key it holds itself instead of the person's passkey;
once the operators install that line, the hub makes approvals under the person's principal without the authenticator
or the person.
Platform passkeys offer no source the hub does not serve: their managers show no public key, and they
mostly give no attestation a target could check.
So for this residual "the platform can never make an approval" does
not hold, and under the two-key rule:

- **a compromised platform holding two listed keys approves alone**: a hub that substituted the keys of two enrollments
  makes and places two approvals for any request on the environment's branch, without any person, and the gate
  deploys it;
- a hub that substituted one key needs only one further approval, for example one blind gesture of another person on
  the platform.

What remains against it, none of it a limit of the gate:

- **The team's choice of keys.**
  Guidance, not enforced by the gate: the residual is excluded only when a target lists
  **at most one** key enrolled through the platform (approval passkey), so that a compromised platform cannot reach
  two keys.
  With two or more listed approval passkeys the residual stands, whatever other keys the list holds: a list
  of two approval passkeys and one device key still lets a platform holding the two passkeys approve alone.
- **The fingerprint is compared outside the platform** (section 5), which catches a substitution only when the person
  reads the fingerprint on a device and at a time where the hub is not yet compromised; this narrows the window, it does
  not close it.
- **The target's own record** (T4) names every approval it holds with its key and principal; operators who see an
  approval the person does not know of remove the line.
  This is detection after the fact: a deploy that two such
  approvals started has already happened.

**Images built by CI.**
For a request with `artifact image`, the approvers confirm that a digest built by CI belongs to
the commit; a person in a browser cannot check that.
The platform therefore asks for passkey approvals only for
artifacts the target builds from the commit itself: `artifact source`, and `artifact npm`, for which the gate design
has the publishing target build the commit, set exactly the named versions and publish only them (section 3).
That
is a refusal of the honest platform, not of the gate: a compromised platform can still serve a page for an image
request, and the gate counts such an approval like any other.

**One person, two keys.**
Because the persons do not have to differ, a person whose principal has two keys in the list -
for example an approval passkey and a key on an approver device - approves a deploy alone.
That is the owner's rule,
not a compromise; whether a person gets a second key is the team's decision when it installs the lines.

**This platform's own production.**
Since the correction of 2026-12-14 of
[ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-14-two-valid-approvals-from-whitelisted-keys),
ADR-758 and CONTRIBUTING.md say that production of this platform is released only after exactly two valid approvals
from whitelisted keys, with no requirement of two different devices or two persons.
This decision does not change
that text: whether the gate of this platform's production may also list approval passkeys is a change of those texts
for the owner (CONTRIBUTING.md is the owner's), named as a follow-up in the pull request of this amendment.
Until then the operators of that target list no approval passkey for
production.

### 3. Operations
Three operation types, each short, executed by the central executor ([ADR-538](538-a-runner-is-only-hardware.md) §4;
the hub routes them there like `dfx.debug`), and one person action on the approval page between them.
No operation
stays open while a person decides, and none runs longer than the 10 minutes of a waiting `deploy.status`.
**The
platform has no credential and no access to any target** (Q3): it reads GitHub and the mailbox and writes into the
mailbox with the owner's GitHub identity, as any approver writes there; the gate fetches everything itself.

**Reading the mailbox.**
The executor never checks the mailbox out and never lists it.
It reads single files at the
expected paths through the GitHub API with the owner's identity, at most 8 KiB each, and ignores everything else of
the tree: `requests/<environment>/<id>.txt` (a request; `<id>` matches `^[a-z0-9][a-z0-9-]{0,62}$`, anything else is
refused before a path is built) and the target's signed status `status/<environment>/<target>.status` with
`status/<environment>/<target>.status.sig` (T4).
The approvals the gate holds come from that status, not from the
signature files.

**The request text** has exactly the lines of the gate's format, in this order, with LF line ends, printable ASCII, at
most 4096 bytes; the `artifact` line is either one `artifact source`, one `artifact image …`, or one or more
consecutive `artifact npm …` lines:

```
dfx-deploy-approval-v1
repository <owner>/<name>
environment dev|stg|prd
target <target>
commit <40 lower-case hex>
artifact source | artifact image <name>@sha256:<64 hex> | artifact npm <name>@<version> (one line per package)
issued <UTC, YYYY-MM-DDTHH:MM:SSZ>
not-after <UTC, YYYY-MM-DDTHH:MM:SSZ>
nonce <32 lower-case hex>
```

The executor parses it strictly: an unknown, missing or reordered line, a repeated line other than consecutive
`artifact npm` lines, a mix of `artifact npm` with another artifact form, the same package named twice, another value
form, an `issued` in the future (beyond the clock skew the gate allows, 5 minutes in the gate design), a `not-after` in
the past or a lifetime `not-after − issued` above the target's maximum (section 4) is `params_invalid` naming the
line.
The text came from an untrusted writer of the mailbox; the
platform shows it, signs nothing else and never renders a text of its own from it.

**`deploy.approval_request` `{target, request?, commit_sha?, approver, note?}`** – class `merge` (ADR-524 §7:
releasing to production belongs with merging).
`target` names one of the owner's `deploy_gate_target` records by its
label (`^[a-z0-9][a-z0-9-]{0,62}$`, section 4).
Exactly one of `request` (the `<id>` of a request in the mailbox, as
the release automation writes it after a merge; `^[a-z0-9][a-z0-9-]{0,62}$`, otherwise `params_invalid`) and
`commit_sha` (40 lower-case hex digits; the executor then writes a new request, below; only for a record whose
`artifact` is `source`, section 4, otherwise `params_invalid`).
`approver` required, a user ID of a member who reads
the session's workgroup (missing: `params_invalid` naming the field; there is no default, because who started the
turn plays no part, below); `note` optional, 1–500 characters, shown on the page as the session's words.
Dedupe
fields: target, request or commit_sha, approver; window 24 h. As [ADR-012](012-operations-contracts-and-idempotency.md)
says, the `succeeded` request holds its slot for the whole
window, and a repetition is a `duplicate` that returns the original result, also after the request was decided.
That
result names the `request_id`, so the session reads the request's state from the continuation or the sealed
`deploy.decision`.
A new request for the same mailbox request and approver after a decline is possible only once the
window ended; the session says so to its person, or asks another approver.
Several approvers on one mailbox request
are the normal case: each gets a request of their own.

- **Access** (pre-check and again at execution, as ADR-110 §3 as amended by ADR-636): the session belongs to a task of
  the record's owner, the record verifies and opens in the central executor, its **sealed** release names the session's
  workgroup and the owner has explicit `read` or `write` access to it now (`rights_denied` or `not_found` otherwise, as
  ADR-110 §3 names them).
  Every read and write of GitHub and the mailbox uses the owner's GitHub identity, so it must
  also open through `credentials.acting`: released to the session's workgroup and the owner still writing in it
  (`_owner_writes`), with the refusals of ADR-636 §2 (`owner_left`, `not_released`), checked at the pre-check and again
  at execution.
  Who started the turn plays no part ([E-72](../KONZEPT.md#e-72)): a prompt of any writer of the task, a
  typed turn and a continuation of the platform use the owner's released record and identity alike; the person of the
  turn is named in the audit only.
  Main sessions only (`rights_denied` for a subagent, as `human.approval`).
  The
  approver must have a registered approval passkey (`not_found`, naming the settings step of section 5 and that the
  target's operators install its line).
- **Checks before anything is shown** (in this order, each with its text, E-05):
  1. The request: with `request`, the executor reads `requests/<environment>/<id>.txt` for the record's environment
     and parses it (above); missing is `not_found`.
     Its `repository`, `environment` and `target` must be those
     of the record (`params_invalid` otherwise), and its artifact form that of the record's `artifact`.
     Its artifact
     must be `source` or `npm`; `artifact image` is `params_invalid` ("a passkey approval cannot confirm that an image
     was built from the commit", section 2), so a record whose `artifact` is `image` never gets a passkey request.
  2. GitHub, read with the owner's identity: the commit exists in the repository (`not_found`) and is on the branch the
     record names for the environment (the compare `<branch>...commit` answers `identical` or `behind`; otherwise
     `params_invalid`: "the commit is not on the branch of this environment").
  3. The target's signed status (T4): the executor verifies its signature with the record's status key in the
     namespace `dfx-deploy-status`, checks that it names the record's repository, environment and target, and reads the
     deployed commit, the approvals the gate holds for this request (with their keys and principals), the targets
     marked dirty, the rollout state and the status time.
     A missing status, a bad signature, a status for another
     target or one older than 15 minutes is `upstream_error`, retryable, naming the target label.
  4. The commit is a descendant of the deployed commit (the compare `deployed...commit` answers `ahead`); the deployed
     commit itself is answered `succeeded` with `already_deployed: true` and no request; an older commit or a diverged
     one is `params_invalid` ("the platform asks for no rollback"; the gate itself allows one as a new request, T8).
- **The compare** the page shows, built by the executor: the pull requests merged between the deployed and the new
  commit (number, title, author, merge commit), the commits without a pull request, the changed paths (at most 1000,
  then `truncated`) and what the deploy will do – the targets the status marks dirty and, where it names them, their
  actions.
  The platform does not guess actions from paths: a target whose status names no actions shows "the target
  names no actions".
- **A new mailbox request** (`commit_sha` given), the last step before the request is stored, after checks 2-4 and the
  compare: the executor writes the request text with `artifact source`, `issued` now, `not-after` the target's maximum
  lifetime later and a nonce of 16 bytes from the operating system's random source to
  `requests/<environment>/<request_id>.txt` of the record's environment, through the write path of
  `deploy.approval_deliver` (below).
  `request_id` is derived from the operation ID, so a retry of the same operation
  finds the file it already wrote and reuses its text, with the same nonce and times, instead of writing a second
  request.
  The mailbox is untrusted, so a reused text must pass the parser and the field checks of check 1 again and
  name exactly the operation's `commit_sha` and `artifact source`; anything else is `params_invalid` ("the request in
  the mailbox was changed") and nothing is written or stored.
  The gate needs two approvals of one text (T7), so a
  further approver of the same commit must sign the same request: the executor keeps the mailbox requests it wrote
  (record, commit, `<id>`, `not-after`) in its own store, and a `commit_sha` request for a record and commit with an
  unexpired request it wrote reuses that request, with the same checks as a reused text, instead of writing another
  one.
  Requests for the same record and commit are serialized (a lock per record and commit in that store), so two
  that run at once never write two mailbox requests.
- **The request** is stored sealed under the workgroup key as an event of the task (`deploy.request`:
  `{request_id, operation_id, target, record_id, mailbox_request, text, namespace, commit_sha, deployed_sha, compare,
  status, blob_sha256, approver, note, expires}`), so the hub sees its metadata only
  ([04-crypto.md](../spec/04-crypto.md) §7).
  The registration carries, as plaintext metadata the hub needs,
  `request_id`, `approver_id` and `expires` (as `person.request` carries its `assignee_id`).
  `expires` is the earlier of
  24 h and the text's `not-after`.
  `record_id` is the immutable ID of the record the label resolved to; everything
  after the request uses that ID and never the label again.
- **The session's answer** ends the operation: `succeeded` with `{request_id, mailbox_request, url, expires,
  deployed_sha}` once the sealed request is stored; a further approver of the same deploy is asked with
  `request: <mailbox_request>`.
  The session ends its turn; it does not poll.

**Notification – an amendment of [ADR-076](076-situation-view-and-attention-categories.md) for this type.**
The rules of
ADR-076 match `human.approval` only, so this decision amends five of them for `deploy.approval_request`:

- **§2 rule 3a:** the newest operation of the ended turn that matters may also be a `deploy.approval_request` that
  `succeeded` and whose request is open (not decided, not expired) → `needs_decision/approval` (ref: the operation; the
  record names the request).
- **§2, the follow-up prompt:** "a follow-up prompt is a new human input: everything before it no longer counts" does
  not apply to an open request.
  A `deploy.approval_request` of the task whose request is open keeps the record at
  `needs_decision/approval` until the request is decided or expires, whatever prompts come in between; a chat line of
  the person neither approves nor declines it.
- **§7:** for such a record `agent-platform task prompt --task T --approve` sends no prompt; it names the approval page
  (`/approve/<request_id>`), because only the passkey ceremony in the browser signs.
  `--decline [--text …]` writes the
  `deploy.decision` `declined` with the text as its reason, as the view's "Decline" does, and only for the approver.
- **§5:** for such a record `task.attention` goes to the request's `approver_id` while that person reads the workgroup,
  and to the task owner only when the owner is the approver.
  The `ref` keeps ADR-076's form
  `needs_decision:approval:<seq>`; each new request changes the record and so is a new occasion with a new `seq`, and
  the rule "a further occasion of the same task notifies only once the previous `task.attention` of that task was read"
  counts per recipient (`recipient_id`, as the hub's attention rule already does): an unread notice of approver A never
  holds back the first notice of approver B's request.
- **§8:** for such a record the view does not offer approve / decline as a prompt `Approved.` / `Declined.`.
  It offers
  "Review and approve", which opens the approval page (`/approve/<request_id>`), and "Decline", which writes the
  `deploy.decision` below; both only to the approver.

**After the decision** the runner that serves the task's main session writes one content-free continuation prompt,
through the same path as the wake of a working mode's driver ([18-working-modes.md](../spec/18-working-modes.md) §6):
`credentials.acting.continuation` with a new cause `deploy`, added in step 6 to `CAUSES` and, by a new runner migration,
to the database check `platform_prompt_cause_check` (as `20261210102738_wait_wake` did for `wait`).
It writes it when it
receives the `deploy.decision` the hub accepted.
The continuation keeps the acting user of the turn that requested the
approval for the audit only (`triggered_by`, while `still_acting` keeps that person); the access of
`deploy.approval_deliver` follows the task (the Access rule above), never that person.
When the task owner no longer
writes in the workgroup (`_owner_writes`), the owner's GitHub identity no longer opens and the delivery could not write
into the mailbox, so no continuation is written and the task shows the decision.
The prompt names only the request ID
and the decision, and says what to do next: `deploy.approval_deliver` after an approval, nothing after a decline (the
reason is in the sealed decision).

A continuation is no human prompt, so it does not end the turn bound of ADR-076 §2.
The record leaves
`needs_decision` through the amended rules of ADR-076 §2 alone: they keep it while the request is open, also across
human prompts, and drop it once it is decided or expired.
The hub refreshes the task's attention when it accepts a
decision (a writer of an input, ADR-076 §4), and a hub job refreshes the tasks whose requests expired, so an expired
request leaves `needs_decision` without any prompt.

**The approval page** (web client, signed in as the approver; another person gets `forbidden`).
It opens the sealed
request and shows: target label, repository, environment and the branch, every line of the request text (the **full**
commit, the artifact, issue time, expiry and nonce), the deployed commit, the compare, the dirty targets and their
actions, the gate's approvals so far (with key fingerprints and principals) and the status time, the session's note
marked as the session's words, the task and the person who asked, the expiry, and the namespace.
It recomputes the blob
from that text and refuses to continue when its SHA-256 differs from `blob_sha256` of the request.
Two buttons:

- **Confirm with passkey** runs the ceremony of section 1 and sends the armored signature and the WebAuthn fields to
  the hub as a person-signed event `deploy.decision` `{request_id, decision: "approved", signature}` (sealed under the
  workgroup key; author signature of the person as every event).
- **Decline**, with an optional reason (≤ 500 characters): `deploy.decision` `{request_id, decision: "declined",
  reason?}`.
  Declining needs no passkey.
  It is recorded and ends the request.

The hub accepts `deploy.decision` only from the request's `approver_id`, only while the request is open, and only once
(the request's state is metadata of the registration).
A decision on an expired or already decided request is refused
with the new code `request_closed` (409, "the approval request is already decided or has expired"; the client shows the
request's state and sends nothing again).
It is not `event_conflict`, whose handling, a new event ID, would send a
second decision.
Step 6 adds `request_closed` to `contracts/enums/error-codes.json` and its row to
[15-prerequisites.md](../spec/15-prerequisites.md) (class `input`, handling: the page shows the decided or expired
request).

**`deploy.approval_deliver` `{request_id}`** – class `merge`, requested by the session after the continuation
instruction.
Dedupe field: request_id; window 24 h. The same access check as the request; the request must be approved
(`params_invalid` otherwise, naming its state).
The executor:

1. opens the record of the request's `record_id`, never the label, and refuses it when it is retired (`not_found`,
   "the target of this approval was retired; ask for a new approval");
2. checks that the text's `not-after` has not passed (`params_invalid`, "the request expired; ask for a new approval")
   and that the mailbox still holds the request with exactly the stored text (`params_invalid` otherwise);
3. checks the signature form (section 1: type, public key = the approver's registered approval key, namespace
   `dfx-deploy-<environment>`, flags `0x01` and `0x04` set and `0x80` clear, RP ID hash, origin = the platform's origin,
   the `clientDataJSON` prefix and challenge = the stored blob) and verifies the P-256 signature itself; a failure is
   `params_invalid` with its reason and nothing is written;
4. writes the armored signature to `requests/<environment>/<id>.passkey-<k>.sig`, where `<k>` is the first 16 bytes of
   the SHA-256 of the public key blob in hex, as one signed commit with the owner's GitHub identity on the mailbox's
   default branch (the write path of `github.commit`, run by the executor, never by a session).
   A non-fast-forward is
   retried on the new tip, at most three times, then `upstream_error` (retryable).
   The file name is only for people:
   the gate takes the key from the signature (T7).

Writing the same file again writes the same bytes, so the operation is retryable at every step, also after a restart
or a lost answer; a file already present with these bytes is `succeeded`.
A file already present at that path with
other bytes (an earlier approval of the same key for the same request, or a write by another writer of the mailbox) is
replaced by this signature in the same signed commit; the earlier bytes stay in the mailbox's history, and the gate
counts one key once in any case.
Result: `{request_id, target, environment,
commit_sha, placed: true, approvals: {held, needed: 2}}`, the approvals read from the status, which the gate updates on
its next run.
When an approval is still missing it says that an approval by another key of the target's list is
needed, on the platform or on an approver device.

**`deploy.status` `{target, commit_sha?, wait_seconds?}`** – class `read`, the same access check, no dedupe: the
target's signed status (deployed commit, dirty marks, approvals per open request with keys and principals, rollout
state, status time), verified as in check 3.
With `commit_sha` and `wait_seconds` (0–600) it waits, reading every
30 s, until the deployed commit is `commit_sha` (`rollout: "rolled_out"`) or the status reports the deploy failed
(`"failed"` with its reason), and otherwise answers the last state at the end of the wait (`"waiting"` or
`"waiting_for_approvals"`).
The gate runs every few minutes and publishes its status after each run, so a deploy shows
up within one wait.
A restart while it waits ends it `timeout` (retryable); it changes nothing, so the session simply
requests it again.

**Audit.**
The executor writes the audit item `deploy.approval` (target kind `credential`, target the
`deploy_gate_target` record) for every `deploy.approval_request` and `deploy.approval_deliver` that passed the access
check: `{operation_id, kind: request|deliver, request_id, requester_id, approver_id, environment, commit_sha,
deployed_sha, key_fingerprint, approvals_held, result}`.
The hub writes `deploy.decision` `{request_id, approver_id,
decision}` when it accepts a decision.
Together they name who asked (the person of the turn), who confirmed
or declined, which commit for which target (the record), the SHA-256 fingerprint of the approval key and the outcome.
Never the signature, the request text or the repository name; the audit chain takes no free text, so neither the
decline reason nor the note.

**Rights profiles.**
`deploy.approval_request` and `deploy.approval_deliver` are class `merge`: the built-in role
`merge` and sessions without a profile may request them; `development`, `review`, `security` and `read_only` may not
(`rights_denied`, ADR-094 §3).
`deploy.status` is class `read`.

**What a session sees.**
The request's result with the link and the expiry, the continuation instruction with the
decision, the delivery's result and the status.
No operation result carries the request text or the signature.
The
sealed events `deploy.request` and `deploy.decision` are content of the workgroup, so a session can read them with the
read tools like its person ([ADR-089](089-sessions-read-like-their-human.md)).
None of them is a secret, and the mailbox
holds the same request and signature anyway.

### 4. The target record `deploy_gate_target`
- A new record kind `deploy_gate_target` in the sealed records of ADR-110 §3, **one record per target** (several per
  user, each with its record ID, like `mailbox`), sealed under the owner's `CK`; the hub never sees its content.
  Body:
  `label` (the name sessions use), `repository` (`owner/name` of the code at GitHub), `environment` (`dev`, `stg` or
  `prd`), `branch` (the branch of that environment), `target` (the value of the request's `target` line,
  `^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$`, at most 128 characters, no `..`; its `/` parts become directories
  of the status path), `artifact` (the
  artifact form the target deploys: `source`, `image` or `npm`), `mailbox`
  (`owner/name` of the approval mailbox at GitHub), `status_key` (the target's public status key, one OpenSSH line),
  `max_lifetime_hours` (the gate's maximum lifetime of a request for this environment) and the release `use {wgs}`, as
  `cloudflare_pages` (ADR-524 §2).
- **It holds no secret and gives no access to any target.**
  The platform reads GitHub and the mailbox and writes into
  the mailbox with the owner's GitHub identity, which needs write access to the mailbox; who may approve is decided only
  by the gate's allowed-signers list.
  Write access to the mailbox lets one place requests and signatures, or withhold
  and delete them - never approve.
- Agent tool: `agent-platform credentials set-deploy-gate-target --label <label> --repository <owner/name>
  --environment <env> --branch <branch> --target <target> --artifact <form> --mailbox <owner/name> --status-key <line>
  --max-lifetime-hours <n> [--release <wg>]...`.
  `credentials list` shows the label, the environment and the released
  workgroups; `credentials retire --kind deploy_gate_target --id <id>` retires one.
  The web client knows the kind
  (lists, checks, changes, retires).
- **Several records of one kind** reuse the machinery of the existing multi-record kinds
  (`src/agent_hub/credentials/records.py`, module docstring and lines 91-107): `deploy_gate_target` joins
  `MULTI_KINDS` with its bound in `MAX_RECORDS` (200, as `mailbox`), the hub migration of step 3 widens
  `credential_primary_check` for the kind as `0040_mailboxes` and `0075_personal_rules_per_workgroup` did, a user's
  first record becomes primary as for `mailbox` (no endpoint uses the primary mark of this kind), records are written
  and addressed by ID through `put_identity`, and the change notices and the `CK` rotation (`rotate`) take the kind like
  every multi-record kind.
- **No deletion** ([E-66](../KONZEPT.md#e-66): the hub does not delete what it received).
  A record is never deleted and
  never overwritten by retiring.
  Retiring leaves the stored row (`hub.credential`: header, ciphertext, signature and
  version) as it is and only sets a mark outside the sealed body, `retired_at`, as `hub.passkey.removed_at` and
  `hub.github_hook.retired_at` do today (a hub migration of step 3 adds the column).
  A later `CK` rotation that
  includes a retired record re-encrypts it like every other record and keeps its `retired_at`; replacing sealed
  credential content in a rotation is an exception E-66 already lists
  ([Offene Abweichungen](../KONZEPT.md#d-offen), E-66 (a)).
  The executor refuses a retired record like a missing one
  (`not_found`, naming the label).
  The agent tool and the web client never store a retired record again: a new record
  takes a new ID.
- **One label per target.**
  Sessions select a record by its `label`, so storing a record (agent tool, web client) is
  refused when its `label` equals the label of another record of the owner that is not retired (`params_invalid`,
  naming the record); a retired record's label may be used again.
  The executor re-checks it at every operation and
  refuses an ambiguous label (`params_invalid`) instead of picking a record.
- Used only by the central executor, and never written to a disk of its host, a log or an audit row.

### 5. Registering the approval passkey
- A section "Deploy approval key" in the person's settings creates the dedicated credential with one WebAuthn `create`
  ceremony: `pubKeyCredParams` only ES256 (`-7`), `userVerification: "required"`, `residentKey: "required"`, a
  **user handle of its own** (not the account's) and a `user.name`/`displayName` that names the purpose
  ("agent.dfx.swiss deploy approval – <person>"), so authenticators keep it as an entry of its own and their prompts
  name it; no PRF and no other extension.
  The section tells the person never to pick that entry when signing in
  (section 2).
- The hub (`agent_core.passkey`) verifies the attestation as for sign-in passkeys and refuses anything else: another
  algorithm, a missing user-verification flag or an extension output (`credential_invalid`, `user_verification_missing`).
  It stores the credential with the purpose `approval`: the sign-in refuses it (`credential_invalid`), the approval
  page uses only it.
  One approval credential per person; a new one retires the old one after a confirmation, and the
  page says that the old line must be removed from every target.
- The page then shows the **allowed-signers line** for the target's operators – `<principal>
  namespaces="dfx-deploy-<environment>[,…]" sk-ecdsa-sha2-nistp256@openssh.com <base64 key blob>`, the principal and
  the environments left for the operators to fill – and the key's SHA-256 fingerprint.
  The operators install it by hand
  on the target after comparing the fingerprint with the person on a channel outside the platform.
  Once installed, the
  line counts like every other key of the list (T7); which keys a target lists is the team's choice (section 2).
  The
  hub serves the page that shows the line, so this comparison narrows but does not close the enrollment residual of
  section 2.
  **The platform never writes a target's allowed-signers list.**
- Retiring the approval credential is possible at any time; the hub keeps it marked retired and never uses it again
  (E-66), and the page says that the line must also be removed from every target, because the platform cannot do it.

### 6. Requirements on a target
A target accepts passkey approvals only when its gate meets these.
They are the rules of the general two-key deploy
gate where it already has them, and additions that passkey approvals need; each is built in the target's own
repository, not as part of this decision:

- **T1** verifies every signature with `ssh-keygen -Y verify` against its own allowed-signers list.
  The list and the
  gate live on the target alone, owned by root and changed only by an operator at the target; neither is part of
  anything the target fetches or applies automatically.
  Nothing from outside - the platform, GitHub, a registry or any
  other remote system - can change the list, override the check or switch it off.
  The list accepts lines of the type
  `sk-ecdsa-sha2-nistp256@openssh.com`.
- **T2** for a signature of type `webauthn-sk-ecdsa-sha2-nistp256@openssh.com`, the gate reads the flags and the
  origin from the signature and requires user verification (`0x04`), an origin that belongs to the key's `application`
  (the RP ID of the platform environment that enrolled it; each environment of ADR-758 has its own) and no
  `crossOrigin` true in the `clientDataJSON`; OpenSSH checks user presence itself.
  This decides whether one signature
  of that type is valid; it is no rule about which keys count (T7).
- **T3** dropped by the owner decision Q2 of 2026-12-12 (section 8): there is no cap on passkey approvals.
  The number
  stays free so that the other requirements keep theirs.
- **T4** publishes after every run a status into the mailbox (`status/<environment>/<target>.status`), signed with a
  status key of its own (`ssh-keygen -Y sign`, namespace `dfx-deploy-status`; the private key never leaves the target),
  for which it holds write access to the mailbox (and only read access to the code): its repository, environment and
  target, the deployed commit, the approvals held per open request with key fingerprint and principal, the targets
  marked dirty (and their actions where it can), the rollout state with its reason, and the time.
  The status informs
  the person; it decides nothing.
- **T5** fetches the code itself, read-only from GitHub, and deploys a commit only when it is on the branch of the
  environment that it fetched itself.
- **T6** verifies in the namespace `dfx-deploy-<environment>` and accepts only requests whose `repository`,
  `environment` and `target` are in its own local mapping, so an approval for one environment or target never counts
  for another.
- **T7** deploys only when two valid approvals by **two distinct keys** of its list verify for exactly that request
  text.
  Every key counts the same, whatever its type, its `application` (a platform passkey key or a key of an approver
  device) or its principal.
  The gate counts distinct key fingerprints taken from the public key blob inside each
  signature; `-Y verify` (and `-Y find-principals`) only check that the key is listed and the signature valid.
  Never a
  file name or path: WebAuthn signatures differ at every gesture, so one key may have several files, and they count
  once; a key listed under several principals counts once; two keys of one principal count twice.
  One approval is
  never enough; two are, also when both are platform passkeys.
- **T8** freshness and replay, as the gate design has them: a request whose `issued` lies in the future (beyond the
  gate's clock skew, 5 minutes there), whose
  `not-after` has passed or whose lifetime exceeds the gate's maximum is refused; a nonce is never accepted twice; a
  request whose `issued` is not newer than that of the last request deployed to the same target is refused.
  A rollback
  is a new request for an older artifact with two new approvals.

### 7. Steps
Each step is one pull request ("ADR-849 step N"), small enough for one worker, with its tests:

1. **Signature format and the executable proof.**
   A pure module `agent_runner.deployapproval.sshsig` (signed-data
   blob, public key blob, wrapping, armored SSHSIG, the allowed-signers line, form checks of section 3, P-256
   verification) and its browser twin in the web client.
   Tests: `tests/platform/runner/deployapproval/test_sshsig.py`
   builds a software-key assertion (P-256 key, `authenticatorData`, `clientDataJSON`), wraps it and verifies it with
   the system's `ssh-keygen -Y verify` and `-Y find-principals` in the namespace `dfx-deploy-dev` (skipped only when
   `ssh-keygen` is missing); a different request text, a missing user-presence flag, another namespace and an
   extension flag fail; the Python and the browser module produce the same bytes for shared vectors
   (`web/tests/core/deploy/sshsig.test.ts`).
2. **Approval passkey registration** (section 5): hub purpose `approval`, the refusals, the sign-in refusal, the settings
   section with line and fingerprint.
   Tests: `tests/test_passkey_approval_credential.py` (ES256 only, UV required, no
   extensions, refused at sign-in), `web/tests/core/account/approval-key.test.ts`.
3. **Record kind `deploy_gate_target`** (section 4): contract `contracts/credentials/deploy_gate_target.json`, the kind
   in `MULTI_KINDS` and `MAX_RECORDS`, one hub migration created with `scripts/new_migration.py hub deploy_gate_target
   --purpose …` (the `hub` series takes IDs, `.agent/migration-ids.json`) that widens `credential_primary_check` and
   adds `retired_at`, the change notices and the `CK` rotation for the kind, agent tool commands, web client kind.
   Tests: `tests/platform/tool/test_deploy_gate_target.py` (`list` shows label, environment and release only; a second
   record with the same label refused; the executor refuses an ambiguous label; more than `MAX_RECORDS` records
   refused; `retire` keeps the row byte for byte and sets only `retired_at`; a `CK` rotation re-encrypts a retired
   record and keeps `retired_at`; the executor refuses a retired record; a new record with the retired label is stored
   and a request with that label reaches the new record; there is no delete path),
   `web/tests/core/credentials/deploy-gate-target.test.ts`.
4. **Mailbox client in the central executor**: bounded reads of single files at the expected paths (never a checkout,
   never a listing), the strict request parser, the status verification, the signed write of a file with at most three
   retries on a non-fast-forward.
   Tests: `tests/platform/runner/deployapproval/test_mailbox.py` against a fake GitHub
   API (every form of the request text refused line by line; one and several consecutive `artifact npm` lines
   accepted, a mix with another form and a package named twice refused; a request `<id>` outside its pattern refused
   before any path is built; a file over 8 KiB; a forged, stale or other-target status; a write that meets a moved
   tip, and one that still fails after three retries; the same file written twice; a file present with other bytes
   replaced).
5. **`deploy.approval_request` and `deploy.status`**: contracts in `contracts/ops/`, classes, pre-checks, the GitHub
   checks, the image refusal, a new mailbox request for `commit_sha` written last and reused on a retry, compare,
   sealed `deploy.request` with its registration metadata, the waiting `deploy.status`, the amendment of ADR-076 (rule
   3a, the open request kept across prompts, `task.attention` to the approver), rows of 15-prerequisites.md for every
   new refusal.
   Tests: `tests/platform/runner/deployapproval/test_request.py` (also: a `commit_sha` request whose
   compare fails writes nothing into the mailbox; a retry after the write reuses the written request; a written request
   replaced in the mailbox by one for another commit is refused on the retry; a second approver asked with
   `commit_sha` for the same record and commit gets the same mailbox request, and with `request: <mailbox_request>`
   as well; two such requests at once write one mailbox request; a missing `approver` refused; an owner who only
   reads, or whose GitHub identity is not released to the workgroup, refused at the pre-check; `commit_sha` for a
   record whose artifact is not `source` refused), `tests/platform/runner/deployapproval/test_status.py`, a hub
   test of the attention derivation next to the existing ones (an open request stays `needs_decision/approval` across a
   later human prompt and a subagent wake, and leaves it at decision and at expiry; with approver A's notice unread, a
   request to approver B notifies B, and B's notice detail names the reason `approval`);
   `tests/platform/test_prerequisites.py` stays green.
6. **Approval page, `deploy.decision` and the continuation** (web client, hub event kind): the page, the blob check, the
   ceremony, decline, the view's actions of the amended ADR-076 §8 and the agent tool's `--approve`/`--decline` of §7,
   `request_closed` with its enum entry and its row, the continuation cause `deploy` in `credentials.acting` (`CAUSES`,
   `src/agent_runner/credentials/acting.py:178`) with a runner migration created with `scripts/new_migration.py runner
   deploy_continuation --purpose …` (the `runner` series takes IDs) that widens `platform_prompt_cause_check`, as
   `20261210102738_wait_wake` did for `wait`, the attention refresh at a decision and the expiry job.
   Tests:
   `web/e2e/deploy-approval.spec.ts` with the Chromium virtual authenticator, `web/tests/core/deploy/page.test.ts`, a
   hub test of the event (only the approver, only once, `request_closed` after a decision and after expiry, the record
   leaves `needs_decision` at both) next to the existing event tests, a runner test of the continuation (written once
   with the requesting turn's acting user for the audit; written also when that person no longer acts; none when the
   task owner no longer writes in the workgroup), and an agent tool test next to `tests/platform/tool/` (`--approve`
   names the page and sends no prompt; `--decline` writes one `deploy.decision` with the reason and is refused for a
   non-approver).
7. **`deploy.approval_deliver`**: the checks, the signature file, the result and the audit items.
   Tests:
   `tests/platform/runner/deployapproval/test_delivery.py` against the fake mailbox of step 4 and a fake gate that
   applies T1, T2 and T5-T8 with `ssh-keygen -Y verify`: two platform passkey keys deploy, as do a passkey and a device
   key and two keys of one principal; one key that signed twice (two files) does not, nor one key listed under two
   principals; an expired request, a reused nonce, an older `issued` and a commit that is not on the branch are
   refused; a retired record is refused before anything is written; a delivery repeated after a restart writes
   nothing new; a signature file present with other bytes is replaced.
8. **Spec and guide**: 03-api.md (types, events), 04-crypto.md (what the hub sees), the operation list of the guide and
   `agent-parity.md`.
   Tests: `tests/platform/test_docs.py`, `tests/platform/test_konzept.py`.

### 8. Questions for the owner
All three are decided (2026-12-12).
Q1 and Q2 are recorded in the owner-decision comment on pull request #849 (comment
7647670138); the owner's further words came with the instructions for this amendment.

- **Q1** A person's passkey as an approver next to the device keys?
  **Decided: yes.**
  The comment: "Q1: yes.
  A person's
  passkey is an approver next to the device keys."
- **Q2** Passkey approvals count as at most one of the required approvals?
  **Decided: no.** The comment: "Q2: no. The
  rule is exactly: two keys.
  Every registered approval key counts the same, whatever kind it is (approval passkey or
  device key) and wherever it comes from.
  There is no cap on passkey approvals, and approvals do not have to come from
  two distinct principals: two approvals by two different keys roll out a commit."
  The owner's own words: „nein 2 keys,
  egal von wo, alle keys sind gleichberechtigt“, „das konzept ist falsch und muss angepasst werden, es sind 2 keys.
  punkt“, and later the same day „zwei Passkeys auf der Plattform allein einen Deploy freigeben ist erlaubt, es braucht
  nur 2 freigaben. es liegt in der verantwortung des teams die schlüssel die whitelistet werden korrek und sinnvoll zu
  wählen“.
  So T3 is dropped and T7 requires two distinct keys; sections 2 and 6 carry the rule and its residuals.
- **Q3** The delivery key and the Access service token as a platform credential?
  **Decided: no.** The owner's words:
  „gerät holt selbst, A“.
  The target fetches the code and the approvals itself; the platform gets no credential and no
  access to any target and only places its signature into the approval mailbox, like every other approver.
  The push
  delivery and the credential kind `deploy_target` of the first version are dropped (sections 3 and 4).

## Consequences
- A person approves a deploy from any browser where their approval passkey is available, without a terminal, an SSH
  key or a Cloudflare login; the deploy follows without manual steps once the gate holds two approvals.
- The platform holds no credential of any target and has no way in: it reads GitHub and the mailbox and writes
  signatures and requests into the mailbox.
  A compromised mailbox or GitHub can withhold or delete approvals, never
  forge them.
- For an honestly enrolled key the platform can carry and display approvals but not make them; a compromised platform
  can trick a person into one approval per gesture, or, by substituting the key at enrollment, make approvals under
  that person's principal.
  Under the owner's two-key rule two such approvals deploy: **a compromised platform holding
  two listed keys approves alone**, without any person, for any request on the environment's branch, a rollback
  included.
  The owner accepted this residual (2026-12-12).
  Only a target that lists at most one approval passkey
  excludes it - the team's choice, not enforced by the gate; with two or more listed approval passkeys it stands,
  whatever other keys are listed.
  The out-of-band fingerprint comparison narrows the substitution case;
  the target's record (T4) reveals it after the fact.
- A person whose principal has two keys in a target's list approves a deploy alone; whether a person gets a second key
  is the team's decision when it installs the lines.
- Passkey approvals are asked only for artifacts the target builds from the commit, not for images built by CI.
- The hub learns from metadata and the audit that a target of a user exists (record ID), when which commit was
  requested, approved or declined by whom, and the outcome; not the repository, the mailbox or the request text.
- Synced passkeys bring the approval key to every device of the person's passkey provider; that is the provider's
  protection, as for sign-in.
  A hardware security key instead keeps it on one device; both register the same way.
- This decision depends on the general two-key deploy gate, which is not built yet: until a target's gate reads the
  mailbox and publishes its signed status, `deploy.approval_request` for it fails at check 3.
- Not part of this decision: a rollback asked for by the platform, writing a target's allowed-signers list, and targets
  whose gate does not read the mailbox.

## Alternatives considered
- **Push delivery with a platform credential (the first version of this decision):** the executor pushed a bundle and
  the signatures over SSH through Cloudflare Access with a sealed delivery credential `deploy_target`.
  Rejected by the
  owner on 2026-12-12 (Q3, „gerät holt selbst“): the platform would hold a way into every target, and a target without
  GitHub access could not check itself that the commit is on the branch.
- **At most one passkey approval per deploy (T3) and two distinct principals (T7 as first proposed):** a compromised
  platform could then at most add one approval and never deploy alone.
  Rejected by the owner on 2026-12-12 (Q2,
  section 8): „nein 2 keys, egal von wo, alle keys sind gleichberechtigt“; the residual this leaves is stated in
  section 2, and the choice of keys is the team's.
- **An SSH approval key sealed under the passkey's PRF and opened in the browser:** the key would live in the memory
  of a page the platform serves; a compromised hub could take it and approve without the person (section 1).
- **An approval key held by the central executor and released by the person's confirmation:** the platform would hold
  approval power; the hub may run on a target whose deploys are approved this way.
- **`human.approval` alone, with the executor signing after "Approved.":** the same, and the answer is text of the
  platform's chat, not a signature the target can verify.
- **A FIDO security key with `ssh-keygen -t ecdsa-sk` on the person's computer:** needs a terminal and OpenSSH on the
  person's side, which the owner excluded.
- **Using the sign-in passkey:** every sign-in would be a gesture of the key that approves, so any sign-in a
  compromised page serves could be an approval.
  With a dedicated credential a prompt that offers it alone is an
  approval, and a sign-in yields one only when the person picks the approval entry (section 2).

## Deviation from DESIGN.md
None.
