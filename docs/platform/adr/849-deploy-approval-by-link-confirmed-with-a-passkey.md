# ADR-849: A session asks a person for a deploy approval by link – the person confirms on agent.dfx.swiss with a dedicated approval passkey, whose WebAuthn assertion the deploy target verifies itself as an OpenSSH signature

Status: Proposed (2026-12-09); the owner decided Q1 and Q2 on 2026-12-12 (section 8), Q3 is open. Amends
[ADR-076](076-situation-view-and-attention-categories.md) §2 (rule 3a and the follow-up prompt), §5, §7 and §8 for the
type `deploy.approval_request` (section 3).

- [KONZEPT](../KONZEPT.md): [§5](../KONZEPT.md#k-5), [§10 Punkt 3](../KONZEPT.md#k-10-b3), [E-05](../KONZEPT.md#e-05), [E-11](../KONZEPT.md#e-11), [E-31](../KONZEPT.md#e-31), [E-50](../KONZEPT.md#e-50), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: A session that needs a release of a signed-approval deploy target rolled out requests `deploy.approval_request`; the central executor checks the commit on `main`, reads the target's status, builds the compare and stores a sealed request; the person gets a link, sees every detail and the exact text to be signed on agent.dfx.swiss and confirms with a dedicated approval passkey (ES256, user verification); the WebAuthn challenge is the OpenSSH SSHSIG signed-data blob, so the assertion is wrapped unchanged as a `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signature that the target host verifies with `ssh-keygen -Y verify` against its own allowed-signers list; for an honestly enrolled key the platform can deliver an approval but never make one (the enrollment residual is stated); after the decision the session requests `deploy.approval_deliver`, which pushes bundle and signature with the owner's sealed delivery credential `deploy_target`, and follows the rollout with `deploy.status`; a commit rolls out once approvals by two distinct keys verify, and every approval key counts the same, approval passkey or device key, wherever it comes from (owner decision Q2), so a compromised platform that holds or tricks two keys can deploy, a residual the owner accepted (section 2)

## Context
- The owner asked for it: a session that needs a release of a deploy target rolled out sends its person a link; the
  person opens it on agent.dfx.swiss, sees every detail and confirms with the passkey they have on the platform. No
  terminal, no SSH key and no Cloudflare login on the person's side; the rollout then runs without manual steps.
- **The deploy target** (the first one is a private infrastructure repository with a host of its own; this public
  repository names neither, and every target-specific value lives in a sealed record of the owner, section 4) rolls out
  a commit of its `main` branch once enough signed approvals are verified on the target host:
  - An approval is an OpenSSH signature (`ssh-keygen -Y sign`, a fixed namespace) over a fixed four-line text that names
    the repository, the branch `main` and the 40-hex commit.
  - An approver's script fetches `main`, checks that the commit is on it, shows the deployed commit, the compare from
    the deployed to the new commit and the targets marked dirty, then pushes a Git bundle and the signature over SSH
    (through Cloudflare Access) to a restricted account whose forced command takes only bundles, signatures and a status
    query.
  - The host verifies every signature with `ssh-keygen -Y verify` against an allowed-signers list that exists only on
    the host. The rule for it is the owner's (Q2 of 2026-12-12, section 8): approvals by two distinct keys of that
    list roll out a commit, and every key of the list counts the same (T7). The host has no GitHub access; a deploy service on it rolls out every
    two minutes.
  - Only persons approve. Automation never approves.
- **Why the platform must not be able to approve.** Everything of a session, its work VM and the central executor of
  [ADR-538](538-a-runner-is-only-hardware.md) is automation. Moreover the hub itself may run on a host whose deploys are
  approved this way, so an approval the hub could produce would protect nothing. An approval therefore has to be made
  by a key that only the person's authenticator holds, and be checked by the target, not by the platform.
- **Approval rule.** [E-11](../KONZEPT.md#e-11) and [ADR-079](079-no-approval-as-precondition.md) forbid approvals the
  platform invents as a precondition. This is not one: the target demands it, and it protects third parties (the
  services the target runs); the platform makes the existing approval reachable without a terminal.
- **Built before.** Passkeys of the account with WebAuthn on the platform's RP ID (`GET /v1/config` `rp_id`,
  `origin`) and the passkey error codes of 03-api.md §11 ([ADR-006](006-passkey-prf-key-management.md) for the PRF key
  management, which this decision does not use); the operation `human.approval` with the attention category
  `needs_decision/approval` and its notification (ADR-076); credential records sealed under the owner's `CK`, released
  to workgroups and used only for the owner's own instructions ([ADR-110](110-dfx-debug-queries-by-the-platform.md) §3);
  the pattern of an operation that delivers to production with the owner's sealed credential
  ([ADR-524](524-cloudflare-pages-deployments-by-the-platform.md)); every credential function in the central executor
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
    origin have to be checked by the target's own script from the signature fields; both are covered by the signature.
  - The assertion must not request extensions (no PRF in this ceremony): authenticator extension data would change the
    signed bytes.

## Decision

### 1. The approval is a WebAuthn assertion that the target verifies itself
- The person's **approval passkey** (section 5) is an ES256 credential on the platform's RP ID. Its public key, written
  as `sk-ecdsa-sha2-nistp256@openssh.com` with `application` = the RP ID, is a line of the target's allowed-signers
  list, installed there by the target's operators by hand.
- To approve, the person's browser runs one WebAuthn `get` ceremony whose `challenge` is the SSHSIG signed-data blob of
  the approval text (namespace and text of the target, section 3), with `allowCredentials` naming only the person's
  approval credential, `userVerification: "required"` and **no extensions**. The browser computes the blob itself from
  the text it shows on the page, so the shown text and the signed text come from the same bytes in the client.
- The browser wraps the assertion without changing a byte: `r` and `s` from the DER signature as `mpint`, the flags and
  the counter from `authenticatorData`, the page's origin, the `clientDataJSON` exactly as the browser produced it and
  empty extensions, inside an armored SSHSIG (version 1, the public key blob, the namespace, empty reserved, `sha512`).
  An assertion whose `authenticatorData` carries the extension flag (`0x80`), lacks user presence (`0x01`) or user
  verification (`0x04`), or names another RP ID hash is refused in the browser and again by the executor before
  anything is delivered (section 3).
- OpenSSH checks the `clientDataJSON` itself: it must begin with the WebAuthn type `webauthn.get` and the challenge
  (base64url of the signed-data blob), in that order, as the browsers produce it (the WebAuthn "limited verification"
  form). The executor checks the same before delivery, so a browser that writes another form fails with a clear text
  on the platform instead of a refusal on the target.
- **What the platform can and cannot do.** The private key never leaves the authenticator. For a key that was enrolled
  honestly, the hub, the central executor, the runner devices and every session can carry, store and deliver an
  approval, never make one: without the authenticator and the person's gesture no signature exists, and the target
  accepts only what verifies against its own allowed-signers list. Two residuals remain, both stated in section 2: the
  page that the platform serves at approval, and the page that shows the key at enrollment.
- **Rejected:** an SSH approval key sealed under the passkey's PRF output ([ADR-006](006-passkey-prf-key-management.md))
  and opened in the browser to sign with `ssh-keygen`'s format. The key would exist in the memory of a page the platform
  serves, so a compromised hub could serve a page that takes it, and from then on approve anything without the person.
  With the assertion the worst a compromised page gets is one signature per gesture of the person (section 2).

### 2. Blind signing and enrollment: the limits, stated openly
The rule of the target is the owner's (Q2, section 8): a commit rolls out with approvals by **two distinct keys** of
its allowed-signers list, and every key counts the same, whatever its kind (approval passkey or device key), its
origin or its principal (T7, section 6). There is no cap on passkey approvals and no requirement of two distinct
principals. This section says what that rule leaves open when the platform is compromised; the owner accepted these
residuals with the decision of 2026-12-12, and this decision adds no limit of its own against them.

**Blind signing.** The page that shows the details and the challenge it passes to the authenticator both come from the
platform. A compromised hub (or a compromised web client release) could show commit A and have commit B signed, or pass
an approval challenge off as a sign-in. The authenticator shows the person no content, only which credential is used.
What the platform does:

- **A dedicated approval passkey** (section 5): a credential of its own, named for its purpose, never used to sign in
  and never with PRF. A sign-in credential produces nothing a target accepts, because it is in no allowed-signers
  list. The approval credential is discoverable, so the sign-in's chooser (empty `allowCredentials`,
  `POST /v1/passkeys/login/begin` of 03-api.md) lists it among the person's entries, and the hub refuses it there. What marks an
  approval is a prompt that offers **only** the approval credential (`allowCredentials` naming only it, section 1), not
  a prompt that names it. A compromised hub can still serve a sign-in whose challenge is an approval blob: when the
  person picks the approval entry there, that gesture is an approval without the approval page. The settings section
  of section 5 tells the person never to pick that entry at sign-in; nothing else limits this case.
- **The full commit SHA and the exact text to be signed** are on the page, above the confirm button, next to the
  deployed commit and the compare; nothing is abbreviated.
- **The commit must be on `main` of the target repository**, checked by the executor against GitHub before anything is
  shown or sent (section 3). The target has no GitHub access: it checks only that the bundle's ref is
  `refs/heads/main` (T5) and that the commit moves forward (T8), not that the commit is on GitHub's `main`. The
  executor's check therefore holds only while the platform is honest.

What this leaves open under the two-key rule: a compromised platform that gets one gesture from each of two persons
with approval passkeys has two approvals of two distinct keys for a commit of its choice - any commit it builds that
descends from the deployed one, whether or not it is on GitHub's `main` - and that commit rolls out, although no
approver device outside the platform ever fetched or showed it. Each gesture still gives at most one signature; but no
approval from outside the platform is needed any more.

**The enrollment residual.** The allowed-signers line and its fingerprint (section 5) are shown by a page the hub
serves. A compromised hub at enrollment can show the line of a key it holds itself instead of the person's passkey;
once the operators install that line, the hub makes approvals under the person's principal without the authenticator
or the person. Platform passkeys offer no source the hub does not serve: their managers show no public key, and they
mostly give no attestation a target could check. So for this residual "the platform can never make an approval" does
not hold, and under the two-key rule:

- a hub that substituted the keys of two enrollments holds two keys of the list and **deploys alone**, any commit it
  builds that descends from the deployed one, whether or not it is on GitHub's `main`, without any person;
- a hub that substituted one key needs only one further approval, for example one blind gesture of another person on
  the platform.

What remains against it, none of it a limit of the target:

- **The fingerprint is compared outside the platform** (section 5), which catches a substitution only when the person
  reads the fingerprint on a device and at a time where the hub is not yet compromised; this narrows the window, it does
  not close it.
- **The target's own record** names every approval it holds with its principal; operators who see an approval the
  person does not know of remove the line (T4). This is detection after the fact: a rollout that two such approvals
  started has already happened.

**One person, two keys.** Because the principals do not have to differ, a person whose principal has two keys in the
list - for example an approval passkey and a key on an approver device - rolls out a commit alone. That is the owner's
rule, not a compromise; whether a person gets a second key is the decision of the target's operators, who install
every line by hand.

### 3. Operations
Three operation types, each short, executed by the central executor ([ADR-538](538-a-runner-is-only-hardware.md) §4;
the hub routes them there like `dfx.debug`), and one person action on the approval page between them. No operation
stays open while a person decides, and none runs longer than the 10 minutes of a waiting `deploy.status`.

**Which values of the record leave the executor.** `host`, `host_key`, `ssh_key`, `access_client_id`,
`access_client_secret` and `template` (section 4) never leave the central executor: no session, VM, event, log line or
audit row carries them. Three values are needed to show and to sign an approval and travel in the sealed request
(`deploy.request` below, sealed under the workgroup key, so readable by the readers of the workgroup and never by the
hub): `repository`, `namespace` and the approval **text** rendered from the template (the four lines, not the
template). The session's results name the `repository` as well; the audit names none of the three.

**`deploy.approval_request` `{target, commit_sha, approver?, note?}`** – class `merge` (ADR-524 §7: releasing to
production belongs with merging). `target` names a target of the owner's `deploy_target` records by its label
(`^[a-z0-9][a-z0-9-]{0,62}$`); `commit_sha` 40 lower-case hex digits; `approver` optional, a user ID of a member who
reads the session's workgroup (default: the person whose instruction started the turn); `note` optional, 1–500
characters, shown on the page as the session's words. Dedupe fields: target, commit_sha, approver; window 24 h, the
lifetime of a request. As [ADR-012](012-operations-contracts-and-idempotency.md) says, the `succeeded` request holds its
slot for the whole window, and a repetition is a `duplicate` that returns the original result, also after the request
was decided. That result names the `request_id`, so the session reads the request's state from the continuation or the sealed `deploy.decision`.
A new request for the same commit and approver after a decline is possible only once the window ended; the session
says so to its person, or asks another approver.

- **Access** (pre-check and again at execution, as ADR-110 §3 and ADR-524 §3): the session belongs to a task of the
  record's owner, the person whose instruction started the turn is that owner (a continuation of the owner's own turn
  counts), the record verifies and opens in the central executor, its **sealed** release names the session's workgroup
  and the owner has explicit `read` or `write` access to it now. Main sessions only (`rights_denied` for a subagent, as
  `human.approval`). The approver must have a registered approval passkey (`not_found`, naming the settings step of
  section 5 and that the target's operators install its line).
- **Checks before anything is shown** (in this order, each with its text, E-05):
  1. GitHub, read with the owner's identity: the commit exists in the target repository (`not_found`) and is on `main`
     (the compare `main...commit` answers `identical` or `behind`; otherwise `params_invalid`: "the commit is not on
     `main` of the target repository").
  2. The target's status query through the intake account (section 4): the deployed commit, the targets marked dirty,
     the approvals the target holds for this commit (`n of m`, with the principals) and its rollout state. No answer:
     `upstream_error`, retryable, naming the target label and the Access or SSH step that failed.
  3. The commit is a descendant of the deployed commit (the compare `deployed...commit` answers `ahead`); the deployed
     commit itself is answered `succeeded` with `already_deployed: true` and no request; an older commit or a diverged
     one is `params_invalid` ("a rollback is not part of this decision").
- **The compare** the page shows, built by the executor: the pull requests merged between the deployed and the new
  commit (number, title, author, merge commit), the commits without a pull request, the changed paths (at most 1000,
  then `truncated`) and what the rollout will do – the targets the target's status marks dirty and, where its status
  names them, their actions (restart, image build). The platform does not guess actions from paths: a target whose
  status names no actions shows "the target names no actions".
- **The request.** The executor renders the approval text from the record's template (placeholders `{repository}`,
  `{branch}` = `main`, `{commit}`; the result must be the target's fixed four lines, at most 1024 bytes, printable
  ASCII), computes the signed-data blob and stores the request sealed under the workgroup key as an event of the task
  (`deploy.request`: `{request_id, operation_id, target, record_id, repository, commit_sha, deployed_sha, compare, status, namespace,
  text, blob_sha256, approver, note, expires}`), so the hub sees its metadata only ([04-crypto.md](../spec/04-crypto.md) §7). The registration carries, as
  plaintext metadata the hub needs, `request_id`, `approver_id` and `expires` (as `person.request` carries its
  `assignee_id`). `record_id` is the immutable ID of the `deploy_target` record the label resolved to; everything
  after the request uses that ID and never the label again. The request expires after 24 h.
- **The session's answer** ends the operation: `succeeded` with `{request_id, url, expires, deployed_sha}` once the
  sealed request is stored. The session ends its turn; it does not poll.

**Notification – an amendment of [ADR-076](076-situation-view-and-attention-categories.md) for this type.** The rules of
ADR-076 match `human.approval` only, so this decision amends five of them for `deploy.approval_request`:

- **§2 rule 3a:** the newest operation of the ended turn that matters may also be a `deploy.approval_request` that
  `succeeded` and whose request is open (not decided, not expired) → `needs_decision/approval` (ref: the operation; the
  record names the request).
- **§2, the follow-up prompt:** "a follow-up prompt is a new human input: everything before it no longer counts" does
  not apply to an open request. A `deploy.approval_request` of the task whose request is open keeps the record at
  `needs_decision/approval` until the request is decided or expires, whatever prompts come in between; a chat line of
  the person neither approves nor declines it.
- **§7:** for such a record `agent-platform task prompt --task T --approve` sends no prompt; it names the approval page
  (`/approve/<request_id>`), because only the passkey ceremony in the browser signs. `--decline [--text …]` writes the
  `deploy.decision` `declined` with the text as its reason, as the view's "Decline" does, and only for the approver.
- **§5:** for such a record `task.attention` goes to the request's `approver_id` while that person reads the workgroup,
  and to the task owner only when the owner is the approver. The `ref` keeps ADR-076's form
  `needs_decision:approval:<seq>`; each new request changes the record and so is a new occasion with a new `seq`, and
  the rule "a further occasion of the same task notifies only once the
  previous `task.attention` of that task was read" counts per recipient (`recipient_id`, as the hub's attention rule
  already does): an unread notice of approver A never holds back the first notice of approver B's request.
- **§8:** for such a record the view does not offer approve / decline as a prompt `Approved.` / `Declined.`. It offers
  "Review and approve", which opens the approval page (`/approve/<request_id>`), and "Decline", which writes the
  `deploy.decision` below; both only to the approver.

**After the decision** the runner that serves the task's main session writes one content-free continuation prompt,
through the same path as the wake of a working mode's driver ([18-working-modes.md](../spec/18-working-modes.md) §6):
`credentials.acting.continuation` with a new cause `deploy`, added in step 6 to `CAUSES` and, by a new runner
migration, to the database check `platform_prompt_cause_check` (as `0064_mode_wake` did for `mode`). It writes it when it receives
the `deploy.decision` the hub accepted. The continuation carries the acting user of the turn that requested the
approval, while `still_acting` keeps that person, so `deploy.approval_deliver` has the owner as its actor and passes
the access check. When that person no longer acts in the workgroup, no continuation is written, and the task shows
the decision. The prompt names only the request ID and the decision, and says what to do next:
`deploy.approval_deliver` after an approval, nothing after a decline (the reason is in the sealed decision).

A continuation is no human prompt, so it does not end the turn bound of ADR-076 §2. The record leaves
`needs_decision` through the amended rules of ADR-076 §2 alone: they keep it while the request is open, also across
human prompts, and drop it once it is decided or expired. The hub
refreshes the task's attention when it accepts a decision (a writer of an input, ADR-076 §4), and a hub job
refreshes the tasks whose requests expired, so an expired request leaves `needs_decision` without any prompt.

**The approval page** (web client, signed in as the approver; another person gets `forbidden`). It opens the sealed
request and shows: target label and repository, branch `main`, the **full** new commit and the deployed commit, the
compare, the dirty targets and their actions, the target's approvals so far (`n of m` and the principals), the
session's note marked as the session's words, the task and the person who asked, the expiry, and the exact approval text
with its namespace. It recomputes the blob from that text and refuses to continue when its SHA-256 differs from
`blob_sha256` of the request. Two buttons:

- **Confirm with passkey** runs the ceremony of section 1 and sends the armored signature and the WebAuthn fields to
  the hub as a person-signed event `deploy.decision` `{request_id, decision: "approved", signature}` (sealed under the
  workgroup key; author signature of the person as every event).
- **Decline**, with an optional reason (≤ 500 characters): `deploy.decision` `{request_id, decision: "declined",
  reason?}`. Declining needs no passkey. It is recorded and ends the request.

The hub accepts `deploy.decision` only from the request's `approver_id`, only while the request is open, and only once
(the request's state is metadata of the registration). A decision on an expired or already decided request is refused
with the new code `request_closed` (409, "the approval request is already decided or has expired"; the client shows the
request's state and sends nothing again). It is not `event_conflict`, whose handling, a new event ID, would send a
second decision. Step 6 adds `request_closed` to `contracts/enums/error-codes.json` and its row to
[15-prerequisites.md](../spec/15-prerequisites.md) (class `input`, handling: the page shows the decided or expired
request).

**`deploy.approval_deliver` `{request_id}`** – class `merge`, requested by the session after the continuation
instruction. Dedupe field: request_id; window 24 h. The same access check as the request; the request must be approved
(`params_invalid` otherwise, naming its state). The executor:

1. opens the record of the request's `record_id`, never the label, and refuses it when it is retired (`not_found`,
   "the target of this approval was retired; ask for a new approval"), so a label reused after the request never
   redirects the delivery to another host or repository; then re-checks that `main` still contains the commit and
   that the target deploys the `deployed_sha` of the request, or a
   descendant of it that is still an ancestor of the approved commit; anything else, also an older base after a
   rollback on the target, is `params_invalid` ("ask for a new approval"), so a delivery never ships more than the
   compare the person approved;
2. checks the signature form before delivery (section 1: type, public key = the approver's registered approval key,
   namespace, flags `0x01` and `0x04` set and `0x80` clear, RP ID hash, origin = the platform's origin, the
   `clientDataJSON` prefix and challenge = the stored blob) and verifies the P-256 signature itself; a failure is
   `params_invalid` with its reason and nothing is delivered;
3. builds the **bundle** the target takes the way `github.bundle` builds its own: without the `git` binary and without
   parsing a single object of the untrusted stream. It fetches the approved commit with the Git fetch of
   `github.bundle` (`gitwire`, the owner's identity), which returns its whole history, and writes the pack unchanged
   behind a bundle header that names the target's deployed commit as its only prerequisite (`-<sha>`) and the one ref
   `refs/heads/main` at the approved commit. `gitwire.bundle_header` writes only ref lines today, so step 7 extends it
   with prerequisite lines. The pack holds more history than the prerequisite needs; a bundle with a prerequisite stays
   valid with it, and the target verifies and applies it with its own `git`. The fetch itself is capped at 512 MiB as
   in `github.bundle` (`snapshot.BoundedSink`), so a larger history ends `size_exceeded` naming the limit, as
   `github.bundle` answers it, before more is written. The bundle never enters a session's workspace or a VM. There is
   no scratch repository, but as in `github.bundle` (`bundle.build`) the bounded raw answer is stored first, the bundle
   file is written from it, and the answer is deleted only then: at most two copies at a time, so the peak footprint on
   the executor's disk is about twice the limit plus the header. Before the fetch the executor checks that much free
   space (otherwise `upstream_error`, retryable, naming the executor's disk). Both files live in the operation's
   scratch directory (`snapshot.scratch_dir`, `op-<operation id>`, below the runner's `tmp`), removed in a `finally`
   after the push and after every failed fetch, build or push. When a restart kills a running delivery and the
   `finally` never runs, the start of the daemon empties `tmp` (`lifecycle.prepare_home`) and with it the directory;
   `snapshot.sweep` only removes a directory that outlives its operation without a restart;
4. pushes the bundle and the armored signature through the intake account, using exactly the forced-command interface
   of the target (bundle, signature, status), and answers the target's word: accepted with `n of m` approvals, or
   refused with the target's reason (printable ASCII, bounded, every value of the record replaced by `[hidden]`).

Result: `{request_id, target, repository, commit_sha, delivered, approvals: {n, m}, reason}`. When approvals are still
missing it says that an approval by another key of the target is still needed, on the platform or on an approver
device. A refusal by the target ends the operation
`failed` (`upstream_error` with the target's reason), which frees its dedupe slot, so the same approved signature can
be delivered again once the cause is mended. Steps 1–3 are retryable. After the push has left
the executor, two paths end the operation `timeout` without a retry, each with the same message of this type ("The
push of the approval may have reached the target. Read `deploy.status` before you deliver again."):

- **A restart while it runs:** `deploy.approval_deliver` joins `INTERRUPTED_ACTIONS`, so the pipeline ends it when it
  finds it `executing`. Step 7 lets each type of that list carry its own message, because `INTERRUPTED` today is a
  sentence about Cloudflare.
- **A lost answer to the push** (no answer, a timeout or a broken connection after the bundle was sent): the executor
  handles it itself, as the deploys of ADR-524 §6 do.

A drain holds it like every executor, and it never runs longer than the push.

**`deploy.status` `{target, commit_sha?, wait_seconds?}`** – class `read`, the same access check, no dedupe: the
target's status (deployed commit, dirty marks, approvals per pending commit with `n of m`, rollout state). With
`commit_sha` and `wait_seconds` (0–600) it waits, querying every 30 s, until the deployed commit is `commit_sha`
(`rollout: "rolled_out"`) or the target reports the rollout failed (`"failed"` with its reason), and otherwise answers
the last state at the end of the wait (`"rolling"` or `"waiting_for_approvals"`). A restart while it waits
ends it `timeout` (retryable) like every operation found `executing`; it changes nothing outside, so the session simply
requests it again. The session follows the rollout with it after the delivery.

**Audit.** The executor writes the audit item `deploy.approval` (target kind `credential`, target the `deploy_target`
record) for every `deploy.approval_request` and `deploy.approval_deliver` that passed the access check:
`{operation_id, kind: request|deliver, request_id, requester_id, approver_id, commit_sha, deployed_sha,
key_fingerprint, approvals_n, approvals_m, result}`. The hub writes `deploy.decision` `{request_id, approver_id,
decision}` when it accepts a decision. Together they name who asked (the owner, whose instruction it was), who
confirmed or declined, which commit on which target (the record), the SHA-256 fingerprint of the approval key and the
outcome. Never the signature, the template, the host, the repository name, the SSH key or the Access token; the audit
chain takes no free text, so neither the decline reason nor the note.

**Rights profiles.** `deploy.approval_request` and `deploy.approval_deliver` are class `merge`: the built-in role
`merge` and sessions without a profile may request them; `development`, `review`, `security` and `read_only` may not
(`rights_denied`, ADR-094 §3). `deploy.status` is class `read`.

**What a session sees.** The request's result with the link and the expiry, the continuation instruction with the
decision, the delivery's result and the status. No operation result carries the namespace, the approval text or the
signature. The sealed events `deploy.request` and `deploy.decision` are content of the workgroup, so a session can read
them with the read tools like its person ([ADR-089](089-sessions-read-like-their-human.md)). None of them is a secret: the
values of the record that are secret never enter them (above).

### 4. The delivery credential `deploy_target`
- A new credential kind `deploy_target`, **one record per target** (several per user, each with its record ID, like
  `mailbox`), sealed under the owner's `CK`; the hub never sees its content. Body: `label` (the name sessions use),
  `repository` (`owner/name` at GitHub), `host` (the SSH address of the intake account), `host_key` (the pinned host
  key line), `ssh_key` (the private key of the restricted intake account), `access_client_id` and
  `access_client_secret` (the Cloudflare Access service token), `namespace`, `template` (the four-line message with its
  placeholders) and the release `use {wgs}`, as `cloudflare_pages` (ADR-524 §2).
- Agent tool: `agent-platform credentials set-deploy-target --label <label> --repository <owner/name> --host <address>
  --host-key <line> --namespace <ns> --template-file <path> [--release <wg>]...` reads the SSH key and the Access secret
  from standard input only. `credentials list` shows the label and the released workgroups, nothing else; `credentials
  retire --kind deploy_target --id <id>` retires one. The web client knows the kind (lists, checks, rotates,
  retires).
- **No deletion** ([E-66](../KONZEPT.md#e-66): the hub does not delete what it received). A `deploy_target` record is
  never deleted and never overwritten by retiring. Retiring leaves the stored row (`hub.credential`: header,
  ciphertext, signature and version) exactly as it is and only sets a mark outside the sealed body, `retired_at`, as
  `hub.passkey.removed_at` and `hub.github_hook.retired_at` do today (a hub migration of step 3 adds the column). The
  executor refuses a retired record like a missing one (`not_found`, naming the label). A retired record is never
  stored again: a new record takes a new ID.
- **Which records the uniqueness checks count.** The label check below and the executor's lookup by label skip retired
  records, so a retired record's label may be used again and a reused label is never ambiguous. The namespace check
  below includes retired records, so a retired target's namespace stays reserved and no later record of the owner can
  make an approval given for the retired target verify elsewhere.
- **One namespace per target.** The signed text names only repository, branch and commit, so one assertion would verify
  on every target that shares the repository and the namespace, and one gesture would count as an approval on each of
  them.
  Storing a record (agent tool, web client) is therefore refused when its `namespace` equals the namespace of another
  `deploy_target` record of the owner (`params_invalid`, naming the other record's label). The executor re-checks this
  before it renders a request. Records of other owners are sealed and cannot be compared; requirement T6 covers them.
- **One label per target.** Sessions select a record by its `label`, so storing a record is refused the same way when
  its `label` equals the label of another `deploy_target` record of the owner (`params_invalid`, naming the record).
  The executor re-checks it at every operation and refuses an ambiguous label (`params_invalid`) instead of picking a
  record.
- Used only by the central executor, for the one operation, and never written to a disk of its host, a log or an
  audit row. Its SSH key is not a key of the target's allowed-signers list, and it is a different key type.
- **It carries no approval power.** Whoever holds it can upload bundles and signatures and read the status – exactly
  what the forced command allows – and nothing else; the target accepts an approval only when it verifies against its
  own allowed-signers list. A leaked delivery credential lets an attacker deliver signatures that already exist or read
  the status, not approve.

### 5. Registering the approval passkey
- A section "Deploy approval key" in the person's settings creates the dedicated credential with one WebAuthn `create`
  ceremony: `pubKeyCredParams` only ES256 (`-7`), `userVerification: "required"`, `residentKey: "required"`, a
  **user handle of its own** (not the account's) and a `user.name`/`displayName` that names the purpose ("agent.dfx.swiss
  deploy approval – <person>"), so authenticators keep it as an entry of its own and their prompts name it; no PRF and
  no other extension. The section tells the person never to pick that entry when signing in (section 2).
- The hub (`agent_core.passkey`) verifies the attestation as for sign-in passkeys and refuses anything else: another
  algorithm, a missing user-verification flag or an extension output (`credential_invalid`, `user_verification_missing`).
  It stores the credential with the purpose `approval`: the sign-in refuses it (`credential_invalid`), the approval
  page uses only it. One approval credential per person; a new one retires the old one after a confirmation, and the
  page says that the old line must be removed from every target.
- The page then shows the **allowed-signers line** for the target's operators – `<principal>
  namespaces="<namespace>" sk-ecdsa-sha2-nistp256@openssh.com <base64 key blob>`, the principal and namespace left for
  the operators to fill – and the key's SHA-256 fingerprint. The operators install it by hand on the target host after
  comparing the fingerprint with the person on a channel outside the platform. Once installed, the line counts like
  every other key of the list (T7). The hub serves the page that shows the line, so this comparison narrows but does
  not close the enrollment residual of section 2. **The platform never writes a target's allowed-signers list.**
- Retiring the approval credential is possible at any time; the hub keeps it marked retired and never uses it again
  (E-66), and the page says that the line must also be removed from every target, because the platform cannot do it.

### 6. Requirements on a target
A target accepts passkey approvals only when it meets these (each in its own repository, not part of this decision's
implementation):

- **T1** verifies every signature with `ssh-keygen -Y verify` against its own allowed-signers list (the first target
  does this today). The list and the check (the target's gate) live on the target alone, owned by root and changed only by an operator at
  the target; neither is part of anything the target fetches or applies automatically. Nothing from outside - the
  platform, GitHub, a registry or any other remote system - can change the list, override the check or switch it off.
- **T2** for a signature of type `webauthn-sk-ecdsa-sha2-nistp256@openssh.com`, its script reads the flags and the
  origin from the signature and requires user verification (`0x04`), the exact origin of the platform and no
  `crossOrigin` true in the `clientDataJSON`; OpenSSH checks user presence itself.
- **T3** dropped by the owner decision Q2 of 2026-12-12 (section 8): there is no cap on passkey approvals. The number
  stays free so that the other requirements keep theirs.
- **T4** the status query names the deployed commit, the targets marked dirty (and their actions where it can), the
  approvals held per pending commit with their principals, and the rollout state with its reason.
- **T5** the intake account stays restricted by its forced command to bundles, signatures and the status query, and
  only accepts bundles of `main`.
- **T6** verifies with a namespace that no other target uses, so an approval made for one target never verifies on
  another.
- **T7** rolls out a commit only when approvals by at least two distinct keys of its allowed-signers list verify for
  it. Every key counts the same, whatever its type, its `application` (a platform passkey key or a key of an approver
  device) or its principal; two signatures of one key count once, two keys of one principal count twice. One approval
  is never enough; two are, also when both come through the platform (section 2).
- **T8** moves forward only: it accepts a bundle and rolls out a commit only when that commit is a descendant of the
  commit it deploys at that moment, and otherwise refuses with a reason. The platform's own check before the push
  (section 3) can be overtaken, for example by another approver's delivery of a later commit; the target's check
  cannot, so a stale approval never becomes a rollback.

### 7. Steps
Each step is one pull request ("ADR-849 step N"), small enough for one worker, with its tests:

1. **Signature format and the executable proof.** A pure module `agent_runner.deployapproval.sshsig` (signed-data
   blob, public key blob, wrapping, armored SSHSIG, the allowed-signers line, form checks of section 3 step 2, P-256
   verification) and its browser twin in the web client. Tests:
   `tests/platform/runner/deployapproval/test_sshsig.py` builds a software-key assertion (P-256 key,
   `authenticatorData`, `clientDataJSON`), wraps it and verifies it with the system's `ssh-keygen -Y verify` and
   `-Y find-principals` (skipped only when `ssh-keygen` is missing); a different commit, a missing user-presence flag,
   a wrong namespace and an extension flag fail; the Python and the browser module produce the same bytes for shared
   vectors (`web/tests/core/deploy/sshsig.test.ts`).
2. **Approval passkey registration** (section 5): hub purpose `approval`, the refusals, the sign-in refusal, the settings
   section with line and fingerprint. Tests: `tests/test_passkey_approval_credential.py` (ES256 only, UV required, no
   extensions, refused at sign-in), `web/tests/core/account/approval-key.test.ts`.
3. **Credential kind `deploy_target`** (section 4): contract `contracts/credentials/deploy_target.json`, hub migration
   for the change notices and the `CK` rotation, agent tool commands, web client kind. Tests:
   `tests/platform/tool/test_deploy_target.py` (secrets from stdin only, `list` shows label and release only, a second
   record with the same namespace or the same label refused; the executor refuses an ambiguous label; `retire` keeps
   the record: after the retire its row is byte for byte the row received before (header, ciphertext, signature,
   version) and only `retired_at` is set; the executor refuses it; a new record with the retired label is stored and a request with that label reaches the new record, a
   new record with the retired namespace is refused; there is no delete path),
   `web/tests/core/credentials/deploy-target.test.ts`.
4. **Target client in the central executor**: SSH through Cloudflare Access with the pinned host key, the forced-command
   interface (status, bundle, signature), redaction of every record value. Tests:
   `tests/platform/runner/deployapproval/test_client.py` against a fake intake (an SSH server with a forced command,
   started by the test).
5. **`deploy.approval_request` and `deploy.status`**: contracts in `contracts/ops/`, classes, pre-checks, the GitHub
   checks, compare, sealed `deploy.request` with its registration metadata, the waiting `deploy.status`, the
   amendment of ADR-076 (rule 3a, the open request kept across prompts, `task.attention` to the approver), rows of 15-prerequisites.md for every new refusal.
   Tests: `tests/platform/runner/deployapproval/test_request.py`, `tests/platform/runner/deployapproval/test_status.py`,
   a hub test of the attention derivation next to the existing ones (an open request stays `needs_decision/approval`
   across a later human prompt and a subagent wake, and leaves it at decision and at expiry; with approver A's notice unread, a request to approver B notifies B, and B's notice detail names the reason
   `approval`); `tests/platform/test_prerequisites.py` stays
   green.
6. **Approval page, `deploy.decision` and the continuation** (web client, hub event kind): the page, the blob check,
   the ceremony, decline, the view's actions of the amended ADR-076 §8 and the agent tool's `--approve`/`--decline` of §7, `request_closed` with its enum entry and its
   row, the continuation cause `deploy` in `credentials.acting` with the runner migration
   `NNNN_deploy_continuation` that widens `platform_prompt_cause_check` (`NNNN` the next free number of the runner
   series on develop when step 6 is written), the attention refresh at a decision and the expiry
   job. Tests: `web/e2e/deploy-approval.spec.ts` with the Chromium virtual authenticator,
   `web/tests/core/deploy/page.test.ts`, a hub test of the event (only the approver, only once, `request_closed` after
   a decision and after expiry, the record leaves `needs_decision` at both) next to the existing event tests, and a
   runner test of the continuation (written once with the requesting turn's acting user, none when that person no
   longer acts), and an agent tool test next to `tests/platform/tool/` (`--approve` names the page and sends no
   prompt; `--decline` writes one `deploy.decision` with the reason and is refused for a non-approver).
7. **`deploy.approval_deliver`**: the bundle with its one prerequisite and ref, the push, `INTERRUPTED_ACTIONS` with a
   message per type, the executor's own handling of a lost push answer, the result and the audit items. Tests: `tests/platform/runner/deployapproval/test_delivery.py` against the fake intake
   of step 4, which verifies with `ssh-keygen -Y verify`, counts distinct keys as T7 says (two platform passkey keys
   roll out, as do two keys of one principal; one key that signed twice does not) and checks the bundle
   (`git bundle verify` against a repository at the deployed commit, the one ref `refs/heads/main`) and refuses, as T8
   says, a bundle that is no descendant of what it deploys - the test rolls out a later commit between the re-check
   and the push; the bundle is built without
   the `git` binary (the test makes `git` unavailable to the executor); a history over 512 MiB ends `size_exceeded`
   with at most the limit written; the scratch directory never holds more than the raw answer and the bundle at once
   (peak about twice the limit plus the header); a failed fetch, build or push leaves no file behind, and the scratch
   directory of a delivery killed while it ran is gone after the daemon's next start (`lifecycle.prepare_home`); the
   bundle header carries the `-<sha>` prerequisite line; a delivery found
   `executing` at a restart, and one whose push answer is lost, end `timeout` without a second push and with this
   type's message; the Cloudflare types keep theirs; a target retired and its label reused by a new record between
   approval and delivery: the delivery opens the request's `record_id`, refuses it as retired and pushes nothing to
   the new record.
8. **Spec and guide**: 03-api.md (types, events), 04-crypto.md (what the hub sees), the operation list of the guide and
   `agent-parity.md`. Tests: `tests/platform/test_docs.py`, `tests/platform/test_konzept.py`.

### 8. Questions for the owner
Q1 and Q2 were decided on 2026-12-12; the decisions are recorded in the owner-decision comment on pull request #849
(comment 7647670138). Q3 is open.

- **Q1** A person's passkey as an approver next to the device keys? **Decided: yes** (2026-12-12). The comment: "Q1:
  yes. A person's passkey is an approver next to the device keys."
- **Q2** Passkey approvals count as at most one of the required approvals? **Decided: no** (2026-12-12). The comment:
  "Q2: no. The rule is exactly: two keys. Every registered approval key counts the same, whatever kind it is (approval
  passkey or device key) and wherever it comes from. There is no cap on passkey approvals, and approvals do not have
  to come from two distinct principals: two approvals by two different keys roll out a commit." The owner's own words,
  given with the instruction for this amendment on 2026-12-12: „nein 2 keys, egal von wo, alle keys sind
  gleichberechtigt“ and „das konzept ist falsch und muss angepasst werden, es sind 2 keys. punkt“. So T3 is dropped
  and T7 requires at least two distinct keys; sections 2 and 6 carry the rule and its residuals.
- **Q3** The delivery key and the Access service token as a platform credential? **Open:** the owner has not answered
  it yet. It is no longer only a yes or no: it also covers whether another transport replaces the delivery (below).
  The text of sections 3 and 4 and steps 3, 4 and 7 describes the case yes; a no changes how the delivery credential
  is held. A general two-key deploy gate on the target host is being designed in parallel, outside this repository,
  with a transport of its own for requests and signatures; whether that transport replaces the push delivery of
  section 3 (`deploy.approval_deliver` with `deploy_target`) is being evaluated and is part of this open question; if
  it does, the target's counting must still be T7. This decision stays Proposed until Q3 is answered.

## Consequences
- A person approves a rollout from any browser where their approval passkey is available, without a terminal, an SSH
  key or a Cloudflare login; the rollout follows without manual steps once the target holds enough approvals.
- For an honestly enrolled key the platform can deliver and display approvals but not make them; a compromised
  platform can trick a person into one approval per gesture, or, by substituting the key at enrollment, make
  approvals under that person's principal. Under the owner's two-key rule (T7, every key equal) two such approvals
  roll out a commit: a compromised platform that tricks two persons, or substituted two keys at enrollment, deploys
  without an approver device outside the platform, in the second case without any person, and the commit need not be
  on GitHub's `main` (the target checks only the bundle's ref and the forward direction). The owner accepted this
  residual (Q2, 2026-12-12). The out-of-band fingerprint comparison narrows the substitution case; the target's record
  (T4) reveals both cases after the fact; neither prevents them.
- A person whose principal has two keys in a target's list rolls out a commit alone; whether a person gets a second
  key is the operators' decision when they install the lines.
- The hub learns from metadata and the audit that a target of a user exists (record ID), when which commit was
  requested, approved or declined by whom, and the outcome; not the repository, the host or the template.
- Synced passkeys bring the approval key to every device of the person's passkey provider; that is the provider's
  protection, as for sign-in. A hardware security key instead keeps it on one device; both register the same way.
- Not part of this decision: a rollback through the platform, several approvers on one request, writing a target's
  allowed-signers list, and targets that do not speak the intake interface of section 3.

## Alternatives considered
- **An SSH approval key sealed under the passkey's PRF and opened in the browser:** the key would live in the memory
  of a page the platform serves; a compromised hub could take it and approve without the person (section 1).
- **An approval key held by the central executor and released by the person's confirmation:** the platform would hold
  approval power; the hub may run on the very host whose deploys are approved.
- **`human.approval` alone, with the executor signing after "Approved.":** the same, and the answer is text of the
  platform's chat, not a signature the target can verify.
- **A FIDO security key with `ssh-keygen -t ecdsa-sk` on the person's computer:** needs a terminal and OpenSSH on the
  person's side, which the owner excluded.
- **At most one passkey approval per commit (T3) and two distinct principals (T7 as first proposed):** a compromised
  platform could then at most add one approval and never deploy alone. Rejected by the owner on 2026-12-12 (Q2,
  section 8; the owner's words with the instruction for this amendment: „nein 2 keys, egal von wo, alle keys sind
  gleichberechtigt“); the residual this leaves is stated in
  section 2.
- **Using the sign-in passkey:** every sign-in would be a gesture of the key that approves, so any sign-in a
  compromised page serves could be an approval. With a dedicated credential a prompt that offers it alone is an
  approval, and a sign-in yields one only when the person picks the approval entry (section 2).

## Deviation from DESIGN.md
None.
