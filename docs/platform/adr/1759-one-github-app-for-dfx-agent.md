# ADR-1759: One GitHub App for DFX Agent, held on the production hub by one shared credential provider

Status: Accepted (2026-12-19, the owner's decision that one existing GitHub App, "DFX Agent" 6080269, serves every DFX GitHub function of the Agent).
Amended the same day by the owner's rule that DEV and STG are development environments without any real access to DFX repositories (section 0), by its correction that this restricts real access and real credentials, never features, and by the owner's rule that access to a repository is a decision of the organization, never of repository code (sections 0, 1 and 3).
Amended on 2026-12-26 by [ADR-2842](2842-the-hub-acts-through-further-installations-of-its-app.md): beside the installation it chose, the organization may name further installations of the App on other GitHub accounts, each with its own verification, tokens and rate limit.
Decides [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) D-1 against its recommendation of a second App held only by the hub.
Supersedes the separate merge App of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7 and, once parity is verified (section 7), the separate read-only App of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 2.
It weakens no condition of [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md), [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) or [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md).
Nor of [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md), and ADR-1316 D-7 stays as it is.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): the organization's scope is the outer bound of the provider; a token for a task or a workgroup is minted only for a repository assigned to that workgroup.
The wide tokens of the hub's reader App are narrowed to the repository read, except for the list of repositories (package RA-11), and devices stop minting tokens of the App themselves (package RA-12, after the steps P4 to P6 of [ADR-538](538-a-runner-is-only-hardware.md)).
The App stays the organization's, and the provider goes on serving one organization.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-62](../KONZEPT.md#e-62), [E-83](../KONZEPT.md#e-83), [E-50](../KONZEPT.md#e-50), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Every DFX GitHub operation of the production hub - the merge writer, the coordination writes of ADR-1661, the approval check and, after verified parity, the reader - acts as the one existing App "DFX Agent" (6080269) through one provider on that hub.
  The provider acts for an organization only while that organization holds the App in its own company record and has chosen there the installation and its GitHub account, binds the hub's own key to that App and to exactly that installation, and limits every token to one repository selected for it and to exactly the permissions of one operation.
  The merge writer asks for the organization of the request, and another organization gets no token.
  Clients never see a token, and only the merge executor's writer takes a token of exactly its scope.
  No organization, account, repository list or host in the code decides access; DEV, STG and every local hub keep every feature but never read a real credential, no other App is created or required, nothing on GitHub changes, and no key is copied, exported or repurposed.

(Numbered after its pull request, `adr/README.md`.)

## Context

- ADR-1316 D-1 left open how the hub writes to GitHub and recommended a second App held only by the hub.
- ADR-1660 section 7 first planned the merge writer on such a separate merge App; pull request #1682, merged into `develop`, built the writer (`agent_hub.merging.github_writer.AppWriter`) on a token source instead, `context.github_tokens` (`merging.policy.TokenSource`, `TokenUnavailable`), which nothing supplied yet, so the writer stayed fail-closed.
- `agent_hub.prflow.live` has a writer for the coordination writes of ADR-1661 that waits for a call over the one App as well.
- ADR-1137 gave the hub a separate read-only App for its reader.
- The App "DFX Agent" (6080269, slug `dfx-agent`, owner DFXswiss) already exists, is installed on the organization and already is the source GitHub's rulesets require for `agent/approval` (ADR-871 section 1).
- Its public record names the repository permissions actions, checks, contents, issues, pull requests, statuses and workflows at write, and metadata at read (checked by #1752 on 2026-12-19).
- The owner decided on 2026-12-19 that this one App serves the Agent; no other App is created or required for DFX CI, coordination or merge.
- The owner ruled on 2026-12-19 that DEV and STG are development environments: they have zero real access to DFX repositories - no read, sync, fetch or clone, build, status, CI, approval or write -, the real App and every real DFX credential are production only, nothing is shared across environments, and non-production uses isolated synthetic fixtures only.
- The owner corrected on 2026-12-19 (#1782) that this restricts real repository access and real credentials, not the testing of features: DEV and STG keep their features, on isolated synthetic fixtures.
- The owner clarified on 2026-12-19 that access to a repository is a decision of the organization, never of repository code.
  The hub uses the organization-owned GitHub connection and installation and the repository scope the organization authorized, with the restrictions of workgroups and the permissions of users, enforced in the trusted hub.
  No hard-coded DFX repository list, tenant name or host-based blanket ban is an authorization decision, and core lists describe inventory only.

## Decision

### 0. No real credentials outside the production hub - a containment, no authorization

- Section 0 is no authorization decision: which organization the App acts for and which repositories it reaches is decided by the organization (sections 1 and 3).
  It is a fail-closed protection kept until the isolation of DEV and STG is verified: DEV and STG are isolated through their own organization configuration, their own identities and authorized test fixtures, and a configuration mistake must not reach a real repository meanwhile.
- It never stops a hub or switches a feature off: a DEV, STG or local hub starts with every feature of its environment as before (`features.json` decides them, not this decision).
- The production hub is exactly the public origin `https://agent.dfx.swiss` (`agent_hub.dfx_app.boundary.PRODUCTION_ORIGIN`) whose environment (`agent_hub.features.environment_of`) is `prd`; both must hold, because `environment_of` names every host it does not know `prd`.
- On every other hub - DEV, STG, a local hub, an unknown or near-miss host - the hub's start leaves every setting of real credentials unread (`agent_hub.dfx_app.boundary.ignored`): the one App's settings and the reader App's `AGENT_HUB_GITHUB_APP_*` alike, also a malformed one.
  So no key is read there and there is no fallback to the reader App; the start names them once, never a value (`agent-hub: dfx_app.disabled reason=not_production ignored=<names>`).
- The provider refuses to be built for any other origin (`environment_refused`) before any request, a second guard behind the start's check.
- Such a hub runs without a provider, without a reader client and with `context.github_tokens` None; only the GitHub paths that need a real credential stay fail-closed (`not_configured`), and their tests and end-to-end suites use isolated synthetic fixtures.
- No key of the App is generated for, delivered to or shared with a DEV, STG or local hub.
- Lifting or narrowing the containment is a reviewed change of its own once the isolation is verified, coordinated with the feature switches (#2184 owns them and #1782).

### 1. The one App, and the organization's decision

- `src/agent_hub/dfx_app/dfx_app.json` (schema `dfx-app/v2`) names the App (ID 6080269, slug `dfx-agent`), the name of the approval check (`agent/approval`) and every operation the hub may mint a token for with its role and exact permissions - the least-privilege catalogue.
- It names no organization, account, repository list or host; the identity file refuses any such key.
- The organization decides: the provider acts for the organization `AGENT_HUB_CORE_REPOS_ORG` (its ID) only while that organization holds the App in a company GitHub record (`agent_hub.dfx_app.binding.org_bound`).
  That record (ADR-681, `hub.github_app`) is stored by an active admin of the organization and never exists in a private organization.
  Without it the provider refuses (`org_not_bound`) and drops every kept token, and the removal of the record ends the binding at the next verification.
- The organization chooses its installation: an active admin of the organization names, on its company record that holds the App, the installation and the ID of the GitHub account it is on (`PUT /v1/github-identities/{id}/installation`, the columns `installation_id` and `account_id` of `hub.github_app`, migration `20261219114809_github_app_installation`, audit `github.installation`).
  The choice is durable and belongs to the record's App: a version of the record with another App clears it, one without an App removes it, and only the organization's admin changes it.
- The provider mints nothing for the organization unless that choice exists (`installation_unbound`), is one (`installation_ambiguous` for two records with different choices) and names exactly the installation the production hub is configured with (`AGENT_HUB_DFX_APP_INSTALLATION_ID`, `installation_mismatch`) - all decided from the binding before any request to GitHub.
  GitHub must then name that installation on exactly the chosen account by its ID (`installation_mismatch` otherwise; a renamed account keeps its ID and is still the chosen one).
  So the operator's setting never chooses or switches the installation or its account, also not after a restart: a changed setting is refused until the organization's admin chooses that installation.
- No setting of the environment widens an operation; the environment of the production hub holds only the organization's ID, the installation's ID (`AGENT_HUB_DFX_APP_INSTALLATION_ID`) and the path of the per-device secrets socket (`AGENT_HUB_DFX_APP_KEY_SOCKET`, section 5); the key itself is no setting.
- `agent_hub.dfx_app.identity.load` refuses a file out of form and every breach of section 3.

### 2. One shared credential provider, on the production hub while the containment holds

- `agent_hub.dfx_app.provider.DfxAppProvider` is the only holder and user of the hub's key of the App; nothing on a device, in a session or in a work VM holds it.
- The hub's start builds nothing and reads no key: it puts `context.github_tokens` in place (`agent_hub.dfx_app.tokens.install`), which takes the process's provider at each call (`shared.current`) and refuses every token with the reason until there is one.
- Only the job `dfx_app.verify` builds the provider, once the secrets socket handed over the key (`shared.build`, section 5); a failed delivery leaves the process without a provider with its code (`delivery_unavailable`, `delivery_timeout`, `delivery_invalid`, `key_reused`) and is tried again at the next pass, so every user stays fail-closed meanwhile and resumes without a restart.
- The key is taken once per process: a new key takes effect with the next start of the hub.
- The job verifies the identity every 300 seconds in the background.
- The verification first reads the organization's binding (section 1, one indexed read in the background), then `GET /app` with the App JWT and requires exactly the App of the file, then `GET /app/installations/{id}` and requires that App's installation on exactly the account the organization chose (by its ID, of type Organization), not suspended.
- Every token passes one check, also for a client made before: while a mismatch stands nothing is answered, and a verification older than 600 seconds is renewed before a new token is minted; a mismatch drops every kept token.
- Each component of the hub takes the view of its own role only (`reader`, `writer`, `coordinator`, `approval`), so a writer never reaches the approval role's operations.
- Without the settings there is no provider, and every user stays fail-closed with `not_configured`.
- Amended on 2026-12-22: the App JWT has one more use, the list of the deliveries of the App's own webhook (`GET /app/hook/deliveries`), which needs no permission.
  The job `deliveryledger.compare` of [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) S1a sends it through `DfxAppProvider.hook_page` while the provider is verified.
  No token is minted for it and no operation of `dfx_app.json` changes; the redelivery, a write at GitHub, comes with S1c.
  Amended on 2026-12-23 (#2187): S1c sends the redelivery (`POST /app/hook/deliveries/{id}/attempts`) the same way, through `DfxAppProvider.hook_redeliver`, with the App's JWT and without a token, while the switch `github_delivery_redelivery` is on.
  Amended on 2026-12-31 (#4715): the same job reads one delivery with its content (`GET /app/hook/deliveries/{id}`) the same way, through `DfxAppProvider.hook_content`, once the redeliveries did not bring it.

### 3. Least privilege per operation and repository

- A token is minted per use with `repositories: [<one repository>]` and exactly the permissions of one operation; GitHub's answer must echo exactly those permissions, the selection `selected` and that repository.
- The scope follows the decisions on GitHub's side and the hub's: only the provider's organization (`cross_tenant` for any other), only a repository of the installation's account (`repo_outside_account`), and only one the account's owners selected for the installation.
  GitHub refuses the token of any other (`not_granted`), and the echo check refuses a token of another repository; the installation is the one the organization chose (section 1).
- No repository list of the hub narrows or widens the scope: `core_repos.json` and `hub.core_repo` are an inventory of what the hub reads and shows, never a grant.
- The rights of a workgroup and of a person - who may order a merge (ADR-1433), which task acts on which pull request (ADR-1661) - are checked in the hub by the calling component before it asks; the provider is the last gate, for the organization, the installation, the repository and the operation.
- A permission the installation does not grant at the operation's level is refused (`permission_missing`), never silently narrowed.
  Amended after Review 2 of #4187 at 1b96196d: a token whose permissions name `workflows: write` (the operation `merge.workflows`) is never kept (`provider.UNKEPT`, and `github_access.InstallationTokens` alike).
  It is minted at the moment of the one write that needs it, for exactly that repository and those permissions, used for that write and forgotten; a client made before mints at each request, and after a `401` it is minted once more.
  So GitHub itself judges the installation's present grant at that moment, whatever the provider's verifications said meanwhile: it refuses the exchange of a permission the installation no longer grants (`422`, `not_granted`) and every exchange of a suspended installation (`403`, `forbidden`).
  Amended after Review 1 of #4187 at 3a67f86b: only the `422` (and the provider's `permission_missing`) ends the request `workflows_permission_missing`; a `403` ends nothing and writes nothing, and the executor puts the request back - `unwritten` when it came before any write, `unclear` (one attempt, read before the next write) when it came for the second write after GitHub refused the first.
  GitHub's answer must still name exactly the asked permissions and the one repository (`scope_mismatch` otherwise).
  It costs one exchange per write that needs the token and none otherwise, outside every request path (inventory, note 10); every other token is kept as before.
- Amended after finding 6 of Review 2 of #4187 (#4357): a kept token never outlives a withdrawn permission by more than a fixed bound.
  - Shared provider (every role, the coordinator's and the merge writer's tokens included; own, further and head installation): every passing verification of an installation's permissions drops each kept token of that installation whose permissions it no longer shows at the token's level (`DfxAppProvider._drop_withdrawn`, log `dfx_app.tokens_dropped` with installation and count, never a token).
    A verification that shows the installation suspended, gone or on another account drops every token, as before.
    Every hand-out checks the token's permissions against the installation's verification, at most `VERIFY_SECONDS` (600 s) old, and refuses with `permission_missing` otherwise.
    The mint and the store hold the provider's lock, and so does the take of a verification with its drop, so a token minted before the withdrawal and stored after the drop is caught by the hand-out check and never handed out again.
    Bound: dropped at the first passing verification after the withdrawal, normally within 300 s (the job `dfx_app.verify`) plus one pass; never handed out later than 600 s after the withdrawal.
    That holds also while every verification fails: a failed or unanswered verification of the provider's own or a further installation drops nothing and proves nothing, and a hand-out then asks again or is refused (`unavailable`); an unusable token may stay in memory until its renewal (about 55 minutes).
    Two exceptions only drop more: any failed verification of the head read installation ends it and drops its tokens at once (`_refuse_head`), and a further installation's check takes a withdrawal GitHub showed for it before its repositories are listed, so a listing that fails after it keeps the smaller permissions and never brings the dropped tokens back (`_withdraw_further`, Review 2 of #4357).
    A request sent before the drop runs to its end; no GitHub request is added, `_fresh` asks only when the job's verification has not passed for 600 s.
  - An organization's own installation (`github_access.InstallationTokens`) has no verification of its own and asks GitHub nothing for one ([KONZEPT E-93](../KONZEPT.md#e-93); Review 2 of #4357 removed the read `verify_due` of #4357).
    Every token it keeps, a write token and the token of the writer's reads alike, is handed out at most `KEPT_SECONDS` (300 s) after its exchange began, and only up to `TOKEN_EXPIRY_MARGIN` (300 s) before its expiry.
    The next ask exchanges anew, so GitHub itself judges the grant: it refuses a permission the installation no longer grants (`422`, `not_granted`) and every exchange of a suspended or removed installation (`scope_refused`), and nothing is kept then.
    Bound: no token of it is handed out later than 300 s after its exchange, whatever was withdrawn meanwhile; a request it was handed to before runs to its end.
    Amended after Review 2 of #4390: the bound is looked at again when the exchange answers, so a token whose exchange took 300 s or longer is dropped and never handed out; one fresh exchange follows, and a second late answer is `unreachable`.
    The age runs on the monotonic clock, so a step of the wall clock neither lengthens nor shortens it.
    It costs no request while the executor writes nothing.
    While it writes, the normal case is one exchange per repository and permission set per 300 s, 12 an hour for each (inventory, H-02).
    These causes cost more, each named in inventory note 10 with its bound: a token renewed early near its expiry or given with too little time left, a token dropped after GitHub's `401`, a failed exchange, an answer of 300 s or longer, and every write with `workflows: write`.
  - A `workflows: write` token is never kept (above), so its bound is the one write it serves.
- The operations are:
  - `pulls.read` (reader): metadata, contents, pull requests, checks, statuses, actions and issues at read, GraphQL queries without mutations.
    Issues at read serves the reconciliation's count of open issues (ADR-1137 section 3); GitHub refuses that count of a private repository without it, and the refusal nulls the whole repository of the answer.
    The reader App of ADR-1137 held it; the first catalogue of this operation left it out, so every private core repository read `forbidden` until #1820 restored it.
  - `merge.read` (writer, protected): metadata and pull requests at read, the merge writer's reads of a pull request and of the merge queue.
  - `merge` and `merge.workflows` (writer, protected): contents and pull requests at write; `merge.workflows` adds workflows at write, which the writer asks for only in the three cases the amendment below names.
    Amended on 2026-12-28 (task 01a2bd7f): until then the merge writer asked for `merge` alone, so GitHub would have refused it every merge that changes a workflow file; the hold `protected_path` had kept such merges from reaching it.
    The facts build keeps `changes_workflows` from the file list it reads anyway: true when a path, also the old path of a rename or a removed file, lies below `.github/workflows/`, false otherwise, and null (not known) for a cut or unread list (`hubfacts.changes_workflows`).
    Right before the merge the executor reads that fact of exactly the pinned head against exactly the pinned base, for a pull request of the core repositories and one outside them alike (`executor.scoped`); facts of another head or another base, of a repository read only for the overview (ADR-1516 section 2), none, or a build without the fact are not known.
    The writer asks for `merge` when the fact is false, whatever the merge method, and for `merge.workflows` otherwise, for the merge call and its enqueue (`github_writer._chosen`); a dequeue changes no file and always takes `merge`; no GitHub read is added.
    A merge commit or a rebase carries every commit of the head while the file list shows only their sum, so GitHub may refuse a write with `merge` whose fact is false.
    Only when GitHub refuses it and names the missing permission `workflows`, in the merge call's refusal or the enqueue's error, does the writer write exactly once more, with `merge.workflows`, at the same pinned head (`github_writer._again`).
    An unclear or timed-out first answer and a refusal for another reason never lead to that second write.
    So the writer asks for `workflows` write in exactly three cases: a head whose fact says it changes `.github/workflows/`, a head whose fact is not known, and the one second write after GitHub named the missing permission `workflows`.
    A head whose fact rules out such a change and that GitHub does not refuse for `workflows` never gets it.
    Only a lasting refusal of `merge.workflows` decides, while `merge` is given: the shared provider's `permission_missing` or GitHub's `422` to the exchange (`not_granted`, also of an organization's own installation); a `5xx`, a rate limit or a malformed answer stays a refusal the executor asks again.
    On such a refusal a head whose fact is true ends `refused` with `workflows_permission_missing`, never put back to ask again; a head not known is written with `merge`, so GitHub's own refusal decides.
    A lasting refusal of the token of the second write, and a second refusal of GitHub naming `workflows`, end the request `refused` with `workflows_permission_missing` too.
    Amended on 2026-12-28 after Review 2 of #3831: only GitHub's `message` as a string counts, with GitHub's own wording of that refusal and word boundaries on both parts (`github_writer.workflows_refusal`).
    The token of the second write is asked exactly where that write is sent, also again after a `401` (`github_writer.TokenRefused`); a refused token there sent nothing, so it is never `unwritten` or `enqueued`.
    An enqueue error naming `workflows` is GitHub's definite refusal and is classed at once, with no read of the pull request; only another error is read once, as before, so a merge reads the pull request at most twice.
    Amended after Review 2 of #4101: the whole message must be GitHub's wording of that refusal, so a quoted or embedded one never counts; an enqueue answer counts only when every error is that refusal and it carries no enqueue data (`github_writer.enqueue_refused_for_workflows`), and every other answer with errors is read once and never sent again.
    Amended after Review 2 of #4187 at 1b96196d: the answer as a whole must be the refusal.
    A merge call's refusal counts only with a refusing status, the exact message and no sign of a merge (`merged`, a commit SHA; else `unclear`, which the executor reads once).
    An enqueue error counts only when it names no path or exactly `enqueuePullRequest` and no type or a refusal's (`FORBIDDEN`, `UNPROCESSABLE`).
    So the same words on another field (`dequeuePullRequest`) or of another type (`NOT_FOUND`) are read once and lead to no second write.
    Amended after Review 2 of #4187 at 0e71c55e: one function classes every answer before any other branch (`github_writer.merge_class`, `github_writer.enqueue_class`).
    A merge call's answer is merged only with `200`, `merged: true` and a valid SHA; the refusal for `workflows` only when it is the whole answer without a sign of a merge; the merge queue's refusal only without the words of that refusal and without a sign of a merge.
    An enqueue answer is enqueued only without any error and with GitHub's queue entry; every other answer is unclear and read once, never written again.
    Unclear never leads to a second write or a recorded result, and the executor reads the pull request's merge state before it records any refusal, on the first attempt too, since GitHub may merge an entry before the writer's settling read.
    Amended after Review 2 of #4187 at 515e2272: that read is gone ([E-93](../KONZEPT.md#e-93) points 3 and 8).
    A refusal that may hide a merge waits for the hub's own synced facts and is never recorded as refused: it ends merged by them or failed with `merge_unconfirmed` (Review 1 of #4332 at c75779de; [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4).
    A merge call's `merged` other than the literal false, null or absent (`0`, `""`) is a sign of a merge; a read that says merged at the pinned head without a valid merge commit is unclear (`invalid_answer`), never "not merged".
    A head refused with `workflows_permission_missing` orders nothing again on any facts of the same head (amendment after Review 1 of #4187 at f012c1f7 below); no facts key of any head depends on the grant.
    The job `dfx_app.verify` decides such a refusal again; the rule below is the one after Review 2 of #4187 at 3a67f86b, which replaces the rules of the amendments after Review 1 and Review 2 of #4101 and after Review 2 of #4187 at 1b96196d (a change of the grant the job saw between two passes, `jobs._SEEN`, kept for later passes in `jobs._PENDING` for at most `jobs.PENDING_FOR`).
    Those rules left a head refused for good when the grant was taken back and given again between two passes, or GitHub refused the exchange (`422`) between two verifications that both showed it, because the job saw no change.
    At every pass the job reads from the verifications the provider keeps, from memory and without a call to GitHub, every account whose installation grants `workflows: write`, with the time of that verification (`DfxAppProvider.granted_at`).
    That is the provider's own verification for its account and the verification of a further installation for that account; a grant whose check failed counts from the next good check.
    Amended after Review 2 of #4187 at 0e71c55e: the time of a verification is the moment before the request that reads the installation's permissions was sent, for every kind of installation (`Verified.at`, `Further.at`, `HeadRead.at`).
    So a refusal GitHub gave after a revocation during the rest of the check, such as the listing of the repositories, never looks older than the observation of the grant.
    It compares with nothing it saw before: it clears the facts key of every link that waits with the key its own last attempt left (`store.LACKING_FACTS`), refused with `workflows_permission_missing` before that verification in a repository of that account, whatever reason the link shows meanwhile (`agent_hub.automerge.granted`), and wakes the hub's decisions; the ended request stays.
    A link still `merging` on such a request is decided at the first pass after the hub took the refusal over.
    Auto-merge orders such a link again with the same head and facts only while its link is still a candidate, not stopped, and its attempts go to the hub's merge executor with the shared provider.
    Nothing else is decided again: no other refusal, no open or handed attempt, no stopped link, no request a person made (origin `api`, made again by a person) and no request of the merge coordinator (origin `coordinator`, planned once per head, so only a new head orders it again).
    It happens at most once per verification, without any memory of the job: a cleared link no longer matches, and its next attempt is ordered after the clear, so a refusal of that attempt ends after the verification and waits for a newer one.
    So a refusal GitHub repeats while the grant says `write` is decided again at most once per pass (every 300 seconds), and each attempt is a new request the executor writes at most once; while the permission stays missing nothing is ordered again.
    Amended after Review 2 of #4187 at 0e71c55e: a refusal for `workflows` says something about the installation, not about the head, so it counts nothing towards the three refusals that stop a link (`store.Outcome.workflows`); the pause of at most one attempt per newer verification bounds it instead.
    Amended after Review 1 of #4187 at f012c1f7: since such a refusal counts nothing, new facts of the same head must not order it either, or every move of the base (the comparison of the base is part of the facts key) would order the head again while the permission is missing, each refusal told to the task, without an end.
    So the link keeps no facts of the attempt but a key no facts ever have (`store.LACKING_FACTS`): no facts of the same head order it again, only a new head or the clear above after a verification that shows the grant.
    A GitHub that keeps answering that refusal while its verifications say `write` costs at most 12 attempts per hour per head, each 3 to 6 requests to GitHub (merge call, token exchange and one write more; on a queue base also the read and the enqueue; since Review 2 of #4187 at 515e2272 no read of the merge state after a refusal), so at most 72 requests per hour per head.
    Amended after Review 2 of #4187 at 515e2272: the link waits with `store.LACKING_FACTS` only where the hub watches the grant (`merging.policy.grant_watched`: the executor's writer takes its tokens from the shared provider, whose job runs this clear).
    With the organization's own installation as the writer (`writer=yes`, no shared provider) nothing would ever clear it, so the refusal keeps the facts of its attempt and new facts of the head order it again, as before #4187; there a grant alone orders nothing until the facts of the head change, as on develop before, where nothing but a new head ordered it again.
    Such a refusal still counts nothing (Review 1 of #4332 at 36cf67d7): counting it would stop a link for good although the grant may come later, against the aim that the hub merges at once what meets the conditions.
    A start of the hub, a failed or partial pass and a revocation and grant between two passes need nothing of their own: the next verification that shows the grant decides every refusal before it.
    When a later statement of the run fails, the states the earlier ones cleared are woken in the same pass (`granted.Interrupted`), the rest at the next pass.
    The run reads the whole partial index `merge_request_workflows_refused` at every pass that shows a grant, in statements of at most 100 rows, each at or below 100 ms.
    Amended after Review 2 of #4187 at 515e2272: a statement skips a link another transaction holds locked (`SKIP LOCKED`) instead of waiting for it, so a report that holds a matching row never makes a statement take longer than 100 ms; the next pass takes the skipped link.
  - `status.hub`, `actions.dispatch`, `actions.runs`, `pull.comment` and `pull.lifecycle` (coordinator): exactly the writes of ADR-1661 - the status `agent/hub`, the dispatch of light workflows, cancel, re-run and (since #2801) the approval of a workflow run, a comment, and ready or draft.
    Amended on 2026-12-26: `status.hub` also writes the status `agent/light-checks`, the state of the light checks ([ADR-2915](2915-the-state-of-the-light-checks-on-the-pull-page.md)).
    Amended on 2026-12-28 ([ADR-3794](3794-a-run-that-is-running-shows-as-running.md)): `run.display` (coordinator), metadata at read and checks at write, writes the check runs that only show a dispatched run or the state of the light checks.
    The client refuses the names of the approval (`approval_forgery`), every other name read as a verdict (`display_forgery`) and every other form (`body_refused`), so the approval stays the only role that can write `agent/approval`.
    Since the owner's decision of 2026-12-21 (ADR-1316 D-1 as extended, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6) `pull.comment` also adds a label (`POST issues/{number}/labels`, never a replacement or a removal): the coordinator's comments and its label `ci`, written by `agent_hub.coordinator.writes`.
    Amended on 2026-12-26 (#2889): `status.release` (coordinator), metadata at read and statuses at write, writes the results of the two reviews of a release on its head and nothing else ([pull request records](../pull-request-records.md), "How a release gate learns the result").
    Amended on 2026-12-27 (#3152): `measuring.results` (coordinator), metadata at read, contents and pull requests at write, writes the commit and the pull request of a measuring run ([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 15).
    Amended on 2026-12-27 (#3205): `measuring.source` (reader), metadata and contents at read, asks for GitHub's download link of the commits a measuring run needs (ADR-2852 point 19).
    Amended on 2026-12-27 (#3234): the job `pulls.skips` uses the same operation for the archive of a private core repository whose skipped tests it counts ([ADR-3234](3234-ignored-measurements-and-tests-per-repository.md)).
    Amended on 2026-12-30 (#4534, [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) P11a): `pull.release` (coordinator), metadata and contents at read, pull requests at write, opens the release pull request of a repository whose checks the platform runs; its bodies are fixed to the pairs and the titles of `agent_hub.dfx_app.release_pull`.
    The hub's CI controller writes its commit statuses with `status.hub` and reads a definition and a download link with `measuring.source`.
    Amended on 2026-12-30 ([ADR-4550](4550-the-ci-controllers-checks-show-as-running.md)): `ci.checks` (coordinator), metadata at read and checks at write, writes the check runs `agent/<check>` and `agent/ci` of the hub's CI controller; `status.hub` is left for `agent/migrations` and for a name of which a commit status stands on the head already.
    The client refuses the name of the approval (`approval_forgery`), every other name the controller does not report, `agent/light-checks`, `agent/hub` and `agent/migrations` among them (`verdict_forgery`), and every other form (`body_refused`); each change names its check run again, so none turns another verdict green.
    `provider.RELEASE_CONTEXTS` names the two statuses; the client refuses every other name, state or field (`body_refused`), and `status.hub` refuses these two names (`release_forgery`).
    Amended on 2026-12-31 (#4680): `pull.base` (coordinator), metadata at read, contents, pull requests and workflows at write, merges the base into the head of a finished pull request ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The base is taken in").
    It needs `workflows` because a base merge brings the workflow files the base changed; its token is never kept, as that of `merge.workflows`.
    The client sends `PUT pulls/{n}/update-branch` with exactly `expected_head_sha` and nothing else (`agent_hub.dfx_app.base_take`), so it merges no pull request and moves no base.
    It refuses the call without a check of its caller (`authorization_missing`), and runs that check once the token is there, right before the send (`provider.CHECKED`).
    Amended on 2027-01-02 (#5748): `merge.check` (coordinator), metadata at read, contents and workflows at write, builds the merge result of finished pull requests for the light checks (ADR-1660 section 4, "The merge result is checked").
    It needs `workflows` because a member may change a workflow file.
    The client deletes and creates the one branch `merge-check/<base>` and merges commits into it (`agent_hub.dfx_app.merge_check`); every other branch and every other body is refused, and none is moved by force.
  - `approval.check` (approval): checks at write with contents, pull requests and statuses at read.
- `pull.lifecycle` holds contents at write because GitHub refuses `markPullRequestReadyForReview` and `convertPullRequestToDraft` to an installation token without it; its client sends no REST write at all and no mutation but these two.
- No operation asks for an organization permission, administration, members, secrets, variables, environments or hooks.
  Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) proposes, as its open decision O-3 for the owner, read permissions for the events an App can get and the organization permission "Webhooks" for the list and the redelivery of an organization webhook; nothing changes here before that decision.
  Amended on 2026-12-23: decision O-3 of ADR-2032 is yes, so this sentence no longer holds for the permissions of that plan's section 7: Members and Administration at read for the organization's events, and "Webhooks" at write for the list and the redelivery of an organization webhook, which the hub's own executor sends.
  No operation of the catalogue asks for them yet; one that uses "Webhooks" for the access to an organization webhook needs the exception from E-62 and KM-36, which stays open until [KONZEPT E-62](../KONZEPT.md#e-62) names it, and is not built before then.
  "Webhooks" at write is the credential of the exception from E-62 and KM-36, which stays open until [KONZEPT E-62](../KONZEPT.md#e-62) names it; it is not set before then.
- Only the role `approval` writes checks that decide something; the role `coordinator` writes, with `run.display` alone, check runs that only show something and can carry no name of a verdict (ADR-3794).
  Amended on 2026-12-30 (ADR-4550): with `ci.checks` the role `coordinator` also writes the results of the hub's own CI controller, which the merge counts, under the names that controller reports and no other.
  No other role posts a commit status named `agent/approval`, so no writer forges an approval (`approval_forgery`).
- Every write path and every GraphQL mutation of a client is fixed per operation (`WRITES`, `MUTATIONS`): no path under `git/refs`, no contents write and no `updateRef`, `createCommitOnBranch` or `mergePullRequest` is among them.
  Amended on 2027-01-02 (#5748): `merge.check` is an exception too, for the hub's branch `merge-check/<base>` alone.
  The first exception is `measuring.results`, whose bodies are fixed as well (`agent_hub.dfx_app.results`): a tree with the two lists of the repository, a commit without an author, and the one branch `measuring/results`, never by force; every ID in them is one GitHub gave the same client.
  Amended on 2026-12-31 (#4596): to finish what an earlier client began without a read of GitHub ([KONZEPT E-93](../KONZEPT.md#e-93)), a client may also name the commit and the pull request the hub kept of it.
  It moves the branch only to this commit, changes the text only of this pull request and only after GitHub answered that the branch is at the commit, and sends nothing else for them.
  Amended on 2026-12-31 (#4631): the caller's word is not enough for that.
  The provider looks both up in the hub's own record of the pending run, for the organization and the repository of the client (`agent_hub.dfx_app.pending`), and refuses every other pair and every client without that record (`recovery_refused`).
  The pull request must be open there and go from `measuring/results` into `develop`.
  Amended on 2026-12-31 (#4680): `pull.base` is the second one that writes a branch: GitHub merges the base into the head of one pull request, only while that head is the one the hub judged; no content and no ref is named in it.
  A commit gets into that record only when the client that keeps it made it of the two lists and GitHub verified it (`ScopedClient.record`), so a commit that is finished later is verified and holds nothing else.
  Amended on 2026-12-31 (#4652): that look authorizes the two writes once each, the branch and then the text.
  The provider asks the record again before each of them, and a refusal, a failure, any other write of the client or the finished text ends the authorization.
  It asks for the repository of the token's key and refuses a client that names another one by then, and the record names no refresh of a run that ended 72 hours ago or more.
  Amended on 2026-12-31 (#4689): when a client begins to finish a refresh, refused or not, it loses every ID GitHub gave it before, the commit it made among them.
  So afterwards the same client can neither move the branch nor write a text, until it reads anew.
  The two come back apart (corrected on 2026-12-31, #4828): the text needs one new read of the list of the open pull requests, which names the open pull request of the branch again, and no new commit; the read of that single pull request gives nothing back.
  The branch needs the heads read anew, a new tree and a new commit that GitHub verified, so a commit from before the recovery never reaches it.
  Amended on 2027-01-01 (#4828): when GitHub answers one of the two writes with `401`, the provider asks the record once more after it has the new token, and repeats the write only when the refresh is still pending.
  Amended on 2027-01-02 (#5483): the provider asks the record right before each send of the two writes, the first and the repeated one, always after it has the token for that send.
  For every operation the key of the token alone says which repository a client reaches, on each request and when the token is renewed; the name a client carries decides nothing.

### 4. Protected ref updates

- A merge is the only ref update of the hub on a branch of people, next to the branch of the measuring runs (section 3), and is decided by the merge executor of ADR-1660, whose assessment of ADR-1688 passed exactly its repository, pull request and pinned head.
- A client of the provider sends a merge only with an `Authorization` of exactly that repository, pull request and head: `PUT /repos/{repo}/pulls/{number}/merge` only for that number and with `sha` that head, and the queue's `enqueuePullRequest` and `dequeuePullRequest` only for that pull request's node ID, the enqueue only with that head as `expectedHeadOid`.
- The merge executor's writer of #1682 takes no client but a token of exactly one of the writer's three scopes (`agent_hub.dfx_app.tokens.HubTokens.token`, its `TokenSource`); every other scope is refused (`scope_refused`), and no other role is offered a token.
- The writer asks for the organization of the request (`TokenSource.token(repo, permissions, org=...)`, the merge request's `org_id`, `merging.policy.Pinned.org`); a request of another organization than the one whose installation the provider holds gets no token (`cross_tenant`) before any request, so no token of one organization ever writes for another.
- The executor claims only what the writer can write now, read from memory (`TokenSource.ready`, `TokenSource.organizations`, `AppWriter.available`, `AppWriter.organizations`): before the provider is verified nothing, afterwards only requests of its organization (`executor._BASES` filters the bases by it).
  A request of another organization, or of this one while the provider is not ready, is neither claimed, put back nor audited and takes no place of a ready one; the queue resumes on the background verification without a restart.
  Not held by the provider are the two steps no write reaches, which ADR-1660 section 4 runs in every pass: a lapsed lease goes back to the queue (`executor._EXPIRED`), and a request that waits for the hub's facts after a refusal that may hide a merge is settled by those facts alone (`executor._WAITING_BASES`, `_settle_waiting`).
  Which repositories a merge may target at all stays the merge path's own scope of #1783 (the organization's kept, listed and coordinated repositories); the provider adds no second list.
- That writer binds each ref update itself: the merge carries the pinned head as `sha` and the enqueue as `expectedHeadOid`, so GitHub merges nothing but the assessed head, and its tests in #1682 pin that.
- GitHub applies every ruleset of the base to the merge, `agent/approval` from App 6080269 included, as it does to a person's merge.

### 5. Keys: one key for the production hub, never copied

- The production hub signs with a private key generated for that hub alone on the App's settings page; GitHub keeps several active keys per App, each revocable on its own.
- No existing key is copied, exported or repurposed: not the company record's key (ADR-871 section 1, sealed to its devices), not the copy of the CI controller on its pool devices, not the reader App's key and not a device's key.
- The key reaches the hub only from the per-device secrets socket (`AGENT_HUB_DFX_APP_KEY_SOCKET`, `agent_hub.dfx_app.socket_key`), into process memory only; the start refuses `AGENT_HUB_DFX_APP_KEY` in the environment, so no plaintext copy and no fallback exist.
- The hub refuses to start with the reader App's settings (`AGENT_HUB_GITHUB_APP_*`) next to `AGENT_HUB_DFX_APP_KEY_SOCKET` (no parallel credentials, `agent_hub.dfx_app.credentials`), so the reader's key is never configured beside the socket; the job's build still refuses a key equal to the reader's key (`key_reused`) as a second guard, which a started hub never reaches.
- A key reaches the production hub only through the existing attested per-device age and YubiKey process, sealed to that host; it never enters a repository, a log, a prompt, a chat, a patch or a deployment example.
- The hub's log names a key only by its fingerprint (`SHA256:...`, as the App's page shows it), recorded with the host it was made for.
- No raw token reaches a client of the provider (a `ScopedClient` has no attribute, repr or error with a token); the merge executor's writer alone takes a token of its scope (section 4), and no token reaches a device, a session, a work VM or the Agent API.
- There is no fallback to a personal token or a second App: a mint answer that is no installation token (`ghs_`) is refused (`token_refused`).

### 6. One quota, retries and the request path

- Every token of the installation shares one rate limit at GitHub, so the provider keeps one rate guard (the rule of ADR-1137 section 3) for every mint and for every request of its clients.
- The merge executor's writer sends its requests with its own client and its token of exactly its scope (section 4), so the guard holds and observes only the mints of its tokens; the writer handles GitHub's rate limit itself (`rate_limited` as unclear, never repeated blindly, ADR-1660 section 4).
- A rate-limit answer holds every operation until the time GitHub names, and the provider shows it (`quota`).
- The provider retries nothing but a request GitHub answers with 401; the merge executor still never repeats an unclear write (ADR-1660 section 4).
- A 401 drops only the token of its key.
  GitHub did nothing of that request, so the provider mints a new token and sends the same request once more, as the merge executor's writer does; a second 401 is the answer.
  A request with a check right before its send (`pull.base`, #4680) is not sent again: one check allows one send, and its caller orders it anew.
- The provider is used by the hub's jobs only: no Agent API route imports it (`tests/platform/hub/dfx_app/test_config.py`), so no request and no SQL statement waits for GitHub (ADR-1191, rule E-87).
- Its state is kept in memory and read without a statement.

### 7. Migration contract and retirement after verified parity

Each consumer moves in its own pull request, behind its existing switch, and keeps its old path until parity is verified on that path:

- The merge writer of #1682 (`agent_hub.merging.github_writer.AppWriter`, already on `develop`) takes its tokens from `context.github_tokens`, which this decision supplies (`HubTokens`, section 4) with the contract's own `merging.policy.TokenUnavailable`; no separate merge App is configured anywhere.
- `agent_hub.prflow.live.GitHubWriter` takes its calls from the role `coordinator`: `status` through `status.hub`, `ready` and `draft_hold` through `pull.lifecycle`, `ci_cancel`, `ci_rerun` and `ci_approve` through `actions.runs`, `ci_dispatch` and `ci_recover` through `actions.dispatch`.
  Since #2801 `agent_hub.prflow.full_writer` does so, registered by the hub's start while `hub_pr_live` is on; the path `actions/runs/<id>/approve` needs no permission `actions.runs` did not hold.
- The approval gate of P10 writes `agent/approval` through the role `approval` when it moves into the hub process (ADR-1316 D-3).
- The coordination part of the CI controller (P11a) moves to the hub and uses the role `coordinator`; its key copy on pool devices is then retired by the operator (ADR-538, rule E-62), never moved.
- The reader of ADR-1137 moves to the role `reader` (#1765) and keeps its separate read-only App until then, on the production hub only.
- The company record of ADR-681 and ADR-871, which acts for sessions through the central executor, is unchanged by this decision; its consumers (session operations, the approval gate on older runners, image builds) keep their path until their own work packages move them.
- Open under the owner's rule of section 0: the company record of the central executor and the CI controller's key copy are outside the hub's boundary; whether a DEV or STG environment reaches DFX repositories through them is to be checked and closed in their own work packages, and this decision does not widen them.
- Parity is proven with synthetic fixtures in the tests and, live, on the production hub only (section 9); nothing is verified with real DFX access on DEV or STG, nothing is uninstalled, and no installation, repository permission or member permission on GitHub changes.

### 8. Rollout and rollback on the production hub

- The only consuming host of this decision is the production hub; DEV, STG and local hubs receive no key and no setting of it (section 0).
- Before the production hub gets a key, the operator verifies its enrollment and delivery metadata in the attested per-device process (its recipient, its YubiKey identity and the last delivery), and support is declared only after that check.
- In this order:
  1. An owner of the organization generates one new key of App 6080269 for the production hub and records its fingerprint with that host.
  2. The owner delivers it sealed to that host alone through the attested process and deletes the downloaded file.
  3. The hub's start then names App 6080269 and that fingerprint in the line `dfx_app.verify ok`.
- The pool devices of the CI controller and the devices of the company record get no new key from this decision; their keys are retired with P11a and D-538-1, never copied to the hub.
- Rollback without a GitHub change: removing the settings stops the provider at the next start, and every user is fail-closed again; revoking only the hub's key on the App's page stops the hub at once without touching another host's key or the installation.
- The merge freeze of ADR-1660 and the switches `merge_executor` and `hub_pr_live` stay the faster stops of the merge and of the coordination writes.

### 9. Verification

- Inert tests (`tests/platform/hub/dfx_app/`, full branch coverage of `agent_hub.dfx_app`) cover:
  - real credentials left unread on DEV, STG, local, unknown and near-miss origins, for every setting alone, also a malformed one, without a request, while the hub starts with the same features as without them;
  - the organization's binding on the real database (`tests/platform/hub/github/test_dfx_app_binding.py`): none, without the App, without a chosen installation, the admin's choice, another App, a second organization, two records with different choices, a private organization, a personal record, a new App on the record, clearing, the record's removal, and every refusal of the route;
  - a wrong, missing, removed or ambiguous choice and a restart with a switched setting refused before any request, and the writer path end to end: the intended repository, App 6080269's token of the chosen installation and no token for another organization;
  - the identity binding cold, warm and stale, with every mismatch and the pinned account, also for a client made before the refusal;
  - the same code for two organizations with different installations, selections and permissions, and every cross-organization refusal;
  - the scope, the exact least-privilege mint and token isolation per role, tenant, repository and permission set;
  - the refusal of widened answers, other token kinds and missing permissions, and every failed identity read and mint;
  - approval forgery, protected merges and the queue's mutations bound to the authorized pull request, the mutation table, the shared quota and a 401;
  - the merge writer's tokens of exactly its scopes;
  - no secret in any output, and every operation on every repository of the double's selection.
- Live evidence, on the production hub only and before a consumer's old path is removed: the organization's company record with App 6080269 and the line `dfx_app.verify ok app_id=6080269` with the hub's fingerprint.
  Then one mint per operation answered with exactly its permissions and repository, a refused mint for a repository the organization did not select, and the reader's rows of `hub.core_repo` read through the one App.

## Consequences

- ADR-1316 D-1 is decided: the production hub writes with the one App "DFX Agent", not with a second App, with its own key of that App on the hub, which is no runner device (rule E-62 is not touched).
- ADR-1660 section 7's separate merge App is superseded: no hub configures a separate merge App, and the merge writer of #1682 takes its tokens from `context.github_tokens`.
- ADR-1137 section 2 keeps its separate App until the reader's move (#1765), and only on the production hub: DEV and STG hold no reader App either (section 0).
- A DEV or STG hub that still carries `AGENT_HUB_GITHUB_APP_*` starts with every feature once this change is deployed there, names those settings once and leaves them unread; its reader shows `not_configured` until it gets isolated synthetic fixtures, and the operator removes the settings at the next change of that host.
- Before the provider acts on the production hub, an admin of the organization stores App 6080269 in the organization's company record (ADR-681), if it is not there already, and chooses its installation and account there (`PUT /v1/github-identities/{id}/installation`).
  This is the organization's decision, not an operator's setting, and until it exists the provider stays fail-closed (`installation_unbound`).
- The runbook [hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md) carries the owner's steps on GitHub; this ADR carries the hub's side.
- Operator steps that remain: the key of the production hub and its delivery (section 8), the verification of its enrollment and delivery metadata, and the live evidence of section 9.
