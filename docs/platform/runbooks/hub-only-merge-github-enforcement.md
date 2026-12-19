# Hub-only merges: what GitHub keeps and which App the hub uses

Status: the owner decided on 2026-12-18 that no GitHub role, ACL, ruleset or setting changes for hub-only merges.
GitHub stays as it is, and hub-only merging depends on nothing that would change it.
The Triage migration, the update-only rulesets, the bypass clean-up and the outage team of the earlier draft of this runbook are not carried out and are no precondition of the hub's merges.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and the private API repository.
The internal repository stays outside hub-only merges: it works with direct pushes to `main` and has no CI (the orchestrator's decision of 2026-12-18 within the owner's order of that day, recorded here).
`agent_hub.merging.MERGE_REPOS` and the tables of ADR-1660 still accept that repository until a code change of the merge executor removes it; until then no merge manager sets a grant for it and no merge order names it, so the hub merges nothing there.
This public text names the private repositories only by their role.
It builds on [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (D-1, the hub's write credential) and [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work).
It also builds on [ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) (the merge executor) and [ADR-1688](../adr/1688-the-merge-executor-decides-with-the-merge-assessment.md) (the release gate as a fact of the hub).
It changes none of their decisions; ADR-1658 and ADR-1661 carry a dated note that people keep their GitHub roles.

## The read-only inventory

`scripts/github_enforcement_inventory.py` reads and never writes: its client has one method, `get`, and sends `GET` only.
It stays a tool to see GitHub's state, never a gate of the hub's merges.

- `inventory --out <file>` reads the organization and the public repositories into one JSON snapshot, anonymously or with `GITHUB_TOKEN`; each `--repo` adds a repository, `--no-staging` and `--main-only` name its branches.
- `findings <file> [--ruleset-export <dir>] [--hub-app-id 6080269]` lists every gap to the earlier target, one line per gap; since nothing on GitHub changes, its findings are information, not work.
- `scan <dir>` is a heuristic over the workflow files of local clones: it names workflows that look like they push a ref, merge, approve or run on `pull_request_target`.

A read GitHub refuses (401, 403 or 404) is recorded as `unreadable`, never as "none", and a list longer than ten pages is unreadable as well.

## Why the hub merges without a change on GitHub

- A merge is one call of the Agent's GitHub App (`PUT /repos/{repo}/pulls/{number}/merge` with the pinned head as the expected head SHA); GitHub applies every ruleset of the base to it as it does to a person's merge.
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

## One GitHub App for every Agent function (D-1)

The owner decided on 2026-12-19 that every GitHub function of the Agent runs under one existing GitHub App: no new App, no new installation, no copy of a key, and no change of a credential or a permission.
That App is "DFX Agent", ID 6080269, slug `dfx-agent`, owned by the organization DFXswiss ([ADR-871](../adr/871-agent-dfx-swiss-the-only-approval-authority.md) section 1).
Its public App record (`GET /apps/dfx-agent`) already grants the repository permissions every write of hub-only merging needs: Contents, Pull requests, Actions, Commit statuses, Checks, Workflows and Issues "Read and write", Metadata "Read-only".
So no permission is added for the hub's merges or for the pull request writes of [ADR-1661](../adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md) (cancelling, re-running and dispatching runs, the status `agent/hub`).

Least privilege stays per operation, not per App: every installation token is narrowed to the permissions of the one use it is made for ([ADR-681](../adr/681-github-app-company-identity.md) section 2, `agent_runner.github.app.WANTED`).
A merge asks for Contents and Pull requests write, a status for Commit statuses write, a run's cancel, re-run or dispatch for Actions write, and a read for read permissions only.

Steps, in this order:

1. The App's private key stays where it is kept today, the organization's company record sealed under its `cred` scope and opened by the central executor for one use (ADR-871 section 1); it is not copied into the hub's environment or anywhere else.
2. The hub's merge writer obtains its narrowed token through that existing path; the separate merge App variables of #1682 (`AGENT_HUB_MERGE_APP_ID`, `AGENT_HUB_MERGE_APP_INSTALLATION_ID`, `AGENT_HUB_MERGE_APP_KEY`) are not set, since setting them would need a second App or a copy of the key.
3. No ruleset, role, installation or setting changes (section above).
4. A reviewed one-line change for `prd` switches `merge_requests` and `merge_executor` on in `src/agent_hub/features.json`, then a release and a restart; the hub's log names App ID 6080269.
5. An admin of the organization appoints at least one merge manager (`POST /v1/orgs/{org}/merge-managers`), who sets the merge grants, the release grants included, and sets none for the internal repository.
   The executor refuses every request with `merge_criteria` until the owner decides ADR-1316 D-7 for the hub's merges and, where the hub's own conditions are to stand for them, the switch `merge_criteria_hub` is on for `prd` in the same way.
6. Revoking the App's key or suspending its installation stops every write of every Agent function at once; that is the emergency stop beside the merge freeze of ADR-1660.

Until step 2 exists in code, the merge executor's writer stays fail-closed and the hub merges nothing.

## Coordination

The hub's own merge writer, the merge assessment and the release flow belong to the other parts of the hub-only merge work; this runbook only names what GitHub keeps and which App the hub uses.
Statements that still assume a separate merge App or a separate reader App are superseded by the decision of 2026-12-19 and change in the pull requests of their own parts: ADR-1660 section 7, the merge App writer and `hub-operation.md` section 2.2 of #1682, and the hub's read-only reader App of [ADR-1137](../adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md).
