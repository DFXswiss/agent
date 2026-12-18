# Hub-only merges: GitHub enforcement and the Triage migration

Status: ready for the owner's stages; the owner ordered the complete roll-out on 2026-12-18.
The tool writes nothing on GitHub: an organization owner runs the generated stage scripts with an owner's login, after the gate of each stage.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and the private API repository.
The internal repository stays outside hub-only merges: it works with direct pushes to `main` and has no CI, so nothing of this runbook applies to it, and the tool is never run with it.
People hold Triage on GitHub, except a few named outage administrators.
This public text names the private repositories only by their role; the tool takes their names with `--repo` on the command line.

Decisions of 2026-12-18 that this runbook carries out:

- A merge into `staging` or `main` is only ever a person's: the hub merges it only on a person's merge request under a release grant (ADR-1660), never on its own paths.
- A release needs two approvals with keys in the hub instead of a GitHub approval: two valid approvals by two distinct approval passkeys of exactly the head (ADR-1684); people with Triage could not give a GitHub approval that counts.
This runbook is the procedure of the GitHub side of that mandate; the inventory's results and the decisions they need belong in the internal repository, not here.
It builds on [ADR-871](../adr/871-agent-dfx-swiss-the-only-approval-authority.md) (the required check `agent/approval`), [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (P6 and the open decision D-1), [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work) and [ADR-1471](../adr/1471-a-merge-queue-on-develop.md) (the queue of `develop`).
It changes none of them.

## The tool

`scripts/github_enforcement_inventory.py` reads and never writes: its client has one method, `get`, and sends `GET` only.

- `inventory --out <file>` reads the organization and the public repositories into one JSON snapshot, anonymously or with `GITHUB_TOKEN`; each `--repo` adds a repository, `--no-staging` and `--main-only` name its branches.
- `inventory --outage-team <slug>` also reads the outage team's ID and members from GitHub; the tool never takes them from a typed list.
- `findings <file> [--ruleset-export <dir>] [--hub-app-id N]` lists every gap to the target below, one line per gap with the least action that clears it, and exits 1 while any gap is left.
- The findings report an outage team that is missing, unreadable or larger than two members, leave the team and the members the inventory read out of the Triage move, judge organization owners once (only outage administrators may stay owners, since an owner's role on a repository cannot be lowered), and check per protected branch that the active update ruleset covers it.
- `plan --hub-app-id N --outage-team-id N` prints the update ruleset of every repository as `gh api` commands marked as a dry run; without both IDs it prints `BLOCKED`.
- `stages <snapshot> --ruleset-export <dir> --hub-app-id N --out <dir>` writes the owner's scripts of stages 3 to 6, each with its rollback script (`stage-<n>-<name>.sh`, `stage-<n>-<name>.rollback.sh`); it prints `BLOCKED` and writes nothing while the hub App, a readable outage team of at most two, an export of every repository ruleset or a read it needs is missing.
- `scan <dir>` is a heuristic over the workflow files of local clones: it names workflows that look like they push a ref, merge, approve or run on `pull_request_target`, and a person still reads every workflow.

A read GitHub refuses (401, 403 or 404) is recorded as `unreadable`, never as "none".
An anonymous read of a private repository, an admin-only read and the anonymous rate limit all look like a missing object, so the findings name them as gaps.
A list longer than ten pages is unreadable as well, never a partial list.
Classic branch protection counts as absent only on GitHub's own answer `Branch not protected`.

## Reading what needs an owner

The inventory reads everything else with a read-only token: a fine-grained token of an organization owner, limited to the eight repositories, with Administration, Members, Custom repository roles and Metadata read, and nothing else.
The owner creates it, stores it as an item of the agent vault released to one task, and revokes it after the run.
It never goes into a file, a repository or a chat.

GitHub shows a ruleset's bypass actors only to a caller who may write rulesets, so that token never reads them, and an empty or missing list proves nothing.
The owner therefore exports every ruleset on GitHub (Settings -> Rules -> Rulesets -> the ruleset -> Export ruleset) into `<dir>/<repository>/<name>.json` and passes the directory with `--ruleset-export`.
No write-capable token is used for the inventory.

Gate of stage 1: `findings` shows no line whose code ends in `_unreadable`.

## The target

1. A separate ruleset `hub-only ref updates` per repository, on its protected branches, whose only rule is `update` (Restrict updates, `update_allows_fetch_and_merge` false).
2. Its bypass actors are exactly the isolated hub App and the outage administrators' team, both in the mode `pull_request`, so neither pushes directly.
3. The existing rulesets keep every rule they have (pull request, required checks, no deletion, no force push, the merge queue) and end with no bypass actor at all; on `staging` and `main` the GitHub approval count becomes 0, since the two key approvals in the hub replace it.
4. A bypass is granted per ruleset, so the hub App bypasses only the update restriction: it still needs the pull request, `agent/approval` from App 6080269 and every required check of the other rulesets.
5. The organization's base role is read, people hold Triage on the eight repositories, and Actions may neither approve pull requests nor write by default.
6. Native auto-merge is off where the hub merges: the hub merges itself, and a person with Triage could not enable it anyway.
7. The outage administrators are a named team of at most two people, with a recovery path that is audited on GitHub (the bypass) and on the platform (a task per use).

The update ruleset counts only while it is active and holds the rule `update` alone; a bypass actor in any other ruleset is a finding.

The isolated hub App is a new App, separate from "DFX Agent" (6080269), which opens and reviews pull requests.
It holds Contents write and Pull requests write on the eight repositories only, has no user authorization (no device flow, no user-to-server tokens), no webhook, and its key lives only on the hub.
Creating it is the open decision D-1 of ADR-1316; nothing of this runbook goes live before it.

## Preconditions per repository

Each must hold before stage 4 on that repository; the findings and the scan show which do not.

- Every protected branch has an active ruleset with the pull request rule; a repository whose rulesets are disabled gets them back first.
- No workflow pushes a protected branch with the workflow token (`scan` names candidates); such a flow moves to a pull request the hub merges, or to tags.
- The release keys exist before stage 5: at least two approval passkeys of persons who hold a release grant, since stage 5 sets the GitHub approval count of `staging` and `main` to 0 and the hub then refuses every release without two key approvals.
- A repository without `staging` gets the update ruleset on `develop` and `main`, a repository with `main` alone on `main`, and the hub's merge rule asks only for checks the repository has.
- `agent` `develop` gets either the merge queue of ADR-1471 or the update ruleset until the queue probe below passed, not both.

## Stages

Each stage has a gate, a canary order and a rollback.
The canary order is `docs`, `packages`, `wallet-api`, `front-api`, `app`, `agent`, then the API repository.
Each stage script is generated by `stages` from one snapshot; the owner may split it by repository to keep the canary order.

1. Inventory: the owner runs `inventory --outage-team <slug>` with the read-only token and exports the rulesets; gate: no `*_unreadable`.
2. Identities: the hub App exists, the outage team holds at most two members, and the release keys are whitelisted through release grants; gate: `stages` prints no `BLOCKED`.
3. Settings (`stage-3-settings.sh`): native auto-merge off, Actions approval off, default token read, base role read; rollback: the old values from the snapshot.
4. Update rulesets (`stage-4-update-rulesets.sh`): the update-only ruleset created and enabled per repository after the probes of that repository passed; rollback: `enforcement=disabled`, which keeps the ruleset and its history.
5. Rulesets (`stage-5-rulesets.sh`): every repository ruleset without bypass actors, and without a GitHub approval on `staging` and `main`, only after stage 4 works on that repository; rollback: the exported ruleset as it was.
6. Triage (`stage-6-triage.sh`): write, maintain and admin of people and teams move to Triage per repository; the outage team and its members keep their role, and every owner who is no outage administrator becomes a member; rollback: the roles from the snapshot.

No stage removes a protection before its replacement is active and proven on that repository.

## Probes

The probes run on a sandbox repository of the organization first, with copies of the rulesets, and then on each repository in canary order.
Each probe records the actor, the call, GitHub's answer and the audit log entry.

Negative probes, each must be refused:

- a Triage person pushes a branch, merges a pull request, enables auto-merge, dispatches a workflow, or approves in a way that counts;
- the hub App pushes directly to a protected branch (its bypass is `pull_request` only);
- a workflow's `GITHUB_TOKEN` pushes or merges into a protected branch;
- a pull request from a fork, or with the label `ci` set by a Triage person, starts anything the gate does not allow;
- a token of "DFX Agent" (6080269) merges: it is no bypass actor of the update ruleset;
- a commit whose author or committer names the hub App, pushed by anyone else, moves a protected branch;
- a user-to-server token through any App merges: the hub App has no user authorization, and the probe proves it.

Positive probes, each must succeed:

- the hub App merges a finished pull request with every required check green;
- the hub App's merge is refused while a required check or `agent/approval` is missing (the other rulesets still apply);
- an outage administrator merges a pull request through the bypass, and GitHub records it.

Open probe: whether GitHub's merge queue merges into a branch whose update ruleset names only the hub App.

Recovery drill: with the hub App's installation suspended, an outage administrator merges a prepared pull request through the bypass, and then disables the update ruleset of one repository and enables it again.

## The least admin actions

1. Create the read-only token, release it to one task for the inventory, and export the rulesets.
2. Create the isolated hub App as described above (D-1) and install it on the seven repositories.
3. Create the outage team with at most two members.
4. Register at least two approval passkeys and give their holders release grants for `staging` and `main`.
5. Then, per repository and after its preconditions and probes: stages 3 to 6.

## Coordination

The hub's own merge (P6), its enqueue and the release flow belong to the other parts of the hub-only merge work; this runbook only names what GitHub must allow them.
The retirement of the guard workflows is a separate part and must not start before stage 4 holds on a repository.
