# ADR-1821: One-step production release of DFXswiss/agent – two approvals with distinct approval keys on the release pull request are the single merge order, and the target deploys exactly the verified merge commit

Status: Proposed (2026-12-19), on the owner's order of 2026-12-19 for DFXswiss/agent only.
Amends, for exactly the release pull request `staging` -> `main` of DFXswiss/agent, three rules.
The rule of `CONTRIBUTING.md` that only a person merges into `main` ("Three environments" and "Release flow").
[ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md): "a release only a person merges".
The correction of 2026-12-14 of [ADR-758](758-three-environments-each-follows-its-branch.md): the two approvals of production come after the merge.
Builds on [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) (approval passkeys and their SSHSIG form), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) (merge requests, release grants, one executor) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) (the executor's assessment).
Every route answers within 100 ms at the hub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); every GitHub read and write runs outside every request.

- [KONZEPT](../KONZEPT.md): [E-11](../KONZEPT.md#e-11), [E-50](../KONZEPT.md#e-50), [E-66](../KONZEPT.md#e-66), [E-87](../KONZEPT.md#e-87), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: On the open release pull request `staging` -> `main` of DFXswiss/agent a person with a release grant gives two approvals, each a WebAuthn signature of a distinct approval key over one immutable release request.
  The second valid approval is the one merge order of ADR-1660; the hub merges at once with its existing writer, and the target deploys only the merge commit whose parents and tree the two signatures name.

## Context

The owner's order of 2026-12-19, in its core sentences:

> Two explicit human passkey approvals on agent.dfx.swiss BEFORE merge of the same-repo staging -> main release PR then the Hub merges immediately through its existing DFX Agent App writer and the target can automatically deploy that exact release without any post-merge approval.

> This is the owner's new narrow change to the old human-only main merge and manual PRD rule.
> Nothing else changes, including DEV/STG, other projects, session denials and other merge conditions.

The owner's further constraints of the same day:

> The owner wants to approve a PR, no separate key administration.

> Treat 2/2 as that single order; guard the ordinary main request route and executor from any missing, stale or single proof.
> Do not enable an ungated release by merely assigning an ordinary grant.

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
- `base` is the commit of `main` the merge will have as its first parent, `head` the commit of `staging` it will have as its second, and `tree` the tree of GitHub's computed merge of exactly these two.
- Object IDs are 40 lower-case hex characters, times `YYYY-MM-DDTHH:MM:SSZ` in UTC, `not-after` lies after `issued` and at most 24 hours after it, and `nonce` is 32 lower-case hex characters from a secure random source.
- There is no rollback and no mutable field: everything a merge or a deploy depends on is in the signed text.
- The request ID is the lower-case hex SHA-256 of the text's bytes.

### 4. One action on the pull request: 0/2, 1/2, 2/2

- The hub writes the request for the pull request's current facts once a person with a live release grant opens the action, and shows it with every line on the page.
- Each approval is one WebAuthn `get` whose challenge is the SSHSIG signed-data blob of exactly that text in the namespace `dfx-deploy-prd`, with `allowCredentials` naming one of the person's approval keys, user verification required and no extension (ADR-849 section 1).
- The hub accepts an approval only when every check holds, else it stores nothing:
  - the request is open, not expired, and the pull request's head, base commit and merge tree are still the request's;
  - the key is an active approval key of the approving person, who holds a live release grant;
  - the signature verifies over exactly the request text with that key's P-256 point, the RP ID of the platform, the exact origin `https://agent.dfx.swiss`, user presence and user verification, no `crossOrigin` and no extension;
  - no approval with the same key fingerprint exists for the request.
- The action shows 0/2, then 1/2, then 2/2; the same person may give both with two distinct keys, and there is no second round for the same request.
- A login, an enrollment or a session's act is never an approval, and the platform never signs by itself.

### 5. The second approval is the single merge order

- The second valid approval with a distinct key creates, in the same transaction, the one merge request of ADR-1660 for exactly the request's pull request, base and head, pinned to the request (origin `release`).
- The ordinary route `POST /v1/workgroups/{wg}/merge-requests` refuses every request into `main` of `dfxswiss/agent` (`403 forbidden`, reason `release_approval_required`), whoever asks and whatever grant they hold: a grant alone never orders this merge.
- No automatic path reaches `main` (ADR-1660 section 1 already refuses it).
- The executor checks right before its single write, besides everything of ADR-1660 section 4: the request has two stored approvals of two distinct key fingerprints that verify again over its text, it has not expired, and the hub's facts still name its head, base commit and merge tree; a request that fails is refused (`release_unapproved`, `release_expired` or `release_stale`) and never written.
- The writer merges with a merge commit and the request's head as GitHub's expected head, as ADR-1660 section 4 does.
- After the merge the hub reads the merge commit `M` and accepts the release only when `M`'s parents are exactly `[base, head]` in this order and its tree is exactly `tree`; otherwise the release ends `release_mismatch`, no authorization is delivered and a person is told.
- An idempotent retry never writes twice: an unclear write is read back as ADR-1660 section 4 says.

### 6. Changes void the request

- A new head of `staging`, a new commit of `main`, another merge tree, a closed pull request or the expiry voids the open request and its approvals; the hub keeps them (E-66) and never counts them again.
- The next action writes a new request with a new nonce, which needs two new approvals.
- A signature over another text, a replayed signature, a signature from another origin or RP ID, and a second signature of the same key never count.

### 7. GitHub's protections stay intact

- The ruleset of `main` (21100936) requires a merge commit and one approving GitHub review; the executor merges with a merge commit, and GitHub refuses the write while the review is missing.
- A qualifying approving review of a person with write access on the current head is respected; with it, the two approvals are the only remaining step.
- The platform never bypasses a ruleset, never submits a review of its own, never uses a personal token and never changes a live rule.
- Two ways to make the two approvals the only interaction, for the owner to decide on GitHub (decision D-1 below):
  - A: the ruleset replaces its required review for `main` by a required status check, for example `release approval`, that only the App of DFX Agent may set, and the hub sets it only after section 5 verified the two approvals for exactly the head, base and tree.
  - B: the ruleset stays; the release pull request needs a person's GitHub review on its head before or after the two approvals, and the page names that review as missing until it exists.

### 8. The authorization for the target

- After section 5 accepted `M`, the hub hands the target the release request text, the two armored signatures exactly as the browsers made them and `M`, through the Agent API's device transport of ADR-849, and keeps no other copy.
- The target verifies everything itself and trusts nothing of the hub:
  - two valid signatures over exactly the text by two distinct keys of its own allowlist (the checks T1, T2, T6, T7 and T8 of ADR-849 section 6);
  - `repository`, `environment`, `target` and `branch` are its own mapping;
  - `M` is fetched from `main` itself, its parents are exactly `[base, head]` in this order and its tree is exactly `tree`; never the branch tip, never the staging commit;
  - the nonce was never seen before.
- Only `M` goes to the gated hook `DFX_GATE_COMMIT` of the target's gate (DFXServer/server #98); a later head of `main` or a merge commit that does not match never deploys.
- Where ADR-849's transport does not fit the release text as it stands, the differences are decision D-2 below; nothing diverges from it before the owner decided.

### 9. Facts in the background

- A hub job reads, for an open release pull request of DFXswiss/agent only, GitHub's computed merge of the pull request (its commit, parents and tree) and the head of `main` with the App's read token, and keeps them with the pull request's facts.
- Every route reads only the hub's own records, so each request and statement stays within 100 ms; a missing or stale fact refuses the action, never waits for GitHub.

## Open decisions

- **D-1** (owner, on GitHub): option A or B of section 7; until decided, B holds.
- **D-2** (owner): the release text and the ADR-849 transport differ in three places: ADR-849's readers accept only a `dfx-deploy-approval-v1` proposal, only the device writes a proposal, and the device proposes after `main` moved.
  The options are the hub writing the release request from its facts (the device verifies everything itself, section 8) or the device proposing it from the pull request it reads read-only.
- **D-3** (operators): which approval keys the target's allowlist holds; with two keys enrolled through the platform, ADR-849 section 2's enrollment residual applies.

## Consequences

- A person who holds a release grant releases production of DFXswiss/agent with two confirmations on the release pull request, plus the GitHub review while D-1 is B.
- A release grant alone, a single approval, an expired, stale or replayed approval, and any automatic path never merge `main`.
- A merge that does not produce exactly the approved parents and tree never deploys.
- The target keeps its own trust: its allowlist, its own fetch of `main` and its own verification decide.

## Alternatives considered

- **A post-merge deploy approval (ADR-849 as built for the other repositories):** the owner wants the approvals before the merge and no step after it.
- **The hub's own GitHub review on the release pull request:** a review that no person gave, which the owner excludes.
- **A ruleset bypass for the App:** excluded by the owner.
- **Counting the signatures at the hub only:** the target would trust the hub; it verifies the original signatures itself.

## Deviation from DESIGN.md

None.
