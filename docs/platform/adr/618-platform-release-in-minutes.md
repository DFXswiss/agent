# ADR-618: A platform release in minutes, with one command

Status: Accepted (2026-12-04); partly superseded by [ADR-758](758-three-environments-each-follows-its-branch.md)
(2026-12-07): who starts a release and which commit an environment runs (section 3 and the Consequences bullet on it)

- [KONZEPT](../KONZEPT.md): [E-50](../KONZEPT.md#e-50), [E-19](../KONZEPT.md#e-19)
- Deviates from DESIGN.md: no
- Summary: A routine release of the hub and every runner device is one command.
  The hub's way back is a restore point taken only when the release has a pending migration, as a physical copy instead of a dump and exports;
  the runner devices are prepared in parallel while they serve, switch with the first device alone and then the others in parallel, drain their operations before the restart instead of ending them with `timeout`, and build their images only when the inputs changed.
  The device tooling lives in this repository (`scripts/release/runner_update.py`) and works for any number of devices.

The owner, 2026-12-04: "das geht so nicht, updates müssen schnell und unkompliziert sein, diese arbeitsweise ist
absolut untragbar" (on a release whose 24 minutes on the hub were 23 minutes of backup, followed by every runner device
driven by hand).
(Numbered after its pull request, `adr/README.md`.)

## Context

A release of the operator on 2026-12-04, measured: building the hub image took 30 s and its preflight 1 s; the backup
before the switch took 21 minutes for a `pg_dump -Fc` of a 39 GB database on one core (1248 s, 31 GB, the checkpoint
archives of `hub.context_chunk`, 25 of the 39 GB, are compressed already and were compressed again), followed by an
export of every organization (the same data again).
Then each runner device was updated in turn by hand with scripts
of the operator's own machine, a third device with another variant of them: preflight, update, restart, golden build,
work image, tools, smoke test, agent check.
Every restart ended the operations the daemon was executing with `timeout`
(10 to 30 per device and release), because the next daemon never executes an operation it finds `executing` again
(`operations/pipeline.py`).
There were 50 releases in 11 days, and 77 hub migrations in the same time: most releases
carry one.

## Decision

### 1. The hub's way back follows the risk of the release

- **No pending migration** (`agent-hub migrate --plan` prints `plan <applied> 0`): the release changes code only; the
  way back is the previous image on the same database.
  No backup is taken; the daily backup and its exports stay as
  they are.
- **A pending migration**: before the switch the release takes a **restore point**, a physical copy of the running
  database (`pg_basebackup` in tar format with its WAL, no compression).
  Its time follows the disks, not one core;
  the way back restores it and starts the previous image, which accepts the schema it built.
  Writes between the
  restore point and the way back are lost, as with the export it replaces (ADR-504 §8).
  One restore point is kept, on
  the backup volume, and the release does not start without one.
- A refused plan (an applied migration the image does not have, a changed checksum) stops the release before any
  change, as hub-operation.md §3 requires.
- The daily backup (dump and exports) is not part of a release any more.
  Its speed is a matter of its own.

### 2. Runner devices: prepared while they serve, switched without ending operations

Every platform runner device runs its release from a directory of its own: `releases/<commit>/` with a worktree of the
commit and its own virtual environment, and a link `current` that the LaunchDaemon starts from.
The first release of a
device switches it over itself (`adopt`: the running commit becomes the first release, the plist starts `current`, no
restart), and no setting is written on a device.
A release of a device (`scripts/release/runner_update.py`, run as root on the device with the file of the
release commit):

1. **prepare** while the old runner serves: fetch, worktree, `pip install -e`, Chromium of the login extra - the
   `login` extra and its Chromium only on a device that still has its login browser: a device stripped per
   [ADR-538](538-a-runner-is-only-hardware.md) gets neither back (rule [E-62](../KONZEPT.md#e-62)).
2. **switch**: `agent-runner operations drain` - the pipeline starts no executor any more and the command waits until
   none is `executing` (`DRAIN_WAIT_S`, 300 s by default, within the marker's 20 minutes; a `busy` drain still
   switches, and what still executes ends with `timeout` as before; a refused drain is red and switches nothing) -, stop the daemon and its PostgreSQL, clone its store (APFS), switch `current`, start it, wait for a new
   hub connection, end the drain.
   Changed by [ADR-3021](3021-a-restart-never-throws-away-a-test-run.md): the drain neither waits for nor counts test runs and the start and instructions of subagents; the new daemon takes them up again.
   Since its amendment of 2026-12-28 the drain does not hold a new test run either: the sentences here and below that no executor starts while the marker holds mean every other operation.
   Red before the clone is done: the old release runs on (started again), its drain
   ended.
   Red after it (link, start, connection): the way back - stopped cluster, the old `current` on the store the
   new daemon left (the clone as the store only when the new daemon never started), a start, the drain ended.
   A
   release that adds runner store migrations (`runner_migrations`, §4) has no automatic way back once its
   daemon started: that daemon migrated the store and the old one refuses it, so the switch ends with exit 3 and the
   new release stays `current`, stopped while its drain still holds (so it executes nothing once the marker expires
   and a restore of the clone runs no held operation twice), for a fix forward or that restore by hand.
   Exit 3 only
   when the daemon does
   not stop, the old daemon cannot be started again, a way back fails or is not possible; also for `plan`,
   `prepare`, `switch`, `images` and `cleanup` while an earlier switch is unfinished (`switch_unfinished`), a switch to the commit
   `current` names whose daemon does not run connected, a `plan` that keeps the runner and a switch the plan keeps
   (`unchanged`) while the daemon of `current` does not run (`current_not_running`), and an unexpected fault during a
   switch.
   `DRAIN_WAIT_S` + the stops + `HEALTH_TIMEOUT_S`
   stay below the 20 minutes of the marker (the script refuses other settings), and the health check ends early enough for the way back to stop the new
   daemon before the marker expires, so a held operation never runs on the new runner and again after the way back.
3. **images**: golden and work image of the new release, each only when its bundle changed since it was built (§4);
   the runner serves with the ready golden meanwhile (golden-image-release.md), a failed build keeps it and the next
   release builds again.
   Then the host parts that used to be steps by hand, each only when it differs: `workvm
   install` (work-vms.md §3) on a device with work VMs when its own code (`workvm_host`, §4) changed since the release
   it last ran with (and once on a device's first release through the command), and Claude Code on the host at the
   golden's pin (runner-installation.md §1), installed as the administrator the release command signs in as.
   The
   release only moves an installed Claude Code to the pin: a host without it gets none (rule
   [E-62](../KONZEPT.md#e-62), a device stripped per [ADR-538](538-a-runner-is-only-hardware.md) has none).
   Amended 2026-12-08 (below): a device of the legacy path without it gets the pin.

The one exception: a device whose running release is from before the drain (its first release after this change)
switches without one - what still executes ends with `timeout` as before, and an operation the new runner executes
before a way back stays final in the store the old one starts on (only a restore of the clone by hand could run it
once more).
A release back to a commit from before this change is not possible with the release command: such a
commit has no `scripts/release/components.py`, so its plan ends red (`plan_failed`) before anything changes; going
back that far is the way back by hand (runbook §2.3).

The drain is a marker in the runner store (`operations/drain.py`) that lasts across the restart: the new daemon
executes nothing until the release saw it healthy and ended the drain, so an operation accepted before the stop is
executed once - by the new daemon while it is healthy, or after the way back by the old one, which starts on the store
the new daemon left: once the new daemon was started it may have reached the hub (its WebSocket, pushes and
registrations over HTTP), so its store is never rewound (forward-only, ADR-504 §8) and the clone stays only for a
restore by hand.
The clone goes back only when the new daemon never started (its link failed).
The marker is checked
in the transaction that sets an operation `executing`, under an advisory lock the drain takes to set it, so no executor slips
past a drain that reported none.
A marker older than 20 minutes holds nothing (the hub keeps an accepted operation 30
minutes), so a release that stopped halfway never blocks a device for long.

The own-device updater (`install/update.py`, ADR-074 §6) does the same job for a different installation: a signed
package from the hub's feed, installed by root into a versioned payload in a root-owned layout, in a nightly window
when no session works.
Platform devices run from a checkout with a virtual environment of the runner account, so their
updater is `scripts/release/runner_update.py`; it takes over that updater's rules - the store is stopped and cloned
before the switch (restored on the way back only when the new daemon never started), healthy means a running daemon with a hub connection newer than before,
within the same window of 600 s (`HEALTH_TIMEOUT_S`).

### 3. One command, every device from a list

The release command of the operator (in the operator's infrastructure repository, beside the hub stack it deploys)
takes the commit and runs: check, adopt (every device not yet in the release layout switches over itself, §2), plan
(§4), stack, preflight (hub and devices in parallel), prepare (hub image and
every device in parallel), hub (§1), runners (the first device of the list alone, then the others in parallel),
images, then cleanup (on a device one after the other, the devices in parallel; one run at a time per device) - each
only for what the plan changes.
It ships the hub stack from the reviewed commit of that repository, never from a local
copy, and fetches the device script from the release commit of this repository.
Red stops: before the hub switch
nothing changed; after it the hub's or the device's way back runs and no further device is switched.
The hub stays
before the runners (hub-operation.md §1).

### 4. A release touches only the components it changes

Publishing a commit does not mean every component needs it.
`scripts/release/components.py` of the release commit
decides per component from the files that differ between the commit the component runs and the release commit, with
rules that name what the component is built or loaded from: the hub image (its packages, the web build and the guide it
serves, its extra), the runner daemon (its import closure, computed from the release tree, the files of its tree it
reads while it runs - the work VM template and the work image sources its source tag is made of -, and its
dependencies) and its store migrations (they decide the way back, §2), the golden and the
work image (each its part of `images/` and what it loads or is built with, pinned to their builders and provisioning
scripts by tests, plus what builds both images: all of `src/agent_runner/vm/`, `src/agent_runner/workvm/` and
`src/agent_runner/config.py`; when in doubt, rebuild - an unneeded build is safe, a stale image is not, so a rule that
rebuilds more than needed is a hint, not a defect), the work VM installation of a device (`workvm_host`: the modules
`workvm install` uses), and - reported only - the operator CLI and the own-device package.
A release that does not change the runner restarts no runner, so no operation ends with `timeout`; one that
does not change a bundle builds no image; one that changes neither the hub nor its stack does not touch the hub.
A
component whose base is not known - an image without a build record, on a device's first release through the
command - counts as changed and is built once: a wrong "unchanged" would leave a stale image in service.
Each
device decides for itself against its own `current` and the commits its images were built from, so a device that
missed a release or a failed image build catches up with the next one.
The decision is printed per component with the
first changed path.
The golden copies the `src/agent_runner/` and `src/agent_platform/` trees for its orchestrator
tool, but only what the tool or the guest loads (their import closures) makes it change, so a runner change elsewhere
builds no golden; a hub left on an older commit is the same hub as the release's, because nothing it is built from
differs.

## Consequences

- A release without migration spends no time on a backup; a release with one spends the time of a physical copy
  (measured in the pull request of this ADR) instead of a dump with recompression and exports.
- Operations no longer end with `timeout` at a release; only an operation that executes longer than the drain's wait
  still does, and the drain names it; a test run does not ([ADR-3021](3021-a-restart-never-throws-away-a-test-run.md)).
  Operations accepted before the stop wait until the new runner
  is healthy; after a way back the old runner executes them, and what the new one recorded stays in the store.
- A device switch costs the daemon's stop and start plus its first hub connection; image builds no longer hold the
  release.
  A device whose new release does not link, start or connect goes back on its own (not after a runner store
  migration its new daemon ran, see below); one whose drain, stop or store clone fails keeps the old release running;
  the command says which.
- Runner devices of one release may run different releases for a while (a red device stays on the old one); the hub
  admits the runners of the release before it.
- The hub, each runner and each image can run different commits at once: each component runs the newest commit that
  changed it.
  `current`, the hub's `RELEASE_COMMIT` and `components.json` of a device say which.
- Who starts a release: superseded by [ADR-758](758-three-environments-each-follows-its-branch.md) (owner,
  2026-12-07).
  The text here said that a release needs the operator's decision which commit of `develop` to ship;
  since then each environment follows its own branch by itself, and the merge into that branch is the release.
- Way back of the runner store stays forward-only beyond the switch (ADR-504 §8): the store clone goes back only when
  the new daemon never started; otherwise the previous release starts on the new store and the clone is kept for a
  restore by hand until the next switch of the device clones the store again.
  A release with a runner store
  migration whose new daemon started but did not become healthy needs a person (exit 3): fix forward, or restore the
  clone by hand and lose what the new daemon recorded.
- No step by hand on a device for a release ([E-50](../KONZEPT.md#e-50); the one-time access stays open, below):
  the first release switches a device over to the release layout itself (phase `adopt`, without a restart), and no
  setting is written on a device - the base directory and the
  Python follow from the installed LaunchDaemon and its venv, the rest has defaults, which only the release command
  overrides, the same for every device (`--set`); no device keeps a setting of its own.
  The host parts of a release
  (`workvm install`, Claude Code on the host) run in the release as well.
  The release command's access (an SSH key
  and `sudo` without a password for an administrator) is part of installing a device (runner-installation.md §3); an
  installed device is then one line in the device list of the operator's release command.
  That access, the key and
  the release settings on the operator's workstation remain an open deviation from E-50
  ([KONZEPT, Offene Abweichungen](../KONZEPT.md#d-offen)), closed by the signed pull deployment of D-1 (c): the device
  fetches its release itself.

## Amendment (2026-12-08): the login program of a device of the legacy path

On 2026-12-07 a platform device had no Claude Code on its host: every subscription login sent to it ended with
`login_cli_failed`, an install by hand repaired it, and nothing recorded that step.
Section 2 step 3 left such a host
without it for good.
From now on the host part installs the golden's pin also where Claude Code is missing, but only
on a device of the legacy path - one that still has its login browser (`<runner home>/ms-playwright`), the same test
that keeps the `login` extra in step 1 (`Device.login_path` of `scripts/release/runner_update.py`).
A device stripped
per [ADR-538](538-a-runner-is-only-hardware.md) has no login browser and still gets none.
This is a fix of a function
that still exists on the device until the strip, which rule [E-62](../KONZEPT.md#e-62) and ADR-538 §6 allow; the plan
names it (`host=do`) and the release log records it (`release.host … claude=installed_<V>`).
Until it is installed
the runner announces `login.cli_missing` instead of `subscriptions` (05-runner.md section 11.2), so the hub sends no
login there.
