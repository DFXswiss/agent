# Hub-only merges: GitHub enforcement and the Triage migration

Status: dry run only.
Nothing in this runbook has been executed on GitHub.
Every live step needs the owner's explicit yes for that step and that repository, and the gates named below.

The owner's mandate: the hub alone coordinates and carries out every normal merge, releases included, in eight repositories: `agent`, `app`, `front-api`, `wallet-api`, `packages`, `docs` and two private ones, the API repository and the internal repository.
This public text names the private repositories only by their role; the tool takes their names with `--repo` on the command line.
People hold Triage on GitHub, except a few named outage administrators.
This runbook is the GitHub side of that mandate.
It builds on [ADR-871](../adr/871-agent-dfx-swiss-the-only-approval-authority.md) (the required check `agent/approval`), [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) (P6 and the open decision D-1), [ADR-1433](../adr/1433-merging-is-the-hubs-work-merge-orders-of-a-person.md) (merging is the hub's work) and [ADR-1471](../adr/1471-a-merge-queue-on-develop.md) (the queue of `develop`).
It changes none of them.

## The tool

`scripts/github_enforcement_inventory.py` reads and never writes: its client has one method, `get`, and sends `GET` only.

- `inventory --out <file>` reads the organization and the public repositories into one JSON snapshot, anonymously or with `GITHUB_TOKEN`; each `--repo` adds a repository, `--no-staging` and `--main-only` name its branches.
- `findings <file> [--hub-app-id N] [--outage-team SLUG]` lists every gap to the target below, one line per gap with the least action that clears it, and exits 1 while any gap is left.
- `plan --hub-app-id N --outage-team-id N` prints the update ruleset of every repository as `gh api` commands marked as a dry run; without both IDs it prints `BLOCKED`.
- `scan <dir>` reads local clones and names every workflow that pushes a ref, merges, approves or runs on `pull_request_target`.

A read GitHub refuses (401, 403 or 404) is recorded as `unreadable`, never as "none".
An anonymous read of a private repository, an admin-only read and the anonymous rate limit all look like a missing object, so the findings name them as gaps.
GitHub leaves `bypass_actors` out of a ruleset for a reader without admin rights; the tool counts that as unreadable as well.

The complete inventory needs a read-only admin token: a fine-grained token of an organization owner, limited to the eight repositories, with Administration, Members, Custom repository roles and Metadata read, and nothing else.
The owner creates it, stores it as an item of the agent vault released to one task, and revokes it after the run.
It never goes into a file, a repository or a chat.

## What the public reads showed on 2026-12-18

Read anonymously from the work VM; everything else needs the admin token.

- `agent`, `app`, `wallet-api`: active rulesets `develop` (0 approvals, squash), `staging` and `main` (1 approval, merge commit), each with no deletion and no force push.
- `app` `main` also requires `Release source branch` from GitHub Actions (`integration_id` 15368).
- `front-api`: `develop` and `approve_develop` (1 approval), `staging` (1 approval), `main` and `approve_main` (1 approval in total).
- `docs`: `develop` and `main` only; there is no `staging`.
- `packages`: all three rulesets (`develop`, `main`, `main-from-develop`) are disabled, and no branch is protected.
- The API repository and the internal repository: private; every anonymous read is 404.
- No ruleset requires `agent/approval`, none restricts updates, and `agent` `develop` has no merge queue: the ruleset steps of ADR-871 section 2 and ADR-1471 section 5 are not live.
- No organization ruleset reaches any public branch (the branch rules name repository rulesets only).
- Workflows that write refs: `packages/publish.yaml` pushes `main` and `develop` with the workflow token, and `wallet-api/ensure-branches.yml` creates missing branches with `contents: write`.
- `packages/a38-guard.yml` runs on `pull_request_target` with `contents`, `pull-requests`, `statuses` and `actions` write.

The earlier observations on the two private repositories (their rulesets answer 403, their branches are unprotected, the API repository allows native auto-merge) cannot be confirmed or refuted without the admin token.
Until then they stay open findings.

## The target

1. A separate ruleset `hub-only ref updates` per repository, on its protected branches, whose only rule is `update` (Restrict updates, `update_allows_fetch_and_merge` false).
2. Its bypass actors are exactly the isolated hub App and the outage administrators' team, both in the mode `pull_request`, so neither pushes directly.
3. The existing rulesets keep every rule they have (pull request, approvals, required checks, no deletion, no force push, the merge queue), and they hold no bypass actor that is not in their protections today.
4. A bypass is granted per ruleset, so the hub App bypasses only the update restriction: it still needs the pull request, the approvals, `agent/approval` from App 6080269 and every required check.
5. The organization's base role is read, people hold Triage on the eight repositories, and Actions may neither approve pull requests nor write by default.
6. Native auto-merge is off where the hub merges: the hub merges itself, and a person with Triage could not enable it anyway.
7. The outage administrators are a named team of at most two people, with a recovery path that is audited on GitHub (the bypass) and on the platform (a task per use).

The isolated hub App is a new App, separate from "DFX Agent" (6080269), which opens and reviews pull requests.
It holds Contents write and Pull requests write on the eight repositories only, has no user authorization (no device flow, no user-to-server tokens), no webhook, and its key lives only on the hub.
Creating it is the open decision D-1 of ADR-1316; nothing of this runbook goes live before it.

## Stages

Each stage has a gate, a canary order and a rollback.
The canary order is `docs`, `packages`, `wallet-api`, `front-api`, `app`, `agent`, then the API repository and the internal repository.

1. Inventory: the owner runs `inventory` with the admin read token; gate: `findings` shows no `*_unreadable`.
2. Decisions: the owner decides D-1 (the hub App), names the outage team, and decides the release approvals (below).
3. Settings: native auto-merge off, Actions approval off, default token read; rollback: the old values from the snapshot.
4. Update rulesets: `plan` output created with enforcement `disabled`, then enabled per repository in canary order after the probes of that repository passed; rollback: `enforcement=disabled`, which keeps the ruleset and its history.
5. Bypass clean-up: every bypass actor the findings name is removed, only after stage 4 works on that repository.
6. Triage: write, maintain and admin of people move to Triage per repository, team by team, the outage team last; rollback: the roles from the snapshot.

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

Open probe: whether GitHub's merge queue merges into a branch whose update ruleset names only the hub App; until it passes on the sandbox, `agent` `develop` gets either the queue or the update ruleset, not both.

Recovery drill: with the hub App's installation suspended, an outage administrator merges a prepared pull request through the bypass, and then disables the update ruleset of one repository and enables it again.

## Blockers per repository

- All: D-1 (no hub App with a write key), no named outage team, the admin read token.
- All with `staging` and `main`: 1 approval is required, and approvals count only from accounts with write access; with people at Triage nobody can approve, so the owner decides between named release approvers with write and a hub two-key gate (ADR-758) that replaces the GitHub approval.
- `packages`: every ruleset is disabled, and `publish.yaml` pushes `main` and `develop` itself; publishing must move to a pull request the hub merges (or a tag-only flow) before any update restriction.
- `wallet-api`: `ensure-branches.yml` creates `staging` and `main` with the workflow token; harmless while they exist, and it must not run under a restriction of creations.
- The API repository and the internal repository: unreadable without the admin token; the observed 403 and unprotected branches need restoring before stage 4.
- The internal repository: `main` only and no CI (`--main-only`); its update ruleset covers `main`, and the hub's merge rule must not ask for checks it does not have.
- `docs`, `packages`: no `staging`; the plan covers `develop` and `main`.
- `agent`: the merge queue of ADR-1471 waits for P6 and the open queue probe.

## The least admin actions

1. Create the read-only admin token and release it to one task for the inventory.
2. Decide D-1 and create the isolated hub App as described above.
3. Name the outage team and its at most two members.
4. Decide the release approvals.
5. Then, per repository and after its probes: stages 3 to 6.

## Coordination

The hub's own merge (P6), its enqueue and the release flow belong to the other parts of the hub-only merge work; this runbook only names what GitHub must allow them.
The retirement of the guard workflows is a separate part and must not start before stage 4 holds on a repository.
