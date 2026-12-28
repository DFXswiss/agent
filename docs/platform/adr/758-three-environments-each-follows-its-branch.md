# ADR-758: Three environments, each follows its branch by itself

Status: Accepted (2026-12-07; decisions of the owner).
Supersedes in part ADR-618 (who starts a release and which
commit an environment runs: its section 3 and the Consequences bullet on release automation), ADR-692 (which pull
request is the release pull request that is not held) and ADR-061 (one release pull request `develop` -> `main`).
Amended by [ADR-854](854-only-lean-checks-run-automatically.md) (2026-12-09): a release pull request waits for the
label `CI` before its heavy suites run, and a push to `develop`, `staging` or `main` runs only the
light checks (`platform-static`, `platform-web`), not `test.yml` or `platform-runner.yml` (section 3).
Amended on 2026-12-12 (decision of the owner, [Amendment](#amendment-2026-12-12-production-only-after-two-device-approvals)):
production is released only after two approvals; DEV and STG stay as decided today, and a two-key gate for all
environments is planned.
Corrected on 2026-12-14 (decision of the owner, [Correction](#correction-2026-12-14-two-valid-approvals-from-whitelisted-keys)):
the two approvals are exactly two valid approvals from whitelisted keys, with no requirement of two different devices
or two persons.
Corrected again on 2026-12-21 (decision of the owner, [Correction](#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key)): production is released after one valid approval from an allowlisted key, no longer two; the owner will introduce two approvals again later.
Extended by [ADR-1065](1065-a38-test-and-review-protocol.md) (2026-12-12, decision of the owner): before every merge of
the release pull request `staging` -> `main`, every heavy suite (started by hand, ADR-1065 section 11), a release review and the Cloudflare
security review have passed on its head.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), and since 2026-12-24 for every core repository by ADR-1065: no heavy suite has to run on that head; the release into `main` needs fresh results of the heavy tests.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): a person whom GitHub lets merge into `main` releases also with such a condition open, and the one valid approval may follow a merge made on GitHub ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 16).
Without that approval production still runs nothing new.

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: The platform has three environments, and each follows one branch of this repository by itself: `develop` → DEV (`dev-agent.dfx.swiss`), `staging` → STG (`stg-agent.dfx.swiss`), `main` → production (`agent.dfx.swiss`).
  A merge into a branch is the release of its environment, with no manual step and no approval after it.
  A change moves along `develop` → `staging` → `main` only through the two release pull requests, which only the release automation opens.
  Each environment has its own hub, database, keys and runner devices; DEV and STG never hold anything of production.

The owner, 2026-12-07 (in translation): the branches are feature → `develop` → `staging` → `main`; `develop` deploys
DEV only, `staging` STG only, `main` production; deployments are fully automatic, without a manual step or an approval
between the merge and the rollout; the release pull requests come only from the release automation, never by hand and
never from an agent; a host name has no dot between environment and service.
(Numbered after its pull request,
`adr/README.md`.)

## Context

[ADR-618](618-platform-release-in-minutes.md) made a release one command: an operator chose a commit of `develop` and
shipped it to the one hub and its runner devices.
That leaves three things the owner's decisions rule out: a person
between the merge and the rollout, production running commits of `develop`, and no environment in which a commit runs
before production gets it.
The repository had one release pull request (`develop` -> `main`), which a person or an
agent could also open by hand, and its pull request suites ran for `develop` only.

## Decision

### 1. Three environments, one branch each

| Environment | Branch | Public origin |
|---|---|---|
| DEV | `develop` | `https://dev-agent.dfx.swiss` |
| STG | `staging` | `https://stg-agent.dfx.swiss` |
| production | `main` | `https://agent.dfx.swiss` |

A host name is `<environment>-<service>.<zone>`, never a name with a dot between environment and service: a
certificate for `*.<zone>` covers it, and no second level of names has to be delegated.

An environment is a hub with its own database, its own configuration and its own runner devices.
Nothing is shared
between two environments (section 4).
An environment runs commits of its branch only.

### 2. A merge is the release

Each environment follows the head of its branch by itself: on its host a timer reads the head of the branch, and when
it differs from the commit the hub runs, it builds the hub image of that commit and switches to it (section 5 names
the steps and what a failure of each means).
Nobody starts a release, and nothing waits for an approval after the
merge; the decision to release is the merge of the pull request into the branch.
A commit whose release turned red is
marked on the host and not tried again; the next commit of the branch is the next attempt.

The release command of ADR-618 section 3 (one call of an operator for the hub and every device) is no longer the way
a release starts.
What ADR-618 decides about a release itself stays: the hub's way back follows the risk of the
release (section 1: a restore point only with a pending migration), a runner device is prepared while it serves and
switched with a drain (section 2), and a release touches only the components it changes (section 4).

### 3. The release path and its pull requests

A change reaches `develop` through its own pull request with both reviews (CONTRIBUTING.md).
From there it moves
along `develop` -> `staging` -> `main` only through the two **release pull requests**:

- `.github/workflows/auto-release-pr.yaml` keeps both open: after every push to `develop` or `staging` it opens the
  pull request of each pair whose head branch has commits the base lacks and that has none open.
- Nobody else opens them: not a person on GitHub, and not an agent with `gh pr create` or the platform's
  `github.create_pull_request`.
  `.github/workflows/platform-release-source.yml` fails every pull request into
  `staging` whose head is not `develop` of this repository, every one into `main` whose head is not `staging` of
  this repository, and every one the release automation did not open (its author is not `github-actions[bot]`, the
  identity of the workflow token).
  The check refuses; it blocks a merge only once the branch protection of `staging`
  and `main` requires it, a setting of the repository's administrators (Consequences).
  It reads the facts of the pull request fresh from GitHub, not from the event.
  GitHub holds the `pull_request` run of a pull request the workflow token opened until a person approves it, so the release automation starts the check right after it opened a release pull request, by a dispatch on the head branch with the pull request's number (`actions: write` of the workflow token).
  The dispatched run fails when the pull request's head is no longer the commit it checks, and marking the draft ready for review starts no run of the check.
  GitHub does not evaluate the check run of a dispatched run for a required check, so the dispatched run reports its result as the commit status `release source branch` on that commit (addendum of [ADR-943](943-release-pull-request-within-seconds.md)).
- The release pull request `develop` -> `main` that the automation opened before this decision is closed with this
  change by a person who may close it; it is no release pull request any more and must never be merged.
- Merging a release pull request is a person's decision; nobody merges into `main` except the owner.
  The merge is
  the last act of a person: the environment of the base branch releases by itself (section 2).
- A release pull request is not held for Review 1 (`scripts/review_hold.py`, `release_pairs`) and is outside the A38
  scope (`.github/pr-guard.json`, `a38.exclude`): every commit of it was reviewed in its own pull request to
  `develop`.
  `develop` -> `main` is no release pull request any more; it would skip STG.
- The pull request suites and the suites of a push (`test.yml`, `platform-static.yml`, `platform-web.yml`,
  `platform-runner.yml`) run for `staging` and `main` as for `develop`.

### 4. Nothing of production in DEV or STG

DEV and STG never use a secret, a key or data of production.
Each environment has its own:

- `AGENT_HUB_PUBLIC_URL`: the origin of the table in section 1.
  Its host is the WebAuthn RP ID, so a passkey of one
  environment is no passkey of another, and an account exists per environment.
- `AGENT_HUB_SIGNING_KEY` and `AGENT_HUB_HUB_KEY_ID`: a hub key of its own, with a key ID that names the environment.
- `AGENT_HUB_PLATFORM_ROOT_KEY`: a platform root key of its own, generated for the environment; the operator CLI is
  enrolled per environment.
  The production root key signs nothing in DEV or STG.
- database, roles and backups of its own; no dump, restore point or export of production is loaded into DEV or STG.
- a web build of its own: the platform root key is compiled into the web client (`VITE_PLATFORM_ROOT_KEY`), so the
  hub image is built per environment with that environment's key and never moved from one environment to another.
- every registration at a third party that holds a secret or names an origin: the GitHub Apps of the device flow and
  of CI, model provider keys and operator subscriptions - one per environment.
- its own runner devices: a device is paired with exactly one hub and holds that hub's pinned key, so it serves one
  environment.

[hub-operation.md §2](../runbooks/hub-operation.md#2-configuration-agent_hub_-fail-closed) lists what an operator
registers for a new environment.

The hub and the web client take their origin, keys and database from that configuration; the domain-separation
labels of the protocol (`agent.dfx.swiss/...`) are constants of the protocol and the same everywhere, so the
separation of two environments rests on their keys, hosts and databases alone.
Places that still name production
and are not per environment yet (none of them carries a secret or data):

- `src/agent_runner/ci/setup.py` (`APP_URL`): the homepage of a CI app's manifest is the production origin.
- `src/agent_platform/guide.md`: the agent guide names `https://agent.dfx.swiss` as the hub unless the user names
  another, so a session of DEV or STG must be told its hub.
- display names: the passkey dialog (`RP_NAME`), the installed web app and its notifications, the title of the SSH
  signing key at GitHub and messages of the local agent say `agent.dfx.swiss` in every environment.

### 5. The hub of an environment: steps of an automatic release

In this order, for the head commit of the environment's branch; the running hub serves until step 4:

1. **Source and image** of the commit, built beside the running hub.
   Red: nothing changed; the commit is marked.
2. **Plan**: `agent-hub migrate --plan --list` from the new image (owner connection, read-only).
   It prints `plan
   <applied> <pending>` and the pending versions.
   Red is exit 1 with `failed <step>`; nothing changed.
   A red plan
   does not mark the commit at once: a connection that breaks gives `failed owner`, or `failed checksum` while the
   applied versions are read, so one failure may be passing.
   The timer tries the same commit on its next run and
   marks it only when the plan fails again with the same `failed <step>` (the step decides, not the rest of the line);
   a plan that stays red is an alert.
   The step says where to look:
   - `failed checksum` (an applied migration the image does not have, or one whose name or checksum differ) and
     `failed files: <rule>: <file> ...` (the image's migration files are unreadable or malformed; since 2026-12-10 the
     line names the rule and every file that breaks it, both files of a duplicate number): the commit; the fix is a
     new commit, never a change on the host.
   - `failed config`: a variable of the host is missing or wrong, or the new image's libpq is too old (the image,
     so a new commit).
   - `failed owner`: no connection as the owner, or the role is not the database's owner: the host or the database.
3. **Restore point**, only when the plan has a pending migration: a physical copy of the running database
   (ADR-618 section 1).
   Red: nothing changed; the commit is not marked (the host is at fault) and is tried again.
   A
   release with a pending migration never goes on without its restore point, in every environment: step 6 has no
   other way back.
   Without a pending migration no backup is taken.
4. **Stop** the running hub: exactly one hub process per database (hub-operation.md §1).
5. **Migrate**: `agent-hub migrate` from the new image.
   It prints `applied <n>` or `unchanged <n>`; every pending
   file is applied in one transaction.
   Correction of 2026-12-14: a file with the header `-- transaction: none` runs after that transaction, outside one; the runbook ([platform-release.md](../runbooks/platform-release.md) step 5) says what a red step 5 means then.
   Red (`failed <step>`): the transaction is rolled back, the schema is the old
   one; start the previous image and mark the commit.
   With a file of `-- transaction: none` pending, an index of its unfinished build (invalid, or valid but unrecorded) may remain beside the old schema; it is harmless to the previous image, and the next migrate drops it and builds it again.
   No restore is needed.
   The one exception is a connection that
   breaks during the commit of that transaction: `failed migrate` is printed although the migration may be applied,
   so after a red step 5 of a release whose plan (step 2) had a pending migration no image starts until a second
   read of the plan decides the way back.
   `migrate --plan` takes no lock and sees only committed rows, while the
   migrate transaction holds the advisory lock `MIGRATE_LOCK` of `agent_hub.db.migrate` until it has ended on the
   server - also after its client lost the connection.
   So the timer first waits until no backend holds that lock
   in the hub's database (`pg_locks` with `locktype = 'advisory'`, `database` the hub database, `classid = 0`,
   `objid = 742180100`, `objsubid = 1`), at most two minutes; a lock still held then counts as an unknown answer
   (below), and the timer keeps checking.
   Only once the lock is free does it run `migrate --plan --list` of the new
   image:
   - the same pending versions as in step 2: rolled back, start the previous image as above;
     with a file of `-- transaction: none` among them it also means that its build did not finish, which may leave such an index;
   - nothing pending any more: the migration is applied, take the way back of step 6 for an applied migration
     (restore point, then the previous image);
   - anything else - the lock still held after two minutes (for example a backend whose client is gone stays idle
     in its transaction until the server notices), the lock check or the plan red (the database is still
     unreachable, or a fault of the host that stays), or another set of pending versions: whether the migration is
     applied is unknown.
     No image starts,
     the hub stays stopped, the timer raises an alert that says so and repeats the lock check and the plan until
     they answer; a fault that stays needs a person.
     Meanwhile no newer head of the branch starts a release.
     A release whose step 2 had nothing pending needs no second read: its schema did not change (apart from the
     one-time widening of `hub.schema_version.version`, which the previous image accepts).
6. **Start** the hub of the new image and **check** it: `GET /v1/health`, and the checks of the stack.
   Red without a
   migration in step 5: start the previous image on the same database.
   Red after a migration was applied: the way
   back restores the restore point of step 3 and then starts the previous image; writes since step 3 are lost
   (ADR-504 section 8).
   The restore is required, not an option: `agent-hub serve` does not read the schema version,
   so the previous image would start on the newer schema without complaint and run on a schema it was not built
   for (only its `migrate` refuses, with `failed checksum`).
   The commit is marked in both cases.

A marked commit is not tried again.
The environment stays on its previous commit until the branch has a new head -
except while the second read of step 5 has no answer: then it runs no hub at all until that read decides.

### 6. Runner devices follow the hub of their environment

A runner device belongs to exactly one environment (section 4).
It follows the release of that environment without
a person: the device itself fetches the commit its environment's hub runs and releases to it with
`scripts/release/runner_update.py` (ADR-618 section 2, all phases, each only for the component the commit changes:
no runner change, no restart).
Three rules:

- The device follows **the hub, not the branch**: its target is the commit the hub of its environment runs.
  So the
  hub is always first (hub-operation.md §1), and a commit whose hub release turned red never reaches a device.
- The device **pulls**.
  No host of an environment holds a key to its devices, and nothing outside a device starts
  its release.
  This is the signed pull deployment ADR-618 left open as its deviation from
  [E-50](../KONZEPT.md#e-50).
- A device release that turns red takes the device's way back (ADR-618 section 2); the device marks the commit and
  does not try it again.

Built for production on 2026-12-25: the rollout orders one device after the other, and a service on the device proves the approved release and installs it ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 14).
Not built yet for DEV and STG, whose releases carry no approval the device could prove: their devices are released with `runner_update.py` as ADR-618 section 3 describes, after the hub.
Which devices belong to DEV and to STG is a decision of the owner, taken outside this repository.

## Consequences

- Production runs what `main` holds, and `main` gets only what `staging` holds.
  That it also ran on STG is the check
  of the person who merges `staging` -> `main` (the checklist of the release pull request): nothing in this
  repository waits for the STG release, so a merge right after the `staging` merge, or after a red STG release,
  ships a commit STG does not run.
- A red release needs no person to keep the environment up: the previous commit keeps running.
  It needs a person, or
  a session, to bring the fix as a new commit along the same path.
  The one exception is a red migrate whose outcome
  stays unknown (section 5, step 5): the hub stays stopped and the alert brings in a person.
- A migration reaches production only after it ran on the DEV and the STG database.
  Their data differ from
  production's; a migration that depends on data is checked there only as far as their data go.
- An account, a passkey, an organization, a device pairing and an operator enrollment exist per environment.
  Nothing
  moves from one environment to another except commits.
- The host side (the timer, the three hosts, DNS, certificates, the registrations of section 4) is outside this
  repository, in the operator's infrastructure repository.
- Open, as named in section 6: the update of the devices of DEV and STG by themselves, and the device assignment to DEV and STG.
- Open, settings of the repository that only its administrators change: the branch protection of `staging` (as
  `main` has it: no direct push, so that every commit of a release pull request came through a reviewed pull request
  to `develop`), `platform-release-source` as a required check of `staging` and `main`, and closing the old release
  pull request `develop` -> `main` (section 3).
- A pull request the automation opens with the workflow token starts no workflow run by its opening.
  The source
  check of a release pull request first runs when a person marks the draft ready, edits or reopens it, or with the
  next push to its head branch; the suites of section 3 first run with that push or a reopening, and until then the
  push run of the same commit on the head branch is their test evidence.
- The release pull requests are merged with a merge commit, never squashed: the automation compares the branches by
  their commits, and a squashed release would leave the base without the head's commits, so a release pull request
  would open again after every push.
  That is a setting of the repository as well.

## Amendment 2026-12-12: production only after two device approvals

Corrected on 2026-12-14 by the [Correction](#correction-2026-12-14-two-valid-approvals-from-whitelisted-keys) below:
the requirement of two different approver devices in this amendment no longer holds.
Corrected again on 2026-12-21 by the [Correction 2026-12-21](#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key) below: one valid approval from an allowlisted key is enough.
The text of the amendment stays as it was decided, as its record.

The owner, 2026-12-12 (in translation): production may only be rolled out after two SSH approvals from two different
approver devices.
This replaces, for production only, the parts of this decision that make a merge into `main` the
release of production (the summary, sections 2 and 3 and the Consequences, as far as they speak of production).
DEV
(`develop`) and STG (`staging`) follow their branch by themselves today, without approval; a two-key gate for all
environments is planned (owner decision 2026-12-12, designed and built in a task of its own).

- A merge into `main` by a person is not the release of production.
  `main` stays the branch of production: production
  runs commits of `main` only, and they reach `main` only through the release pull request `staging` -> `main`.
- The host of production runs no release timer: it is switched off, and production does not follow the head of `main`
  by itself.
- An operator releases a commit of `main` to production by hand, with the steps of section 5, and starts only after
  two SSH approvals of that commit from two different approver devices.
  A release back to an older commit is a
  release as well.
- The workflow `agent-core-prd.yaml` stays disabled.
- Open: no tool for the two device approvals exists yet.
  Until it does, a production release is a manual step of an
  operator after the two approvals.
- Open: the body the release automation writes for the release pull request `staging` -> `main`
  (`.github/workflows/auto-release-pr.yaml`) still says that merging releases to production, which follows `main` by
  itself.
  That workflow is pinned (`tests/platform/test_ci_start_rule.py`), so its text changes in a pull request of
  its own with the owner's review and a new pin; until then the amendment above is what holds.

## Correction 2026-12-14: two valid approvals from whitelisted keys

Superseded on 2026-12-21 by the [Correction 2026-12-21](#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key) below: production needs one valid approval from an allowlisted key, no longer two.
The text of this correction stays as it was decided, as its record.

The owner, 2026-12-14 (in translation): remove the rule; what is required is exclusively two valid approvals, there is
no rule that they must come from two devices or two persons, the only requirement is two approvals from whitelisted
keys.
This corrects the [Amendment 2026-12-12](#amendment-2026-12-12-production-only-after-two-device-approvals) and the
status line at the top of this decision.
Everything else of the amendment holds, as the points below restate it.

- Production is released only after exactly two valid approvals of the commit from whitelisted keys.
- Nothing requires the two approvals to come from two different devices or from two different persons.
- A merge into `main` by a person is not the release of production, and no production rollout starts by itself.
- The host of production runs no release timer: it stays switched off, and production does not follow the head of
  `main` by itself.
- An operator releases a commit of `main` to production by hand, with the steps of section 5, and starts only after
  the two approvals of that commit.
- Open: no tool for the two approvals exists yet.
  Until it does, a production release is a manual step of an operator after the two approvals.
- DEV (`develop`) and STG (`staging`) follow their branch by themselves today, without approval; a two-key gate for all
  environments is planned.

## Correction 2026-12-21: one valid approval from an allowlisted key

The owner, 2026-12-21 (verbatim): „wenn der rollout durch ist, bitte die rollout bedingung von 2 signaturen auf 1 signatur ändern, wir führen später wieder 2 signaturen ein, aber aktuell reicht 1.“
In translation: once the rollout is through, change the rollout condition from 2 signatures to 1 signature; we will introduce 2 signatures again later, but for now 1 is enough.
This corrects the [Correction 2026-12-14](#correction-2026-12-14-two-valid-approvals-from-whitelisted-keys) and the status line at the top of this decision.
It holds from the end of the production rollout that was under way when the owner decided.
Everything else of the correction of 2026-12-14 holds, as the points below restate it.

- Production is released only after one valid approval, a signature of the commit by an allowlisted key.
- The allowlisted keys are the whitelisted keys of the correction of 2026-12-14; nothing requires the approval to come from a particular device or person.
- A merge into `main` by a person is not the release of production, and no production rollout starts by itself.
- The host of production runs no release timer: it stays switched off, and production does not follow the head of `main` by itself.
- An operator releases a commit of `main` to production by hand, with the steps of section 5, and starts only after the approval of that commit.
- Open: no tool for the approval exists yet.
  Until it does, a production release is a manual step of an operator after the approval.
  Amended by [ADR-2207](2207-one-approved-release-publishes-the-hub-and-its-runner-package.md) (proposed 2026-12-23): the tool is the approval page of agent.dfx.swiss with the device's deploy gate ([production-release-without-ssh.md](../runbooks/production-release-without-ssh.md)); until it is switched on on the device, the manual step stays.
- Two approvals are to return later, by a new decision of the owner; until then one is enough.
- The one-step release of this repository ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md)) needs one approval as well (amended on 2026-12-24).
- The other proposed designs keep their two approval keys ([ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md), the planned two-key gate); they do not set the rule of today's manual release.
- DEV (`develop`) and STG (`staging`) follow their branch by themselves today, without approval; a two-key gate for all environments is planned.
