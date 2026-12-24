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

### 13. The canary task of a rollout

A rollout that runs without a person needs a proof that a device works after its update, not only that its runner names the new release ([ADR-075 addendum 12](075-resource-choice.md)).
The proof is one real task on one named device: it makes a commit GitHub reports as verified.
The switch `release_canary` is off in every environment.

- **An ordinary task of the approving person.**
  The hub can neither seal an instruction nor sign a commit (ADR-003, ADR-538), so it creates no task.
  The release page does not create it yet.
  It will create it with `POST /v1/tasks` and `release_request`, in the same click as the person's approval, with a fixed instruction: one empty signed commit on the branch `release-canary` of DFXswiss/agent, a push, a look at GitHub's verification, then the end.
  It runs with the session, the commit path, the model access and the rules of every task; there is no new credential, no new right and no new job type.
- **Who.**
  Only a person whose own stored approval of exactly this request counts now; no session, and one canary per request.
  The hub already answers whether the person has a usable model access (`canary.model_access` of `GET .../release-approvals`); the page does not show a missing one before the click yet.
- **It waits without a device.**
  Until one of its sessions had a device or the canary ended, every device counts as offline for the task (`device_offline`), whatever is free.
- **Bound by the rollout.**
  `agent-hub release canary <device> <commit> <request>` on the hub's host names the device.
  It does so only when the request is ordered, its merge request made exactly this commit, the device is one of the platform's own, closed by exactly this request, its runner names exactly this commit, and the kept head of the canary branch was read within the last 180 seconds.
  That head is kept as the one before the run.
  From then on the scheduler may place exactly this task on exactly this device; the device stays closed for every other work.
  When a newer request takes the pause over before the canary started, the canary does not start any more.
  A repeated call answers the same canary, and another device or commit is refused.
- **The result comes from the hub's own records.**
  While a canary waits, the job `release.facts` reads the head of the canary branch, its parents and GitHub's state of its signature every 30 seconds and keeps them in the canary's row (`hub.release_canary`) with the time the read began.
  Only this job reads GitHub; the command and the result use the kept row alone (rule E-93).
  The canary passes when the task's session succeeded with `github.commit` and `github.push` on the bound device and the head read after that is a new commit on top of the head from before the run whose signature GitHub reports as valid.
  A signature GitHub could not check yet, like a head it still shows as the old one, gets five minutes after the push; any other invalid signature fails at once.
  The result of an operation is sealed, so the hub knows no commit ID of the session: the new head after the push stands for it, by record and time.
- **The end without a run.**
  A canary that had no device yet ends, and its task is closed, when the request is void, its merge was refused, the switch is off, the rollout opened a device of the request again, its session was ended, no rollout named a device within 24 hours, or the named device took no session within one hour.
  The 24 hours end with the naming: a device named late has its full hour.
  The same step lifts the restriction to the named device: a task a person opens again is placed like every other, and the canary's record stays as it ended.
- **The rules on runner devices.**
  Nothing is stored or installed on the device for the canary (E-62).
  The canary checks a device after its update, so the check itself needs that device.
  It binds no kind of work to a device (E-78 point 6): any runner device of the platform can be the canary, and it is one single piece of work, ordered by the approving person's click and placed by the rollout's command.
  The restriction to the named device is bounded: it lasts only until the first placement or the canary's time limit, one hour after the device was named.
  When the canary ends without a placement (`not_placed`), its command answers exit 1, so the rollout stops, and the same step closes the task and lifts the restriction; closing is what the hub does with every task that is over, so no second way is needed.
  After the first placement the task is like every other: when the device fails, the hub gives it to another one, and the canary counts as failed (`moved`) unless the named device had made its verified commit before.
- **Audit.**
  Each step writes `pr.release_approval` with the event `canary_created` (the person), `canary_bound`, `canary_passed`, `canary_failed` or `canary_ended` (the hub), the task and the device.
- Not chosen: a task the hub creates itself (it would need a key that opens or seals content); a fixed technical account (a standing right to write that nobody uses); the runner's health check as the proof (it makes no commit).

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
- The target keeps its own trust: its allowlist, its own fetch of `main` and its own verification decide.

## Alternatives considered

- **A post-merge deploy approval (ADR-849 as built for the other repositories):** the owner wants the approval before the merge and no step after it.
- **The hub's own GitHub review on the release pull request:** a review that no person gave, which the owner excludes.
- **A ruleset bypass for the App:** excluded by the owner.
- **Counting the signatures at the hub only:** the target would trust the hub; it verifies the original signatures itself.

## Deviation from DESIGN.md

None.
