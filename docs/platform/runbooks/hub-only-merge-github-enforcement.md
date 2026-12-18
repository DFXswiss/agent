# Hub-only merges: GitHub enforcement and the Triage migration

Status: dry run only.
Nothing in this runbook has been executed on GitHub.
Every live step needs the owner's explicit yes for that step and that repository, and the gates named below.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in eight repositories: `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and two private ones, the API repository and the internal repository.
People hold Triage on GitHub, except a few named outage administrators.
This public text names the private repositories only by their role; the tool takes their names with `--repo` on the command line.
This runbook is the procedure of the GitHub side of that mandate; the inventory's results and the decisions they need belong in the internal repository, not here.
It builds on [ADR-871](../adr/871-agent-dfx-swiss-the-only-approval-authority.md) (the required check `agent/approval`), [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (P6 and its decision D-1, which the owner took on 2026-12-18 for the merge),
[ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work) and [ADR-1471](../adr/1471-a-merge-queue-on-develop.md) (the queue of `develop`).
It changes none of them.

## The tool

`scripts/github_enforcement_inventory.py` reads and never writes: its client has one method, `get`, and sends `GET` only.

- `inventory --out <file>` reads the organization and the public repositories into one JSON snapshot, anonymously or with `GITHUB_TOKEN`; each `--repo` adds a repository, `--no-staging` and `--main-only` name its branches.
- `inventory --outage-team <slug>` also reads the outage team's ID and members from GitHub; the tool never takes them from a typed list.
- `findings <file> [--ruleset-export <dir>] [--hub-app-id N]` lists every gap to the target below, one line per gap with the least action that clears it, and exits 1 while any gap is left.
- The findings report an outage team that is missing, unreadable or larger than two members, leave the team and the members the inventory read out of the Triage move, judge organization owners once (only outage administrators may stay owners, since an owner's role on a repository cannot be lowered), and check per protected branch that the active update ruleset covers it.
- `plan --hub-app-id N --outage-team-id N` prints the update ruleset of every repository as `gh api` commands marked as a dry run; without both IDs it prints `BLOCKED`.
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
3. The existing rulesets keep every rule they have (pull request, approvals, required checks, no deletion, no force push, the merge queue) and end with no bypass actor at all.
4. A bypass is granted per ruleset, so the hub App bypasses only the update restriction: it still needs the pull request, the approvals, `agent/approval` from App 6080269 and every required check of the other rulesets.
5. The organization's base role is read, people hold Triage on the eight repositories, and Actions may neither approve pull requests nor write by default.
6. Native auto-merge is off where the hub merges: the hub merges itself, and a person with Triage could not enable it anyway.
7. The outage administrators are a named team of at most two people, with a recovery path that is audited on GitHub (the bypass) and on the platform (a task per use).

The update ruleset counts only while it is active and holds the rule `update` alone; a bypass actor in any other ruleset is a finding.

The isolated hub App is a new App, separate from "DFX Agent" (6080269), which opens and reviews pull requests.
It holds Contents write and Pull requests write on the eight repositories only, has no user authorization (no device flow, no user-to-server tokens), no webhook, and its key lives only on the hub.
The owner decided D-1 of ADR-1316 for the merge on 2026-12-18 and creates the App and its key ([hub-operation.md](hub-operation.md) section 2.2); nothing of this runbook goes live before the App is in place.

## Preconditions per repository

Each must hold before stage 4 on that repository; the findings and the scan show which do not.

- Every protected branch has an active ruleset with the pull request rule; a repository whose rulesets are disabled gets them back first.
- No workflow pushes a protected branch with the workflow token (`scan` names candidates); such a flow moves to a pull request the hub merges, or to tags.
- Where a ruleset asks for an approval, someone with write access can still give it after stage 6: approvals count only from write access, so the owner decides between named release approvers and a hub gate that replaces the GitHub approval (ADR-758).
- A repository without `staging` gets the update ruleset on `develop` and `main`, a repository with `main` alone on `main`, and the hub's merge rule asks only for checks the repository has.
- `agent` `develop` gets either the merge queue of ADR-1471 or the update ruleset until the queue probe below passed, not both.

## Stages

Each stage has a gate, a canary order and a rollback.
The canary order is `docs`, `packages`, `wallet-api`, `front-api`, `app`, `agent`, then the API repository and the internal repository.

1. Inventory: the owner runs `inventory` with the read-only token and exports the rulesets; gate: no `*_unreadable`.
2. Decisions: the owner creates the hub App of D-1 (decided on 2026-12-18), names the outage team, and decides the release approvals.
3. Settings: native auto-merge off, Actions approval off, default token read; rollback: the old values from the snapshot.
4. Update rulesets: `plan` output created with enforcement `disabled`, then enabled per repository in canary order after the probes of that repository passed; rollback: `enforcement=disabled`, which keeps the ruleset and its history.
5. Bypass clean-up: every bypass actor the findings name is removed, only after stage 4 works on that repository.
6. Triage: write, maintain and admin of people move to Triage per repository, team by team; the outage team and its members keep their role, and the organization owners are reduced to them; rollback: the roles from the snapshot.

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
2. Create the isolated hub App of D-1 (decided by the owner on 2026-12-18) as described above.
3. Name the outage team and its at most two members.
4. Decide the release approvals.
5. Then, per repository and after its preconditions and probes: stages 3 to 6.

## Coordination

The hub's own merge (P6), its enqueue and the release flow belong to the other parts of the hub-only merge work; this runbook only names what GitHub must allow them.
The retirement of the guard workflows is a separate part and must not start before stage 4 holds on a repository.
