# Hub-only merges: what GitHub keeps and what the hub's merge App needs

Status: the owner decided on 2026-12-18 that no GitHub role, ACL, ruleset or setting changes for hub-only merges.
GitHub stays as it is, and hub-only merging depends on nothing that would change it.
The Triage migration, the update-only rulesets, the bypass clean-up and the outage team of the earlier draft of this runbook are not carried out and are no precondition of the hub's merges.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and the private API repository.
The internal repository stays outside hub-only merges: it works with direct pushes to `main` and has no CI.
This public text names the private repositories only by their role.
It builds on [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (D-1, the hub's write credential) and [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work).
It also builds on [ADR-1660](../adr/1660-merge-requests-merge-grants-and-one-merge-executor.md) (the merge executor) and [ADR-1688](../adr/1688-the-merge-executor-decides-with-the-merge-assessment.md) (the release gate as a fact of the hub).
It changes none of them.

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
- Where they require an approving review (`develop` of `front-api`, and `staging` and `main` of every repository that has them), GitHub counts it only from an account with write access, so the hub's merge waits for that person's approval, exactly as a person's merge does today.
- `main` stays a person's merge (`merge: human` in `src/agent_runner/github/approval-policy.json`), and the hub merges into `staging` or `main` only on a person's request under a release grant (ADR-1660), never on its own paths.
- Where a ruleset of `develop` requires a merge queue (ADR-1471), GitHub refuses the direct call and the hub enqueues instead.
- No ruleset gets a bypass actor: the App needs none, and adding one would weaken the base.

## Release requirements that stay

- A release pull request (`develop` -> `staging`, `staging` -> `main`) is opened by the release automation and merged with a merge commit.
- `main` requires the status `release gate`, which waits for every heavy suite on the newest `staging` head, the release review and the Cloudflare security review ([ADR-1065](../adr/1065-a38-test-and-review-protocol.md)); the hub's merge executor waits for the same gate (ADR-1688).
- Production is released only after exactly two valid approvals of the release commit from whitelisted keys ([ADR-758 correction](../adr/758-three-environments-each-follows-its-branch.md#correction-2026-12-14-two-valid-approvals-from-whitelisted-keys)); a merge into `main` is not the release.
- For agent.dfx.swiss itself no tool for these two approvals exists yet ([platform-release.md](platform-release.md)); an operator runs the release steps by hand once the two approvals of that commit exist.
- No further approval, key gate or check is added by hub-only merging.

## The hub's merge App (D-1): operator steps

The writer of the merge executor stays fail-closed until all of these hold; until then the hub merges nothing.

1. An owner of the GitHub organization creates a GitHub App of the organization: installable only on this account, no webhook, no user authorization (no device flow, no user-to-server token).
2. Its repository permissions: Contents "Read and write", Pull requests "Read and write", Metadata "Read-only"; no organization permission.
3. The owner installs it on the seven repositories of the mandate, never on the internal repository, and notes the App ID and the installation ID.
4. The owner generates one private key and puts it only into the hub's service environment from the owner's age/YubiKey-protected store, never into a file of a repository, a chat or a device; the downloaded file is deleted.
5. The hub's environment holds `AGENT_HUB_MERGE_APP_ID`, `AGENT_HUB_MERGE_APP_INSTALLATION_ID` and `AGENT_HUB_MERGE_APP_KEY` (the PEM in base64 on one line), all three or none, once the pull request that brings the App writer has reached the release.
6. No ruleset, role or setting changes for it (section above).
7. A reviewed one-line change per environment switches `merge_requests` and `merge_executor` on in `src/agent_hub/features.json`, then a release; the hub's log names the App ID it runs with.
8. Rotating or revoking the key on the App's page stops every write within the hour the last token lives.

## Coordination

The hub's own merge writer, the merge assessment and the release flow belong to the other parts of the hub-only merge work; this runbook only names what GitHub keeps and what the merge App needs.
