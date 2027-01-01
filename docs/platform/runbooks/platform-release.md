# Runbook: platform release (hub and runner devices of an environment)

Scope: how a commit reaches the hub and the platform runner devices of one environment
([ADR-758](../adr/758-three-environments-each-follows-its-branch.md), [ADR-618](../adr/618-platform-release-in-minutes.md)).
There are three environments, one branch each: `develop` → DEV (`dev-agent.dfx.swiss`), `staging` → STG
(`stg-agent.dfx.swiss`), `main` → production (`agent.dfx.swiss`).
An environment runs commits of its branch only.
The
hub comes first ([hub-operation.md §1](hub-operation.md#1-operating-rules)).

**In DEV and STG a merge is the release today.**
Nobody starts one: on the host of each of the two a timer reads the
head of the environment's branch and, when the hub runs another commit, builds the hub image of that commit and
switches to it (§0).
Today nothing waits for a person or an approval after the merge.
Planned: a two-key gate for all
environments (owner decision 2026-12-12).

**Production is released only after one approval:** one valid approval of the release commit from an allowlisted key, from any device and any person (owner decision of 2026-12-21, [ADR-758 correction](../adr/758-three-environments-each-follows-its-branch.md#correction-2026-12-21-one-valid-approval-from-an-allowlisted-key)).
From 2026-12-14 to 2026-12-21 two valid approvals were required; the owner will introduce two approvals again later.
A merge into `main` is not the release of production.
The release timer of the production host is off; an operator
releases a commit of `main` by hand with the steps of §0, and only after the approval of that commit.
The release without SSH, one approval of the merged commit on the approval page and the device's gate deploying it,
is not yet switched on on the device:
[production-release-without-ssh.md](production-release-without-ssh.md).
The one-step release, one approval before the merge on the page of the release pull request:
[one-step-release.md](one-step-release.md).
It also says how a person releases with open conditions, and how a release merged on GitHub is rolled out.

A commit reaches `staging` and `main` only through
the release pull requests `develop` -> `staging` and `staging` -> `main`, which only the release automation opens
(`.github/workflows/auto-release-pr.yaml`); never open one by hand or from a session.

The runner devices of an environment follow the commit its hub runs (ADR-758 section 6).
In production a device installs the approved release by itself when the rollout orders it (§2.4).
In DEV and STG, and once per device to set that up, the devices are released with the release command of §1, which
lives with the hub stack in the operator's infrastructure repository and fetches the device side,
`scripts/release/runner_update.py`, from the release commit itself.
It ships only the commit the environment's hub
runs, to the devices of that environment.

## 0. The hub's release, step by step

In DEV and STG the host's timer runs these steps in this order for the head commit of the environment's branch.
In
production the timer is off: an operator runs the same steps by hand for the release commit, and starts only after
one valid approval of that commit from an allowlisted key (the path without SSH: [production-release-without-ssh.md](production-release-without-ssh.md)).
The
running hub serves until step 4.
A step that turns red ends the release (step 5 first decides its way back, below).
In DEV and STG a commit that is at fault is marked on the host and not
tried again - the next head of the branch is the next attempt; a red plan (step 2) is marked only when it repeats,
and a failure of the host (step 3) marks nothing: the timer tries the same commit again on its next run.
In
production the operator decides the next attempt, and every attempt needs the approval of its commit.
2026-12-14: release production only from a commit that carries #1224, whose `agent-hub migrate` records the drop of #1133 without running it; no step by hand, and never insert its row before the release ([hub-storage.md §8](hub-storage.md#8-the-drop-of-1133-and-production-no-operator-step)).

- #: 1
  - Step: source and hub image of the commit, built beside the running hub
  - Red means: nothing changed; the commit is marked
- #: 2
  - Step: `agent-hub migrate --plan --list` from the new image (owner connection, read-only): `plan <applied> <pending>` and the pending versions
  - Red means: exit 1 with `failed <step>`; nothing changed.
    A broken connection can give `failed owner` or `failed checksum` once, so the commit is tried again on the next run and marked only when the same `failed <step>` repeats (then an alert).
    Where to look: `failed checksum` (the image lacks an applied migration, or a name or checksum differs) and `failed files: <rule>: <file> ...` (the image's migration files; the line names the rule and every file that breaks it, both files of a duplicate number): the commit, fixed by a new commit, never on the host; `failed config`: a variable of the host, or the new image's libpq is too old;
    `failed owner`: the owner connection or role, the host or the database
    The plan runs no migration, so a migration's own refusal (`failed migrate: <message>`, SQLSTATE `HM001`) shows only in the step that applies the migrations: its message names the tables and counts a person settles before the migration can run.
- #: 3
  - Step: only with a pending migration: a restore point, the physical copy of the running database (ADR-618 section 1)
  - Red means: nothing changed; the commit is not marked.
    A release with a pending migration never goes on without its restore point, in every environment
- #: 4
  - Step: stop the running hub (exactly one hub process per database)
  - Red means: the old hub keeps running: start nothing new
- #: 5
  - Step: `agent-hub migrate` from the new image: `applied <n>` or `unchanged <n>`; all pending files except those with the header `-- transaction: none` in one transaction
    Then, after its commit, each pending file whose header holds `-- transaction: none` outside a transaction, statement by statement (an index built concurrently, which blocks no writer of its table; under the advisory lock `OUTSIDE_LOCK`, `objid = 742180105`, which the run takes before its transaction and holds to its end, each statement with the 60 s lock timeout).
    A second run started meanwhile waits for that lock up to the lock timeout (60 s), also while the first one builds its indexes, applies nothing in that time and then ends `failed lock`; run it again once no backend holds `OUTSIDE_LOCK` any more.
    Migration `20261214164819_routing_indexes` builds five indexes this way, three of hub.audit and two of hub.session_transition.
    In the measurement of its pull request (12 million audit rows, 10 GB; 5.4 million transitions, 402 MB; cold) the first four took 6.4 s, 6.4 s, 1.7 s and 0.8 s, and the file with them 10.5 s; each build of hub.audit reads the table about twice.
    The fifth, `audit_task_action`, was added later and measured on another copy (12 million audit rows in 5.5 GB; cold): 3.4 s, where `audit_session_action` took 2.8 s, so expect about as long as each other build of hub.audit.
    Migration `20261226200200_event_expiry_index` builds one partial index of hub.event this way while the hub is stopped; it reads the rows of the table (14 GB on 2026-12-26, without their TOAST) about twice.
    No measurement of it exists; at the rate of the builds of hub.audit above it takes in the order of ten seconds.
    Migration `20261214231626_insert_vacuum_routing_tables` runs in the transaction of the other files: it sets storage parameters of hub.audit and hub.session_transition under a SHARE UPDATE EXCLUSIVE lock for the moment of the change, without a rewrite.
  - Red means: `failed <step>`; the commit is marked.
    Step 2 had nothing pending: the schema is the old one (at most the one-time widening of `hub.schema_version.version`, which the previous image accepts), start the previous image, no restore.
    Step 2 had a pending migration: start no image yet.
    Wait, at most two minutes, until no backend holds the advisory lock `MIGRATE_LOCK` of `agent_hub.db.migrate` in the hub's database (`pg_locks`: `locktype = 'advisory'`, `database` the hub database, `classid = 0`, `objid = 742180100`, `objsubid = 1`;
    the migrate transaction holds it until it has ended on the server, also after its client lost the connection), then run `migrate --plan --list` of the new image: the same pending versions as in step 2 - rolled back, start the previous image, no restore; nothing pending any more - the connection broke during the commit and the migration is applied, take the way back of step 6;
    anything else (the lock still held after two minutes, the lock check or the plan red, or other pending versions) - unknown whether it is applied: keep the hub stopped, alert that it is stopped, repeat until they answer; a fault that stays needs a person, and no newer head starts a release meanwhile
    With a file of `-- transaction: none` among the pending versions, "the same pending versions" also means that its build did not finish: an invalid index, or a valid one whose version is not recorded, may remain; it is harmless to the previous image, and the next `agent-hub migrate` drops it and builds it again.
    One case of "other pending versions" is decided: only versions of files with `-- transaction: none` are pending, the others are applied (the transaction committed and such a file stopped, for example at its lock timeout).
    Then wait, at most two minutes, until no backend holds `OUTSIDE_LOCK` either (`objid = 742180105`), and run `agent-hub migrate` of the new image again: such a file drops what the stopped build left and builds it again.
    `applied <n>`: go on with step 6; red again: take the way back of step 6.
- #: 6
  - Step: start the hub of the new image and check it (`GET /v1/health` answers `200`, the checks of the stack; once the image build passes the commit, `commit` of the answer equals the release commit - `unknown` is no reason for red, §0.1)
  - Red means: the commit is marked.
    Without a migration in step 5: start the previous image on the same database.
    After an applied migration: restore the restore point of step 3, then start the previous image; writes since step 3 are lost.
    Never start the previous image without that restore: `agent-hub serve` does not read the schema version and would run on the newer schema

An environment whose release turned red keeps running its previous commit - except while the outcome of a red
step 5 is unknown: then it runs no hub until the second read of step 5 decides.
Each environment has its own database,
keys and registrations ([hub-operation.md §2](hub-operation.md#2-configuration-agent_hub_-fail-closed)): nothing of
production is ever used in DEV or STG.

### 0.1 Which commit runs

Check which commit the hub of an environment runs with its health answer, anonymously:

```sh
curl -fsS https://dev-agent.dfx.swiss/v1/health
# {"ok":true,"version":"0.1.0","commit":"<40 hex>"}
```

`commit` is the full SHA of the commit the running hub image was built from: the image carries it as
`AGENT_HUB_COMMIT`, set from the build argument of step 1 (the hub's `RELEASE_COMMIT`, §1.1), so the way back of
steps 5 and 6, which starts the previous image, also reports the previous commit.
In DEV and STG, `commit` equals the
head of the environment's branch (`git rev-parse origin/develop` for DEV, `origin/staging` for STG) once the timer has
released it; another commit means the release is still running or turned red and the hub runs the commit before
(§0).
In production, `commit` equals the commit of `main` an operator released after its approval; it may
be behind `origin/main`.
`"unknown"` means the image was built without the commit: a fault of the image
build, not of the hub - the hub serves normally, and the image build of the stack must pass the commit.
`version` is
the same on every environment and release and says nothing about the commit; the `commit` of `/build-manifest.json`
describes the web files, not the running hub process.

**Order of the image build change, per environment.**
A hub from before the setting `AGENT_HUB_COMMIT` refuses it like
every unknown `AGENT_HUB_*` name and does not start (`… is not a hub setting`); step 2 does not see it (`migrate` reads
no hub settings), so step 6 turns red and, after an applied migration, the restore of step 3 loses the writes since
then.
The image build of an environment therefore sets `AGENT_HUB_COMMIT` only once the environment's branch contains
the setting: DEV after its merge into `develop`, STG and production only after their release pull requests brought it
to `staging` and `main`.
The image build of each environment changes on its own, never all three at once.
A release
back to a commit from before the setting needs the image build without it.

### 0.2 Release order and the compatibility window

The hub of a release is released before the runners of that release ([hub-operation.md §1](hub-operation.md#1-operating-rules)).
The rule for every new check of the hub: a check that needs a field or a behaviour of a newer runner requires it only from a device that announced the feature of the runner that brings it (`Agent-Features`, `agent_hub.device.features`).
The registration of an older runner without that field then passes as it did before the check existed: that is the compatibility window.
Where letting an older runner pass would be unsafe, the hub refuses it with the code `runner_outdated`, never with a bare `params_invalid`.
Check H3b (`review_once`) is gated on the runner's feature `review.once`: the review comments of older runners pass.
A device that announced a feature and still leaves its field out runs a broken runner of the release, not an outdated one, and keeps the check's own code (H3b: `params_invalid`).
The checks H3a (`label_ci`) and H3c (`merge_release`) refuse every registration without their field, also from an older runner, with `runner_outdated`.
H3a refuses a `label_ci` without `person` the same way, which a runner from before #3317 sends.
Check H3e refuses a `github.update_pull_request` without `ready_target` with `runner_outdated` from a runner below version 7 or of an unknown version (ADR-1932, `policy.GATE_WORK_MINIMUM`): its own Ready rule would take the base's `review2_model`; a runner from 7 without `ready.hub` passes, and `MINIMUM` stays 6.
A device whose runner does not know `runner_outdated` reads the code it read for the same refusal before, by the operation's type: `params_invalid`, whose sentence names the missing facts, or `rights_denied` for a `github.merge`.
A runner that knows the code names the missing registration field when the hub's answer names one.
The answer names none when `label_ci` is there and only its `person` is missing, nor for the refusal of H3e by version; the session then reads a general reason.
`src/agent_hub/compat.py` lists every optional field of a registration with what the hub does without it.
`tests/platform/hub/operations/test_compat_window.py` fails on a field that is not listed.
It also fails on a listed optional or gated field without which the hub rejects the registration of a device that announced no feature.
It also fails on a gated field the hub does not require from a device that announced its feature.
It also fails on a refusal without a field the list marks as refused that is not `runner_outdated`.
The reason: on 2026-12-15 a hub released before its runners refused every `github.comment` of the older runners for 30 minutes with a bare `params_invalid`.

A hub release that drops the compatibility with an older runner (a check that refuses its operations with `runner_outdated`, or a raised runner version, §1.2 where it exists) needs every device of the environment on a runner that has the feature first.
Before such a hub release the operator checks which devices still run an older runner:

1. List the active devices that did not announce the feature, read-only with the hub's owner connection (the feature token from the pull request that adds the check, for example `code.runner_outdated`):

   ```sql
   SELECT id, kind, agent_version, updated_at FROM hub.device
   WHERE state = 'active' AND NOT ('<feature>' = ANY(features));
   ```

   Where no feature token marks the change, list them by the runner version instead; a device that named no version counts as older:

   ```sql
   SELECT id, kind, runner_version, updated_at FROM hub.device
   WHERE state = 'active' AND (runner_version IS NULL OR runner_version < <version>);
   ```

   `<version>` is the number the raise file of the change has in the merge order of `develop` (`agent_hub.device.runner_version`, "One file per raise").
   For the `person` of `label_ci` (check H3a) it is 118, the number of `PR-3317.json`.

2. On each device the list names, `runner_update.py plan --commit <release commit>` (§2) names `release.plan runner=switch` while its runner is older than the release.
3. Release the runners of those devices (§1, §2) and repeat step 1 until it lists none; only then release the hub.

A device that stays on an older release meanwhile keeps working for every check gated on a feature; for a check that refuses without its field it gets `runner_outdated` (or its former code) for exactly the operations that need the newer runner.

**A runner needs a hub at least of its own release once it reads the hub's decisions (ADR-820, runner version 19).**
A runner of version 19 or later takes its former settings - VM sizes, idle and queue times, warm pools, checkpoint
limits, the browser's limits and operator root - only from the device state's `decisions`; it holds no default.
Beside a hub without the field it leaves its running work alone and refuses new work (`decision_missing decisions`,
`runner.alert decision_missing`), so the hub of the release goes first, as always.
The release keeps the hub's `MINIMUM` at 6: a runner before 19 keeps working with its own former defaults, which the
hub's platform and kind defaults equal, and the hub refuses a decision of one such device and, while `MINIMUM` is
below 19, any platform or kind default other than the former runner default (`409 decision_ignored`); a
later release raises `MINIMUM` to 19 once every device, also an organisation's own, runs 19 (§1.2).
**Before a hub way back to a release older than the runners'** (§3, and the hub steps of §0) check which runners are
of version 19 or later; if any is, the way back stops new work on them until the hub is forward again:

```sql
SELECT id, kind, runner_version, agent_version FROM hub.device
WHERE state = 'active' AND runner_version >= 19;
```

Take the way back only when that list is empty, or accept that those devices start no new work until the hub runs a
release with `decisions` again (their running sessions go on); switching those runners back by hand (§2.3) first is
the other way.

## 1. What one release does

The table shows the release command, which still names a hub column: where the hub of an environment releases by
itself (§0), the command finds the hub on the commit already and its hub phases keep it.
A release touches only the components whose files it changes (§1.1): publishing a commit does not mean the runners need
a change.
Each phase below runs only for what the plan names.

- Phase: check
  - Hub: the infrastructure checkout is clean and merged; the scripts of the commit load
  - Runner devices: -
- Phase: adopt
  - Hub: -
  - Runner devices: every device: one not yet in the release layout switches over itself, without a restart (§2.1); a switched-over device answers `state=adopted`
- Phase: plan
  - Hub: the hub's running commit against the release: hub, web, model catalog, migrations; the stack files against the running stack
  - Runner devices: each device decides for itself: the runner against `current`, each image against the commit it was built from
- Phase: stack
  - Hub: only when the hub or its stack changes: the stack files of that checkout go to the hub host
  - Runner devices: -
- Phase: preflight
  - Hub: database and hub healthy
  - Runner devices: devices that change: `current`, free space ≥ 5 GiB, a hub connection, `doctor` without `fail` (run as the runner account with the daemon's environment as launchd builds it, §2; a `workvm_queue` `stuck` whose `granted_s` is at most 900 passes as a warning, `release.preflight workvm_queue_busy`, ADR-953)
- Phase: prepare
  - Hub: only when the hub changes: source and image of the commit, built beside the running hub (a stack change alone reuses the running image)
  - Runner devices: `releases/<commit>/` with its `.venv`, beside the running runner, only when the runner or an image changes
- Phase: hub
  - Hub: migration plan; a restore point only with a pending migration; switch; checks; red: way back
  - Runner devices: -
- Phase: runners
  - Hub: -
  - Runner devices: only devices whose runner changes - the first of them alone, then the others in parallel: drain, stop the daemon and its PostgreSQL, store clone, switch, `workvm install` when its own code changed, start, new hub connection, end of the drain; red: way back.
    Then, on a device with work VMs, the proof that a work VM starts (§2.5); red: no further device is switched
    A device whose runner does not change is not drained and not restarted
- Phase: images
  - Hub: -
  - Runner devices: golden and work image, each only when its bundle changes since it was built; the runner serves meanwhile.
    Then the host parts, each only when it differs, and the proof of §2.5 once more: `workvm install` ([work-vms.md §3](work-vms.md#3-installation-root-runner-device), on a device with work VMs) when its own code (`workvm_host`, §1.1) changed since the release it last ran with and the switch did not run it already,
    and Claude Code on the host ([runner-installation.md §1](runner-installation.md#1-prerequisites)) when its version is not the golden's pin (one that is there and does not answer counts as another version) or, on a device of the legacy path (its login browser exists), when it is missing;
    a stripped host without Claude Code gets none: rule [E-62](../KONZEPT.md#e-62), a device stripped per [ADR-538](../adr/538-a-runner-is-only-hardware.md) has none ([ADR-618](../adr/618-platform-release-in-minutes.md), amendment 2026-12-08)
- Phase: cleanup
  - Hub: -
  - Runner devices: devices that change, after their images: release directories other than `current`, `previous` and the release go

Every phase logs its duration; the last line names all of them, and one line per component names the decision.
Red stops the release: before the hub switch nothing changed, after it the hub or the device that turned red took its
way back and no further device is switched.
A device that stays on the old release keeps working for every check gated on a feature, and gets `runner_outdated` or its former code for a check that refuses without its field (§0.2); release again once the cause is fixed.

A green release ends with the new runner connected to the hub.
The owner's operational check of every release
([work-vms.md §4](work-vms.md#4-operation), "Operational check of every release") follows it on every device whose runner the
release restarted: `agent-runner doctor` shows `workvm_queue ok` 2, 5 and 15 minutes after the restart, and the audit
holds no `runner.alert` `workvm_start_wait` for the device since then.
The release does not wait for it; a device
that fails it is a fault of work VMs (work-vms.md §5), not a reason to release again.
A release that restarts no
runner needs no such check.

### 1.1 Which components a release changes

`scripts/release/components.py` of the release commit decides, from the files that differ between the commit a
component runs (its base) and the release commit; its docstring names exactly what each component is made of:

- Component: hub (with web, model catalog, migrations)
  - Base: the hub's `RELEASE_COMMIT` (what runs: `commit` of `GET /v1/health`, §0.1)
  - Changed by: `src/agent_hub/`, `src/agent_core/`, `web/` without its tests, lint, format and dev-server files and the agent guide `src/agent_platform/guide.md` its build serves, the `hub` extra and build metadata of `pyproject.toml`, `contracts/model-catalog.example.json`
- Component: hub stack
  - Base: the running stack commit
  - Changed by: the stack files of the infrastructure repository
- Component: runner
  - Base: the device's `current`
  - Changed by: every module the daemon can import (all of `agent_runner` and what it imports, transitively), every file of the `agent_runner` packages it loads and the data the other packages it loads declare (`[tool.setuptools.package-data]`), the files of its tree it reads while it runs (`images/workvm.yaml`, the slot template,
    and the work image sources its work VM service computes its source tag from and compares with the ready image: `images/workvm/`, `images/no-auto-updates-check.sh` and the work image's pins of `images/versions.json` (`workvm/image.py` `SOURCE_PINS`, equal to `RUNNER_PINS` of `scripts/release/components.py`: Node.js, PostgreSQL, Rust) - only on a device with work VMs;
    not the other pins, which only the `doctor` and `image build` commands read), the runner's dependencies
- Component: runner store migrations
  - Base: the device's `current`
  - Changed by: migration files (`.sql`) below `src/agent_runner/store/migrations/` the release has and `current` does not have the same: decides only the way back - a started daemon of such a release migrated the store, so a red switch ends with exit 3 instead of starting the previous release (§4 `way_back_migrated`).
    A release back to an older commit lacks migrations and migrates nothing: its way back is the normal one
- Component: golden
  - Base: the commit the ready golden was built from
  - Changed by: its part of the bundle: of `images/` its template `golden.yaml` and what its provisioning reads (`provision/`, `files/`, `harness/`, `orchestrator/`, `mcp.json`, `mcp-orchestrator.json`, `versions.json`) and the check its builder runs in the built image (`no-auto-updates-check.sh`), `src/agent_guest/`, the JSON contracts the guest validates, `src/agent_cli/__init__.py`,
    `src/agent_cli/keys.py`, and of the `src/agent_runner/` and `src/agent_platform/` trees the golden copies for its orchestrator tool what the tool or the guest loads (their import closures), and its builder `src/agent_runner/vm/golden.py` with the modules it imports, and what builds both images (all of `src/agent_runner/vm/`,
    `src/agent_runner/workvm/` and `src/agent_runner/config.py`) - a runner change elsewhere builds no golden
- Component: work VM installation (`workvm_host`, devices with work VMs)
  - Base: the commit `workvm install` last ran with (`<base>/.workvm-installed`)
  - Changed by: `src/agent_runner/workvm/cli.py` and the modules the installation uses with what they import (`config`, `errors`, `identity`, `vm/capacity`, `workvm/accounts`, `workvm/firewall`, `workvm/volume`)
- Component: work image
  - Base: the commit the ready work image was built from
  - Changed by: `images/workvm.yaml`, `images/workvm/` and the two files both images are made of, `images/versions.json` and `images/no-auto-updates-check.sh` (a change of the golden's own files builds no work image, and the other way) and its builder `src/agent_runner/workvm/image.py` with the modules it imports (the bundle filter of `vm/golden.py`, `vm/lima.py`, `workvm/shell.py`, ...),
    and what builds both images (as for the golden)
- Component: operator CLI (`agent-platform`: `src/agent_platform/` and what it imports), own-device package
  - Base: the hub's commit
  - Changed by: reported only: they are not delivered by a release

Everything else - documentation, tests, CI, tools, the web's lint, format, test and dev-server files - changes
nothing: a release of such a commit touches no component (after a device's first release through the command, whose
images have no build record yet and are built once, §2.1).
For the images the rule is: when in doubt, rebuild.
A rule may count a file that does not change an image - an
unneeded build costs build time and is safe - but must never leave out one that does, because a wrong "keep" would
leave a stale image in service.
A rule that rebuilds more than needed is therefore a hint, not a defect.
An unknown base (an image without a record) changes the component.
The release output shows every decision with the
first changed path: `component <name> <change|keep> base=<sha12> paths=<n> first=<path>` for the hub,
`release.component …` and `release.plan runner=<switch|keep> golden=<build|keep> workvm=<build|keep> host=<do|keep>`
per device (`host=do`: a host part of §2 differs - also after an exit 4 of a host part, so the same release again
finishes it on that device alone).

### 1.2 A release that raises the runner version

The hub gives no work to a device whose runner is below the runner version it expects ([KONZEPT E-89](../KONZEPT.md#e-89), [ADR-1299](../adr/1299-no-work-for-a-device-below-the-minimum-runner-version.md)).
A release whose commit raises `MINIMUM` (`src/agent_hub/device/runner_version.py`, the first one is #1299; since [ADR-1932](../adr/1932-the-minimum-runner-version-rises-for-vm-operation-only.md) only for VM operation) therefore releases its runners before its hub, an exception to "update the hub before the runners" ([hub-operation.md §1](hub-operation.md#1-operating-rules)).
A release that raises only `RUNNER_VERSION` keeps the usual order: its hub accepts the older runners.
An older hub ignores the header `Agent-Runner-Version`, so the new runners run under it as before, and when the new hub starts only the devices that did not get the runner are held back.
The release command lives with the hub stack in the operator's infrastructure repository, not here, and its phases put the hub before the runners (§1): it does not choose this order by itself.
The order an operator follows:

1. On each runner device, one at a time for the first and then the others, `runner_update.py all --commit <release commit>` (§2) while the hub still runs its previous commit.
2. Publish the runner package of the same commit for the organizations' own devices ([own-device-release.md](own-device-release.md) §2 to §4) while the hub still runs its previous commit.
3. Check that every platform device runs the release (`release.plan runner=keep` on a second `plan`, or the device list's `runner_version` is `ok` once the hub runs the release).
4. The hub's steps of §0 for the same commit.

The rule holds for every device, also a device an organization owns.
Such a device is not updated by `runner_update.py`: it installs the published package by itself ([own-device-release.md §5](own-device-release.md#5-what-devices-do): it checks the feed at most hourly and installs when no task runs, between 02:00 and 05:00 local time or after seven days of waiting).
Or its owner installs the package at once as on the first installation ([05-runner.md §16](../spec/05-runner.md#16-own-device-installation-without-a-terminal), [runner-installation.md](runner-installation.md)).
Until then the device gets no new work: a resting session with new work continues on another device of the workgroup or waits `device_outdated`, and the web device list (badge) and `agent-platform device list` show `below_minimum_version` with the running and the expected version, so the owner sees that the device must be updated.

In DEV and STG the host's timer switches the hub at the merge by itself (§0): there step 4 happens at the merge, so the runner release of steps 1 and 2 follows it at once, and until then the devices take no new work and the work waits visibly (`device_outdated`).
Together with #1284, which needs its hub with or before its runners: #1284 first (its hub, then its runners), then the runners of #1299, then the hub of #1299.
#1966 (ADR-820, WP-00) adds the raise file `runner_raises/ADR-820.json` (runner version 19, kind `vm`) and keeps `MINIMUM` at 6, and its runners need its hub's `decisions` (§0.2): its hub first, then its runners; an organisation's own device keeps working on its older runner until it updates itself.

### 1.3 Closing the devices and proving their release

A production rollout closes the runner devices for its release request, opens them again and proves what they run with the operator commands of the hub ([ADR-075 addendum 12](../adr/075-resource-choice.md)).
They run on the hub's host with the hub's environment, like `agent-hub migrate`, and talk to the database directly:

```sh
agent-hub release devices                                  # one JSON line: every runner device of the platform
agent-hub release pause  <device_id> <commit> <request>    # close it for new sessions
agent-hub release update <device_id> <commit> <request>    # let the closed device install the approved release
agent-hub release runs   <device_id> <commit>              # prove that it runs this release
agent-hub release canary <device_id> <commit> <request>    # run the release's canary task on the closed device
agent-hub release reopen <device_id> <commit> <request>    # open it again
```

`<commit>` is the release commit (40 lower-case hex), `<request>` the ID of the release request (64 lower-case hex).
`devices` prints `{"devices":[{"device_id","kind","state","online","connected_at","runner_commit","pause"}]}`; the others print one line.
`connected_at` is the time the device's newest connection began (null: it never connected); the line of `runs` for a connected device ends with the same time, `Connected since <time>.`
Every command may be repeated at any time, also in parallel.

| Exit code | `pause` | `reopen` | `runs` |
|---|---|---|---|
| 0 | the device is closed: for this request, by an operator before, or for a newer request | the device is open, or an operator or another request holds it closed and it stays so | the device is connected and runs exactly this commit |
| 1 | no such runner device, one of an organization, or another request holds it and the hub cannot prove which is newer | no such runner device, or one that belongs to an organization | not connected, another release, no commit named, no such runner device, or one that belongs to an organization |
| 2 | an argument or the hub's configuration is wrong | the same | the same |
| 3 | the database is not reachable or refused the work: repeat the call | the same | the same |
| 70 | an unexpected error, a defect of the command: the outcome is unknown, stop the rollout and report it | the same | the same |

A rollout of the platform never closes a device an organization owns: the commands refuse it with exit 1 and `devices` does not list it; it updates itself (§1.2).
A newer release request takes over the pause of an older one, never that of an operator: then the older request's `reopen` leaves the device closed (exit 0) and the newer one's opens it.
Newer is the request whose text was issued later.
When the hub does not hold both requests, `pause` ends with exit 1 and the device stays closed for the request `devices` shows as `pause.release`: once that rollout is over, `reopen` the device for that request, then repeat `pause`.
A rollout waits for `runs` by repeating it: exit 1 is normal until the new runner has connected.
When the runner restarts on the release it already ran, exit 0 alone proves no restart, and a runner that vanished still counts until the online window ends: the restart is over when `Connected since` is later than it.
A runner from before these commands names no commit, so the first release that brings them proves nothing about a device before that device runs it.
A device closed for new sessions keeps what runs on it (no drain, §2.2).

`update` lets a closed device install the approved release by itself (§2.4, [ADR-1821 section 14](../adr/1821-one-step-production-release-of-dfxswiss-agent.md#14-the-devices-install-the-approved-release)); the first call orders it, every further one answers how it stands.

| Exit code | `update` |
|---|---|
| 0 | the device installed the release and is connected with it |
| 1 | it refused, failed, passed a time limit (§2.4) or did not come back; the sentence says why and what runs now |
| 2 | an argument or the hub's configuration is wrong |
| 3 | the database is not reachable or refused the work: repeat the call |
| 70 | an unexpected error, a defect of the command: the outcome is unknown, stop the rollout and report it |
| 75 | no result yet: repeat the call |
| 76 | an operator closed the device: it stays as it is, go on with the next one |

An update that ended is not ordered again for the same request: remove the cause, then update that device with the release command of §1 or release again.

`canary` runs the one task the approving person created with the release on the named device ([ADR-1821 section 13](../adr/1821-one-step-production-release-of-dfxswiss-agent.md#13-the-canary-task-of-a-rollout)); it needs a hub that serves.

| Exit code | `canary` |
|---|---|
| 0 | the device made a commit that GitHub reports as verified |
| 1 | the canary failed, ended or cannot run on this device (for example a device of an organization); the sentence says why |
| 2 | an argument or the hub's configuration is wrong |
| 3 | the database is not reachable or refused the work: repeat the call |
| 70 | an unexpected error, a defect of the command: the outcome is unknown, stop the rollout and report it |
| 75 | no result yet: repeat the call |

Call it after `update` answered 0 for the device (after `runs` where the release command updated it) and before the first `reopen` of the rollout: a `reopen` that is done ends a canary that has not started.
A canary that ended or failed is not started again; a new one needs a new release request.
Once it is bound to the device ("The canary may start on the device now.") it ends within one hour while the hub serves.
Before that exit 75 means that the hub has no read of the canary branch from the last 180 seconds, so the rollout sets its own limit for the wait; the command itself never reads GitHub.
The command reads the release gate's trusted configuration (`AGENT_HUB_RELEASE_TRUST_DIR`) for the number of approvals in its audit row; when it cannot, it says so on stderr and counts none, and its answer and exit code stay the same.

After a rollout that ended early, open its devices with `reopen` and the same request, or as a platform operator with `agent-platform device resume` ([device-certification.md §5](device-certification.md#5-closing-a-device-for-new-sessions)).
Before you roll the hub back to a release from before the migration `20261224111851_device_release_pause`, open every device a release holds closed (`devices` shows `pause.release`).
The older hub knows no such pause: its overview shows a device closed by nobody, and an operator's `device resume` there fails on the check of the table, so the device stays closed.

## 2. A runner device's side

`runner_update.py <phase> --commit <sha>` as root, phases `adopt` (§2.1), `plan`, `preflight`, `prepare`, `switch`,
`images`, `cleanup` or `all`.
The central executor on the hub host is updated with the same script and the same phases, with the runner devices: on Linux it reads the executor's systemd unit instead of a LaunchDaemon, and builds no image there ([central-executor.md §12](central-executor.md#12-update-with-every-release), which also names the steps by hand until the release command lists the hub host).
Its setting `LOGIN_CONTAINER_IMAGE=sha256:<64 hex>` (`--set`, any other form is `conf_invalid`) names the login container image of a release that changes the login extra's Playwright version; only the hub host reads it, a Mac ignores it.
Every `agent-runner` command (among them `doctor`, `status` and the drain) and every
program from the daemon's `PATH` (`pg_ctl`, `claude`) that a step runs as the runner account runs with the daemon's
environment as launchd builds it for the LaunchDaemon: the account's `HOME`, `USER`, `LOGNAME` and `SHELL` from the account database, the plist's
`EnvironmentVariables` over them.
The installers write no `HOME` into the plist, and none is needed there: without
it in a step's environment Lima's `limactl` stops and `doctor` reports `lima_missing` and `vz_unavailable` on a
healthy device; an account the database does not know is red `account_unknown`.
Every command of a step, as root or as the runner account, runs in `/`, never in the working directory the release command started the script in: the runner account cannot read the administrator's home, and Python fails there in its import machinery (`PermissionError`, the plan of 2026-12-21).
`plan` fetches the commit into `<base>/repo.git` and runs its `components.py` as the runner account; the
other phases act on that plan: `prepare` is `not_needed` when nothing changes, `switch` is `unchanged` (no drain, no
restart) when the runner does not change - green only while the running daemon runs, else exit 3
`current_not_running` -, `images` builds only the images whose bundle changed and records each in
`<base>/components.json` (`{"golden": <sha>, "workvm": <sha>}`; a failed build records nothing, so the next release
builds it again).
A work image build the runner refuses with `workvm_image_exists` (an image of the same source tag was built the same day) counts as built when `workvm image list` of the release, with the release's templates, says that the ready work image carries the release's source tag (`state=current`).
The release then prints `release.images.workvm state=current build=exists image=<name>`, records the release in `components.json` and goes on green, cleanup included.
Any other refusal, and `workvm_image_exists` while the ready image is of other sources, missing or unreadable, stays red `image_workvm_failed`.
The golden has no such refusal on the release's path: a build without `--tag` takes the next free version.
A release builds from the release's own `images/golden.yaml` and `images/workvm.yaml`, whatever the
daemon's settings name; an image built or activated by hand ([golden-image-release.md](golden-image-release.md)) makes
the record wrong - remove its entry, and the next release builds it.
After the images, `images` takes the host parts
along (the release command calls it only on devices the plan changes, `all` the same; each part checks itself, so a
call again after an exit 4 does what is left; they also run after a failed image build, which is reported after them)
(`release.host workvm=<installed|current|not_installed> claude=<installed_<V>|current|absent> program=<installed_<V>|current|absent|left>`):
`workvm install --runner-account <account>` (no quota, #1855) as root with the
daemon's settings and the command of `current` (with `--exact` the source of root's own clone, §2.4), when the device has work VMs (below) and the installation's
own code (`workvm_host`, §1.1) changed since the release recorded in `<base>/.workvm-installed` (it keeps what exists
and adds what the release needs; its pf reload
pauses the work VMs' internet for seconds, work-vms.md §3), and `npm install -g @anthropic-ai/claude-code@<V>` as
the administrator the release command signs in as (`sudo` names them), into the daemon's `PATH`, when the `claude`
there is not the pin `<V>` of the release's `images/versions.json` or, on a device of the legacy path (its login
browser `<runner home>/ms-playwright` exists), when there is none - the plan then says `host=do` for that device
alone; a stripped device without it stays without (`claude=absent`, rule E-62).
The hub host has no npm: there the step writes the pinned native package to `/usr/local/bin/claude` instead ([central-executor.md §12](central-executor.md#12-update-with-every-release)).
A host part that is red after a failed image build with exit 4 as well is named on its own line `release.host state=red reason=<reason>`, and the build's failure stays the red line.
A host red with another exit code after a failed image build is the red line instead.
A device has work VMs when the daemon's settings carry the retired quota setting, the volume of the slot homes is mounted at `/var/agent-workvm`, or the wrapper `/usr/local/libexec/agent-runner-workvm-limactl` is installed; the release builds the work image and installs the work VM host part on all of them, never with a quota (#1855).
A volume made before #1855 keeps its quota until a person moves it with `workvm unquota` ([work-vms.md §3](work-vms.md#3-installation-root-runner-device)); the release never touches a volume.
Then, by the same rule as Claude Code (the second agent program's login runs only where the first program's login
runs, decision A of the ADR-1027 amendment), that program's login program: on a stripped device without it nothing
(`program=absent`, rule E-62; its doctor reports `program_login_cli` ok `stripped` there; a stripped device that
still has the link `host/bin/codex` keeps it at the pin like a left-over `claude`, so the strip removes the link and
its build folders, [runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device) step 4), otherwise the build of the release's
`scripts/macos-package/lock.json` `codex` for the device's system and architecture (`darwin-arm64`,
`darwin-x86-64`; the package's pin; `linux-arm64` for the central executor on the hub host, the golden's musl build of
`images/versions.json`, which a test keeps equal), downloaded as root, refused unless its SHA-256 is the pin's
(`program_digest`, nothing installed), installed root-owned 0755 at
`/Library/Application Support/DFXAgentRunner/host/codex-<sha12>/codex` and linked as `host/bin/codex` (the runner's
login command, an absolute path fixed in its code and no device setting), when that link does not point at the pin's build or it does not answer `--version` with
the pin; an architecture without a pinned build is exit 4 (`program_architecture`, `program_not_pinned`).
A device that updates itself (§2.4) leaves that program as it is (`program=left`): it gets nothing but its own release from GitHub ([E-93](../KONZEPT.md#e-93) point 11), and the next run of the release command brings the program to the pin.
It runs `workvm install` with every update, from the update service's own clone of the approved commit, never from the release's directory, which belongs to the runner account (`workvm_source`: that source could not be read; exit 4).
The version of Claude Code and the checksum of the service's script come from that clone too, so nothing the runner account can write chooses them.
A changed `EXTRAS` takes effect with the next
release that switches the runner.
When the switch changes the runner, the release command runs `workvm install` between the stop of the old runner and the start of the new one, never after it (§2.5).
Exit 0 green, 1 red before the switch (the old release runs on, started again if the stop got that far), 2 red
after the switch (the previous release runs again), 3 the daemon did not stop, could not be started again, the way
back failed or a fault left the switch's state unknown, 4 an image build or a host part failed (the new runner runs,
with the previous golden) or a step after a green switch failed - in `all`, or `images`/`cleanup` on their own while `current` is the release - (the new runner runs), 64 usage.
`images` builds only once
`current` is the release, or when the release does not change the runner (`not_switched` otherwise).
One run at a time per device (`/var/run/agent-runner-release.lock`): a run started while another
still goes on - after a dropped SSH connection - is red `busy` and changes nothing.
A switch to the commit `current`
already names is green only when the daemon runs and its store records a hub connection (at any time), and then ends a
drain left behind.
Every line is
`release.<phase> … seconds=<n>`, the last `release.green …` or `release.red phase=… reason=… exit=…`; the same lines go
to `/var/log/agent-runner-release.log`, and a step goes on to its end when the caller's SSH connection drops.
The red line keeps that form; where a reason has a cause to show, it stands on its own lines right before it (`release.images.<name>.output <line>`, `release.plan.output <cause>`, §4).

Settings: a device keeps none of its own, and none is read from or written on it (KONZEPT E-50).
The base directory
follows from the installed LaunchDaemon (it starts `<base>/current/.venv/bin/python`), the Python of new releases is
the one the running venv was made with (`pyvenv.cfg`), the rest has defaults.
Only the release command overrides them,
the same for every device, with `--set KEY=VALUE` (from its own settings, kept with the release command), in the form
a POSIX shell reads the same way (no space around `=`, a value with spaces in double quotes such as
`IMAGES="golden workvm"`, no `$`, backquote, backslash, single quote, control character or trailing comment; anything
else is `conf_invalid`): `RELEASE_BASE` (must match the plist), `PYTHON`, `EXTRAS`
(default `platform,login`; `login` and its Chromium only on a device that still has its login browser `<runner home>/ms-playwright` - a device stripped per [ADR-538](../adr/538-a-runner-is-only-hardware.md) has none and gets neither back, rule [E-62](../KONZEPT.md#e-62)), `IMAGES` (default `golden workvm`; the work image only on a device with work VMs, whose daemon settings carry
`AGENT_RUNNER_WORKVM_DISK_QUOTA_GIB` or whose volume of the slot homes is mounted at `/var/agent-workvm`), `HEALTH_TIMEOUT_S` (600, the window of the own-device
updater), `DRAIN_WAIT_S` (300, at most 900) and `REPO_URL`; `DRAIN_WAIT_S` + 30 s for the daemon's stop
+ 30 s for its PostgreSQL + `HEALTH_TIMEOUT_S` + 60 s stay below the 1200 s a drain holds (`conf_invalid` otherwise),
  and the health check of a switch ends at the latest 120 s before the drain would expire, so the way back stops an
  unhealthy new runner while the held operations still wait.
  The runner account, its home and the daemon's settings (its `PATH` finds `pg_ctl`)
  come from the installed LaunchDaemon.

### 2.1 Switch-over (by itself, on the first release)

A device installed as in [runner-installation.md §3](runner-installation.md#3-install) - its LaunchDaemon starts the
venv of its installation, an editable install of a clean checkout - needs no step by hand: phase `adopt` (the release
command runs it on every device before the plan; `all` runs it first) prepares the commit the daemon runs as
`<base>/releases/<sha>` (base: `agent-release` beside the runner home), points `current` to it and writes the plist
so that it starts `<base>/current/.venv/bin/python`.
Nothing restarts: launchd keeps the loaded definition until the
next switch starts the daemon again, and both paths run the same commit.
The images have no record yet, so the first
release that plans them builds both once.
A switched-over device answers `release.adopt state=adopted`; every other
phase refuses a device that is not switched over (`not_switched_over`).
`adopt` refuses a daemon that does not run
from a checkout (`adopt_source`) or from one with local changes (`adopt_dirty`) and changes nothing then.

The release command reaches a device over SSH as an administrator with `sudo` without a password; that access is set
up once when the device is installed ([runner-installation.md §3](runner-installation.md#3-install) step 5).
An
installed device is then one line in the command's device list, and no release needs a step on it.
That access and
the command's key and settings outside agent.dfx.swiss are an open deviation from
[E-50](../KONZEPT.md#e-50) (KONZEPT, Offene Abweichungen), closed by the signed pull deployment of D-1 (c); production has it with §2.4, which needs that access once per device.

### 2.2 Drain by hand

`agent-runner operations drain [--wait <seconds>]` (runner account, daemon settings; at most 900 s) stops the pipeline
from starting executors and waits until none executes: `runner.operations.drain state=drained`, or `state=busy
executing=<n> types=<…> oldest_s=<n>` (exit 1) when the wait ended first - a restart now ends those with `timeout`.
Test runs and the start and instructions of subagents (`test.run`, `subagent.request`, `subagent.instruct`) are neither waited for nor counted: the restarted runner takes them up again ([ADR-3021](../adr/3021-a-restart-never-throws-away-a-test-run.md)).
The drain lasts across a restart: `agent-runner operations resume` ends it once the restarted runner is healthy (a
release does that itself); a drain older than 20 minutes holds nothing.
While it lasts, accepted operations wait (log
`runner.operations drain_held`); the hub keeps them 30 minutes.
Only a new `test.run` starts all the same, because the restart does not end it.
A device whose running release is from before the
drain (its first release after the switch-over) switches without one (`drain=unsupported`): what still executes ends
with `timeout`, and an operation the new runner executes before a way back stays final in the store the old one starts
on (only a restore of `pg.before-release` by hand could run it once more).
A release back to a commit from before the
drain does not happen: such a commit has no `scripts/release/components.py`, so its plan ends red `plan_failed` and
nothing changes; going back that far is the way back by hand (§2.3).

### 2.3 Way back by hand

The link `previous` names the release before `current`.
On a device without work VMs, switch back with `ln -sfn <base>/releases/<previous> <base>/current`
as the runner account, then `sudo launchctl kickstart -k system/swiss.dfx.agent-runner`.
On a device with work VMs never do that alone: the previous release needs its own network boundary and slots before it starts, also when the number of slots is the same (§2.5).
There, follow all of this:

Take the release lock for all of it, so no release command and no update of §2.4 runs meanwhile.
macOS has no `flock` command; this holds the lock while the root shell it opens is open, and says `busy` when another run holds it:

```bash
sudo python3 -c 'import fcntl,os,subprocess as s;f=os.open("/var/run/agent-runner-release.lock",os.O_RDWR|os.O_CREAT,0o600);fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB);s.call(["/bin/bash"])' || echo busy
```

In that shell, `<n>` is the number of slots below which work VMs may run on.
`workvm install --runner-account <account> --plan` of the previous release names its slots (`step=accounts count=<slots>`), and `grep -c user= /usr/local/libexec/agent-runner-workvm-limactl` the installed ones.
With fewer slots than installed `<n>` is 0, because the runner would end every work VM when the installation fails; otherwise it is `<slots>`.

1. Drain as the runner account: `agent-runner operations drain --wait 300` (§2.2).
2. Ask as root with the daemon's settings: `workvm idle --from <n>` of the new release.
   When it answers `workvm_slots_busy`, also with `unknown`, nothing changed: end the drain with `agent-runner operations resume`, wait until the work VMs ended, and begin again.
3. Stop the daemon: `launchctl bootout system/swiss.dfx.agent-runner`, and wait until `launchctl print system/swiss.dfx.agent-runner` finds no service.
4. Ask the same again, because a work VM may have started before the stop.
   Busy or `unknown` now: start no runner and install nothing, because either could end that VM.
   Leave the daemon stopped, repeat the question until it answers `result=ok`, and only then go on.
   To give the way back up instead, wait for the same answer, then start the daemon as in step 6 without step 5.
5. Remove `<base>/.workvm-installed`, run `workvm install` of the previous release and link `current` to it.
   Without that record the next release installs its part again; with it, a release of the same installation code would start its runner beside the previous release's boundary.
   When the installation fails, ask `workvm idle --from 0`; start the daemon only when that is `result=ok`.
6. Start it: `launchctl bootstrap system /Library/LaunchDaemons/swiss.dfx.agent-runner.plist`, then `agent-runner operations resume` as the runner account.
7. Prove it as the runner account with `agent-runner workvm prove`, then close the shell.

A Mac with the update service (§2.4) begins no update of its own after that (`way_back_unapproved`) until a run of the release command noted its installation anew.

Its store stays the new one: the
runner store is forward-only ([ADR-504 §8](../adr/504-migration-ids-instead-of-numbers.md)).
A release whose runner
migration the previous release does not know needs a fix-forward release instead.
A green switch removes
`pg.before-release`; only after a switch that did not end green (exit 2 on the store the new runner left, exit 3
`way_back_migrated`) is it still there, until the next switch replaces it, for a restore of the store before that
switch: stop the daemon and its PostgreSQL (`pg_ctl -D <runner home>/pg/data -m fast stop`), move `pg` aside and
`pg.before-release` to `pg` as the runner account, link `current` to the release before (the link `previous` is only
written by a green switch) and start; what the new runner recorded since the switch is lost.

### 2.4 The update service: one step per Mac, once

In production a Mac installs the approved release by itself ([ADR-1821 section 14](../adr/1821-one-step-production-release-of-dfxswiss-agent.md#14-the-devices-install-the-approved-release)).
For that it needs the LaunchDaemon `swiss.dfx.agent-runner.update` and the list of the approval keys it accepts.

**Condition: nobody sets up the update service on any Mac until pull request #3053, the follow-up of #3016, and the proof of the work VMs (§2.5) are merged and live and the Review 2 of both is clean.**
Live means that production runs a release that contains both.
The Review 2 of the proof named two merge blockers after the merge; pull request #3120 repairs them, so the release must hold #3120 as well.
The Review 2 of #3120 named one more, which #3177 repairs, and #3186 closes the case #3177 left open: the release must hold both, and the Review 2 of #3186 must be clean.
When Review 2 names a merge blocker after the merge, the step waits for the release that holds its repair as well.
An earlier version of the service can start an update whose approval ran out while it waited, can start a stopped runner while a release command copies its store or leave it stopped after one, can end a process that is not its own, can end running work VMs when a lookup of their accounts fails, and can end green on a Mac that starts no work VM.
The release command before #3120 can start a new runner after its drain ran out and can end running work VMs on its way back.
Before #3177 the service can start a runner that a release left stopped because a work VM still ran, and before #3186 the release command itself can do so when launchd never confirmed the stop; that runner would end the VM.
The release must also hold #3362: before it the service took the runner's Python, and on a Mac whose runner uses a Python of the runner account (every production Mac on 2026-12-27) the command ends red with `update_python`.
Check it on the commit production runs, `<sha>`; without the line `ok`, leave `RELEASE_APPROVERS` empty and stop here.
The third line stands for #3177 and #3186, the fourth for #3362:

```bash
git show <sha>:scripts/release/self_update.py | grep -q '^def again' &&
  git show <sha>:scripts/release/runner_update.py | grep -q '^def noted_installation' &&
  git show <sha>:scripts/release/runner_update.py | grep -q '^def start_ends' &&
  git show <sha>:scripts/release/runner_update.py | grep -q '^def install_python' && echo ok
```

One ordinary run of the release command of §1 sets up both on every Mac:

1. Read the fingerprint of each approval key (a passkey the person signs in with, or a dedicated approval passkey) from the person who holds it, over a way outside the platform, and compare it with the one the hub's trust folder names.
   A fingerprint has the form `SHA256:` and 43 characters.
2. Set `RELEASE_APPROVERS` in the settings of the release command, several keys (at most 100) separated by a comma without a space: `RELEASE_APPROVERS=SHA256:<43 characters>`.
   A value of another form is `conf_invalid` before anything changes.
3. Run the release command for the commit production runs, or with a later release, once the condition above holds.
   A Mac without the service, or with another list, plans `host=do`, also when nothing else changes; it is not drained and its runner is not restarted for this.
   The line `release.host update=installed` proves it; a later run says `update=current`.
4. Check each Mac once:

```sh
sudo launchctl print system/swiss.dfx.agent-runner.update | grep -E 'state|last exit'   # last exit code 0
cat "/Library/Application Support/DFXAgentRunner/update/config.json"                      # the keys and this device's ID
ls -l "/Library/Application Support/DFXAgentRunner/update"                                # all owned by root
```

**The service's own Python.**
Root never starts a program, and never looks one up in a directory, that the runner account or anyone but root and the signed-in administrator can write.
So the service never uses the Python of the release's virtual environments, which may lie in the runner account's home (uv) or belong to an administrator (Homebrew).

- The release command installs one for it, the same on every Mac: the pinned CPython 3.12 build the runner's package ships, 25 MB to download and 69 MB on the disk, at `/Library/Application Support/DFXAgentRunner/update/python-<sha12>`, owned by root and writable by root alone.
  Its address and its SHA-256 stand in `runner_update.py` of the release (`UPDATE_PYTHON`), never in a file of the device.
- No step by hand is needed on a Mac, no package is installed first, and no setting names this Python: `PYTHON` (§2) is for the virtual environments of new releases alone.
  The Mac must reach `releases.astral.sh`, the server of the build's publisher; the build never comes from GitHub, where a device gets nothing but its own release ([E-93](../KONZEPT.md#e-93) point 11).
- The service needs Python 3.11 or later and the standard library, no other package; the release command proves that with the installed one before it loads the service (`UPDATE_PYTHON_CHECK`).
- A release that pins another build brings it with the next run of the release command, which loads the service again and removes the older one.
  It proves the new one, then stops the service, and changes nothing of it before launchd says it is gone.
  A damaged one of the same build is replaced in the same way, and stays when the new one cannot take its place.
  An update the Mac installs by itself keeps the Python it runs with, because it gets nothing but its own release.
  So a release that needs a newer Python than the Macs have goes through the release command first.

From then on every rollout updates the Macs without a command on them, and a release brings a new version of the service along.
An empty `RELEASE_APPROVERS` names no key and changes nothing on a Mac: the service there keeps the list it has.

- **Another key.**
  Set the new list and run the release command again; the service is loaded anew with it.
  A release the service installs never changes the list.
- **A lost or withdrawn key.**
  Remove the sign-in passkey or retire the dedicated one on the platform and take it off the hub's trust folder first, then replace the list on the Macs in the same way.
- **Ending it on a Mac.**
  `sudo launchctl bootout system/swiss.dfx.agent-runner.update` and remove `/Library/LaunchDaemons/swiss.dfx.agent-runner.update.plist` and the directory above; the next rollout then stops at this Mac with `service_missing`.
- **Where to look.**
  The release page and the output of `agent-hub release update` name the reason.
  On the Mac `result.json` in the same directory holds the state, the reason and the exit code of the last order, and `/var/log/agent-runner-release.log` the lines of the update itself.
  `installation` beside it names the approved release whose `workvm install` the Mac has, and what `current` named then; the way back of an update runs only that one.
  `floor` names the last release the release command of §1 started to install, and `floor` in `result.json` the last one the service did; the service takes no release older than either.
  `/var/log/agent-runner-update.log` is the service's own log: one line per order, one per minute while it waits (`state=waiting`), or why the service is not ready.
  `state=started` in `result.json` while no update runs and the release lock is held means that another release run is at work.
  A report can get lost, so after `not_started` the state in `result.json` counts.

| Reason | What to do |
|---|---|
| `service_missing` | set the service up (this section) |
| `service_not_ready` | its own files are damaged or writable by others: set it up again, see below |
| `not_started` | no start within 15 minutes: check the runner's connection, the LaunchDaemon, the service's log and `result.json` |
| `not_ended` | no end reported within 70 minutes after the start: it may still run, so read `result.json` and the release log first |
| `key_not_allowed` | the list on this Mac does not hold the approving key: compare the fingerprint, then set the list |
| `signature_missing`, `signature_invalid` | do not install by hand: find out where the approval was changed first |
| `approval_expired`, `approval_future` | approve again; for `approval_future` check the clock of the Mac |
| `commit_mismatch`, `tree_mismatch`, `other_device`, `order_invalid`, `order_unreadable` | do not install by hand: the hub handed out something nobody approved, or the file was changed on the Mac |
| `older_than_installed` | a newer release runs on the Mac or was last started there: ignore an old request, else compare the commits |
| `installed_unknown` | `current` names no release or could not be read for six minutes: §4, `not_switched_over` |
| `already_run` | this Mac tried this request before: release again, or use the release command of §1 |
| `fetch_failed` | the Mac did not reach GitHub in several tries over six minutes: check its network, then use the release command of §1 |
| `check_unanswered` | `git` or `ssh-keygen` gave no answer for six minutes: check the Mac's load and disk, then use the release command of §1 |
| `start_failed` | the update's process could not start for six minutes: check the Mac's load and memory, then as above |
| `busy` | another release run held the Mac for 20 minutes or installed another release: once it ended, compare the commits |
| `interrupted` | the Mac or the service ended during the update: look at the release log, then use the release command of §1 |
| `update_timeout` | the update hung for two hours and was ended: check that the runner runs, see below |
| another reason | a line of `runner_update.py`, see §4 (a `+` in it reads `_` here) |

- After `service_not_ready`: read the service's log, then run the release command of this section with the commit production runs and the keys; it writes every file of the service anew.
- After `update_timeout`, or exit code 3 in `result.json`: read the last lines of the release log, then `sudo launchctl print system/swiss.dfx.agent-runner`.
  The service starts a stopped runner itself, also after another release run gave the release lock back.
  It tries again every minute until that succeeds; until then the file `runner-owed` lies in the directory above.
  It starts none while `<base>/.switch-pending` exists: then act as §4 says for `switch_unfinished` before `sudo launchctl bootstrap system /Library/LaunchDaemons/swiss.dfx.agent-runner.plist`.

### 2.5 The slots and the proof of the work VMs

A runner counts its work VM slots once, at its start.
On 2026-12-26 a release ran `workvm install` after it had started the new runner, the installation added slots, and every device refused every work VM (`anchor_mismatch`) until its next restart, while the runner was healthy and connected.
Three rules prevent that:

- **Installed while no runner runs.**
  A switch runs `workvm install` of the new release while no runner runs, when its code changed or the settings now give fewer slots than are installed.
  Its way back runs the one of the previous release, but only when the new one had begun.
  An update the device starts itself (§2.4) does the same from root's own source, because a new runner beside the boundary of the release before would end the work VMs that run.
  When the runner runs on (phase `images`) and the installation changes the number of slots or makes an account anew, the runner is drained and stopped for it and started again, also when the installation failed (`release.restart commit=<sha12> drain=<…> state=running`).
- **No work VM ends for it.**
  With fewer slots `workvm install` ends what runs in the others.
  A runner that starts counts the fewer slots also when the installation failed, and beside the old boundary it ends every work VM.
  So the release command first asks both releases how many slots they set up (`workvm install --plan`) and whether a work VM runs beyond the smaller number, or in any slot when that is less than the installed number (`workvm idle --from <n>`): before the switch, after the drain and once the runner stopped.
  A work VM there is `workvm_slots_busy`, and nothing changes.
  When it started right before the stop and the number shrinks, no runner starts while it runs (exit 3).
  The same holds in any slot when the installation of the way back failed, or one in the phase `images` after it had changed the slot accounts.
  The look comes also when the service manager never confirmed the stop (`daemon_did_not_stop`), before the old runner is started again.
  Before it stops the runner for an installation, the command writes `<base>/.switch-pending`, and drops it once a start can end no work VM: beside it neither the update service (§2.4) nor another release command starts a runner.
  A slot account that was deleted looks like a lookup that failed, so it is `workvm_slots_busy` with `unknown` as well (§4).
- **Proved after the update.**
  On every device with work VMs the running runner proves with `agent-runner workvm prove` that its network boundary holds, that a new work VM of one core is cloned, starts and answers, and that the boundary still holds beside it; then the VM must be gone.
  A ready reserve VM does not count.
  This ends the phase `switch`, the phase `images` and every update of §2.4: `release.proof workvm=proven`.
  Without the proof the step is red with exit 4 (`workvm_proof_<cause>`, §4) and the new runner stays: a proof that fails takes no way back.
  The proof stays owed (`<base>/.workvm-unproven`): every later plan of the device says `host=do` until its runner proved it.
  What a red step stops depends on who calls it.
  A rollout of §1.3 orders one device after the other and stops, because `update` answers 1.
  The release command of §1 switches the first device alone, so its proof holds back all others; it switches those side by side, so a red one of them ends the release but not the switches that already run.
  A release whose commit is from before this proof answers `release.proof workvm=unsupported`.
  When test runs that outlived the restart hold the RAM, the disk or the slot the VM lacks, the answer after five minutes is `release.proof workvm=occupied` and the update goes on: the boundary holds, but the start of a new VM is not proven, so the proof stays owed.
  Run `agent-runner workvm prove` once those runs ended (at most 90 minutes) to see it; only the next update or `switch` of the device ends the owed proof.

Run by hand as the runner account it changes nothing: `agent-runner workvm prove` prints `runner.workvm.proof state=<proven|occupied|failed> cause=<cause|-> seconds=<n>` and ends with exit 1 when it is `failed`.
It takes about a minute, and waits up to five minutes for a device that is not ready yet and two for a VM that could not be deleted.

## 3. The hub's side

Before any way back of the hub, check the runners of version 19 or later (§0.2, ADR-820): a hub without `decisions`
makes them refuse new work.
The hub's way back follows the risk ([ADR-618 §1](../adr/618-platform-release-in-minutes.md)): no pending migration -
the previous image on the same database; a pending migration - the restore point the release took right before the
switch (a physical copy with `pg_basebackup`, its time follows the disks).
The daily backup and the organization exports
([export-restore.md §2](export-restore.md#2-export-regularly-and-before-every-risky-change)) are not part of a release.

## 4. Faults

- Line: `release.red phase=<phase> reason=not_switched_over`
  - Meaning: the plist does not start `current`: `adopt` did not run on the device
  - Action: run `adopt` (the release command does it first, §2.1)
- Line: `reason=adopt_source` / `adopt_dirty` / `adopt_plist` (phase `adopt`, exit 1)
  - Meaning: the running daemon is no editable install of a checkout, its checkout has local changes, or the plist could not be written; nothing changed for the daemon
  - Action: `adopt_source`: install the runner as in runner-installation.md §3; `adopt_dirty`: `git status` in that checkout; `adopt_plist`: the plist's directory
- Line: `reason=python_unknown`
  - Meaning: the running venv's `pyvenv.cfg` names no Python: the venv the daemon runs from is damaged
  - Action: install the runner again (runner-installation.md §3); nothing changed
- Line: `reason=browsers_unreadable` (exit 1)
  - Meaning: `<runner home>/ms-playwright` cannot be read, so the release does not know whether the device still has its login browser
  - Action: nothing changed; make the directory readable for root or remove it (a stripped device has none, runner-installation.md §7) and release again
- Line: `reason=plan_failed` (exit 1)
  - Meaning: `components.py` of the release gave no decision
  - Cause: the line `release.plan.output <cause>` right before it: the last non-empty line of its stderr (of its stdout when stderr has none; for a traceback the exception), the credentials of a URL shown as `***@`, as one line of printable ASCII of at most 400 characters; `exit=<code>` when it wrote nothing, `answer_unreadable <exception class>` when its answer was no decision
  - Action: nothing changed; run `git -C <base>/repo.git show <sha>:scripts/release/components.py | <python3.12> - --repo <base>/repo.git --to <sha> --base runner=<current>` as the runner account for the error
- Line: `reason=busy` (exit 1)
  - Meaning: another run on the device still goes on
  - Action: wait for its end in `/var/log/agent-runner-release.log`, then release again
- Line: `reason=current_not_prepared`
  - Meaning: the release `current` names has no `.release-prepared` (neither `adopt` nor `prepare` made it), and the release asks for it again; the script never rebuilds the release the daemon runs from
  - Action: nothing changed; release a newer commit, whose `prepare` builds a complete release beside it
- Line: `reason=switch_unfinished` (exit 3)
  - Meaning: `<base>/.switch-pending`: an earlier switch moved `current` and neither ended green nor went back; the store may still show the old daemon's hub connection.
    Or a run stopped the runner for an installation of the work VM part and did not end well (§2.5): then `current` is as before
  - Action: look at the device as for exit 3; once the runner of `current` is known to run with the hub (`agent-runner status` after its start), `operations resume`, point `previous` at the release before, remove `pg.before-release` and `.switch-pending`.
    On a device with work VMs start no runner before `workvm idle --from 0` answers `result=ok` (§2.3); when `current` is as before, leave `previous` as it is.
    When the runner of `current` runs with the hub and `current` is as before, the run was ended before the stop, or the stop was sent and never confirmed; then the runner may still end.
    So leave the drain and the file, and wait until `workvm idle --from 0` answers `result=ok`; then end the runner with `launchctl bootout` and ask `launchctl print` until it no longer knows it.
    Ask `workvm idle --from 0` again, because until then it could start a work VM; at `result=ok` start the runner as in §2.3 step 6, and remove the file once it runs with the hub
- Line: `reason=switch_record` (exit 1, or 4 once the runner runs the release: phase `images`, or the same step of `all`)
  - Meaning: `<base>/.switch-pending` could not be written, before the runner was stopped for an installation of the work VM part (§2.5) or before the link moved
  - Action: the runner of `current` runs, and its drain ended; check the disk and the rights of `<base>`, then release again
- Line: `release.switch record_left=<path>`
  - Meaning: `<base>/.switch-pending` could not be removed, although the run no longer needs it; the next switch is red `switch_unfinished`
  - Action: read how that run ended (its last line): when the runner of `current` runs with the hub (`agent-runner status`), check the disk and the rights of `<base>` and remove the file; else act as for that line first
- Line: `reason=daemon_did_not_stop` (exit 3)
  - Meaning: the service manager did not confirm in time (30 s) that the runner stopped.
    Without a line `release.switch … way_back=<old>` in the run's log it was the old runner, and nothing was switched or installed; with that line it was the stop of the way back, of the new one if it was started
  - Action: without that line the old runner was kept or started again (with `+bootstrap` its start failed); it may still end later, so look at the device as for exit 3 below.
    With that line `current` is still the new release (with `state=link` it may be the old one), no runner was started again, the drain holds and `.switch-pending` is there: act as for `switch_unfinished`.
    When a work VM ran that a start would end, the line is `workvm_slots_busy` with exit 3 instead
- Line: `reason=current_not_running` (exit 3)
  - Meaning: `current` names the commit, but the daemon does not run or its store records no hub connection; or the release keeps the runner (phase `plan`, which every release runs on every device, or `switch` with `unchanged`) and the daemon of `current` does not run
  - Action: as exit 3 below
- Line: `reason=way_back_unknown` (exit 3)
  - Meaning: the new release was started and unhealthy; after its stop neither release's `status` read the store's last hub connection, so the previous release was not started
  - Action: both daemons are stopped, the store is the new release's (`pg.before-release` the one before); `agent-runner status` of `previous` for the error, then start the previous release or fix forward (§2.3)
- Line: `reason=way_back_migrated` (exit 3, after `release.switch … way_back=none store=migrated from=<old>`)
  - Meaning: the new release adds runner store migrations, its daemon was started (the link had moved) and it did not start or connect in time (a failed link goes back with the clone, exit 2); its daemon migrated the store, which the previous release refuses (`migration_unknown`)
  - Action: `current` is the new release, its daemon stopped while the drain held (with `+daemon_did_not_stop`: it may still run - stop it first); read its `runner.err.log`.
    Fix forward: start it (`launchctl bootstrap system <plist>`); once it runs with the hub (`agent-runner status`), `operations resume` and finish as for `switch_unfinished`, or release a fixed commit after that.
    Or go back by hand (§2.3): put `pg.before-release` in place as the store, link `current` to the release `from=` names (not `previous`: only a green switch writes it), start - what the new daemon recorded is lost, and the held operations run once on the previous release
- Line: `reason=store_restore` (exit 3)
  - Meaning: the new release never started (its link failed) and `pg.before-release` did not become the store again
  - Action: the store is the new one or, while `pg.after-release` exists, there; put `pg.before-release` in place as the runner account, then start the previous release
- Line: `reason=workvm_install` / `workvm_source` (phases `switch` and `all`, exit 2)
  - Meaning: `workvm install` of the release ended red, or did not end in the time the drain left it, before its runner started (§2.5); the previous release runs again with its own installation
  - Action: the line `release.host workvm_install_output <cause>` before it names the reason; act as work-vms.md §3 says for it, then release again
- Line: `reason=switch_out_of_time` (exit 2)
  - Meaning: the drain and the steps after it left less than two minutes for the health check of the new runner, so it never started; the previous release runs again
  - Action: find in the release log what took so long, then release again; a shorter `DRAIN_WAIT_S` leaves more time
- Line: `reason=workvm_slots_unknown` (exit 1, or 4 in phase `images`)
  - Meaning: `workvm install --plan` of the release or of the previous one named no number of slots (§2.5)
  - Action: with exit 1 nothing changed, with exit 4 the runner runs on; the line `release.host workvm_plan_output` before it holds the error, correct what it names, then release again.
    When only the previous release cannot answer, go to the release by hand as §2.3 says for a way back, with the two releases exchanged
- Line: `reason=workvm_slots_busy` (phases `switch` and `images`, exit 1, 3 or 4, after the line `release.host workvm_idle_output`)
  - Meaning: a work VM runs in a slot that `workvm install` of the release, or of the previous one on the way back, would take away, or in any slot while the number shrinks (§2.5), or that could not be told (`unknown`)
  - Action: with exit 1 nothing changed, with exit 4 the runner runs on: close the device, wait until its work VMs ended, then release again.
    With exit 3 the runner was told to stop and the VM still runs: wait until it ended or end it, with `workvm idle --from 0` as in §2.3.
    Then ask `launchctl print system/swiss.dfx.agent-runner`: when the stop was never confirmed the old runner may still run.
    Then end it with `launchctl bootout`, ask `launchctl print` until it no longer knows it, and `workvm idle --from 0` again; start a runner only at `result=ok`.
    `<base>/.switch-pending` is there, so nothing else starts the runner.
    Without a line `release.switch … way_back=<old>` in the run's log `current` is as before: start its runner as in §2.3 step 6, remove the file once the runner has connected to the hub, and release again.
    With that line the new runner did not connect or never started: run `workvm install` of the previous release, link `current` to it and start it as in §2.3; finish as for `switch_unfinished`.
    With `unknown` because a slot account was deleted (`id -u <account>` finds none), no wait helps: act as the entry for phase `all` below says for it, and restart the runner right after that `workvm install`
- Line: `reason=way_back_unapproved` (phase `all`, exit 1)
  - Meaning: an update the device started itself found no note of root that names the approved work VM installation of the running release (§2.4): it is missing, or `current` was changed by hand since
  - Action: nothing changed; find out who changed `current`, then run the release command for the release, which notes it anew
- Line: `reason=installation_record` (exit 1 or 4)
  - Meaning: that note could not be written or examined
  - Action: the runner that ran goes on; check the disk and the directory `/Library/Application Support/DFXAgentRunner/update`, then release again
- Line: `reason=way_back_workvm` (exit 3)
  - Meaning: the previous release runs again, but its `workvm install` ended red, so nobody knows whether its network boundary holds
  - Action: run `workvm install` by hand as root, restart the runner, then `agent-runner workvm prove`; finish as for `switch_unfinished`
- Line: `reason=workvm_proof_<cause>` / `workvm_proof_unanswered` (phases `switch`, `images` and `all`, exit 4)
  - Meaning: the new runner runs, but did not prove that it starts work VMs (§2.5).
    `boundary`: its network boundary does not hold; `slots`: it counts no slot; `image`: no work image is ready; `volume`: the volume of the slot homes is away;
    `no_room`: no slot or memory for a VM within five minutes; `start`: the VM did not start; `delete`: the VM could not be deleted; `starting`: the runner still sorts its VMs after its start; `silent`: the runner did not answer within 15 minutes; `unanswered`: the command failed
  - Action: close this device for new sessions; which others go on says §2.5.
    `boundary`: `agent-runner workvm firewall check` names the problem; for `anchor_mismatch` restart the runner once, for another one act as work-vms.md §5 says.
    `start`, `delete` and `no_room`: `agent-runner doctor` and `runner.workvm` in the runner's log.
    Then `agent-runner workvm prove`; once it says `proven`, release again, which proves it once more
- Line: `reason=proof_record` (exit 1 or 4) / `proof_unreadable`
  - Meaning: `<base>/.workvm-unproven` could not be written or examined (§2.5)
  - Action: the runner that ran goes on; check the disk and the rights of `<base>`, then release again
- Line: `reason=restart_unhealthy` (phase `images`, exit 3)
  - Meaning: the runner was restarted for other work VM slots (§2.5) and did not connect to the hub in time
  - Action: as exit 3 below
- Line: `reason=workvm_install` / `workvm-installed_record` (phase `images`, exit 4)
  - Meaning: `workvm install` of `current` ended red, or its record could not be written; the runner runs
  - Action: read the install's lines in `/var/log/agent-runner-release.log` and act as work-vms.md §3 says for its reason; the next release that changes the device runs it again
- Line: `reason=claude_pin_unreadable` / `claude_admin_unknown` / `claude_install` (phase `images`, exit 4)
  - Meaning: the release's `images/versions.json` names no version; `sudo` named no administrator (the release command signs in as root); or `npm install -g` failed or left another version in the daemon's `PATH`
  - Action: the runner and the golden run; doctor warns `login_cli version_mismatch` until the next release installs it - sign in as an administrator, check `npm` in the daemon's `PATH` (runner-installation.md §1).
    The line before it says which: `release.host claude_install_output <npm's last output>` when `npm install -g` ended red, `release.host claude_found=<path|none> version=<version|none> wanted=<pin>` when the install ended green and the program the daemon's `PATH` finds first is another one (on the hub host the install goes to `/usr/local/bin/claude`, the first directory of the unit's `PATH`).
  - On the hub host, which has no npm and takes the pinned native package ([central-executor.md §12](central-executor.md#12-update-with-every-release)): `claude_pin_unreadable` also means that `images/versions.json` names no `https` address or no SHA-256 of that package.
    `claude_install_output` then holds what the new program answered instead of the pinned version, or the error of the write (`<error> errno=<n>`, for example a full disk); the program that was there stays, so free the disk or correct the pin and release again
- Line: `reason=claude_download` / `claude_digest` / `claude_archive` (phase `images`, exit 4, the hub host only)
  - Meaning: the native package `images/versions.json` pins could not be downloaded, is not the pinned one, or holds no program; the program that was there stays
  - Action: the new runner runs; check the host's way to the package's address, or the pin of the release, then release again
- Line: `reason=update_python` (phase `images`, exit 4)
  - Meaning: root does not start the update service's own Python (§2.4): the directory `/Library/Application Support/DFXAgentRunner/update`, one above it or the Python in it belongs to someone else than root or the signed-in administrator, or others can write there; or the Python does not start or lacks what the service needs.
    The line before it says which: `release.host update_python_output not_trusted` for owner and mode, else the last line the Python wrote, `exit=<code>` when it wrote none, or `not_started errno=<n>` when it could not be started at all.
    The release command checks a new Python twice: before it puts it in its place, where a failure removes it and leaves the service as it was, and once more in its place, where a failure leaves it there.
    After the second failure a service that ran is stopped when a Python of the same build was replaced; with a newly pinned build it goes on with its older Python.
    The runner's own Python is never the reason; a release from before #3362 ends so when that one belongs to the runner account
  - Action: the new runner runs; for `not_trusted`, `ls -lde` of that directory and each one above it shows whose it is.
    Find out who changed it, give it back to root with mode 0755, then release again, which installs the Python anew.
    For any other line release again once: that repairs a fault that passed and starts a stopped service.
    When the same line comes again, check the Mac's free disk and memory; when both are fine, the pinned build may not fit this Mac.
    Report the line and what `sudo launchctl print system/swiss.dfx.agent-runner.update` says, and leave the Mac as it is until the cause is found; a stopped service only means that the Mac does not update itself
- Line: `reason=update_python_download` / `update_python_digest` (phase `images`, exit 4)
  - Meaning: the pinned build of the service's Python did not come from its publisher's server, or what came is not that build; nothing of it was unpacked
  - Action: the new runner runs, the update service stays as it was; check the device's way to `releases.astral.sh`, then release again.
    For `update_python_digest` find out what changed the download, and never put a Python there by hand
- Line: `reason=update_bootout` (phase `images`, exit 4)
  - Meaning: launchd did not say within 30 s that the update service the release command stopped is gone: it is still loaded, or `launchctl` gave no clear answer; its files and its Python were not changed
  - Action: the new runner runs; `sudo launchctl print system/swiss.dfx.agent-runner.update` shows what holds it, then release again
- Line: `reason=update_install` (phase `images`, exit 4)
  - Meaning: the files of the update service or its Python could not be written or unpacked (§2.4); a service that was loaded may be stopped until the next release command
  - Action: the new runner runs; check the free disk and the directory `/Library/Application Support/DFXAgentRunner/update`, then release again
- Line: `reason=update_path` (phase `images`, exit 4)
  - Meaning: root does not look programs up in the daemon's `PATH` for the update service (§2.4): one of its directories, a link to it or a directory above it belongs to someone else than root or the signed-in administrator, or others can write there; a directory that does not exist is fine
  - Action: the new runner runs, the update service stays as it was; correct owner and mode of the directory, or take it out of the daemon's `PATH` (runner-installation.md §1), then release again
- Line: `reason=update_floor` (exit 1, or 4 in phase `images` once the runner runs the release)
  - Meaning: the release could not be noted beside the update service's configuration (§2.4)
  - Action: with exit 1 nothing changed, with exit 4 the images and the host parts stay as they were; check the disk and the directory `/Library/Application Support/DFXAgentRunner/update`, then release again
- Line: `reason=switch_too_late` (phase `all`, exit 1)
  - Meaning: an update the device started itself needed more than an hour before its switch, counted from its first start and with every wait for another release run, so it began none (§2.4)
  - Action: nothing changed and the release is prepared; find in the release log what took so long, then release again
- Line: `reason=older_than_installed` (phase `all`, exit 1)
  - Meaning: a release command started another release on the device after the update service had checked its order (§2.4)
  - Action: nothing changed; compare the two commits and release the newer one
- Line: `reason=workvm_slots_busy` (phase `all`, exit 1, 2, 3 or 4)
  - Meaning: the settings on disk give the device fewer work VM slots than it serves now (for example a larger memory reserve without a restart), or one its boundary blocks, and a VM runs; an update the device started itself ends none for that (§2.4).
    The line before it names the slot, or `unknown` when the processes could not be read, the installed slot wrapper names none of the slots of the settings or is an older one without their UIDs, that wrapper is gone while the boundary is installed, or an account the wrapper names or the boundary blocks did not answer `id -u` with its UID
  - Action: with exit 1 nothing changed, with exit 2 the previous release runs again: close the device, wait until its work VMs ended, then release again.
    With exit 3 the runner was told to stop and the VM still runs: act as the entry above says for exit 3; `.switch-pending` is there, also when `current` is still the previous release.
    With exit 4 the new runner runs and starts no work VM: end the VM of the named slot, then run `workvm install` by hand as root ([work-vms.md §3](work-vms.md)); the release command alone skips it when the installation's code did not change.
    When the wrapper names none of the slots, has no UIDs or is gone, `workvm install` by hand is the way in both cases.
    When an account does not answer, release again once `id -u <account>` answers; for an account that was deleted, `workvm install` by hand
- Line: `reason=workvm_slots_changed` (phase `all`, exit 1)
  - Meaning: the runner already runs the release, so it is not restarted, and the settings on disk give the device another number of work VM slots than are installed; the runner would not know the new boundary, end its work VMs and start none
  - Action: nothing changed: close the device, wait until its work VMs ended, run `workvm install` by hand as root and restart the runner right afterwards ([work-vms.md §3](work-vms.md)), then release again
- Line: `reason=workvm_check` (phase `all`, exit 1 or 3)
  - Meaning: the check of the work VM slots failed; the line `release.host workvm_check_output` before it holds the error
  - Action: with exit 1 nothing changed; correct what the error names in the daemon's settings, then release again.
    With exit 3 the check failed once the runner had been told to stop, which may be unconfirmed: act as `workvm_slots_busy` says for exit 3
- Line: `reason=workvm_idle` (phase `all`, exit 3)
  - Meaning: the way back of an update the device started itself could not install the previous release's work VM part, and the question whether a work VM runs failed as well; the line `release.host workvm_idle_output` before it holds the error
  - Action: the runner is stopped, and `.switch-pending` is there: act as `workvm_slots_busy` says for exit 3
- Line: `reason=update_config_untrusted` (phase `images`, exit 4)
  - Meaning: the configuration of the update service (§2.4) is a link, writable by others, not root's or not in the form a release command writes, so nobody knows whose approval keys it names; it stays as it is
  - Action: the runner runs; find out who changed it, then run the release command of §2.4 with the keys, which writes it anew
- Line: `reason=update_download` (phase `images`, exit 4)
  - Meaning: `self_update.py` of the release did not come from GitHub
  - Action: the new runner runs, the update service stays as it was; check the device's way to `raw.githubusercontent.com`, then release again
- Line: `reason=update_checksum` (phase `images`, exit 4)
  - Meaning: the downloaded `self_update.py` is not the file the release commit names, or the device's clone does not name it
  - Action: the new runner runs, the update service stays as it was; do not copy the file by hand - find out what changed the download or the clone, then release again
- Line: `reason=workvm_source` (phase `all`, exit 1 before the switch, when nothing changed, 3 or 4)
  - Meaning: a device that updates itself could not take the source of `workvm install` from the update service's own clone (§2.4), also not in three tries
  - Action: with exit 3 the runner had been told to stop already, which may be unconfirmed: act as `workvm_slots_busy` says for exit 3.
    With exit 4 the new runner runs; the work VM part stays as it was, because its installation did not start; check the device's way to GitHub and its free disk, then run the release command for this device
- Line: `reason=unexpected_<error>`
  - Meaning: a fault of the script or the device
  - Action: exit 1: nothing switched; exit 3 (during a switch): as exit 3 below; exit 4 (after a green switch, in `all` or in `images`/`cleanup` while `current` is the release): the new release runs - run `images` and `cleanup` again on their own
- Line: `reason=doctor_failed` (with `doctor_fail=<checks>`)
  - Meaning: a `doctor` check fails on the device (not a `workvm_queue` `stuck` whose queue granted a request its VM within 900 s, `granted_s`: that one is normal load, `release.preflight workvm_queue_busy`, ADR-953)
  - Action: fix it as in [runner-installation.md §4](runner-installation.md#4-agent-runner-doctor)
- Line: `reason=account_unknown`
  - Meaning: the account database does not know the runner account the LaunchDaemon names (`UserName`)
  - Action: compare the plist with the device's accounts; nothing changed on the device
- Line: `reason=hub_never_connected`
  - Meaning: the running runner never reached the hub
  - Action: `agent-runner status`, `doctor hub`
- Line: `release.drain busy …`
  - Meaning: operations other than test runs and subagent starts still executed when the drain's wait ended
  - Action: none: they end with `timeout` as before; a longer `DRAIN_WAIT_S` (within the limit of §2) waits for them
- Line: `release.drain resume_failed release=… expires_s=1200`
  - Meaning: the drain could not be ended after the switch
  - Action: the release is green; the runner executes the held operations when the drain expires, or at once after `agent-runner operations resume` by hand (§2.2)
- Line: `reason=runner_operations_failed` (exit 1)
  - Meaning: the drain was refused or gave no state
  - Action: the old release runs on, its drain ended; run `agent-runner operations drain --wait 0` by hand for the error (and `agent-runner operations resume` after it, which ends that drain)
- Line: `reason=runner_operations_unreadable` (exit 1)
  - Meaning: the drain's answer could not be read; or the release script could not read whether a release has the drain: `src/agent_runner/operations/drain.py` of the running release or of the release it switches to (`<base>/releases/<sha>/`) exists but `stat` fails on it, which it reads before it changes anything
  - Action: the release that ran goes on running and nothing was stopped; a drain this run began is ended, and for an unreadable `drain.py` it began none.
    That is the old release - except on a run again whose `current` already is the release (after an exit 3): there the new release runs, and a drain left by the earlier run is not ended.
    Run `agent-runner operations drain --wait 0` by hand for the error and `agent-runner operations resume` after it, which ends every drain; when the drain answers, find why `stat` of `drain.py` fails in both releases as root (the file's or a parent directory's rights, the disk), repair it and release again
- Line: `reason=store_running` (exit 1)
  - Meaning: the runner's PostgreSQL did not stop
  - Action: the old release runs again; look at `pg/pg.log` under the runner home
- Line: `release.switch … state=<unhealthy|link|bootstrap> way_back=…`
  - Meaning: the new release did not link, start or connect within `HEALTH_TIMEOUT_S`
  - Action: the previous release runs again (exit 2) on the store the new one left (forward-only), `pg.before-release` kept for a restore by hand until the next switch clones again; a release with a runner store migration does not go back once started (`way_back_migrated`); after a failed link nothing started and the store is the one before; read `runner.err.log` of the new start
- Line: exit 3
  - Meaning: the daemon did not stop, could not be started again, or the way back failed
  - Action: look at the device: `launchctl print system/swiss.dfx.agent-runner`, the links, the store (`pg.before-release` is the store before the switch), `/var/log/agent-runner-release.log`; a drain left behind ends with `operations resume` or after 20 minutes
- Line: `reason=image_golden_failed` / `image_workvm_failed`
  - Meaning: a build failed
    The lines `release.images.<golden|workvm>.output <line>` before it are the last 40 lines of the build's own output (stdout, then stderr, each line cut to 400 characters); they name the error also of a build refused before its first Lima step.
    A line `release.host state=red reason=<reason>` before it names a host part that failed as well.
    An `output` line `runner.error code=workvm_image_exists` here means that an instance of the image's name exists but the ready work image is not the one of the release's sources (a refusal with a ready image of those sources is green, `build=exists`).
  - Action: the runner keeps the ready golden; `image.log`, [golden-image-release.md](golden-image-release.md)
    Read the `output` lines first: `image.log` is written only for a failed Lima step.
    For `workvm_image_exists`, `agent-runner workvm image list` as the runner account names the ready image and the source tag.
- Line: `reason=workvm_volume_unreadable` (exit 1)
  - Meaning: the release script could not read whether the volume of the slot homes is mounted at `/var/agent-workvm`: `stat` of it or of `/var` failed with an error other than a missing path, which is never taken for a device without work VMs
  - Action: find as root why `stat` of `/var/agent-workvm` fails (its rights, its volume, the disk), repair it and release again
