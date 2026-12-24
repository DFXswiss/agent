# ADR-1821: One-step production release of DFXswiss/agent – one approval with an allowlisted approval key on the release pull request is the single merge order, and the target deploys exactly the verified merge commit

Status: Proposed (2026-12-19), on the owner's order of 2026-12-19 for DFXswiss/agent only.
Amended on 2026-12-24: one approval orders the release instead of two, as the correction of 2026-12-21 of ADR-758 decided for production.
Amends, for exactly the release pull request `staging` -> `main` of DFXswiss/agent, three rules.
The rule of `CONTRIBUTING.md` that only a person merges into `main` ("Three environments" and "Release flow").
[ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md): "a release only a person merges".
The correction of 2026-12-14 of [ADR-758](758-three-environments-each-follows-its-branch.md): the approval of production comes after the merge.
Since the correction of 2026-12-21 of [ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key), production needs one valid approval from an allowlisted key; this decision follows it, and two approvals return only with a new decision.
For the target `agent-core/agent-hub` only, it also amends [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) sections 3.3 and 3.4 (a second proposal text, `dfx-agent-release-v1`, parsed as section 3 below says), section 3.7 step 4 (the device proposes it before the merge, while `main` has not moved) and section 4 (the optional `release` mark of the target's sealed record).
Builds on [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) (approval passkeys and their SSHSIG form), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) (merge requests, release grants, one executor) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) (the executor's assessment).
Every route answers within 100 ms at the hub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); every GitHub read and write runs outside every request.

- [KONZEPT](../KONZEPT.md): [E-11](../KONZEPT.md#e-11), [E-50](../KONZEPT.md#e-50), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: On the open release pull request `staging` -> `main` of DFXswiss/agent a person with a release grant gives one approval, a WebAuthn signature of an allowlisted approval key over one immutable release request.
  The valid approval is the one merge order of ADR-1660; the hub merges at once with its existing writer, and the target deploys only the merge commit whose parents and tree the signature names.

## Context

The owner's mandate of 2026-12-19, for DFXswiss/agent only: personal passkey approval on the release pull request, followed by the hub's direct merge and the automatic deployment of exactly that release, in one flow.
That mandate asked for two approvals; since the correction of 2026-12-21 of ADR-758 one is enough.
It narrowly changes the earlier rule that only a person merges into `main` and releases production by hand; nothing else changes.

The implementation keeps to these constraints of the task:

- one action on the pull request and no separate key administration;
- the approval is the single merge order, and the ordinary route and the executor refuse every missing or stale proof;
- a grant alone never releases.

What existed before:

- ADR-849 gives a person dedicated approval passkeys (`hub.approval_passkey`, routes of 03-api.md section 4.1b) whose assertions verify as OpenSSH `webauthn-sk-ecdsa-sha2-nistp256@openssh.com` signatures in the namespace `dfx-deploy-prd`; its deploy targets, mailbox and approval page (its steps 4 to 8) are not built yet.
- ADR-1660 lets a person with a release grant request a merge into `main`, and its executor writes with the App of DFX Agent; nothing required an approval of a release before that write.
- The repository's ruleset of `main` (21100936) requires a merge commit and one approving GitHub review.

## Decision

### 1. Scope: one release, nothing else

- The one-step release covers exactly the release pull request of DFXswiss/agent from its own `staging` into `main`, opened by the release automation, and the target `agent-core/agent-hub`.
- DEV and STG, every other repository and base, every other merge condition and every refusal of a session stay as they are.
- Sessions, subagents, the hosted orchestrator and every automatic path never give an approval, never sign and never order this merge; a sign-in is never an approval.
- There is no page to manage keys: the person sets up keys inline where the release is approved.

### 2. First use: one approval key in one step

- The pull request page and, while no release pull request is open, a card on the workgroup's pull request page offer the person with a live release grant of `dfxswiss/agent` into `main` "Create approval key" (pull request #1819).
- The step asks first for a fresh assertion of a sign-in passkey (KOR-01), then for the new key's own gesture with user verification, on the existing routes of ADR-849 section 5.
- The approval page of ADR-849's post-merge deploy requests uses the same step and still asks for two distinct keys, as its gate does.
- Once a key is registered, the same place offers a further one, the replacement of a lost key; it is one more line for an operator to allowlist and changes no other key.
- The hub excludes the person's existing approval keys from each new one; only when an authenticator refuses for that reason does the page suggest another passkey provider or security key.
- Each key's public fingerprint and allowed-signers line sit under "Details for an operator"; creating a key never allowlists it, and an operator adds a line to the target's own list by hand after comparing the fingerprint outside the platform.

### 3. The release request

The request is a text of its own, never a request of ADR-849's post-merge deploy approval.
ASCII lines in exactly this order, one space between name and value, LF line ends and a final LF:

```
dfx-agent-release-v1
repository DFXswiss/agent
environment prd
target agent-core/agent-hub
pull 1830
branch main
base 0123456789abcdef0123456789abcdef01234567
head-branch staging
head fedcba9876543210fedcba9876543210fedcba98
tree 89abcdef0123456789abcdef0123456789abcdef
artifact source
issued 2026-12-19T09:00:00Z
not-after 2026-12-19T21:00:00Z
nonce 9f1c2a7e5b3d4c6a8e0f1a2b3c4d5e6f
```

- `pull` is the positive decimal number of the pull request without leading zeros.
- `base` is the head of `main`, which is the deployed commit, and the merge's first parent; `head` is the head of `staging` and the merge's second parent; `tree` is the tree of the merge of exactly these two (`git merge-tree --write-tree`).
- The target's device writes the request, never the hub (D-2, ADR-849's device protocol in its release variant): it reads both branches into its mirror, computes the tree, reads the number of the one open pull request `staging` -> `main` with exactly this head read-only from GitHub, signs the text in the namespace `dfx-deploy-proposal` and seals it as a proposal of ADR-849's mailbox.
- The hub, the mailbox and the device API stay those of ADR-849 sections 3 and 4; this text is a second kind of proposal text, for the target `agent-core/agent-hub` only.
- The sealed record of that one target may carry `release: true` (only with the repository `DFXswiss/agent` and the target `agent-core/agent-hub`), so the browser finds the target whose proposals are release texts.
- The mark decides nothing: which target and which keys count is only the trusted configuration of section 10, checked by the hub, and the device's own allowlist.
- Object IDs are 40 lower-case hex characters, times `YYYY-MM-DDTHH:MM:SSZ` in UTC, `not-after` lies after `issued` and at most 24 hours after it, and `nonce` is 32 lower-case hex characters from a secure random source.
- There is no rollback and no mutable field: everything a merge or a deploy depends on is in the signed text.
- The request ID is the lower-case hex SHA-256 of the text's bytes.

### 4. One action on the pull request: one approval

- The pull request page of a person with a live release grant opens the newest proposal of the target for exactly this pull request with the target's reader key, checks the device's signature over it, parses it strictly and shows every line.
- Without a registered approval key it first shows the key step of section 2 inline.
- The approval is one WebAuthn `get` whose challenge is the SSHSIG signed-data blob of exactly that text in the namespace `dfx-deploy-prd`, with `allowCredentials` naming one of the person's approval keys, user verification required and no extension (ADR-849 section 1).
- The page seals the signature as a `signature` entry of the mailbox for the device (ADR-849 section 3.4) and gives the hub the text, the device's proposal signature and the approval's signature (`POST /v1/workgroups/{wg}/release-approvals`).
- The hub verifies independently and accepts an approval only when every check holds, else it stores nothing:
  - the text is the proposal of that target and mailbox sequence number (its `meta.request` is the text's SHA-256) and the device's Ed25519 signature over it verifies with the target's device key in the namespace `dfx-deploy-proposal`;
  - the text parses as section 3 says, is not expired, and the hub's own facts of the pull request still name its number, head, base commit and merge tree;
  - the key is an active approval key of the approving person, who holds a live release grant;
  - the key's fingerprint is a line of the receiving device's own allowlist for the target, and the target is the one real production target, both read from the trusted configuration of section 10; a registered key that is not allowlisted never counts;
  - the signature verifies over exactly the request text with that key's P-256 point, the RP ID of the platform, the exact origin `https://agent.dfx.swiss`, user presence and user verification, no `crossOrigin` and no extension;
  - no approval with the same key fingerprint exists for the request.
- The number of distinct counting keys a release needs is one, held in one constant at the hub (`gate.REQUIRED`), one in the web client and one in the agent tool.
- The action shows whether the approval is given; there is no second round for the same request.
- With several registered keys the page names the one it asks for, and the person can use another one.
- When the hub refuses a key as not allowlisted, the page offers the person's next registered key.
- A login, an enrollment or a session's act is never an approval, and the platform never signs by itself.

### 5. The approval is the single merge order

- The valid approval creates, in the same transaction, the one merge request of ADR-1660 for exactly the request's pull request, base and head, pinned to the request (origin `release`).
- The ordinary route `POST /v1/workgroups/{wg}/merge-requests` refuses every request into `main` of `dfxswiss/agent` (`403 forbidden`, reason `release_approval_required`), whoever asks and whatever grant they hold: a grant alone never orders this merge.
- No automatic path reaches `main` (ADR-1660 section 1 already refuses it).
- The executor checks right before its single write, besides everything of ADR-1660 section 4: the request has a stored approval of an allowlisted key that verifies again over its text, it has not expired, and the hub's facts still name its head, base commit and merge tree; a request that fails is refused (`release_unapproved`, `release_expired` or `release_stale`) and never written.
- The writer merges with a merge commit and the request's head as GitHub's expected head, as ADR-1660 section 4 does.
- The merge request keeps the merge commit `M` the writer reports; whether `M` deploys is the target's decision alone (section 8).
- An idempotent retry never writes twice: an unclear write is read back as ADR-1660 section 4 says.

### 6. Changes void the request

- A new head of `staging`, a new commit of `main`, another merge tree, a closed pull request or the expiry voids the open request and its approvals; the hub keeps them (E-66) and never counts them again.
- The device's next proposal carries a new nonce and needs a new approval.
- A signature over another text, a replayed signature, a signature from another origin or RP ID, and a second signature of the same key never count.

### 7. GitHub's protections stay intact

- The ruleset of `main` (21100936) requires a merge commit and one approving GitHub review; the executor merges with a merge commit, and GitHub refuses the write while the review is missing.
- Implementation choice D-1: every existing GitHub approval and every ruleset stays in live operation as it is.
- A qualifying approving review of a person with write access on the current head is respected; on such a ready pull request the approval is the final action, and the person presses nothing else.
- While the review or another protection is missing, the page says so; the executor's assessment refuses the merge as ADR-1660 section 5 says (`approvals_missing`), and nothing is written.
- The platform never bypasses a ruleset, never submits a review of its own, never uses a personal token and never changes a live rule.
- A required status check that only the App of DFX Agent may set could be added later; it may only be added beside the existing protections, never replace one, and is no part of this decision.

### 8. The authorization for the target

- The target reads the sealed signature entry through ADR-849's device API, as for every proposal; there is no signature after the merge and no other message of the hub.
- The target verifies everything itself and trusts nothing of the hub:
  - a valid signature over exactly the text by a key of its own allowlist, as many as its own `REQUIRED_KEYS` asks (it must be one before an operator sets the trusted configuration of section 10; the checks T1, T2, T6, T7 and T8 of ADR-849 section 6);
  - `repository`, `environment`, `target` and `branch` are its own mapping;
  - `M` is fetched from `main` itself, its parents are exactly `[base, head]` in this order and its tree is exactly `tree`; never the branch tip, never the staging commit;
  - the nonce was never seen before.
- Only `M` goes to the gated hook `DFX_GATE_COMMIT` of the target's gate (the gate's release-merge hook, `DFX_GATE_KIND=release-merge`); a later head of `main` or a merge commit that does not match never deploys.

### 9. Facts in the background

- A hub job reads, for an open release pull request of DFXswiss/agent only, GitHub's computed merge of the pull request (its commit, parents and tree) and the head of `main` with the App's read token, and keeps them with the pull request's facts.
- Every route reads only the hub's own records, so each request and statement stays within 100 ms; a missing or stale fact refuses the action, never waits for GitHub.

### 10. The trusted allowlist before the merge

Registration alone never counts: before the hub merges, the approving key must be a key of the receiving device's own allowlist, and the target must be the one real production target an operator bound by hand.
A target a workgroup member created through the Agent API never authorizes itself.

- The hub reads a narrowly scoped trusted configuration from root-owned, read-only files on its own production host, in the directory named by the setting `AGENT_HUB_RELEASE_TRUST_DIR` (an absolute path; without it no release counts).
- The directory is owned by root, is a real directory and is not writable by group or others; it is mounted read-only into the hub.
- It holds three regular files, no symlinks, owned by root, not writable by group or others, ASCII, at most 65,536 bytes each:
  - `allowed_signers`: an exact copy of the gate's own allowlist for `agent-core/agent-hub` in OpenSSH format;
  - `device_sig.pub`: the device's public `ssh-ed25519` signing key, one line;
  - `target`: the hub's ID of the bound deploy target, one lower-case UUID.
- A line of `allowed_signers` counts only with the key type `sk-ecdsa-sha2-nistp256@openssh.com`, the platform's RP ID as its application and the option `namespaces` containing `dfx-deploy-prd`.
- A `cert-authority` line, another key type and a line without that namespace never count; principals are ignored; the fingerprint is the SHA-256 of the key blob.
- One unparsable line, or no counting line at all, makes the whole configuration untrusted.
- The job `release.trust` loads the files into memory at the hub's start and every 30 seconds; requests and the executor read only that memory, never the files, and nothing of the hub, the browser or the database writes them.
- A failed reload removes the trust loaded before and logs its reason: `not_configured`, `missing`, `unsafe`, `unreadable`, `invalid` or `empty`.
- The route refuses with `409 conflict` and the reason `trust_unavailable` while no trusted configuration is loaded.
- It refuses `target_untrusted` when the request's target is not the configured one, not live in this workgroup, or its stored device key differs from `device_sig.pub`.
- It refuses `403 forbidden` with `key_not_allowlisted` when a key verifies but is not allowlisted.
- Right before its single write the executor checks the same again and ends the request `refused` with `release_untrusted` (trust gone, target rebound or retired, device key changed), `release_unapproved` (no allowlisted key still verifies, for example after a withdrawal), `release_expired` or `release_stale`.
- The device keeps its own independent verification at deployment (section 8); the hub's check only keeps it from merging what the device would refuse.
- The operators' steps are in the runbook of the release gate that pull request #1830 adds.

### 11. The rollout steps in the device's signed status

After the order the page of the pull request shows every step of the rollout as the receiving device reports it.
The device writes them into its status of ADR-849 (kind `status`, signed in the namespace `dfx-deploy-status`), so its one signature covers them and the hub learns nothing of them.

**The place.**
The status text `dfx-deploy-status-v1` begins with five head lines: its version line, `target`, `time`, `deployed` and `request`.
The result lines of the last run (`approved`, `rejected`, `failed`, `running`) follow them.
The records follow the result lines, up to the end of the text, one record per line; a record line is the JSON object itself and starts with `{`, with nothing before it.
Nothing else of the status changes: not its version line, its head lines, its `meta` or its size limit of 16384 bytes.
A reader of the approvals takes only the result lines it knows and skips every other line, so a status with records stays readable to every reader built before this section, and a status without records stays valid.
A reader of the rollout never skips a line that starts with `{`: one that is no valid record counts as not readable.

**The record.**
Exactly these keys, in any order; the line below shows them in the order the device writes:

```
{"v":1,"request":"<request ID>","n":2,"step":"backup","device":null,"state":"running","started":"2026-12-19T10:00:00.000Z","ended":null,"cause":null}
```

- `v` is `1`; `request` is the request ID of section 3 (64 lower-case hex characters); `n` is a whole number from 1 to 99.
- `n` counts 1, 2, 3 and so on in the order the steps begin, one per step and device, without a gap; several `n` can share a step such as `pause`.
- `step` is one of `pause`, `backup`, `hub`, `canary`, `device`, `executor`, `reopen` and `done`.
- `pause`, `device` and `reopen` stand once per device; the first device appears only as `canary` and never again as `device`.
- When no device was paused there is one `reopen` with `device` null, first `running` and then `skipped`, never in another state; every other `reopen` names its device.
- `done` is written only at the end, never as `running` or `skipped`.
- `state` is one of `running`, `done`, `failed`, `not_permitted` and `skipped`.
- `started` and `ended` are times `YYYY-MM-DDTHH:MM:SS.mmmZ` in UTC, and `ended` is never before `started`.
- `ended` is null for `running` and a time for `done` and `failed`; for `not_permitted` and `skipped` it may be either.
- `device` is null or the device's label `runner-1`, `runner-2` and so on (up to three digits), never a host name.
- `cause` is null for `running` and `done`; for every other state it is a text of 1 to 200 characters without control characters.
- A cause that begins with `State unknown: ` belongs to `failed` only: the step failed because its result is unknown.
- A cause that begins with `Not available: ` belongs to `not_permitted` only.
- The text is printable ASCII, so every other character inside a string is written as a JSON escape `\uXXXX`, never as half of a surrogate pair.
- No key appears twice, and the object holds no further key.
- Every number is written as a whole number without a fraction or an exponent, and every year is 1 or later.

**What the device keeps.**
Every status carries the whole flow of the newest release request the device began or refused, not only what changed, and later runs repeat it until the next one.
It holds only the newest line of each `n`, so that the text stays within its size limit.
A later line with the same `n` replaces the earlier one.
The step `done` ends the flow, and while it is missing the rollout is running, also after a step that failed.

Two marker lines may follow the records; both start with `{` and are on purpose no valid records:

- `{"cut":n}`: not every step fits into the text.
  The device then keeps the steps that run or failed first and after them the newest ones; `n` is the number of steps it left out.
- `{"unreadable":true}`: the device could not read the steps, or no new step came for four hours; the result line `running <request> <reason>` names why.

Every reader counts both as not readable, so the flow is `unclear` unless a readable `done` says that it stopped.

- `done` in the state `done`: the rollout is finished when every earlier step has ended and the step `hub` is `done`; beside a step that still runs or without that `hub` it is a contradiction.
- `done` in the state `not_permitted` with a cause that begins with `Incomplete: `: the rollout ended and is incomplete, for example because the devices are not updated yet; this is never a success.
- `done` in the state `failed`, or `not_permitted` with another cause: the rollout stopped.
- A request refused before the start is a single line: the step `done`, the state `failed`, and the reason as its cause.

**Which target.**
The steps come only from the production target an operator bound on the hub's host (section 10).
`GET /v1/workgroups/{wg}/release-approvals` names it in `target` when it is live in the workgroup with exactly the configured device key, else null.
The trusted configuration holds one target, so there are never several.
Without a named one the page says so and picks none: any member who writes to the workgroup can add a target with a device key of their own, and its reports are no rollout of production.

**What the page does.**
The agent tool (`release rollout`) reads and says the same; `contracts/release/rollout-status.json` holds the cases both are tested with.
It reads only the newest status whose signature verifies with the target's device key and that names the target, for the newest request of the pull request the hub ordered.
It ignores a record of another request, and it shows a record that is not exactly of this form as not readable and never guesses it.
While a record is not readable or missing, or the records contradict these rules, it says neither that the rollout runs nor that it finished.
It says plainly when the flow was refused, stopped or ended incomplete and names the step.
It never calls a rollout a success in which a step failed or was not permitted.
A flow that still goes on in a report older than five hours is shown as out of date, because a device at work reports again after at most four hours.
The page stops reading again once the target has said its last word on the release.

Without a record of the release it says what the status says of it, in this order:

- the head line `request` names it: the target deployed this release last;
- `failed <request>`: it failed, with the target's reason;
- `running <request>` or `approved <request>`: the target accepted it and has reported no step yet;
- `rejected <request>` with a reason that ends with `nonce already used`: the target ran it once and does not repeat it; how that ended is not said;
- another `rejected <request>`: the target refused it, with its reason;
- records of another release only: the last report holds the steps of another release;
- none of these: the last report does not name this release.

Only when no status was read does it say that there is no report.
The result lines hold only the last run: a request that stays in the mailbox after a refused or failed start is `failed` in one status and `nonce already used` in the next.
A lasting record of that end needs a change of the target's gate, tracked in its own repository.

The steps are a report for people; neither the hub nor the page decides anything from them.

### 12. The overview before the click, its lock and an exception for checks that did not pass

Amended on 2026-12-24 by the owner's decision on releasing with red checks: what a person can do on the platform is what they could do on GitHub, neither stricter nor looser.
A person may release with checks that did not pass where a GitHub admin could merge the pull request with them, and only when the person is registered as an admin on the platform.

- The release pull request's page shows before the click, for exactly its current head and the head of `main`:
  - the pull requests the release contains, by number and title, and the commit;
  - the checks of the head by name with their state and a link to GitHub's page of the run;
  - the migrations `main` does not have yet, by series, and the feature switches whose production value goes on.
- The job `release.overview` reads the pull requests, migrations and switches from GitHub once per such pair and keeps numbers and names only (`hub.release_overview`), never a file's text; titles are those the hub keeps of its pull requests.
- `GET /v1/workgroups/{wg}/release-overview` answers from the hub's own tables with the head the facts belong to and the time they were read; facts of another head or base are never answered.
- One function of the hub decides whether the release takes an approval and names exactly one reason (`agent_hub.release.overview`); the page shows it in one sentence and locks the button.
- `POST .../release-approvals` asks the same function before it verifies the signature, so the page is never the only guard.
- What the page alone knows comes on top of it there: no approval key, no target, no proposal, an expired or another commit's proposal.
- The checks are judged as the merge executor judges them: the hub's merge assessment of the kept facts of exactly this head (ADR-1688).
- The merge constraints of the workgroup that releases (ADR-1316 D-7) are judged there too, by the executor's own function (`agent_hub.mergepolicy.constraints`), so no approval is offered that the executor then refuses for them.
  No exception lifts them; only the workgroup's own criterion on the checks gives way to one, as at the executor.
  A workgroup without valid kept constraints releases nothing (`merge_criteria`), as it merges nothing.
- An exception for checks that did not pass: when nothing but checks that failed, are missing or still run holds the release, an admin may release anyway.
  - The page names each of these checks with its state; the admin ticks one box, and the approval carries the names and the states the page showed.
  - An admin is a person with the active role `admin` of the organization the release's workgroup belongs to, which another admin sets explicitly in the signed membership log.
    No role on GitHub, no release grant, no merge manager and no role of the platform's operators stands for it; everyone else sees no box, and the hub refuses with `exception_not_admin`.
  - The hub accepts the exception only with the verified approval of section 4 in the same transaction, and only when the list names every check it holds as failed, missing or running for exactly this head; every approval of one release must except the same checks.
    A named check that passed meanwhile needs no exception and is not stored.
    A skipped check is named only where no other check is open, because GitHub takes it as passed.
  - The person decides on what the page showed, so the state counts too, in the order failed, missing, running, skipped, passed.
    A check that is in a worse state than the person saw, such as a running one that failed since, is not excepted; one that got better, such as a failed one that runs again or passed, stays excepted.
  - A check is named with its workflow (`platform / unit`).
    A name without a workflow covers a check of any workflow only while it was excepted as `missing`, because GitHub knows a check that never ran by no other name.
  - The hub's own status `agent/hub` explains the head and is not judged, unless GitHub requires it on `main`: then the page names it like every other check.
  - What the hub cannot name one by one (`checks_unclear`), checks it has not read (`checks_unread`) and every blocker that is no check are never excepted.
    So a failure in the kept facts that no failed check of the head explains stays `checks_unclear`, also for the moment in which the only failed check runs again.
  - It keeps the exception append-only (`hub.release_exception`) and writes the audit row `pr.release_exception`: who, when, the head, the checks with their states, the role and the time of the read of GitHub's rules that justified it.
  - The executor lets the checks pass only for a merge request of origin `release` into `main` of DFXswiss/agent, only for exactly that head and only while every failed, missing or running check is one of the named ones in no worse state.
  - A release that excepts nothing also meets the workgroup's own merge criterion on the checks, like every other merge request.
  - It asks again right before its write: a further check that failed, is missing or runs, one that got worse, a new head, an approver who is no admin any more, a check GitHub requires by then, and rules that no longer read refuse the merge.
- For the release pull request alone the hub keeps GitHub's two answers on the merge apart: whether there is a conflict (`mergeable`) and its word (`mergeable_state`).
  The page, the approval route and the executor name the true reason (`agent_hub.release.merge_word`); auto-merge and every other pull request still ask for `clean`.
  - `clean` and `unstable` hold nothing: `unstable` says that a check GitHub does not require did not pass, and the checks are judged as above.
  - A conflict is `not_mergeable`; no computed answer or a word the hub does not know is `github_unclear`; a head GitHub wants brought up to date with `main` is `github_behind`.
  - `blocked` is never called a conflict: the hub names a missing approving review (`review_missing`) or a check GitHub requires (`github_requires_checks`), and where it can prove neither `github_blocked`.
  - `review_missing` counts the approving reviews of exactly the head by people who may write the repository against the number the rulesets of `main` ask for.
    The App cannot read the number a classic branch protection asks for, so a missing review of that kind is `github_blocked`.
  - No exception lifts any of these reasons.
- Which checks GitHub itself requires on `main` is a fact the hub reads in the background, no assumption: the job `release.overview` reads all rules of the rulesets for the branch and the classic branch protection every pass and keeps the names and the number of approving reviews with the time of the read (`hub.release_overview`).
  - A check that did not pass and that GitHub requires takes no exception (`github_requires_checks`, with its name); GitHub takes a skipped one as passed, and so does the hub.
  - Without a read of the last three minutes, the limit of the other release facts, no exception holds (`github_rules_unread`); an answer that does not say what the classic protection requires counts as no read.
- One exception names at most 50 failed, missing or running checks: a head with more is `checks_unclear` and takes none, where GitHub sets no such number.
  Skipped checks do not count toward the 50, except where nothing but skipped checks is open.
- One more limit remains against GitHub: there an actor on the bypass list of a ruleset can merge past a required check.
  - The hub's App is on no such list, so GitHub would refuse its write, and the App cannot read the list without an administration permission it does not have.
  - The platform therefore refuses there and says so; it builds no bypass and asks for no further permission, and such a merge stays a person's act on GitHub's page.
  - Rules of another kind, for example a required workflow or deployment, name no check: the hub does not judge them, and GitHub refuses the write while one is not met.
- No other rule is ever excepted and no rule of GitHub is bypassed: section 7 holds.
- The passkey signs the release text alone, not the list: the list is bound to the approval by the hub's transaction and its audit row, and the receiving device does not see it.
- The merge policy accepts an ordered release as the person's act its approval is: a request of origin `release` passes the rule that only a person merges into `main`, in the stage of releases and nowhere else.

## Settled points

- **D-1 (implementation choice):** every existing GitHub approval and ruleset stays in live operation (section 7).
- **D-2 (device protocol per ADR-849 and the release variant of the gate's hub client):** the device proposes the release text before the merge through ADR-849's sealed transport (section 3); the hub verifies independently, and no signature follows the merge.
- **D-3 (operational enrollment):** which approval keys the target's allowlist holds is the operators' enrollment, no blocker of this decision; with one key enrolled through the platform, that key alone releases production, so ADR-849 section 2's enrollment residual applies to every single key.
  An operator therefore compares each fingerprint with the person outside the platform before allowlisting it.
- Until an operator confirmed it, the platform calls an approval key registered, never ready.

## Consequences

- A person who holds a release grant releases production of DFXswiss/agent with one confirmation on a release pull request whose GitHub review exists.
- A release grant alone, an expired, stale or replayed approval, and any automatic path never merge `main`.
- A merge that does not produce exactly the approved parents and tree never deploys.
- An admin of the organization can release with checks that did not pass, but only with named ones GitHub does not require and never unnoticed: the names stay in the audit log.
- The target keeps its own trust: its allowlist, its own fetch of `main` and its own verification decide.

## Alternatives considered

- **A post-merge deploy approval (ADR-849 as built for the other repositories):** the owner wants the approval before the merge and no step after it.
- **The hub's own GitHub review on the release pull request:** a review that no person gave, which the owner excludes.
- **A ruleset bypass for the App:** excluded by the owner.
- **Counting the signatures at the hub only:** the target would trust the hub; it verifies the original signatures itself.

## Deviation from DESIGN.md

None.
