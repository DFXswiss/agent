# Hub-only merges: what GitHub keeps and what the hub's merge App needs

Status: the owner decided on 2026-12-18 that no GitHub role, ACL, ruleset or setting changes for hub-only merges.
GitHub stays as it is, and hub-only merging depends on nothing that would change it.
The Triage migration, the update-only rulesets, the bypass clean-up and the outage team of the earlier draft of this runbook are not carried out and are no precondition of the hub's merges.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and the private API repository.
The internal repository stays outside hub-only merges: it works with direct pushes to `main` and has no CI (the orchestrator's decision of 2026-12-18 within the owner's order of that day, recorded here).
`agent_hub.merging.MERGE_REPOS` and the tables of ADR-1660 still accept that repository until a code change of the merge executor removes it; since the merge App is not installed there (step 3 below), a merge request for it fails at the write and nothing is merged.
This public text names the private repositories only by their role.
It builds on [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (D-1, the hub's write credential) and [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work).
It also builds on [ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) (the merge executor) and [ADR-1688](../adr/1688-the-merge-executor-decides-with-the-merge-assessment.md) (the release gate as a fact of the hub).
It changes none of their decisions; ADR-1658 and ADR-1661 carry a dated note that people keep their GitHub roles.

## The read-only inventory

`scripts/github_enforcement_inventory.py` reads and never writes: its client has one method, `get`, and sends `GET` only.
It stays a tool to see GitHub's state, never a gate of the hub's merges.

- `inventory --out <file>` reads the organization and the public repositories into one JSON snapshot, anonymously or with `GITHUB_TOKEN`; each `--repo` adds a repository, `--no-staging` and `--main-only` name its branches.
- `findings <file> [--ruleset-export <dir>] [--hub-app-id N]` lists every gap to the earlier target, one line per gap; since nothing on GitHub changes, its findings are information, not work.
- `scan <dir>` is a heuristic over the workflow files of local clones: it names workflows that look like they push a ref, merge, approve or run on `pull_request_target`.

A read GitHub refuses (401, 403 or 404) is recorded as `unreadable`, never as "none", and a list longer than ten pages is unreadable as well.

## Why the hub merges without a change on GitHub

- A merge is one call of the hub's merge App (`PUT /repos/{repo}/pulls/{number}/merge` with the pinned head as the expected head SHA); GitHub applies every ruleset of the base to it as it does to a person's merge.
- Where the rulesets of a base require a pull request and no approval (`develop` of most repositories), an App with Contents and Pull requests write merges there without any bypass.
- `packages` has no active ruleset and no branch protection on `develop` and `main` today, so GitHub holds nothing there; a release into its `main` is held only by the person's release grant and the hub's assessment.
- Where the rulesets require an approving review (`develop` of `front-api`, and `staging` and `main` of every other repository that has them), GitHub counts it only from an account with write access, so the hub's merge waits for that person's approval, exactly as a person's merge does today.
- `main` stays a person's merge (`merge: human` in `src/agent_runner/github/approval-policy.json`), and the hub merges into `staging` or `main` only on a person's request under a release grant (ADR-1660), never on its own paths.
- No ruleset of `develop` requires a merge queue today; should the queue of ADR-1471 be switched on, GitHub refuses the direct call and the pull request waits with the reason `merge_method` for a person's "Merge when ready" until the hub's own enqueue of ADR-1471 exists.
- No ruleset gets a bypass actor: the App needs none, and adding one would weaken the base.

## Release requirements that stay

- A release pull request is opened by the release automation and merged with a merge commit: `develop` -> `staging` and `staging` -> `main` where a repository has `staging`, `develop` -> `main` in `packages` and `docs`.
- The release gate of [ADR-1065](../adr/1065-a38-test-and-review-protocol.md) (every heavy suite on the newest `staging` head, the release review and the Cloudflare security review) exists for `main` of `agent`, `app` and `wallet-api`; `packages` and `docs` have none (ADR-1065 section 4).
- The hub declares that gate for `main` of these three repositories and its merge executor waits for it ([ADR-1688](../adr/1688-the-merge-executor-decides-with-the-merge-assessment.md)); GitHub's `main` rulesets do not require the status `release gate` today, which ADR-1688 leaves to an admin and which this runbook does not change.
- In `front-api` and the private API repository the items of ADR-1065 section 4 hold before the `staging` -> `main` merge as well; with no gate there, the person who asks the hub for that merge under a release grant checks them on the head, as ADR-1065 section 4 says.
- agent.dfx.swiss production is released only after exactly two valid approvals of the release commit from whitelisted keys ([ADR-758 correction](../adr/758-three-environments-each-follows-its-branch.md#correction-2026-12-14-two-valid-approvals-from-whitelisted-keys)); a merge into `main` is not the release.
- No tool for these two approvals exists yet ([platform-release.md](platform-release.md)); an operator runs the release steps by hand once the two approvals of that commit exist.
- The other repositories of the mandate have no such key gate.
- No further approval, key gate or check is added by hub-only merging.

## The hub's merge App (D-1): operator steps

The writer of the merge executor stays fail-closed until steps 1 to 7 hold; the hub merges a request only once step 8 holds as well.

1. An owner of the GitHub organization creates a GitHub App of the organization: installable only on this account, no webhook, no user authorization (no device flow, no user-to-server token).
2. Its repository permissions: Contents "Read and write", Pull requests "Read and write", Actions "Read and write", Commit statuses "Read and write", Metadata "Read-only"; no organization permission.
   Actions and Commit statuses write are needed because the same installation is the hub's only write credential for its pull request writes as well (cancelling, re-running and dispatching runs, and the status `agent/hub`, [ADR-1661](../adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md)); without them those writes stay refused.
3. The owner installs it on the seven repositories of the mandate, never on the internal repository, and notes the App ID and the installation ID.
4. The owner generates one private key and puts it only into the hub's service environment of production from the owner's age/YubiKey-protected store, never into a file of a repository, a chat or a device; the downloaded file is deleted.
5. Only the production hub gets the App: its environment holds `AGENT_HUB_MERGE_APP_ID`, `AGENT_HUB_MERGE_APP_INSTALLATION_ID` and `AGENT_HUB_MERGE_APP_KEY` (the PEM in base64 on one line), all three or none, once the pull request that brings the App writer has reached the release.
6. No ruleset, role or setting changes for it (section above).
7. A reviewed one-line change for `prd` switches `merge_requests` and `merge_executor` on in `src/agent_hub/features.json`, then a release and a restart; the log line `merging.execute wired app_id=<id>` shows the executor runs with the App.
8. An admin of the organization appoints at least one merge manager (`POST /v1/orgs/{org}/merge-managers`), who sets the merge grants, the release grants included.
   The executor refuses every request with `merge_criteria` until the owner decides ADR-1316 D-7 for the hub's merges and, where the hub's own conditions are to stand for them, the switch `merge_criteria_hub` is on for `prd` in the same way.
9. Rotating or revoking the key on the App's page stops every write within the hour the last token lives.

## Coordination

The hub's own merge writer, the merge assessment and the release flow belong to the other parts of the hub-only merge work; this runbook only names what GitHub keeps and what the merge App needs.
