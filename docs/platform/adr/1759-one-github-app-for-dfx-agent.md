# ADR-1759: One GitHub App for DFX Agent, held on the hub by one shared credential provider

Status: Accepted (2026-12-19, the owner's decision that one existing GitHub App, "DFX Agent" 6080269, serves every DFX GitHub function of the Agent).
Decides [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) D-1 against its recommendation of a second App held only by the hub.
Supersedes the separate merge App of [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7 and, once parity is verified (section 7), the separate read-only App of [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 2.
It weakens no condition of [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md), [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) or [ADR-1276](1276-auto-merge-only-for-changes-that-alter-nothing-in-production.md).
Nor of [ADR-1433](1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) and [ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md), and ADR-1316 D-7 stays as it is.

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-62](../KONZEPT.md#e-62), [E-83](../KONZEPT.md#e-83), [E-50](../KONZEPT.md#e-50), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Every DFX GitHub operation of the hub - the merge writer, the coordination writes of ADR-1661, the approval check and, after verified parity, the reader - acts as the one existing App "DFX Agent" (6080269) through one provider on the hub.
  The provider binds the hub's own key to that App and to its installation on DFXswiss, limits every token to one core repository and to exactly the permissions of one operation, and hands out clients that never reveal a token.
  No other App is created or required, no installation, permission, ruleset or role on GitHub changes, and no key is copied, exported or repurposed.

(Numbered after its pull request, `adr/README.md`.)

## Context

- ADR-1316 D-1 left open how the hub writes to GitHub and recommended a second App held only by the hub.
- ADR-1660 section 7 and pull request #1682 built the merge writer on such a separate merge App (`AGENT_HUB_MERGE_APP_*`), and `agent_hub.prflow.live` waits for that credential.
- ADR-1137 gave the hub a separate read-only App for its reader.
- The App "DFX Agent" (6080269, slug `dfx-agent`, owner DFXswiss) already exists, is installed on the organization and already is the source GitHub's rulesets require for `agent/approval` (ADR-871 section 1).
- Its public record names the repository permissions actions, checks, contents, issues, pull requests, statuses and workflows at write, and metadata at read (checked by #1752 on 2026-12-19).
- The owner decided on 2026-12-19 that this one App serves the Agent; no other App is created or required for DFX CI, coordination or merge.

## Decision

### 1. The one App, named in one versioned file

- `src/agent_hub/dfx_app/dfx_app.json` names the App (ID 6080269, slug `dfx-agent`, owner DFXswiss), the account its installation must belong to (DFXswiss), the name of the approval check (`agent/approval`) and every operation the hub may mint a token for.
- No setting of the environment names or widens any of it.
- The environment holds only the installation's ID (`AGENT_HUB_DFX_APP_INSTALLATION_ID`) and the hub's own private key of the App (`AGENT_HUB_DFX_APP_KEY`), both or neither, and only together with `AGENT_HUB_CORE_REPOS_ORG`.
- `agent_hub.dfx_app.identity.load` refuses a file out of form and every breach of section 3.

### 2. One shared credential provider, only on the hub

- `agent_hub.dfx_app.provider.DfxAppProvider` is the only holder and user of the hub's key of the App; nothing on a device, in a session or in a work VM holds it.
- The job `dfx_app.verify` builds the provider at its first pass and verifies the identity every 300 seconds in the background.
- The verification reads `GET /app` with the App JWT and requires exactly the App of the file, then `GET /app/installations/{id}` and requires that App's installation on the DFX organization, not suspended.
- A verification older than 600 seconds is renewed before the next token; any mismatch drops every kept token and refuses every operation until a verification passes again.
- Each component of the hub takes the view of its own role only (`reader`, `writer`, `coordinator`, `approval`), so a writer never reaches the approval role's operations.
- Without the settings there is no provider, and every user stays fail-closed with `not_configured`.

### 3. Least privilege per operation and repository

- A token is minted per use with `repositories: [<one core repository>]` and exactly the permissions of one operation; GitHub's answer must echo exactly those permissions, the selection `selected` and that repository.
- The scope is the eight core repositories of `core_repos.json` with the aliases of `AGENT_HUB_CORE_REPO_ALIASES`, although the installation covers more repositories of the organization.
- A permission the installation does not grant at the operation's level is refused (`permission_missing`), never silently narrowed.
- The operations are:
  - `pulls.read` (reader): metadata, contents, pull requests, checks, statuses and actions at read, GraphQL queries without mutations.
  - `merge` and `merge.workflows` (writer, protected): contents and pull requests at write, and workflows at write only for a merge that changes `.github/workflows/`.
  - `status.hub`, `actions.dispatch`, `actions.runs`, `pull.comment` and `pull.lifecycle` (coordinator): exactly the writes of ADR-1661 - the status `agent/hub`, the dispatch of light workflows, cancel and re-run, a comment, and ready or draft.
  - `approval.check` (approval): checks at write with contents, pull requests and statuses at read.
- No operation asks for an organization permission, administration, members, secrets, variables, environments or hooks.
- Only the role `approval` writes checks, and no other role posts a commit status named `agent/approval`, so no writer forges an approval (`approval_forgery`).
- Every write path and every GraphQL mutation is fixed per operation (`WRITES`, `MUTATIONS`): no path under `git/refs`, no contents write and no `updateRef`, `createCommitOnBranch` or `mergePullRequest` is among them.

### 4. Protected ref updates need their own authorization

- A merge is the only ref update of the hub, and it needs an `Authorization` of exactly its repository, pull request and pinned head: the merge executor's request of ADR-1660, which the executor's assessment of ADR-1688 passed.
- The client sends `PUT /repos/{repo}/pulls/{number}/merge` only for that number and with `sha` that head, and the queue's `enqueuePullRequest` only with that head as `expectedHeadOid`.
- GitHub applies every ruleset of the base to the merge, `agent/approval` from App 6080269 included, as it does to a person's merge.

### 5. Keys: one key per host, never copied

- The hub signs with a private key generated for the hub alone on the App's settings page; GitHub keeps several active keys per App, each revocable on its own.
- No existing key is copied, exported or repurposed: not the company record's key (ADR-871 section 1, sealed to its devices), not the copy of the CI controller on its pool devices, not the reader App's key and not a device's key.
- The hub refuses to start with `AGENT_HUB_DFX_APP_KEY` equal to the reader's key (`AGENT_HUB_GITHUB_APP_KEY`).
- A key reaches its host only through the existing attested per-device age and YubiKey process, sealed to that host; it never enters a repository, a log, a prompt, a chat, a patch or a deployment example.
- The hub's log names a key only by its fingerprint (`SHA256:...`, as the App's page shows it), recorded with the host it was made for.
- No raw token leaves the provider: a caller holds a `ScopedClient`, which has no attribute, repr or error with a token, and no token reaches a device, a session, a work VM or the Agent API.
- There is no fallback to a personal token or a second App: a mint answer that is no installation token (`ghs_`) is refused (`token_refused`).

### 6. One quota, retries and the request path

- Every token of the installation shares one rate limit at GitHub, so the provider keeps one rate guard (the rule of ADR-1137 section 3) for every mint and request.
- A rate-limit answer holds every operation until the time GitHub names, and the provider shows it (`quota`).
- The provider retries nothing; the merge executor still never repeats an unclear write (ADR-1660 section 4), and a 401 drops only the token of its key.
- The provider is used by the hub's jobs only: no Agent API route imports it (`tests/platform/hub/dfx_app/test_config.py`), so no request and no SQL statement waits for GitHub (ADR-1191, rule E-87).
- Its state is kept in memory and read without a statement.

### 7. Migration contract and retirement after verified parity

Each consumer moves in its own pull request, behind its existing switch, and keeps its old path until parity is verified on that path:

- The merge writer of #1682 (`agent_hub.merging.github_writer.AppWriter`) takes its client from the role `writer` with the executor's `Authorization` instead of `AGENT_HUB_MERGE_APP_*`; the adaptation belongs to the task that owns #1682, and no separate merge App is configured anywhere.
- `agent_hub.prflow.live.GitHubWriter` takes its calls from the role `coordinator`: `status` through `status.hub`, `ready` and `draft_hold` through `pull.lifecycle`, `ci_cancel` and `ci_rerun` through `actions.runs`, `ci_dispatch` and `ci_recover` through `actions.dispatch`.
- The approval gate of P10 writes `agent/approval` through the role `approval` when it moves into the hub process (ADR-1316 D-3).
- The coordination part of the CI controller (P11a) moves to the hub and uses the role `coordinator`; its key copy on pool devices is then retired by the operator (ADR-538, rule E-62), never moved.
- The reader of ADR-1137 moves to the role `reader` once a shadow comparison of both readers shows the same state for the eight core repositories; until then it keeps its separate read-only App.
- The company record of ADR-681 and ADR-871, which acts for sessions through the central executor, is unchanged by this decision; its consumers (session operations, the approval gate on older runners, image builds) keep their path until their own work packages move them.
- Each old path is removed only after parity on it is verified on DEV and STG with the evidence of section 9; nothing is uninstalled, and no installation, repository permission or member permission on GitHub changes.

### 8. Rollout and rollback per consuming host

- The only new consuming host of this decision is the hub of each environment (DEV, STG, production).
- Before a hub gets a key, the operator verifies its enrollment and delivery metadata in the attested per-device process (its recipient, its YubiKey identity and the last delivery), and the support of that host is declared only after that check.
- Per host, in this order:
  1. An owner of the organization generates one new key of App 6080269 for that hub and records its fingerprint with the host.
  2. The owner delivers it sealed to that host alone through the attested process and deletes the downloaded file.
  3. The hub's start then names App 6080269 and that fingerprint in the line `dfx_app.verify ok`.
- The pool devices of the CI controller and the devices of the company record get no new key from this decision; their keys are retired with P11a and D-538-1, never copied to the hub.
- Rollback without a GitHub change: removing the two settings stops the provider at the next start, and every user is fail-closed again; revoking only the hub's key on the App's page stops the hub at once without touching another host's key or the installation.
- The merge freeze of ADR-1660 and the switches `merge_executor` and `hub_pr_live` stay the faster stops of the merge and of the coordination writes.

### 9. Verification

- Inert tests (`tests/platform/hub/dfx_app/`) cover:
  - the identity binding cold, warm and stale, with every mismatch;
  - the scope, the exact least-privilege mint and token isolation per role, tenant, repository and permission set;
  - the refusal of widened answers, other token kinds and missing permissions;
  - approval forgery, protected merges, the mutation table, the shared quota and a 401;
  - no secret in any output, and every operation on every one of the eight core repositories.
- Live evidence, before a consumer's old path is removed: the line `dfx_app.verify ok app_id=6080269` with the hub's fingerprint on DEV and STG, one mint per operation answered with exactly its permissions and repository, a refused mint for a repository outside the scope, and for the reader its shadow comparison (section 7).

## Consequences

- ADR-1316 D-1 is decided: the hub writes with the one App "DFX Agent", not with a second App, as a further exception to rule E-62 only for the hub's own key of that App.
- ADR-1660 section 7 and the merge App of #1682 are superseded: `AGENT_HUB_MERGE_APP_*` is not configured on any hub.
- ADR-1137 section 2 keeps its separate App until the reader's parity is verified (section 7), then the reader uses the role `reader`.
- The runbook [hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md) carries the owner's steps on GitHub; this ADR carries the hub's side.
- Operator steps that remain: the key per hub and its delivery (section 8), the verification of each hub's enrollment and delivery metadata, and the live evidence of section 9.
