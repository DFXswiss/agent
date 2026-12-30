# Hub-only merges: what GitHub keeps and which App the hub uses

Status: the owner decided on 2026-12-18 that no GitHub role, ACL, ruleset or setting changes for hub-only merges.
GitHub stays as it is, and hub-only merging depends on nothing that would change it.
The Triage migration, the update-only rulesets, the bypass clean-up and the outage team of the earlier draft of this runbook are not carried out and are no precondition of the hub's merges.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and the private API repository.
The internal repository stays outside hub-only merges: it works with direct pushes to `main` and has no CI (the orchestrator's decision of 2026-12-18 within the owner's order of that day, recorded here).
That exclusion is the organization's decision, held by its configuration and its admins: nobody sets a merge grant for it, no merge order names it, and no admin asks the hub to merge there, so the hub merges nothing there.
Since 2026-12-29 an admin needs no grant for a base that is no release branch (ADR-1660, amendment of that day), so for an admin's own request this is a rule and no lock.
The organization's own kept and coordinated scope decides what the hub may merge (ADR-1660 section 1), never a list in the code: the owner's clarification of 2026-12-19 removes a hardcoded repository list as the authorization decision and keeps the fail-closed protections until the isolation is verified.
The fail-closed refusal stays, enforced by that scope: a repository the hub does not keep for the requesting organization, listed and coordinated, and an unknown one are refused at the request, at `enqueue_automatic`, at the hand-over and by the executor's revalidation before every write.
Today that scope is the reader's inventory for the one organization, the same repositories as before; the tables of ADR-1660 grant nothing by themselves.
This public text names the private repositories only by their role.
It builds on [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (D-1, the hub's write credential) and [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work).
It also builds on [ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) (the merge executor) and [ADR-1688](../adr/1688-the-merge-executor-decides-with-the-merge-assessment.md) (the release gate as a fact of the hub).
It changes none of their decisions, except where the owner's decision of 2026-12-19 settles ADR-1316 D-1 and drops the separate merge App of ADR-1660 section 7; those ADRs carry a dated note of it (section "Coordination").
ADR-1658 and ADR-1661 also carry a dated note that people keep their GitHub roles.

## The read-only inventory

`scripts/github_enforcement_inventory.py` reads and never writes: its client has one method, `get`, and sends `GET` only.
It stays a tool to see GitHub's state, never a gate of the hub's merges.

- `inventory --out <file>` reads the organization and the public repositories into one JSON snapshot, anonymously or with `GITHUB_TOKEN`; each `--repo` adds a repository, `--no-staging` and `--main-only` name its branches.
- `findings <file> [--ruleset-export <dir>] [--hub-app-id 6080269]` lists every gap to the earlier target, one line per gap; since nothing on GitHub changes, its findings are information, not work, and none asks for a change on GitHub.
- `scan <dir>` is a heuristic over the workflow files of local clones: it names workflows that look like they push a ref, merge, approve or run on `pull_request_target`.

A read GitHub refuses (401, 403 or 404) is recorded as `unreadable`, never as "none", and a list longer than ten pages is unreadable as well.

## Why the hub merges without a change on GitHub

- A merge is one call of the Agent's GitHub App (`PUT /repos/{repo}/pulls/{number}/merge` with the pinned head as the expected head SHA); GitHub applies every ruleset of the base to it as it does to a person's merge.
- Where the rulesets of a base require a pull request and no approval (`develop` of most repositories), an App with Contents and Pull requests write merges there without any bypass.
- `packages` has no active ruleset on `develop`, so GitHub holds nothing there.
  Its ruleset of `staging` forbids deletion and force-push and requires a pull request without an approval, a merge commit and the status `release source branch`; its ruleset of `main` forbids only deletion and force-push (both belong to its release process, ADR-1065 section 12, not to hub-only merges).
  So a release into its `main` is held only by the person's release grant and the hub's assessment, which waits for the status `release gate`.
- Where the rulesets require an approving review (`develop` of `front-api`, and `staging` and `main` of every other repository that has them), GitHub counts it only from an account with write access, so the hub's merge waits for that person's approval, exactly as a person's merge does today.
- `main` stays a person's merge (`merge: human` in `src/agent_runner/github/approval-policy.json`), and the hub merges into `staging` or `main` only on a person's request under a release grant (ADR-1660), never on its own paths.
- Beside the hub's merges, a person merges on agent.dfx.swiss through their own GitHub account ([ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md)): GitHub applies to it the rulesets and the bypass of that account, and no merge grant is asked.
- No ruleset of `develop` or `staging` of DFXswiss/agent requires a check or a merge queue: GitHub never holds the owner's merge by hand (the owner's correction of 2026-12-27, [ADR-1921](../adr/1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)).
  The hub judges the light checks itself before its own merges.
  Should such a ruleset exist without a bypass for the owner, a person switches it off.
- The App gets no bypass, since it needs none; whether a ruleset with a bypass for the owner is wanted is open for the owner.

## Release requirements that stay

- A release pull request is opened by the release automation and merged with a merge commit: `develop` -> `staging` and `staging` -> `main` where a repository has `staging`, `develop` -> `main` in `docs`.
- The release gate of [ADR-1065](../adr/1065-a38-test-and-review-protocol.md) (fresh results of the heavy tests at the newest `staging` head, the release review and the Cloudflare security review) exists for `main` of `agent`, `app` and `wallet-api`;
  the gate of `wallet-api` also reads the rows of the app's full-stack E2E in the app's result file and asks for no run of it; `docs` has none (ADR-1065 section 4).
  `packages` has one as well (ADR-1065 section 12), without an item for heavy tests.
- The organization's setting "When the hub merges" names the gate for `main` of `agent`, `app`, `wallet-api` and `packages`, and the hub's merge executor waits for it ([ADR-1688](../adr/1688-the-merge-executor-decides-with-the-merge-assessment.md)).
  For `main` of `agent` an administrator of the organization may approve the release past a gate that failed, is missing or still runs ([ADR-1821](../adr/1821-one-step-production-release-of-dfxswiss-agent.md) section 12).
  A person whom GitHub lets merge there may do it past any open condition (section 16 of that ADR).
  GitHub's `main` rulesets do not require the status `release gate`, and nobody has them require it without a bypass for the owner (ADR-1921, amendment of 2026-12-27).
- In `front-api` and the private API repository the items of ADR-1065 section 4 hold before the `staging` -> `main` merge as well; with no gate there that the hub waits for, the person who asks the hub for that merge under a release grant checks them on the head, as ADR-1065 section 4 says.
- agent.dfx.swiss production is released only after one valid approval of the release commit from an allowlisted key ([ADR-758 correction](../adr/758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key)); a merge into `main` is not the release.
- The release without SSH, one approval on agent.dfx.swiss and the device's gate, is not yet switched on on the device ([production-release-without-ssh.md](production-release-without-ssh.md)); until then an operator runs the release steps by hand once the approval of that commit exists ([platform-release.md](platform-release.md)).
- The other repositories of the mandate have no such key gate.
- No further approval, key gate or check is added by hub-only merging.

## One GitHub App for every Agent function (D-1)

The owner decided on 2026-12-19 that every GitHub function of the Agent runs under one existing GitHub App: no new App, no new installation, no copy of a key, and no change of an installation or a permission.
That App is "DFX Agent", ID 6080269, slug `dfx-agent`, owned by the organization DFXswiss ([ADR-871](../adr/871-agent-dfx-swiss-the-only-approval-authority.md) section 1).
Its public App record (`GET /apps/dfx-agent`) already grants the repository permissions every write of hub-only merging needs: Contents, Pull requests, Actions, Commit statuses, Checks, Workflows and Issues "Read and write", Metadata "Read-only".
So no permission is added for the hub's merges or for the pull request writes of [ADR-1661](../adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) (cancelling, re-running and dispatching runs, Ready and the draft hold, the status `agent/hub`).

Least privilege stays per operation, not per App.
Today `agent_runner.github.app.WANTED` narrows the token of each operation type of the platform to the permissions of its endpoints ([ADR-681](../adr/681-github-app-company-identity.md) section 2); the CI controller's token is the exception ADR-871 section 1 names, not narrowed.
There a merge asks for Contents write and Pull requests read (`github.merge`), a re-run or a dispatch for Actions write, and a read for read permissions only.
The hub's merge writer of #1682 asks the shared credential provider for a token of exactly one repository and one set per call: Contents and Pull requests write with Metadata read for a merge and the merge queue's enqueue and dequeue, Metadata and Pull requests read for its reads, never an installation-wide token.
The other writers get their sets with the shared credential provider: Commit statuses write for the status `agent/hub`, Checks write for the check runs that only show a run or the light checks ([ADR-3794](../adr/3794-a-run-that-is-running-shows-as-running.md)), Pull requests and Contents write for Ready and the draft hold, and Actions write for a cancel, a re-run or a dispatch.

### Production only

The owner's rule of 2026-12-19: DEV and STG are development environments and have no real access to DFX repositories.
No hub, runner, executor, VM or job of DEV or STG reads, syncs, fetches, clones, builds, checks, approves or writes a DFX repository, not even read-only, because none of them is given a DFX connection, installation or credential.
The App "DFX Agent" (6080269) and every other real DFX credential exist only in production; DEV and STG never receive one of its keys, a token minted from it, an installation of it or any other real DFX credential, and nothing is shared across environments.
DEV and STG test against isolated synthetic fixtures only.
The rule restricts real access and real credentials, not features (the owner's correction of 2026-12-19): every feature that is on in DEV or STG stays on there and runs its behavior against those fixtures.
The approval gate is the one open point: the addendum of 2026-12-19 of ADR-871 (#1781) decides where the gate runs, and that it limits the gate's environments stands against this correction and is open for the owner (section "Coordination").
A fixture must make real access impossible also under a wrong configuration: no real DFX repository, DFX data or DFX credential, and no GitHub call on a DFX repository, can be reached from an organization of DEV or STG.

How the isolation is achieved (the owner's clarification of 2026-12-19):

- Access to a repository is a decision of the organization, never of repository code: the trusted hub grants it from the organization's own GitHub connection or installation and its authorized repository scope, within the workgroup's restrictions and the user's permissions.
- DEV and STG are isolated by their own organization configuration and identities: no organization of DEV or STG holds a DFX installation, connection or credential, and their test organizations reach only authorized synthetic fixtures.
- No hardcoded list of DFX repositories, no tenant or organization name and no host or environment test in code is an authorization decision; lists of core repositories such as `core_repos.json` grant nothing, a check that refuses what is not authorized is only one of the fail-closed checks below, and the read-only inventory tool above is no gate.
- The owner list `REAL_OWNERS` of `agent_runner.github.approval_policy` (ADR-871, addendum of 2026-12-19) refuses a policy by owner name and environment; it is such a fail-closed check, and whether it stands against this clarification is open for the owner.
- No other organization is denied as a whole by this rule, and the existing fail-closed checks stay until the isolation is verified: the hub's merges keep refusing every repository outside the requesting organization's kept and coordinated scope (above), which took over the refusal of the removed list.

So "the hub" below is always the production hub, and every step of this runbook that names the App or a real repository is a step of production.

### One key per host

From the hub on, every new key of the App is made for one production host: only the production hub holds and uses its key for the hub's path.
The key of the company record and the CI controller's copy on its pool devices stay shared as ADR-871 section 1 describes until their own follow-up rotates the key and moves the copy.
A GitHub App can hold several active private keys, each generated on the App's settings page and revoked there on its own, so a host gets a new key instead of a copy of another host's key.

- No existing key is copied, exported or repurposed: neither the key of the organization's company record (ADR-871 section 1), nor the copy the CI controller keeps on its pool devices, nor the key of the hub's read-only reader App of [ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md), nor any other key bound to a device.
- A new key reaches its host only through the existing attested per-device age/YubiKey process, sealed to that host alone; it is never written to a repository, a log, a prompt, a chat, a patch or a deployment example, and the downloaded file is deleted after sealing.
- Each key's fingerprint, shown on the App's settings page, is recorded with the host it was made for, so a key is revoked on its own when its host is retired or suspected, without stopping the other hosts.
- The names of the hub's configuration for this key and the provider that reads it belong to the shared credential provider of the single-App work, a task of agent.dfx.swiss on the hub's one GitHub App; this runbook names none of its own.

### Steps, in this order

Preconditions, checked before step 1: the shared credential provider of the single-App work has reached the release, the hub's merge writer of #1682 uses it instead of a separate merge App, and the enrollment and delivery metadata of the production hub for the per-device process is verified.

1. An owner of the organization generates one new private key of App 6080269 on the App's settings page, for the production hub only, and records its fingerprint with that host.
2. The owner delivers it to the production hub through the attested per-device age/YubiKey process, sealed to that host, and deletes the downloaded file; no other host receives it.
3. No ruleset, role, installation, permission or setting changes (section above), and no second App or installation exists.
4. A reviewed one-line change for `prd` switches `merge_requests` and `merge_executor` on in `src/agent_hub/features.json`, then a release and a restart; the credential provider is to log the App ID 6080269 and the key's fingerprint at the start, never the key, and the operator compares the fingerprint with the one recorded in step 1.
5. An admin of the organization, or a merge manager an admin appoints (`POST /v1/orgs/{org}/merge-managers`), sets the merge grants, the release grants included, and sets none for the internal repository.
   The executor refuses every request with `merge_criteria` until the hub keeps every workgroup's own merge criteria, separate duties and protected branches (ADR-1316 D-7, #1751) and the switch `merge_criteria_hub` is on for `prd` in the same way; the hub's own conditions never stand for them.
6. Rollback: the merge freeze of ADR-1660 stops every merge at once, the switch `merge_executor` off stops the executor with the next release, and revoking only the hub's key on the App's page stops the hub's writes within the hour the last token it minted lives, without touching the other hosts' keys or the installation.

Until the preconditions hold, the merge executor's writer stays fail-closed and the hub merges nothing.

## Coordination

The shared credential provider, the token scoping, the migration contract and the retirement of separate App requirements belong to the single-App work; the hub's merge writer belongs to #1682; this runbook owns only what GitHub keeps and the operator steps above.
Statements that still assume a separate merge App, a separate reader App or a separate App of the image builds are superseded by the decision of 2026-12-19 and change in the pull requests of their own parts:

- the hub's read-only reader App of ADR-1137;
- the image builds' own App of ADR-538 section 4c, `central-executor.md`, `spec/04-crypto.md` section 4.15e and `spec/16-ci-runners.md` section 18.8;
- the reader App in `spec/00-overview.md` and, as the owner's own rule E-83, in `KONZEPT.md` and `spec/01-requirements.md`, which stay with the owner;
- the approval gate with this App on the central executor of DEV in ADR-871 (section 6, section 8 steps 3 and 5, the addenda of 2026-12-11 on phase 2 and phase 3), superseded by the rule of section "Production only" as far as they use the App or a real repository (ADR-871 carries the note).
  Only an organization whose configuration holds the App's installation gives the gate real repositories; ADR-871's addendum of 2026-12-19 (#1781) decides where the gate runs, and whether it runs wherever features stay on, against isolated synthetic fixtures whose wiring belongs to the single-App work, is open for the owner.

ADR-1316, ADR-871, ADR-1137, ADR-538, ADR-1660, ADR-1661, `hub-operation.md` section 2.1, `central-executor.md`, `spec/04-crypto.md`, `spec/16-ci-runners.md` and `spec/00-overview.md` carry a dated note of the decision meanwhile.
