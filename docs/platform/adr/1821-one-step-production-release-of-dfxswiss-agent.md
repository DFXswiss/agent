# ADR-1821: One-step production release of DFXswiss/agent – one approval with an allowlisted approval key on the release pull request is the single merge order, and the target deploys exactly the verified merge commit

Status: Proposed (2026-12-19), on the owner's order of 2026-12-19 for DFXswiss/agent only.
Amended on 2026-12-24: one approval orders the release instead of two, as the correction of 2026-12-21 of ADR-758 decided for production.
Amended on 2026-12-25 by two decisions of the owner: the platform's runner devices install the approved release by themselves (section 14), and the canary task stays on its device (section 13).
Amended on 2026-12-26: a person approves with a passkey they already sign in with; creating an approval key is possible and never needed (sections 2, 4 and D-3).
Amended on 2026-12-28: a release pull request no task touched is released the same way (section 15).
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person gives a release as GitHub lets them, also with open conditions, without a release grant or after a merge on GitHub (section 16, which amends sections 1, 4, 5, 7, 8 and 12).
Amended on 2026-12-28 by the owner's order that the passkey alone releases, without a GitHub account of the person: the platform's GitHub App gives the review and merges in the person's name (section 7, "The App gives the review", which also amends sections 5, 9, 12 and 16).
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28; the level of the target is open for the owner's confirmation): the release grant names person, repository and base without the workgroup.
The deploy target belongs to the repository at the level of the organization, so a member of a workgroup can no longer add a target of their own.
The approval and its keys stay as they are.
Amends, for exactly the release pull request `staging` -> `main` of DFXswiss/agent, three rules.
The rule of `CONTRIBUTING.md` that only a person merges into `main` ("Three environments" and "Release flow").
[ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md): "a release only a person merges".
The correction of 2026-12-14 of [ADR-758](758-three-environments-each-follows-its-branch.md): the approval of production comes after the merge.
Since the correction of 2026-12-21 of [ADR-758](758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key), production needs one valid approval from an allowlisted key; this decision follows it, and two approvals return only with a new decision.
For the target `agent-core/agent-hub` only, it also amends [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) sections 3.3 and 3.4 (a second proposal text, `dfx-agent-release-v1`, parsed as section 3 below says), section 3.7 step 4 (the device proposes it before the merge, while `main` has not moved) and section 4 (the optional `release` mark of the target's sealed record).
Builds on [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) (approval passkeys and their SSHSIG form), [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) (merge requests, release grants, one executor) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md) (the executor's assessment).
Every route answers within 100 ms at the hub ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); every GitHub read and write runs outside every request.
Amended on 2026-12-31 by [ADR-4749](4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md): sections 2, 4, 5, 13 and 16 are superseded where they keep the approval of a release, its key or its canary for the person against their own agent with full access; who merges into `main` stays a working rule.
Until the pull request that opens it lands, the code still behaves as described here, which is a known defect listed there (section 4, B1, B2 and B5).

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
- There is no page to manage approval keys: a person approves with a sign-in passkey, or sets up a dedicated key inline where the release is approved.
  The page `/o/:org/w/:wg/pulls/release-keys` only lists the keys: the operator details show the first ten and lead there with more (ADR-796 section 12).

### 2. First use: one approval key in one step

**Amendment of 2026-12-26: the passkey of the sign-in is the approval key.**

- An active approval key of a person is an active sign-in passkey or an active dedicated approval passkey ([ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 5); one definition at the hub (`agent_hub.auth.approval_keys`) serves the listing, the approval, the executor's check and the canary.
- There is no step of first use at the platform any more: the hub offers the sign-in passkeys with the public keys it holds and registers nothing.
- What is left before the first approval is the operator's part: comparing the key's fingerprint outside the platform and adding its line to the device's allowlist (D-3).
- Creating a dedicated key stays possible as the points below say, for a person who wants one; the button is now called "Create a separate approval key", is a quiet option beside a usable key, and nothing demands it.
- The accepted residual stands in ADR-849 section 2: a compromised hub or web client can serve a sign-in whose challenge is an approval blob and so get a release approved with an ordinary sign-in.

**The dedicated key:**

- The pull request page and, while no release pull request is open, a card on the workgroup's pull request page offer the person with a live release grant of `dfxswiss/agent` into `main` "Create a separate approval key" (pull request #1819).
- The step asks first for a fresh assertion of a sign-in passkey (KOR-01), then for the new key's own gesture with user verification, on the existing routes of ADR-849 section 5.
- The approval page of ADR-849's post-merge deploy requests uses the same step and still asks for two distinct keys, as its gate does.
  Since 2026-12-26 each of the two signatures may come from a sign-in passkey, and nobody has to create a key for it.
- Once a key is registered, the same place offers a further one, the replacement of a lost key; it is one more line for an operator to allowlist and changes no other key.
- The hub excludes the person's existing dedicated approval keys from each new one; only when an authenticator refuses for that reason does the page suggest another passkey provider or security key.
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
- Since 2026-12-26 it offers the person's sign-in passkeys and dedicated approval keys; only without any active approval key does it first show the key step of section 2 inline.
- The approval is one WebAuthn `get` whose challenge is the SSHSIG signed-data blob of exactly that text in the namespace `dfx-deploy-prd`, with `allowCredentials` naming one of the person's approval keys, user verification required and no extension (ADR-849 section 1).
- The page seals the signature as a `signature` entry of the mailbox for the device (ADR-849 section 3.4) and gives the hub the text, the device's proposal signature and the approval's signature (`POST /v1/workgroups/{wg}/release-approvals`).
- The hub verifies independently and accepts an approval only when every check holds, else it stores nothing:
  - the text is the proposal of that target and mailbox sequence number (its `meta.request` is the text's SHA-256) and the device's Ed25519 signature over it verifies with the target's device key in the namespace `dfx-deploy-proposal`;
  - the text parses as section 3 says, is not expired, and the hub's own facts of the pull request still name its number, head, base commit and merge tree;
  - the key is an active approval key of the approving person (section 2: a sign-in passkey or a dedicated one), who holds a live release grant;
  - the key's fingerprint is a line of the receiving device's own allowlist for the target, and the target is the one real production target, both read from the trusted configuration of section 10; a registered key that is not allowlisted never counts;
  - the signature verifies over exactly the request text with that key's P-256 point, the RP ID of the platform, the exact origin `https://agent.dfx.swiss`, user presence and user verification, no `crossOrigin` and no extension;
  - no approval with the same key fingerprint exists for the request (section 7 names the one exception).
- The number of distinct counting keys a release needs is one, held in one constant at the hub (`gate.REQUIRED`), one in the web client and one in the agent tool.
- The action shows whether the approval is given; there is no second round for the same request, except after a merge that was refused for a reason section 7 names.
- With several usable keys the page names the one it asks for, and the person can use another one.
- When the hub refuses a key as not allowlisted, the page offers the person's next usable key.
- A login, an enrollment or a session's act is never an approval, and the platform never signs by itself.
  With one credential for both, the challenge keeps them apart: a login has the SHA-256 of its statement, which carries the hub's 32 random bytes, an approval the blob of the shown text, and each side accepts only its own (ADR-849 section 2).

### 5. The approval is the single merge order

- The valid approval creates, in the same transaction, the one merge request of ADR-1660 for exactly the request's pull request, base and head, pinned to the request (origin `release`).
- One merge has one record, owned by one request; the rollout under a later valid text of the same pull request and head, once every text that ordered that merge expired, refers to the record without owning it (`merge_owner` false, hub migration `20261230120000_release_request_refers`, ADR-1660 note 14), so a recorded merge can always be rolled out under a valid approval.
  One valid approval allows exactly one rollout, whatever text asks: a text refers to the record only while no other text ordered with it or with another record of the same merge, owner or referring, is still valid (`approvals._HOLDING`, follow-up of #4464, Review 2 of #4614).
  The trigger `release_request_one_rollout` (hub migration `20261230215000_release_request_one_rollout`) refuses the same write of a hub that still reads the owner alone: the previous hub code during a rolling start or after a way back to it.
  Since migration `20261231094851_release_request_one_rollout_every_record` the trigger judges the texts of every record of the merge, and also the write that makes a text the owner of a record (Reviews of #4730).
  A text holds the rollout by its time alone (`not_after`): it blocks every other text until then also when its approval key was retired or left the allowlist meanwhile, at most `text.MAX_VALIDITY` (24 hours) after the text was issued, since neither `_HOLDING` nor the trigger reads the key (Review 2 of the follow-up of #4464, finding 3).
- The ordinary route `POST /v1/workgroups/{wg}/merge-requests` refuses every request into `main` of `dfxswiss/agent` (`403 forbidden`, reason `release_approval_required`), whoever asks and whatever grant they hold: a grant alone never orders this merge.
- No automatic path reaches `main` (ADR-1660 section 1 already refuses it).
- The executor checks right before its single write, besides everything of ADR-1660 section 4: the request has a stored approval of an active, allowlisted key that verifies again over its text, it has not expired, and the hub's facts still name its head, base commit and merge tree; a request that fails is refused (`release_unapproved`, `release_expired` or `release_stale`) and never written.
  Facts the hub does not have right now (none, older than 180 seconds, or no merge GitHub computed yet) are no change of the release: nothing is written, and the request waits for them (section 7).
- The writer merges with a merge commit and the request's head as GitHub's expected head, as ADR-1660 section 4 does.
- The merge request keeps the merge commit `M` the writer reports; whether `M` deploys is the target's decision alone (section 8).
- An idempotent retry never writes twice: an unclear write is read back as ADR-1660 section 4 says.
- Amendment of 2026-12-28 (ADR-3726): with the person's own act (section 16) the approval needs no release grant, and the central executor writes the merge with the person's account in place of this executor.

### 6. Changes void the request

- A new head of `staging`, a new commit of `main`, another merge tree, a closed pull request or the expiry voids the open request and its approvals; the hub keeps them (E-66) and never counts them again.
- The device's next proposal carries a new nonce and needs a new approval.
- A signature over another text, a replayed signature, a signature from another origin or RP ID, and a second signature of the same key never count.

### 7. GitHub's protections stay intact

- The ruleset of `main` (21100936) requires a merge commit and one approving GitHub review; the executor merges with a merge commit, and GitHub refuses the write while the review is missing.
- Implementation choice D-1: every existing GitHub approval and every ruleset stays in live operation as it is.
- A qualifying approving review of a person with write access on the current head is respected; on such a ready pull request the approval is the final action, and the person presses nothing else.
- While the review or another protection is missing, the page says so, and nothing is written.
- The platform never bypasses a ruleset, never submits a review of its own, never uses the account of an operator or of an App for a review and never changes a live rule or the number of required approvals.

**Amendment of 2026-12-28, the owner's order: the App gives the review.**

> Once more: I want to order a rollout with my passkey.
> With my passkey, not with my GitHub.
> I want it to work fully automatically with a button.

- **What happened.**
  On 2026-12-28 at 16:34 UTC the owner approved a release with the passkey and the exception for one open check, and the merge ended after three seconds as `act_not_connected`.
  The record the platform keeps for the owner holds the operator's account, and that account is never used for a person's act or review, so both ways the release had asked for an account the owner had not connected.
- **The rule.**
  A verified passkey approval of the release text by a person who may approve releases (sections 4 and 12) is by itself enough to merge the release pull request and to start the rollout.
  The person needs no GitHub account, and the page asks for none.
- **Who writes.**
  The platform's GitHub App `dfx-agent` writes both parts in the name of the person who approved: the approving review the ruleset of `main` requires, and the merge.
  The review stays the device request `github.release_review` of the points below, with every check they name; only the account that writes it changes.
  The merge stays the hub's one merge executor (section 5), which has always written with this App.
- **How the App's record opens.**
  The central executor opens the App record with the slug `dfx-agent` of an organization the person is an active member of, by the verified membership log, only for a request the person's own identity signed and only after it verified the passkey signature itself.
  It opens the company records of these organizations one after another until it finds that App, and uses no other one.
  For the write GitHub only makes a token for the installation the record names; nothing is read there ([E-93](../KONZEPT.md#e-93)), so a record without an installation for the repository's owner ends as `review_not_connected`.
  It never opens a personal record for a release review, neither the person's nor the operator's.
- **What replaces what.**
  This order replaces the decision above and below that the platform submits no review with an App: "never submits a review of its own, never uses the account of an operator or of an App for a review", "an App's record and the operator's account are never used" and "through the person's own connected GitHub account".
  What stays: no ruleset is bypassed or changed, the App stands on no bypass list, the operator's account writes no review, and no session, agent or automatic path can order one.
  An App review without a person's passkey over exactly this release does not exist, because the executor writes only after that proof.
- **Whether GitHub counts it.**
  The ruleset asks for one approving review and says nothing about who gives it.
  GitHub's documentation counts reviews "from people with write or admin permissions" and is silent on Apps; public reports agree that an App's approval counts when its installation holds `contents: write`, which this App needs for its merges ([ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) section 2).
  The release automation opens the pull request as `github-actions[bot]`, so the App does not approve a pull request of its own, which GitHub would refuse.
  The proof on this repository is the first release given this way: the hub merges only when GitHub itself no longer answers `blocked`.
  When GitHub did not count it, the merge ends `github_blocked` or `not_mergeable` with nothing written, and the way left is a bypass entry for the App in the ruleset of `main` (21100936), rule "Require a pull request before merging", actor type "Integration", which only the owner may decide.
- **What the hub counts.**
  For the platform's own release pull request alone, never for one of a fork, the facts count the review of exactly this App as one of an account that may write; every other App's review counts nothing, there and everywhere else.
- **What the audit log keeps.**
  `pr.release_approval` names with `approved` and `ordered` the person and the fingerprint of the key, with `ordered` also who writes at GitHub (`written_by`: `app`, or `person` for the act of section 16), and with the new event `reviewed`, whose actor is the person, that the approving review stands at GitHub for that person's approval.
  `reviewed` names no writer: the hub cannot tell whether this request wrote the review or one the App gave before stands for it.
- **What the trust boundary is now.**
  The hub already held the App's right to write for its merges, so it gains none.
  A dishonest hub still cannot make the executor write a review, because the executor checks the person's signature and the passkey over the text itself.
- **The page.**
  Where only open checks hold the release and the person may except them, one enabled button names how many are open (section 12); the locked button stands only where no exception of the person lifts the lock.
  After the approval the section reads the merge and the rollout again by itself; nothing is left to press.
  The person's own act (section 16) is offered only to a person who connected a GitHub account of their own, and only where the approval with an exception is not possible.

The points below hold as amended here: where they say "the person's own account" or "their connected account" for the review, it is the App's.

**Amendment of 2026-12-24, the owner's decision:** the approval GitHub requires for `main` is part of the one release button.
The act of the person who approves the release with their passkey also gives that person's GitHub approval of exactly the released commit; it replaces for this one review the rule that the platform submits none.
The decision covers the approval as part of the button, in that person's own name through their connected account, only after their verified passkey approval and only for that commit.
Only the central executor of [ADR-538](538-a-runner-is-only-hardware.md) submits the review (rule E-62); no runner device does, neither of the platform nor of an organization.

- The browser seals a device request `github.release_review` with the release text, the approval's signature and the approval key to the central executor, and hands it in with the approval (`review` of `POST /v1/workgroups/{wg}/release-approvals`).
- The hub names only an online central executor for it and stores it only for one (`requests.store.CENTRAL_ONLY`, as for `model.check`): for every other device it answers `403 device_not_assigned`, without any executor `409 conflict` `central_unavailable`, and the whole approval is refused.
  A device that no valid central certificate names answers the request `failed` `forbidden` before it reads anything.
- The hub stores it, and thereby releases it, only in the transaction in which that approval was verified and ordered the merge; a refused approval and an approval that does not order the merge release nothing, and no other route takes the kind.
- The central executor trusts nothing of the hub or the body.
  It refuses a request that the person's own identity did not sign (an agent, a session), parses the text strictly, verifies the passkey signature over exactly this text for the RP ID and origin of its own configured hub, and checks the expiry.
  It then asks the hub whether it may write (`POST /v1/device/requests/{id}/release-review`).
- The hub judges that question from its own database alone, which the background job of section 9 fills (rule E-93, point 3).
  It lets a write happen only while the request is the release's present one, the text has not expired, the pull request is open from `staging` into `main` at exactly the text's head, `main` still is the text's base and none of it moved since the approval.
  Facts that are missing or older than 180 seconds let nothing happen: the central executor asks again every 10 seconds for at most 10 minutes and then ends with `review_facts_missing`.
  The hub names the accounts whose approval of that head it keeps; the central executor compares them with the App's own account.
- Every answer of the hub names the release it judged: `release`, the ID of the release request whose passkey approval it verified, which is the SHA-256 of that request's text.
  The central executor writes only when it equals the SHA-256 of the text in the sealed body, compared on every answer before a write; another, a missing or a malformed value ends the request `review_invalid`, and nothing is written.
  The hub cannot open the body, so without this a body with another signed text would get a review of its own pull request or commit under the answer for the approved release.
  The pull request and the commit of the write are read from that one text, so the hash binds them.
  It need not bind the approval key of the body as well: the hub counted an approval of exactly this text by an allowlisted key before it released the request, the text alone decides what is written, and the person's signed request decides in whose name; another key in the body that signed the same text changes neither.
- Only then it submits one review `APPROVE` with that head as its commit, since 2026-12-28 through the App `dfx-agent` (until then through the person's own connected GitHub account); the operator's account is never used.
  That write is the only request the central executor sends to GitHub for the approval: it reads nothing before it, after it or between two tries, and `commit_id` pins the commit whatever moves meanwhile.
  An approval of the account that the hub keeps for this head already is the result; no other review is changed or dismissed.
- The hub records the time of every write it lets happen before it answers (`hub.release_review.written_at`), one request after the other for the same commit.
  Until facts whose read began more than 60 seconds later are kept, it answers `wait` with `unconfirmed`, also to another executor, a renewed approval or a new release text of the same commit; so an unclear answer is never followed by a blind second review (rule E-93, point 8).
  Only when those facts show no approval of the account may the central executor write again; the hub counts the writes of a request and lets at most 3 happen (`exhausted`).
  A review GitHub named as made is never written again and stays `given`, also when the release ends, its text expires or the hub refuses the question afterwards.
  A review of an account that may not push to the repository does not count at GitHub; the facts show it, and the request ends `review_no_access`.
  The hub keeps no list of who may push, so such an account's review is written once before that is known.
- The review depends only on the verified passkey approval of exactly that head: the central executor asks for no green checks before it, and it never replaces a check.
  Whether checks hold the release is decided by the hub's merge assessment, before the approval (section 12) and at the merge, not by the review.
  No ruleset is bypassed or loosened for it, and no App gets a bypass.
- The central executor cannot see the target's allowlist; the hub checked the key against it before it released the request, and the merge executor and the target check it again.
- The hub cannot open the central executor's answer, so that executor posts the outcome beside it as one code (`given`, or why it wrote none); the hub keeps it in `hub.release_review` and reads the pull request's facts anew after `given`.
- The merge executor puts a request of origin `release` for which nothing but the GitHub approval is missing back to `queued` with the reason `github_approval_pending`, for at most 30 minutes from its creation, without an attempt.
  An approval given near that end has 2 more minutes until the facts that count it are built, also while the hub has no fresh facts of the head at all.
  A release request whose facts did not come in that time ends `review_facts_missing`, after which the same release may be approved again.
  The same holds for the facts of section 5: while they are missing, a request that nothing else refuses waits with the reason `facts_pending` within the same limit and is judged again as soon as they are kept; a head, base or tree that really changed ends it `release_stale` as soon as the hub knows it.
  It waits also when the approval ordered no review, and when nothing fails while the facts count no approval, since the assessment does not count GitHub approvals where the workgroup asks for none.
- GitHub answers `blocked` for a missing review as for every other unmet rule of the base, and the hub reads that as not mergeable.
  For the release pull request alone the build of its facts keeps beside it why (`review_hold`, `agent_hub.automerge.release_hold`): `review` when GitHub computed a merge without a conflict, every rule of `main` is of a type the hub knows and fewer approvals count than they require; `settling` while GitHub still computes or, for 2 minutes, has not taken a new approval into account.
  Only then `not_mergeable` counts as the missing approval; the wait covers nothing else, so a conflict, a missing, pending or red check that is not excepted (section 12), an unknown rule and every other protection are left to the assessment, which refuses them, and other merge requests are judged as before.
  A rule of `main` whose type the hub does not know keeps `review_hold` as `rule_` and the type; the refused request has that as its reason, and the page names the type.
- A definite failure of the review ends the request with its reason (`review_not_connected`, `review_no_access`, `review_refused`, `review_stale`, `review_invalid`, `review_unreachable`, `review_facts_missing`), and the page says in one sentence what the person does.
  A request that ended without an outcome (`review_unanswered`) is not definite: the wait goes on, and an approval a person gives at GitHub by hand counts.
- A merge request that was refused for want of the GitHub approval does not use the release request up, which would leave the person without a way on until the text expires.
  The same holds when the head did not pass the merge assessment (`assessment_failed`, `checks_not_green`): a check that failed, is missing or runs, an exception that no longer holds, or GitHub's own word on the merge (section 12).
  Each of these can turn on the same head, for example by a check that ran again.
  While the text is valid and nothing moved, the person approves the same request again on the page with one new gesture, and only what the page offers at that moment passes; a key that approved it already may do so, and its stored approval still counts once.
  The new gesture is kept in the append-only `hub.release_approval_again`, which nothing counts, so the same call after a lost reply gets the stored state and not `key_used`.
  A gesture is new only by what no encoding changes, the key and the ECDSA value `r` of its assertion (`hub.release_gesture`, whose primary key admits each once): the same signature in another line wrapping, with a needless leading zero or with the other valid value `n - s` is refused `key_used` (Review 2 of #4452, finding 1).
  That approval orders a new merge request and a new review; every other end of the merge request, such as a refusal of the write by GitHub, stays final, and sections 4 and 5 hold otherwise.
- While no central executor is online, or the page cannot read whether one is, the approval orders the merge without the request, and the page says so in one sentence; the merge waits as above for a review that may come from any account, ends without merging when none comes, and the person approves again on the page.
- A required status check that only the App of DFX Agent may set could be added later; it may only be added beside the existing protections, never replace one, and is no part of this decision.

**Amendment of 2026-12-28 (ADR-3726):** the platform still bypasses no ruleset with its App and changes no live rule.
A person whose own account GitHub lets pass a rule may merge the release past it with that account (section 16); GitHub decides it at the write.

**One rollout per valid approval (follow-up of #4464):** hub migration `20261230215000_release_request_one_rollout` names this section; its rule stands in section 5.
A text that holds the rollout blocks every other text until its `not_after`, also when its approval key was retired or left the allowlist meanwhile, at most `text.MAX_VALIDITY` (24 hours).

### 8. The authorization for the target

- The target reads the sealed signature entry through ADR-849's device API, as for every proposal; there is no signature after the merge and no other message of the hub.
- The target verifies everything itself and trusts nothing of the hub:
  - a valid signature over exactly the text by a key of its own allowlist, as many as its own `REQUIRED_KEYS` asks (it must be one before an operator sets the trusted configuration of section 10; the checks T1, T2, T6, T7 and T8 of ADR-849 section 6);
  - `repository`, `environment`, `target` and `branch` are its own mapping;
  - `M` is fetched from `main` itself, its parents are exactly `[base, head]` in this order and its tree is exactly `tree`; never the branch tip, never the staging commit;
  - the nonce was never seen before.
- Only `M` goes to the gated hook `DFX_GATE_COMMIT` of the target's gate (the gate's release-merge hook, `DFX_GATE_KIND=release-merge`); a later head of `main` or a merge commit that does not match never deploys.
- Amendment of 2026-12-28 (ADR-3726): the approval may also come after a merge made on GitHub (section 16); the target's own checks stay the same.

### 9. Facts in the background

- A hub job reads, for an open release pull request of DFXswiss/agent only, GitHub's computed merge of the pull request (its commit, parents and tree), the head of `main` and the accounts whose newest opinion approves exactly the head, with the App's read token, and keeps them with the pull request's facts.
  Those accounts are kept apart by whether they may push to the repository, and the facts carry the time their read began.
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
- Right before its single write the executor checks the same again and ends the request `refused` with `release_untrusted` (trust gone, target rebound or retired, device key changed), `release_unapproved` (no allowlisted key still verifies, for example after a withdrawal), `release_expired` or `release_stale`; missing facts are a wait (section 7).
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
Every status carries the whole flow of the newest release request whose rollout the device stored, not only what changed, and later runs repeat it until the next one.
A request refused before its rollout was stored has no step record, only its result line, and the records of the rollout before it stay.
It holds only the newest line of each `n`, so that the text stays within its size limit.
A later line with the same `n` replaces the earlier one.
The step `done` ends the flow, and while it is missing the rollout is running, also after a step that failed.

Two marker lines may stand beside the records; both start with `{` and are on purpose no valid records:

- `{"cut":n}`, after the records: not every step fits into the text.
  The device then keeps the steps that run or failed first and after them the newest ones; `n` is the number of steps it left out.
- `{"unreadable":true}`, before the records: the device could not read the steps, or no new step came for four hours; the result line `running <request> <reason>` right before it names why.

Every reader counts both as not readable, so the flow is `unclear` unless a readable `done` says that it stopped.
Where such a result line gives a reason, the reader says instead that the target itself cannot tell how the rollout stands, and shows that reason.

- `done` in the state `done`: the rollout is finished when every earlier step has ended and the step `hub` is `done`; beside a step that still runs or without that `hub` it is a contradiction.
- `done` in the state `not_permitted` with a cause that begins with `Incomplete: `: the rollout ended and is incomplete, for example because the devices are not updated yet; this is never a success.
- `done` in the state `failed`, or `not_permitted` with another cause: the rollout stopped.
- A stored rollout refused before its start is a single line: the step `done`, the state `failed`, and the reason as its cause.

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
- `rejected <request>` with a reason that ends with `nonce already used`: the target tried to start it once and does not repeat it; whether it ran is not said;
- `rejected <request>` because signatures are missing (`<n> of <m> keys`), the merge is missing (`approved, waiting for the merge of pull <n> into main`) or another rollout goes on (`the rollout of request <request> still runs`): the target did not start it yet and waits, which is no refusal;
- another `rejected <request>`: the target refused it, with its reason;
- records of another release only: the last report holds the steps of another release;
- none of these: the last report does not name this release.

Only when no status was read does it say that there is no report.
When the last report is older than the newest approval it says so, because the target did not count that approval in it.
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
- Since 2026-12-26 the hub also answers these lists in short, at most `limit` entries each with their totals (a page asks for 10), and page by page.
  The short list of the checks begins with those that did not pass and names how many there are and how many an exception has to name.
  The page of the complete list of the checks names every open check, the exception and the lock, so an approval with an exception can be confirmed there with nothing hidden.
  The hub decides over every check, never over a short list.
- One function of the hub decides whether the release takes an approval and names exactly one reason (`agent_hub.release.overview`); the page shows it in one sentence and locks the button.
- `POST .../release-approvals` asks the same function before it verifies the signature, so the page is never the only guard.
- What the page alone knows comes on top of it there: no approval key, no target, no proposal, an expired or another commit's proposal.
- The checks are judged as the merge executor judges them: the hub's merge assessment of the kept facts of exactly this head (ADR-1688).
- The merge constraints of the workgroup that releases (ADR-1316 D-7) are judged there too, by the executor's own function (`agent_hub.mergepolicy.constraints`), so no approval is offered that the executor then refuses for them.
  No exception lifts them; only the workgroup's own criterion on the checks gives way to one, as at the executor.
  Its criterion on approvals at GitHub holds no approval, since the approval gives one; the merge waits for it as for the review `main` asks for (section 7).
  A workgroup without valid kept constraints releases nothing (`merge_criteria`), as it merges nothing.
- An exception for checks that did not pass: when nothing but checks that failed, are missing or still run holds the release, an admin may release anyway.
  - The page names each of these checks with its state; the admin confirms them with one button on a page that shows every one of them, and the approval carries the names and the states that page showed.
    Amended on 2026-12-28 by the owner's words „I want it to work fully automatically with a button.“: wherever the exception is possible, an enabled button says what it does and with how many open checks, in place of the locked one, on the pull request and on the page of the approval.
    Up to ten open checks are named as a warning right above that button on the page of the approval; pressing it is the one confirmation, and the gesture follows.
    More than ten do not fit there, so the same button leads to the page that shows every one of them and no other list.
  - An admin is a person with the active role `admin` of the organization the release's workgroup belongs to, which another admin sets explicitly in the signed membership log.
    No role on GitHub, no release grant, no merge manager and no role of the platform's operators stands for it; everyone else gets no such button, and the hub refuses with `exception_not_admin`.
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
  - An exception lifts only checks: while the approving review is missing the merge waits for it (section 7), and the exception is judged anew at every look and right before the write.
  - An exception belongs to the approval it was given with.
    An approval given again after a refusal brings its own or none, and only the newest approval of a key counts.
  - A release that excepts nothing also meets the workgroup's own merge criterion on the checks, like every other merge request.
  - It asks again right before its write: a further check that failed, is missing or runs, one that got worse, a new head, an approver who is no admin any more, a check GitHub requires by then, and rules that no longer read refuse the merge.
- For the release pull request alone the hub keeps GitHub's two answers on the merge apart: whether there is a conflict (`mergeable`) and its word (`mergeable_state`).
  The page, the approval route and the executor name the true reason (`agent_hub.release.merge_word`); auto-merge and every other pull request still ask for `clean`.
  - The checks of a workflow the trusted lifecycle ignores (`ignored_workflows`) hold nothing, because the merge leaves them out: the build of the facts keeps the IDs of their runs and check suites (`ignored_checks`), and the page, the exception and the executor leave exactly those out.
    Of a workflow the base branch no longer has, only its skipped check runs are left out, and only while the hub's own row of the run says skipped as well ([ADR-695](695-auto-merge-per-task-and-pull-request.md), addendum of 2026-12-31).
    Its check suite is never left out, so a failed one still holds the release.
    A check whose name GitHub requires is never left out, and a run newer than that build counts until the next one.
  - `clean` and `unstable` hold nothing: `unstable` says that a check GitHub does not require did not pass, and the checks are judged as above.
  - A conflict is `not_mergeable`; no computed answer or a word the hub does not know is `github_unclear`; a head GitHub wants brought up to date with `main` is `github_behind`.
  - `blocked` is never called a conflict: the hub names a missing approving review (`review_missing`) or a check GitHub requires (`github_requires_checks`), and where it can prove neither `github_blocked`.
  - `review_missing` counts the approving reviews of exactly the head by people who may write the repository, and by the App of section 7, against the number the rulesets of `main` ask for.
    The one source of it is the fact `review_hold` of section 7, also while GitHub has not taken a new approval into account.
    The App cannot read the number a classic branch protection asks for, so a missing review of that kind is `github_blocked`.
  - `review_missing` locks neither the page nor the approval: the approval gives the review itself, and the merge waits for it.
    An approval without a sealed review is taken as section 7 says.
  - No exception lifts any of these reasons; every other one locks the approval.
- Which checks GitHub itself requires on `main` is a fact the hub reads in the background, no assumption: the job `release.overview` reads all rules of the rulesets for the branch and the classic branch protection every pass and keeps the names with the time of the read (`hub.release_overview`).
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

**Amendment of 2026-12-28 (ADR-3726):** the lock and the exception above hold the approval that orders the hub's own merge.
Beside a lock the page offers the person's own act (section 16), so "such a merge stays a person's act on GitHub's page", the limit of 50 checks and the need of the platform's role `admin` bind only the exception.

### 13. The canary task of a rollout

A rollout that runs without a person needs a proof that a device works after its update, not only that its runner names the new release ([ADR-075 addendum 12](075-resource-choice.md)).
The proof is one real task on one named device: it makes a commit GitHub reports as verified.
There is no feature switch: the canary is active in every environment.
The hub starts none by itself: without a person's counting approval of the request no canary exists, and without the rollout's command it gets no device.

- **An ordinary task of the approving person.**
  The hub can neither seal an instruction nor sign a commit (ADR-003, ADR-538), so it creates no task.
  The release page creates it with `POST /v1/tasks` and `release_request` as soon as the hub stored the person's approval, without a further click, with a fixed instruction: one empty signed commit on the branch `release-canary` of DFXswiss/agent, a push, a look at GitHub's verification, then the end.
  It runs with the session, the commit path, the model access and the rules of every task; there is no new credential, no new right and no new job type.
- **Who.**
  Only a person whose own stored approval of exactly this request counts now; no session, and one canary per request.
  The hub already answers whether the person has a usable model access (`canary.model_access` of `GET .../release-approvals`), and the page says a missing one in one sentence before the click.
  It judges the agent program and access kind the canary gets as a new task without a choice of its own - the workgroup's default, else the person's current access - by the same rule for both programs (`agent_hub.release.canary.access`).
- **Never a second one, and never a harm to the approval.**
  The page keeps the prepared task and sends the same bytes again after a lost answer, so the hub answers the task it created.
  After a reload the page reads from the same answer which requests have their canary (`canary.created`); a second creation in any other way is refused by the hub (`exists`), which the page takes as created.
  Creating the canary is a step of its own after the approval: when it fails, the page says why and offers it again while the request is valid, and the approval stays as it is.
  An older hub answers no `canary`, and the page then creates none.
- **It waits without a device.**
  Until the rollout names its device, every device counts as offline for the task (`device_offline`), whatever is free; afterwards every other one does, for the canary's whole life.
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
  A canary that had no device yet ends, and its task is closed, when the request is void, its merge was refused, the rollout opened a device of the request again, its session was ended, no rollout named a device within 24 hours, or the named device took no session within one hour.
  A merge refused for a reason after which section 7 takes a new approval ends it not, because the same request may be approved again (section 7) and has one canary only.
  The 24 hours end with the naming: a device named late has its full hour.
  The 24 hours are the longest validity of a release text (section 3), one constant in the code.
  Every end of a canary, passed, failed or without a run, closes its task in the same transaction and lifts the restriction to the named device: a task a person opens again is placed like every other, and the canary's record stays as it ended.
- **The rules on runner devices.**
  Nothing is stored or installed on the device for the canary (E-62).
  The canary checks a device after its update, so the check itself needs that device.
  The task stays on that device from the naming to the canary's end: the owner's decision of 2026-12-25, the one exception of E-78 point 6.
  Any runner device of the platform can be the canary, and it is one single piece of work, ordered by the approving person's click and placed by the rollout's command; no kind of work is bound to a device.
  Its session runs in a Lima VM like every other, never on macOS.
  When the device does not take the task within one hour (`not_placed`), or its session fails there (`session_failed`), the command answers exit 1 with the reason and the rollout stops; the hub gives the task to no other device.
  The reason `moved` stays as a guard: a canary whose session ran elsewhere never passes.
- **Audit.**
  Each step writes `pr.release_approval` with the event `canary_created` (the person), `canary_bound`, `canary_passed`, `canary_failed` or `canary_ended` (the hub), the task and the device.
- Not chosen: a task the hub creates itself (it would need a key that opens or seals content); a fixed technical account (a standing right to write that nobody uses); the runner's health check as the proof (it makes no commit).

### 14. The devices install the approved release

Amended on 2026-12-25 by the owner's decision that the runner devices update themselves, a narrow exception of rule [E-96](../KONZEPT.md#e-96) ([ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), amendment of the same day).
It is the pull [ADR-758](758-three-environments-each-follows-its-branch.md) section 6 asks for: no host holds a key to a device, and nobody runs a command on one.
There is no feature switch.

- **What the device reads from GitHub.**
  The owner's exception of 2026-12-26 to rule [E-93](../KONZEPT.md#e-93) (point 11), granted with the words „mach alles vollständig!“ to the question whether the runner devices may fetch their approved update directly from GitHub, only for that:
  a runner device of the platform downloads its own approved release directly from GitHub, checks its signature and checksum before it installs, and gets nothing else from GitHub.
  - The release is the commit, fetched by its full hash: Git names every file by its checksum, and the signature of the approval covers the commit's parents and its file tree.
  - The device never loads another branch: a clone that is not there yet starts empty and gets this commit alone.
    Only the commit itself can show its parents and its tree, so the device fetches it once the signature is proved, and installs nothing before both are the approved ones.
  - The service's own script comes as one file of the same commit and is refused unless its checksum is the one the commit names (`update_checksum`).
  - The second agent program's login program, which the release command keeps at its pin, stays as it is in such an update (`program=left`).
  - A golden image still loads its two pinned archives of other projects inside its build VM (rows X-234 and X-235 of the [inventory](../github-request-inventory/other-components.md)), as before; the exception neither covers nor changes that.
- **The order.**
  `agent-hub release update <device> <commit> <request>` on the hub's host orders the update of one device.
  It does so only when the request's merge made exactly this commit and exactly this request closed the device.
  A device a person closed stays untouched: exit 76, also when the person takes it over before it starts.
  One device gets one order per request (`hub.release_update`); a repeated call answers what became of it, and an order that ended is never given again.
- **The runner carries it.**
  The runner of a platform device asks `GET /v1/device/release-update` once a minute and writes the answer to `release/order.json` in its home: the commit, the release text and the approvals exactly as the persons signed them.
  It decides nothing and installs nothing.
- **A service of root checks it.**
  The LaunchDaemon `swiss.dfx.agent-runner.update` (`scripts/release/self_update.py`) looks at that file once a minute and ends at once without a new order.
  It trusts nothing in the file and nothing the hub says.
  Its own root-owned configuration names the approval keys it accepts, the device's ID and the two paths it reads; an operator's release command wrote it.
- **What it proves, all before anything is installed:**
  - the order names this device, and this device did not try this request before;
  - the text is a release text of section 3, issued in the past (a device clock up to five minutes behind is accepted), and the present lies before its `not-after`; both are checked again right before the installation, so an approval that runs out during the download starts nothing;
  - at least one approval verifies over exactly this text, in the form and the namespace of section 4, with the person present and verified, by a key the operators named; any other signature neither helps nor harms;
  - the commit GitHub serves is the merge of exactly the approved base and head, with exactly the approved tree;
  - the commit contains the release installed now, and the last one this service or an operator's release command started to install, however that ended: an old approval never brings an older release back.
    The release command notes that commit in a root-owned file beside the service's configuration before it switches; an operator who installs an older release by hand lowers this note.
    The update reads the note once more under the lock of the release command, right before its switch.
- **A refusal changes nothing.**
  The first check that fails ends the order with its reason, the hub stores it, the command prints it in one sentence, and the rollout stops at that device.
  The other devices stay as they are.
- **What passes ends no order.**
  A failed fetch, a check command that hung, was ended or could not tell, a clock before the approval, a fault of a file and an update whose process could not start say nothing of the order.
  Before the update began, the service then looks again every minute, for six minutes in all (`waiting.json` beside its configuration), and only after that the order ends with the reason, before the hub gives it up.
  All commands of one round of checks share three minutes, and the six minutes are counted by a clock a corrected time does not move.
  While another release run holds the device's lock, the update waits for it, tries 20 times a minute apart and then ends as `busy`.
  A service that is not ready says so only once that held for three minutes, and takes it back as soon as it can read its files.
- **What changed meanwhile counts.**
  Right before the update, after it wrote the start down, the service reads the order, the time and its own configuration again: when the hub gave the order up, or a release command changed the keys or noted another release, nothing starts and the next run checks anew; an approval that ran out until then ends the order.
  An update that waited for another release run goes through every check again before each further try, so an approval that ran out, a key taken off the list or a newer release ends it there.
  When that other run started to install another release, also an older one, the update ends as `busy`, so it never undoes a person's way back.
  The runner takes the order away before it reports a failure, and the service looks at the order once more after it wrote `started`: the hub never calls an order failed that the device still starts.
- **What it runs.**
  Exactly one command: `runner_update.py` of the proven commit with `all --commit <commit> --exact --began <seconds> --floor <sha>`: the runner ends on this commit, also when the release changes nothing it loads.
  `--began` is the service's own clock when the update began, and `--floor` is the release a release command had noted when the order was checked; both come from root's own files and clock, never from the order.
  The script compares `--floor` under the device's lock and ends as `busy` when a person started another release meanwhile.
  The approval's time is asked once more when only the start of the process is left.
  No field of the order becomes an argument, a path or an address, except that commit after its proof.
  That script is the existing update: it waits for the operations, keeps the running VMs and their sessions, and goes back to the previous release by itself when the new one does not come up.
- **What runs as root.**
  Only files root fetched itself.
  The work VM part of the host (`workvm install`) runs from the service's own clone of the proven commit, in a directory of root's, with the service's Python and without the packages of the release's environment, which belongs to the runner account (`workvm_source` when it cannot be read).
  Every update installs that part, because only the runner account's plan could say that nothing changed.
  It installs it between the stop of the old runner and the start of the new one, and its way back installs the previous release's part again before that runner starts: a runner beside the boundary of another release would end the work VMs that run.
  Which release that is says root's own note `installation` beside the service's configuration, never the link `current`, which belongs to the runner account.
  The note names the approved release whose installation the device has, and the commit `current` named then; without it, or when `current` moved since, no switch begins (`way_back_unapproved`).
  Its source is loaded before the switch, so the way back needs nothing from GitHub; without it no switch begins either (`workvm_source`).
  A changed number of slots ends no running VM.
  With fewer slots, or one the boundary blocks, the update refuses with `workvm_slots_busy` before its switch while a VM runs, asks again after the drain and once the old runner stopped, and the part itself refuses the same way when a VM still runs in a slot that would go.
  When the runner already runs the release it is not restarted and would not know the boundary of another number of slots, so the update refuses that with `workvm_slots_changed`, whether a VM runs or not.
  Every slot the installed wrapper names and every account the boundary blocks must answer with its UID, because a lookup that fails looks like a missing account; else the update refuses with `workvm_slots_busy` and `unknown`.
  More slots than are installed it never adds; an operator adds them with `workvm install`.
  The version of Claude Code and the checksum of the service's own script come from the same clone.
  The release command, which an operator runs, takes it from the release's directory as before, and runs it before the new runner starts, because it may change the number of slots.
  It never ends a work VM for that either: it asks before the switch, after the drain and once the old runner stopped, whether one runs in a slot the new release or the way back would take away, and changes nothing then (`workvm_slots_busy`).
  With fewer slots than installed none may run in any slot, because a runner that starts after a failed installation counts the fewer ones and would end them all.
  When one started right before the stop, no runner starts while that VM runs (exit 3), and a person decides.
  The same holds, for the release command and for an update of the device itself, when the installation of the way back failed: the boundary may still be the new release's, also with the same number of slots.
  The command records that before it stops the runner for an installation (`.switch-pending`), and drops the record once a start can end no work VM.
  So the update service and a later release command start none either, also when the run was ended in between.
  The installation counts in the time the drain holds, and a new runner that would have less than two minutes for its health check is never started (`switch_out_of_time`), so no held operation runs twice.
- **A device proves that it starts work VMs.**
  A runner that is connected may still refuse every work VM: on 2026-12-26 a release changed the slots after it had started the runners, and no device started one.
  So every update, by the device itself or by the release command, ends with a proof of the running runner on a device with work VMs: its network boundary holds, a new work VM is cloned, starts and answers, the boundary holds beside it, and the VM is gone afterwards (`agent-runner workvm prove`).
  Without it the update fails with `workvm_proof_<cause>` and the rollout stops at that device, before the canary task and before any other device.
  The proof stays owed on the device until its runner gave it, so no later run passes the device by.
  The new release stays on the device: a restart or a repair of the boundary is the remedy, and the previous release would meet the same boundary.
  One case stops nothing, but leaves the proof owed: test runs that outlived the restart ([ADR-3021](3021-a-restart-never-throws-away-a-test-run.md)) hold the room for the VM and the boundary holds (`occupied`).
- **The result.**
  The service writes `started`, then `done` or `failed`, bound to the digest of the order and, once it started, to the request; the runner posts it to `POST /v1/device/release-update/report`.
  It does so also when the hub names no order any more, because the service may have started or refused it just before.
  The runner keeps the digest and the request of the order it wrote last in a file, so a restart loses no result.
  An order the service cannot read has no digest: the runner reports `order_unreadable` only when the service said so after the runner wrote this order, and never once the service started the same request.
  `done` is the device's claim: the command answers 0 only when the device is also connected and its runner names exactly the ordered commit.
  What the device reports about its runner is kept, but decides nothing.
  An order the device does not start within 15 minutes fails as `not_started`, and so does the rollout.
  The hub names it for 13 minutes, and the service starts only an order the runner confirmed with the hub within the last minute, so none starts after it failed.
  An update that does not report its end within 70 minutes after its start fails as `not_ended`: its state is unknown, and the rollout stops.
  A report after one of these limits ends the update by the limit, also when the command did not ask since.
  A run that was cut off ends as `interrupted` and is never resumed; while its update still goes on without the service, which the lock shows, it is not called ended.
  The service ends an update that still runs after two hours with every process it started (`update_timeout`), so it takes the next order.
  All limits count from the first start of the update, with the time it waited for another release run and the time the Mac slept.
  An update that did not reach its switch within an hour begins none (`switch_too_late`), and every command of a switch and its way back ends within a minute, the drain within six and `workvm install` within five, so the switch itself starts the old runner again when one hangs.
  A launchd that does not answer counts neither as a stopped nor as a running runner: the store is not touched, and before the switch the start of the old runner is tried.
  Where that start could end a work VM, the command looks for one first, also without a confirmed stop; when one runs, or nobody can tell, it starts none and a person looks (exit 3).
  Should that end, or an update that broke off (exit 3) or that a signal ended, still meet a stopped runner, the service starts it, except while a switch is unfinished (`.switch-pending`): the store may then be half moved, or a work VM run that a runner would end, and a person looks first.
  It does so only while it holds the device's release lock, so it never starts the runner while a release command copies the store.
  While another run holds that lock, or the look got no answer or the start failed, the service keeps the look open (the file `runner-owed` beside its configuration) and repeats it every minute, also after it ended itself during the update.
- **The first device.**
  The first device of the rollout updates, runs the canary task of section 13 and only then the next device is ordered.
- **Installed once by an operator.**
  A device gets the service with the first release command that names the approval keys (`RELEASE_APPROVERS`, [platform-release.md](../runbooks/platform-release.md) section 2.4); a device without it answers `service_missing`, and one whose service cannot read or trust its own files `service_not_ready`.
  That command also installs the Python the service runs with, a build pinned by its SHA-256 in the command's own script, in the service's root-owned directory (amendment of 2026-12-27, #3362).
  The build comes from its publisher's server and not from GitHub, because rule [E-93](../KONZEPT.md#e-93) point 11 lets a device get nothing but its own release there.
  Before, the service took the Python of the runner's release, which on every production device belongs to the runner account, so root refused it and no device could get the service.
  An update the device installs by itself never downloads a Python; it keeps the one the service runs with.
  Every later release keeps the script current; whom a device trusts changes only with an operator's release command, never with a release the service installs.
  A release command that names no keys keeps the list only from a configuration the service itself would trust (`update_config_untrusted`).
- **Speed.**
  Both routes read or write rows by their key, wait for no lock of the audit log and answer within 100 ms.
- **Limits, stated plainly:**
  - the update runs as root and starts programs of the runner's environment as the runner account, as the operator's command always did; the service adds no new reach, it only starts the same script without a person;
  - what the runner account says about itself (which Claude Code it finds, whether it has a login browser) still decides whether the approved version is installed there;
  - the Python of the service changes only with an operator's release command, so a release that needs a newer one than the devices have goes through that command first; root starts it only while nobody but root or the administrator can change it;
  - a changed LaunchDaemon of the service counts from the next start of the Mac, because the service cannot replace the process it runs in;
  - an operator who takes a device over in the minute after it fetched its order may still see that update run;
  - the exception covers the runner's own software alone: no build, test or session runs on macOS because of it, and the CI controller of one device is not part of it.
- Not chosen for the service's Python: the one of the Command Line Tools (3.9, below the 3.11 this package needs); a copy of the runner's (the runner account wrote it); one an operator installs on each device (a step by hand, and devices that differ).
- Not chosen: an SSH key of the hub's host to the devices (one key that opens every device); a dispatcher of the runner account (the account that runs sessions could then install software as root); a signature of the hub as the proof (a hub that was taken over could then install anything).

### 15. Amendment of 2026-12-28: a release pull request no task touched

The owner's order: a person with a release grant opens the page of the open release pull request `staging` -> `main` and can approve there, with no task, no link, no session and no command by hand before it.
Production had the one-step release on since 2026-12-27, and the release pull request of the automation could not be approved, for four reasons.

- **The section shows by the grant.**
  The page showed the approval only for workgroups with a task that links the pull request, and none links the one the automation opened.
  It now shows it for every workgroup the hub names for the person's live release grant (`start_in` of `GET /v1/orgs/{org}/release-reviews`) and for the workgroup of the person's own release act, each once.
  A task link names no workgroup for it any more (amendment of 2026-12-31, #4621): without a live grant nobody approves there, and the links only added empty rows and a wrong "none" when their read failed.
  The hub names at most ten workgroups, the one of the bound production target first and then those with another live deploy target (same amendment and #4656), so neither grants that release nothing nor other targets hide the one that does.
  The workgroup of the person's own act is named only for the repository's own `staging` (#4656) into exactly `main` (#4678), because no other pull request into `main` has a release approval.
  Once the hub answered for the grants, the page shows the first ten, and "Show all" leads to the list of every one (`/github/:owner/:repo/pull/:number/all?list=release`).
  Since #5234 the page takes the workgroups from `places` of `GET /v1/me/release-reviews` (`contracts/changes/LISTS-RELEASE-REVIEWS.md`): every one in the same order, ten at a time, with their total.
  No route and no field is added, and every check of sections 4 and 10 stays: the page still reads the grant, the target and the pull request before it shows anything.
- **The hub builds the facts by itself.**
  The facts of a head were due only when a task, a merge request or a review record named the pull request, so the lock stayed `checks_unread` for good.
  The open release pull request `staging` -> `main` of DFXswiss/agent is now due like one a live merge request names (`hubfacts._RELEASE`): built first, renewed while it is open, and also while the budget of GitHub's API is scarce.
  A pull request from a fork's branch `staging` is built once, and never again once its facts say that it is a fork's.
  `checks_unread` then lasts the seconds until the next build.
- **The release gate starts without a person.**
  GitHub holds the `pull_request` run of a pull request the workflow token opened (`action_required`), so the status `release gate` was missing.
  The automation dispatches the gate once on `staging` with the number of the pull request it opened, as it does for the release source check ([ADR-943](943-release-pull-request-within-seconds.md)).
  The dispatched run judges the same items by the same rules and posts the same status.
  It runs on `staging` only and judges only the open pull request into `main` from `staging` of this repository whose head is its commit.
  With any other number it judges nothing, sets `release gate` of its own commit to `pending` and ends red, because older runs count it as the newest one and an older `success` must not stand behind it.
  This order is newer than the one of 2026-12-26 that no dispatch starts the gate ([ADR-1065](1065-a38-test-and-review-protocol.md) section 13) and amends it for this one start.
- **The automation opens it ready.**
  A draft locks the approval, and section 7 has the approval as the final action on a ready pull request, so a step "Ready" on the page would be a second one.
  Drafts are for the work of a task that waits for its reviews; the commits of `staging` had theirs.
  `develop` -> `staging` stays a draft, as before.
  A person who makes the release a draft holds it, as section 12 says.

Nothing is weaker: the two release reviews, the gate, the allowlist, GitHub's rules and the administrator's exception hold as sections 4, 7, 10 and 12 say.
What a person still does before the approval stands in [one-step-release.md](../runbooks/one-step-release.md).

Rejected: a pull request opened with another token, whose runs GitHub does not hold, because `release source branch` accepts only the workflow's own and a new secret would open releases;
an approval of the held run by the platform, because it would approve a run in a person's place; and a link of the release to a task made by the hub, because the approval belongs to a grant and not to a task.

### 16. A release as the person may give it on GitHub

Amendment of 2026-12-28 with [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) (rule [E-102](../KONZEPT.md#e-102)).
Since the owner's order of the same day (section 7, "The App gives the review") it is never needed for a release: it stays for a person who connected a GitHub account of their own, where the approval with an exception is closed to them.
It amends section 1 (which merge is ordered), section 4 (who approves), section 5 (who writes the merge), section 7 (GitHub's rules), section 8 (when the approval comes) and section 12 (what locks the approval).
There is no feature switch.

**What stays.**
The approval is the device's release text, signed with an allowlisted passkey, as sections 3, 4 and 10 say.
Nothing replaces it, because it decides what production runs, and GitHub has no such step.
The person needs the right to write in the workgroup that releases, as for every approval.

**The open release** (act `merge`).

- The page keeps its one button.
  The approval carries the person's act beside it: the conditions the person passes over and a sealed device request `github.person_act` to the central executor.
- A person whose GitHub account may merge into `main` needs no release grant.
- Only what makes the text wrong refuses: the pull request is not open, its facts are missing or older than 180 seconds, or GitHub computed no merge or a conflict.
- Everything else of section 12 is a condition the person names: the freeze, an overview not read yet, checks that failed, are missing, run, are unclear or unread, a missing review, the criteria of the workgroup and GitHub's own word on the merge.
- A check or a review GitHub requires, another rule that blocks and a head behind `main` are conditions as well: GitHub judges at the write whether the account may pass them.
- The hub judges the conditions again when it takes the approval and refuses a list that leaves a present one out (`conditions_changed`).
  An open check in the list covers every check in every state, but `checks_unread` has to be named itself, and a check that moves after the approval no longer holds the merge.
- The central executor verifies the approval over the text itself, asks the hub once whether it may write, and merges with a merge commit and the text's head pinned.
  Before it lets the write happen, the hub judges the release once more: the text has not expired, the facts name the text's head, base and tree, and no new condition came up.
- Whether GitHub merged, only the hub's own facts say (rule [E-93](../KONZEPT.md#e-93)): the job `personacts.settle` ends the merge request `merged` once they show the merge at exactly the head.
  It ends the request `refused` with the reason of the central executor, or when no outcome came (`act_unanswered`) or the facts never showed the reported merge (`act_unconfirmed`).
  After such a refusal the same text may be approved again while it is valid.

**The release that was merged on GitHub** (act `rollout`).

- The approval of the release text also counts after the merge, and orders the rollout of exactly that merge; nothing is written on GitHub.
- The hub takes it when its own facts show the pull request merged at the text's head.
  Where it keeps the last facts of that head, they must name the text's base and tree as well.
- The one condition the person names is `merged_on_github`.
- A person with a merge grant of `main` needs nothing more.
  Without one, the person's GitHub account must have the right to write there and must be confirmed: the central executor has opened it for an earlier act, because GitHub judges nothing here at a write.
- The merge request is `merged` from the start, so the rollout follows as after every other release, and the target checks the merge commit, its parents and its tree itself (section 8).

**Limits.**

- A release text is valid for at most 24 hours (section 3).
  After that the target has to propose the merged release again, which is a change of its gate outside this repository.
- The hub does not see who may pass GitHub's own rules, so the page offers the merge past them to every account that may write, and GitHub refuses the one that may not.
- Only the person in the browser gives such an approval; no session, no agent and no command line does.

Every act is audited as `pr.person_act`, beside the row `pr.release_approval` of the approval.

## Settled points

- **D-1 (implementation choice):** every existing GitHub approval and ruleset stays in live operation (section 7).
- **D-2 (device protocol per ADR-849 and the release variant of the gate's hub client):** the device proposes the release text before the merge through ADR-849's sealed transport (section 3); the hub verifies independently, and no signature follows the merge.
- **D-3 (operational enrollment):** which approval keys the target's allowlist holds is the operators' enrollment, no blocker of this decision; with one key enrolled through the platform, that key alone releases production, so ADR-849 section 2's enrollment residual applies to every single key.
  An operator therefore compares each fingerprint with the person outside the platform before allowlisting it.
  Since 2026-12-26 this holds for the line of a sign-in passkey as well, and when a person removes such a passkey from their account, an operator also removes its line from the allowlist by hand.
- Until an operator confirmed it, the platform calls an approval key registered, never ready.

## Consequences

- A person who holds a release grant releases production of DFXswiss/agent with one confirmation on the release pull request; with that approval the platform's App also gives the review GitHub asks for, in the person's name; no GitHub account of the person is needed.
- A release grant alone, an expired, stale or replayed approval, and any automatic path never merge `main`.
- Since 2026-12-28 a person whom GitHub lets merge into `main` releases with any open condition they name, and rolls out a release that was merged on GitHub (section 16).
- A merge that does not produce exactly the approved parents and tree never deploys.
- An admin of the organization can release with checks that did not pass, but only with named ones GitHub does not require and never unnoticed: the names stay in the audit log.
- A rollout reaches every device without a person's command on it; the device's own service decides whether a release is the approved one.
- The target keeps its own trust: its allowlist, its own fetch of `main` and its own verification decide.

## Alternatives considered

- **A post-merge deploy approval (ADR-849 as built for the other repositories):** the owner wants the approval before the merge and no step after it.
- **A GitHub review the platform gives by itself on the release pull request:** a review that no person gave, which the owner excludes.
  The review of section 7 is not that: a person orders it with their verified passkey approval, for exactly that commit, and it replaces no check; since 2026-12-28 the App writes it in that person's name.
- **The person's own GitHub account for the review and the merge, connected once:** the state of 2026-12-24 to 2026-12-28; the owner orders a release with the passkey and with no GitHub account.
- **A second step at GitHub for the person:** the state before 2026-12-24; the owner wants one button.
- **Sending the person's GitHub token to the hub:** the hub never holds it; the central executor writes the review.
- **The central executor reads the pull request, `main` and the reviews at GitHub right before the write:** rule E-93 allows no such read, and the review pins its commit; the hub judges from its synchronized facts instead.
- **A runner device writes the review while no central executor is online:** it would open the App's credential on a device that is only hardware (E-62); the person approves again once one is online.
- **A ruleset bypass for the App:** excluded by the owner, and not needed while GitHub counts the App's review (section 7).
  A person's own bypass is no bypass for the App: since 2026-12-28 the person's own account writes such a merge (section 16).
- **Counting the signatures at the hub only:** the target would trust the hub; it verifies the original signatures itself.

## Deviation from DESIGN.md

None.
