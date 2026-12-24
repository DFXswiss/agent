# ADR-1821: One-step production release of DFXswiss/agent – two approvals with distinct approval keys on the release pull request are the single merge order, and the target deploys exactly the verified merge commit

Status: Proposed (2026-12-19), on the owner's order of 2026-12-19 for DFXswiss/agent only.
Amends, for exactly the release pull request `staging` -> `main` of DFXswiss/agent, three rules.
The rule of `CONTRIBUTING.md` that only a person merges into `main` ("Three environments" and "Release flow").
[ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md): "a release only a person merges".
The correction of 2026-12-14 of [ADR-758](758-three-environments-each-follows-its-branch.md): the two approvals of production come after the merge.
Since the correction of 2026-12-21 of [ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key), today's manual release of production needs one valid approval from an allowlisted key; this proposal keeps its design of two approvals with distinct approval keys.
For the target `agent-core/agent-hub` only, it also amends [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) sections 3.3 and 3.4 (a second proposal text, `dfx-agent-release-v1`, parsed as section 3 below says), section 3.7 step 4 (the device proposes it before the merge, while `main` has not moved) and section 4 (the optional `release` mark of the target's sealed record).
Builds on [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) (approval passkeys and their SSHSIG form), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) (merge requests, release grants, one executor) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) (the executor's assessment).
Every route answers within 100 ms at the hub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); every GitHub read and write runs outside every request.

- [KONZEPT](../KONZEPT.md): [E-11](../KONZEPT.md#e-11), [E-50](../KONZEPT.md#e-50), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: On the open release pull request `staging` -> `main` of DFXswiss/agent a person with a release grant gives two approvals, each a WebAuthn signature of a distinct approval key over one immutable release request.
  The second valid approval is the one merge order of ADR-1660; the hub merges at once with its existing writer, and the target deploys only the merge commit whose parents and tree the two signatures name.

## Context

The owner's mandate of 2026-12-19, for DFXswiss/agent only: two personal passkey approvals on the release pull request, followed by the hub's direct merge and the automatic deployment of exactly that release, in one flow.
It narrowly changes the earlier rule that only a person merges into `main` and releases production by hand; nothing else changes.

The implementation keeps to these constraints of the task:

- one action on the pull request and no separate key administration;
- the 2/2 is the single merge order, and the ordinary route and the executor refuse every missing, stale or single proof;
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

### 2. First use: two approval keys in two steps

- The pull request page and, while no release pull request is open, a card on the workgroup's pull request page offer the person with a live release grant of `dfxswiss/agent` into `main` "Create first approval key" and "Create second approval key" (pull request #1819).
- Each step asks first for a fresh assertion of a sign-in passkey (KOR-01), then for the new key's own gesture with user verification, on the existing routes of ADR-849 section 5.
- The same person and the same device may hold both keys; the rule is two distinct keys, never two devices or two persons.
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

### 4. One action on the pull request: 0/2, 1/2, 2/2

- The pull request page of a person with a live release grant opens the newest proposal of the target for exactly this pull request with the target's reader key, checks the device's signature over it, parses it strictly and shows every line.
- With fewer than two registered approval keys it first shows the two key steps of section 2 inline.
- Each approval is one WebAuthn `get` whose challenge is the SSHSIG signed-data blob of exactly that text in the namespace `dfx-deploy-prd`, with `allowCredentials` naming one of the person's approval keys, user verification required and no extension (ADR-849 section 1).
- The page seals the signature as a `signature` entry of the mailbox for the device (ADR-849 section 3.4) and gives the hub the text, the device's proposal signature and the approval's signature (`POST /v1/workgroups/{wg}/release-approvals`).
- The hub verifies independently and accepts an approval only when every check holds, else it stores nothing:
  - the text is the proposal of that target and mailbox sequence number (its `meta.request` is the text's SHA-256) and the device's Ed25519 signature over it verifies with the target's device key in the namespace `dfx-deploy-proposal`;
  - the text parses as section 3 says, is not expired, and the hub's own facts of the pull request still name its number, head, base commit and merge tree;
  - the key is an active approval key of the approving person, who holds a live release grant;
  - the key's fingerprint is a line of the receiving device's own allowlist for the target, and the target is the one real production target, both read from the trusted configuration of section 10; a registered key that is not allowlisted never counts;
  - the signature verifies over exactly the request text with that key's P-256 point, the RP ID of the platform, the exact origin `https://agent.dfx.swiss`, user presence and user verification, no `crossOrigin` and no extension;
  - no approval with the same key fingerprint exists for the request (section 7 names the one exception).
- The action shows 0/2, then 1/2, then 2/2; the same person may give both with two distinct keys, and there is no second round for the same request, except after a merge refused only for want of the GitHub approval (section 7).
- A login, an enrollment or a session's act is never an approval, and the platform never signs by itself.

### 5. The second approval is the single merge order

- The second valid approval with a distinct key creates, in the same transaction, the one merge request of ADR-1660 for exactly the request's pull request, base and head, pinned to the request (origin `release`).
- The ordinary route `POST /v1/workgroups/{wg}/merge-requests` refuses every request into `main` of `dfxswiss/agent` (`403 forbidden`, reason `release_approval_required`), whoever asks and whatever grant they hold: a grant alone never orders this merge.
- No automatic path reaches `main` (ADR-1660 section 1 already refuses it).
- The executor checks right before its single write, besides everything of ADR-1660 section 4: the request has two stored approvals of two distinct key fingerprints that verify again over its text, it has not expired, and the hub's facts still name its head, base commit and merge tree; a request that fails is refused (`release_unapproved`, `release_expired` or `release_stale`) and never written.
- The writer merges with a merge commit and the request's head as GitHub's expected head, as ADR-1660 section 4 does.
- The merge request keeps the merge commit `M` the writer reports; whether `M` deploys is the target's decision alone (section 8).
- An idempotent retry never writes twice: an unclear write is read back as ADR-1660 section 4 says.

### 6. Changes void the request

- A new head of `staging`, a new commit of `main`, another merge tree, a closed pull request or the expiry voids the open request and its approvals; the hub keeps them (E-66) and never counts them again.
- The device's next proposal carries a new nonce and needs two new approvals.
- A signature over another text, a replayed signature, a signature from another origin or RP ID, and a second signature of the same key never count.

### 7. GitHub's protections stay intact

- The ruleset of `main` (21100936) requires a merge commit and one approving GitHub review; the executor merges with a merge commit, and GitHub refuses the write while the review is missing.
- Implementation choice D-1: every existing GitHub approval and every ruleset stays in live operation as it is.
- A qualifying approving review of a person with write access on the current head is respected; on such a ready pull request the second approval is the final action, and the person presses nothing else.
- While the review or another protection is missing, the page says so, and nothing is written.
- The platform never bypasses a ruleset, never submits a review of its own, never uses the account of an operator or of an App for a review and never changes a live rule or the number of required approvals.

**Amendment of 2026-12-24, the owner's decision:** the approval GitHub requires for `main` is part of the one release button.
The act of the person who approves the release with their approval passkey also gives that person's GitHub approval of exactly the released commit; it replaces for this one review the rule that the platform submits none.
The decision covers the approval as part of the button, in that person's own name through their connected account, only after their verified passkey approval and only for that commit.
Only the central executor of [ADR-538](538-a-runner-is-only-hardware.md) submits the review (rule E-62); no runner device does, neither of the platform nor of an organization.

- The browser seals a device request `github.release_review` with the release text, the approval's signature and the approval key to the central executor, and hands it in with the approval (`review` of `POST /v1/workgroups/{wg}/release-approvals`).
- The hub names only an online central executor for it and stores it only for one (`requests.store.CENTRAL_ONLY`, as for `model.check`): for every other device it answers `403 device_not_assigned`, without any executor `409 conflict` `central_unavailable`, and the whole approval is refused.
  A device that no valid central certificate names answers the request `failed` `forbidden` before it reads anything.
- The hub stores it, and thereby releases it, only in the transaction in which that approval was verified and ordered the merge; a refused approval and an approval that does not order the merge release nothing, and no other route takes the kind.
- The central executor trusts nothing of the hub or the body.
  It refuses a request that the person's own identity did not sign (an agent, a session), parses the text strictly, verifies the passkey signature over exactly this text for the RP ID and origin of its own configured hub, and checks the expiry.
  It then reads at GitHub that the person's connected account may write the repository and that the pull request is open from `staging` into `main` at exactly the text's head, and that `main` still is the text's base.
- Only then it submits one review `APPROVE` with that head as its commit, through the person's own connected GitHub account; an App's record and the operator's account are never used.
  An approval of the account that stands on this head already is the result; after an unclear answer everything is read again before another write; no other review is changed or dismissed.
- The review depends only on the verified passkey approval of exactly that head: neither the hub nor the central executor asks for green checks before it, and it never replaces a check.
  Whether checks hold the release is decided by the hub's merge assessment, not by the review.
  No ruleset is bypassed or loosened for it, and no App gets a bypass.
- The central executor cannot see the target's allowlist; the hub checked the key against it before it released the request, and the merge executor and the target check it again.
- The hub cannot open the central executor's answer, so that executor posts the outcome beside it as one code (`given`, or why it wrote none); the hub keeps it in `hub.release_review` and reads the pull request's facts anew after `given`.
- The merge executor puts a request of origin `release` for which nothing but the GitHub approval is missing back to `queued` with the reason `github_approval_pending`, for at most 30 minutes from its creation, without an attempt.
  An approval given near that end has 2 more minutes until the facts that count it are built.
  It waits also when the approval ordered no review, and when nothing fails while the facts count no approval, since the assessment does not count GitHub approvals where the workgroup asks for none.
- GitHub answers `blocked` for a missing review as for every other unmet rule of the base, and the hub reads that as not mergeable.
  For the release pull request alone the build of its facts keeps beside it why (`review_hold`, `agent_hub.automerge.release_hold`): `review` when GitHub computed a merge without a conflict, every rule of `main` is of a type the hub knows and fewer approvals count than they require; `settling` while GitHub still computes or, for 2 minutes, has not taken a new approval into account.
  Only then `not_mergeable` counts as the missing approval; the wait covers nothing else, so a conflict, a missing, pending or red required check, an unknown rule and every other protection are left to the assessment, which refuses them, and other merge requests are judged as before.
- A definite failure of the review ends the request with its reason (`review_not_connected`, `review_no_access`, `review_refused`, `review_stale`, `review_invalid`, `review_unreachable`), and the page says in one sentence what the person does.
  A request that ended without an outcome (`review_unanswered`) is not definite: the wait goes on, and an approval a person gives at GitHub by hand counts.
- A merge request that was refused only for want of the GitHub approval does not use the release request up, which would leave the person without a way on until the text expires.
  While the text is valid and nothing moved, the person approves the same request again on the page with one new gesture; a key that approved it already may do so, and its stored approval still counts once.
  That approval orders a new merge request and a new review; every other end of the merge request stays final, and sections 4 and 5 hold otherwise.
- While no central executor is online, or the page cannot read whether one is, the approval orders the merge without the request, and the page asks the person in one sentence to approve at GitHub; the merge waits for that approval as above.
- A required status check that only the App of DFX Agent may set could be added later; it may only be added beside the existing protections, never replace one, and is no part of this decision.

### 8. The authorization for the target

- The target reads the two sealed signature entries through ADR-849's device API, as for every proposal; there is no signature after the merge and no other message of the hub.
- The target verifies everything itself and trusts nothing of the hub:
  - two valid signatures over exactly the text by two distinct keys of its own allowlist (the checks T1, T2, T6, T7 and T8 of ADR-849 section 6);
  - `repository`, `environment`, `target` and `branch` are its own mapping;
  - `M` is fetched from `main` itself, its parents are exactly `[base, head]` in this order and its tree is exactly `tree`; never the branch tip, never the staging commit;
  - the nonce was never seen before.
- Only `M` goes to the gated hook `DFX_GATE_COMMIT` of the target's gate (the gate's release-merge hook, `DFX_GATE_KIND=release-merge`); a later head of `main` or a merge commit that does not match never deploys.

### 9. Facts in the background

- A hub job reads, for an open release pull request of DFXswiss/agent only, GitHub's computed merge of the pull request (its commit, parents and tree) and the head of `main` with the App's read token, and keeps them with the pull request's facts.
- Every route reads only the hub's own records, so each request and statement stays within 100 ms; a missing or stale fact refuses the action, never waits for GitHub.

### 10. The trusted allowlist before the merge

Registration alone never counts: before the hub merges, both keys must be two distinct keys of the receiving device's own allowlist, and the target must be the one real production target an operator bound by hand.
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
- Right before its single write the executor checks the same again and ends the request `refused` with `release_untrusted` (trust gone, target rebound or retired, device key changed), `release_unapproved` (fewer than two distinct allowlisted keys still verify, for example after a withdrawal), `release_expired` or `release_stale`.
- The device keeps its own independent verification at deployment (section 8); the hub's check only keeps it from merging what the device would refuse.
- The operators' steps are in the runbook of the release gate that pull request #1830 adds.

## Settled points

- **D-1 (implementation choice):** every existing GitHub approval and ruleset stays in live operation (section 7).
- **D-2 (device protocol per ADR-849 and the release variant of the gate's hub client):** the device proposes the release text before the merge through ADR-849's sealed transport (section 3); the hub verifies independently, and no signature follows the merge.
- **D-3 (operational enrollment):** which approval keys the target's allowlist holds is the operators' enrollment, no blocker of this decision; with two keys enrolled through the platform, ADR-849 section 2's enrollment residual applies.
- Until an operator confirmed it, the platform calls an approval key registered, never ready.

## Consequences

- A person who holds a release grant releases production of DFXswiss/agent with two confirmations on the release pull request; the approval that orders the merge also gives the person's GitHub review.
- A release grant alone, a single approval, an expired, stale or replayed approval, and any automatic path never merge `main`.
- A merge that does not produce exactly the approved parents and tree never deploys.
- The target keeps its own trust: its allowlist, its own fetch of `main` and its own verification decide.

## Alternatives considered

- **A post-merge deploy approval (ADR-849 as built for the other repositories):** the owner wants the approvals before the merge and no step after it.
- **The hub's own GitHub review on the release pull request:** a review that no person gave, which the owner excludes.
  The review of section 7 (amendment of 2026-12-24) is not that: the person gives it with their verified passkey approval, through their own account, for exactly that commit, and it replaces no check.
- **A second step at GitHub for the person:** the state before 2026-12-24; the owner wants one button.
- **Sending the person's GitHub token to the hub:** the hub never holds it; the central executor writes the review.
- **A runner device writes the review while no central executor is online:** it would open the person's credential on a device that is only hardware (E-62); the person approves at GitHub instead.
- **A ruleset bypass for the App:** excluded by the owner.
- **Counting the signatures at the hub only:** the target would trust the hub; it verifies the original signatures itself.

## Deviation from DESIGN.md

None.
