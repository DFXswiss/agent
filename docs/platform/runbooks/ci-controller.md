# Runbook: the CI controller `agent-ci` on a pool device

Scope: installing the CI controller next to `agent-runner` on one macOS pool device, creating the GitHub App "agent
CI" without the platform browser, starting it and checking that the pull requests of a configured repository get their
commit statuses or check runs (`agent/ci` and/or `agent/<name>`, §9), whichever pool device created them, and that its release pull requests open by themselves ([16 §18](../spec/16-ci-runners.md) with §17.9, §18.6 and
§18.7).
Placeholders in angle brackets; nothing here names a device.

> **Stop: install nothing from this runbook on a device.**
> Rule [E-78](../KONZEPT.md#e-78) (2026-12-11): a runner device
> is a plain, interchangeable VM host; it carries no service, token or configuration of its own.
> This runbook only
> serves to update and restart the CI controller that already runs, with its repositories and rules unchanged (section
> 6), to let it report check runs instead of commit statuses (section 9, "Check runs instead of statuses"), and to
> remove it (section 8).
> Add no repository, release rule, build rule, App key or registry token; section 10
> does not apply any more.

**Legacy path until ADR-538 P4** (rule [E-62](../KONZEPT.md#e-62), [ADR-538](../adr/538-a-runner-is-only-hardware.md)
§2): the App's private key and the GitHub calls belong to the central executor of the platform, never to a pool
device.
From P4 `agent-ci setup` converts the manifest code and reads the installations in the central executor, which
keeps the key as a record; the steps in the platform browser stay.
Until the central executor takes them, the steps
below that create the App key file and let the controller call GitHub stay as they are; the strip ([runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device))
deletes the key file.
Do not put the key on a further device.

## 1. Prerequisites

- **Hard requirement: the hub runs this version before any runner does** (deploy the hub first, then the runners of
  all pool devices).
  A runner ahead of the hub gets `404` from the hub's device link route, so pull requests of other
  devices are refused after 30 minutes; the hub refuses the CI VMs' metric samples and logs that name another
  device's session (one such sample refuses the device's whole metrics item); and the re-registrations of adopted
  pull requests stay pending (`pr_link_retry ... adopted_unconfirmed` in the runner's log) until the hub is updated.
- `agent-runner` installed and running on the device under its runner account (default `agentrunner`,
  [runner-installation.md](runner-installation.md)), with work VMs switched on, and the device assigned to the
  workgroup of the repository's tasks.
- An interpreter root can run that imports this version (`<installer python>`), only to run the installer: for
  example `<runner venv>/bin/python` of the runner's virtual environment once its checkout is at the release commit
  (root may run it; the controller's account cannot, and it need not).
  Do not assume a console script `agent-ci` in
  the runner's virtual environment: an older editable install has none.
  Every command below starts the program as
  `<python> -m agent_runner.ci.controller`.
- The release commit `<release commit>` (40 hexadecimal characters) whose package the controller runs.
- A Python 3.11 or later that the controller's account can run, that does not live below the runner's home and that
  belongs to neither the runner's nor the controller's account: Homebrew's (`/opt/homebrew/bin/python3`),
  `/usr/local/bin/python3` or the python.org framework, which root owns (section 1.1, the recommended one);
  otherwise name one with `--python <path>`.
  Install refuses `python_unusable` (with the reason of every interpreter it
  tried and a pointer to section 1.1) when none starts as the controller's account; it never downloads one itself.
  The system's `/usr/bin/python3` of the Command Line Tools is 3.9 and does not qualify.
- `git` for `pip` (the Xcode Command Line Tools) and access to github.com from the device.
- An operator account with passwordless `sudo`.
- The repository's **fixed task** on agent.dfx.swiss (decision D-12, for example a task titled "CI <owner>/<name>"):
  its organization, workgroup, task and main session IDs.
- A person who is an owner of the GitHub organisation, with a browser signed in to GitHub, for the app's creation and
  installation (steps 3 and 5).

### 1.1 A Python for the program environment

On a device without a usable interpreter (for example one whose only Python is the system's 3.9), install the
python.org framework, which lives in `/Library/Frameworks/Python.framework` (root's files, outside every home) and is
the third path install tries by itself.
`<version>` is the newest `3.13.x` with a macOS installer on
<https://www.python.org/downloads/macos/> (for example `3.13.16`):

```sh
curl -fLO https://www.python.org/ftp/python/<version>/python-<version>-macos11.pkg
pkgutil --check-signature python-<version>-macos11.pkg
sudo installer -pkg python-<version>-macos11.pkg -target /
sudo chmod -R g-w /Library/Frameworks/Python.framework
/Library/Frameworks/Python.framework/Versions/Current/bin/python3 --version
rm python-<version>-macos11.pkg
```

`pkgutil --check-signature` must show `Status: signed by a developer certificate issued by Apple for distribution` and
`Developer ID Installer: Python Software Foundation` in its certificate chain; otherwise remove the file and stop.
The
package's files belong to root, and its `postinstall` makes the framework writable by the group `admin`; the `chmod`
leaves it writable by root alone.
The `--version` line prints `Python 3.13.<n>`.
No `--python` is needed afterwards:
install finds the interpreter by itself (`/usr/local/bin/python3`, which the package links to the framework, or
`/Library/Frameworks/Python.framework/Versions/Current/bin/python3`; a Homebrew Python of 3.11 or later is tried
first).
Its dry run names the interpreter in the line `would build the program environment ... with <python>`.

## 2. Install (root)

Check every step first, then install:

```sh
sudo <installer python> -m agent_runner.ci.controller --config /var/agent-ci/config.json install \
  --source <release commit> \
  --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>' \
  --task-url 'https://agent.dfx.swiss/o/<org id>/t/{task_id}' --poll-seconds 60 --dry-run
sudo <installer python> -m agent_runner.ci.controller --config /var/agent-ci/config.json install \
  --source <release commit> \
  --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>' \
  --task-url 'https://agent.dfx.swiss/o/<org id>/t/{task_id}' --poll-seconds 60
sudo launchctl kickstart -k system/swiss.dfx.agent-runner
```

`<org id>` in `--task-url` may stay the ID where the organization has a unique name (ADR-2813): the links of the statuses carry the current name by themselves.
The hub names it to the runner in `org_names` of the device state, the runner hands it to the controller on every tick, and the controller puts it in place of the ID, the name or the former name the configuration holds.
A name that is set, changed or removed needs no `install` and no restart: the next statuses carry the new address, after a removal the ID, and the links posted before lead to the page for ever.
The address stays as it is configured while the hub names no such organization: the device is assigned to none of its workgroups, it never had a name, or the hub or the runner is older than the field.
`org=<org id>` in `--repository` is always the ID.

`--source` builds the controller's own program environment `<env>` = `/usr/local/agent-ci/<id>` (root's; the
controller's group may read it) with the package of that commit and its extra `platform` (`pip install
'dfx-agent[platform] @ git+…@<commit>'`; the controller needs `psycopg-pool` from it), checks that the controller's account can run
`<env>/bin/python -m agent_runner.ci.controller` and writes the plist with it; the output names it
(`+ build the program environment <env> ...`), and `sudo plutil -extract program.current raw
/var/db/agent-ci/install.json` prints its `<id>` later.
From here on `<program>` stands for
`<env>/bin/python -m agent_runner.ci.controller`.
A refusal names its code before anything changes:
`python_unusable` (section 1.1, or `--python <path>`), `program_not_executable` (the program, run as the controller's
account with the plist's own `--config <file> --textfile-dir <dir>` and `--help`, does not end with 0: the account
cannot run it, or it is a bare interpreter, which refuses `--config`; never a plist it cannot start),
`program_not_controller` (it starts but does not answer the controller's `usage: agent-ci ...`), `source_invalid` / `source_untrusted` (a path must be a checkout outside
the runner's home that root owns, in directories that root owns up to `/` and nobody else can write, and every file,
directory and link in it must be root's and not writable by group or others, a link only leading inside the checkout;
the refusal names the first path that is not - for example a checkout cloned with `sudo git clone`);
`program_dir_invalid` (`--program-dir`, by default `/usr/local/agent-ci`, must be absolute, without `..`, at least two
levels below `/`, outside `/var/agent-ci` and the runner's home, and it - when it exists - and every directory above
it must be root's and writable by nobody else; a parent that does not exist is named alone: create it or name another
`--program-dir`); `python_without_source` (`--python` is given without `--source`; it only names the
interpreter of a program environment); `program_build_failed` (a failed download or build) removes the half-built
environment again and leaves the plist as it was.
Without `--source`, install keeps the program the plist starts
(`+ keep the recorded program ...`), or starts `--program <path>`; `--program` names an executable that is the
controller itself (such as `<env>/bin/agent-ci`), never a bare interpreter such as `<env>/bin/python`, which is
refused as `program_not_executable`.

The last line restarts the runner, which reads `<runner home>/ci/area.json` only at its start.
Its log
`<runner home>/log/runner.out.log` then shows `runner.ci listening`.
`--repository` may be given several times; a
second install changes only what differs and keeps what `agent-ci setup` wrote.
The commands above use the default
accounts (`--account agentci`, `--runner-account agentrunner`); if you give others, every later `install` (also
step 6) repeats the same `--account` and `--runner-account`.
A different account is refused as `account_changed`
before anything changes; to change an account, uninstall first (step 8), then install again.
The same holds for
`--base`, `--runner-home` and `--program-dir`: a later `install` with another base is refused as `base_changed`, with
another runner home as `runner_home_changed`, with another program directory as `program_dir_changed`; to move one,
uninstall first, then install.

### VM sizes of the checks and builds

A VM size is the number of CPU cores, a size of the table of the class of the device that runs the check; the sizes
with their RAM and disk are those of the package catalogue `contracts/vm/packages.json` (spec 16 §7.2), which the
runner reads through `src/agent_runner/vm_size.py`.
The configuration names no size for the checks: every check of the repository's `.agent/ci.json` names its own `cpus`.
The controller and the merge gate take a size of any class; the runner that starts the check refuses one its device's
class does not offer.
During the transition (ADR-1085 D10) a check may still name a former size `size` alone: the runner reads it by the
`legacy_names` of its device's class (on M5 `xlarge` is 16 cores, on M6 12), and the controller logs
`ci.definition_deprecated` for it.
A check without either, with `size` next to `cpus` or with another name fails with `vm_size_invalid` on `agent/ci`.
This repository's checks name `cpus` (pull request #1173): `platform` 8, `legacy` 8, `static` 4, `web` 8 - sizes every
class offers, so every check fits every device class (KONZEPT E-78).
The former option `size=` of `--repository` is refused with `vm_size_invalid`.
A configuration written by an earlier install keeps running: the controller ignores an entry's `size` and logs
`agent-ci: warning: configuration ...` for it at its start; it ignores the build rules and their sizes too (section
"Build rule" below).
A second install with `--repository` writes the entry anew without them.
Update the runner before the controller: the runner's CI area reads the size names of a controller not updated yet as
cores, while a runner of an earlier version refuses the controller's `cpus`.

### Release rule (the release pull request and its CI)

Without a rule a release pull request `develop` → `main` that a person opened on GitHub is not checked (it was created
by no session: `pull_request_not_from_agent`), and nothing opens one.
A release rule in the repository's
`--repository` option (spec 16 §18.2) does both: the controller opens the release pull request of the pair itself
whenever the head branch has commits the base branch lacks and none of the pair is open, and every release pull request
of the pair from the repository's own branch is checked:

```sh
sudo <program> --config /var/agent-ci/config.json install \
  --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>,release=develop>main' \
  --start
```

Neither `--program` nor `--source` is needed for such a change: install keeps the program the plist starts and says so
(`+ keep the recorded program ...`; `would keep ...` with `--dry-run`).
`release=<head>><base>` may repeat, one per pair.
A repository that moves to `develop` → `staging` → `main` names both
steps:

```sh
sudo <program> --config /var/agent-ci/config.json install \
  --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>,release=develop>staging,release=staging>main'
```

In the configuration this is `"releases": [{"head": "develop", "base": "staging"}, {"head": "staging", "base":
"main"}]`.
Each pair matches exactly, head branch and base branch: with these two rules a pull request `develop` →
`main` is not a release pull request (it needs its own `release=develop>main`), and a fork never matches.
A branch name
or pair that does not fit is refused as `repository_invalid`.
`--repository` is the repository's whole entry: a later install with
`--repository` repeats `release=...` to keep the rule (without `--repository` the repositories and their rules stay).
The controller reads its configuration at its start, so restart it afterwards (`install --start`, step 6).

From then on a pull request from the repository's own `develop` (never a fork, whatever its branch is called) into
`main` is checked whoever opened it, under the fixed task, and its checks are not held for a Review 1 comment.
No rule starts a heavy check (§11, [ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)).
The log
shows `ci.head_accepted number=<n> checks=<k> task_id=<fixed task id> rule=release_rule`, the audit an `accepted`
row with basis `repository_task` and reason `release_rule`.
Whoever can push to `develop` decides what runs in the CI
VM; the VM holds no secret and the statuses are informational (security review in spec 16 §18.2).

The checks of a release pull request come from `.agent/ci.json` on the rule's base branch (`main`), as for every pull
request (spec 16 §18.1 step 3): a change of the file on `develop` counts only once the release is merged.
Put a valid
`.agent/ci.json` on the base branch before the first release pull request; while it has none, no check runs
(`ci.head_without_checks`) and a gated `github.merge` refuses.
A `timeout_seconds` from 5281 to 21600 that `main` still holds from before the limit of 5280 is read as 5280, with the log line `ci.definition_deprecated` ([ADR-1849](../adr/1849-a-test-or-ci-vm-lives-at-most-90-minutes.md), addendum of 2026-12-27).
A controller from before that addendum fails the release pull request with `timeout_seconds above 5280` until it is updated (section 6); the updated controller checks the same head again without a push.

When no release pull request of the pair is open and the head branch is ahead, the controller opens one through the
app within one poll interval: title `Release: <head> -> <base>`, author the app's bot, the commit count and the
checklist in its text.
The log shows `ci.release_opened number=<n> commits=<k> task_id=<fixed task id>`, and the next
poll serves it as above.
It never merges or pushes.
A missing branch of the pair opens nothing (`ci.release_branch_missing
rule=<index>`, the index of the rule in `--repository`).
A person who opens the release pull request first is fine:
the controller then opens none.

**The app needs Pull requests: write for this** (spec 16 §18.4).
An app created by `setup` before 2026-12-06 holds
Pull requests: read; until an owner of the organisation raised it, every poll logs `ci.github_failed call=release_open
error=forbidden` and `agent_ci_github_errors_total{call="release_open"}` grows, while the checks run as before.
An
owner raises it once:

1. Open `https://github.com/organizations/<owner>/settings/apps/<slug>/permissions` (`<slug>` is `app.slug` of the
   configuration, printed by `setup convert`), set **Repository permissions → Pull requests** to **Read and write**,
   click **Save changes** and confirm.
2. Open `https://github.com/organizations/<owner>/settings/installations`, click **Configure** next to the app; the page
   shows that the app requests updated permissions: click **Review request** and **Accept new permissions**.
   GitHub
   applies the new permission to the installation only after this acceptance.

No restart is needed: the controller takes a new installation token at the latest after an hour, and the next token
carries the new permission.

### Build rule (the container images of DEV and STG)

The CI controller on the pool device builds no image any more: rule [E-78](../KONZEPT.md#e-78) allows no build rule and no registry token on a device, and the build rules, the registry token and the registry calls are central records and calls of the central executor ([ADR-538](../adr/538-a-runner-is-only-hardware.md) section 4c, spec 16 §18.8).
Set them up with the operator's steps of [central-executor.md, "Image builds (P4, Q3)"](central-executor.md#9-image-builds-p4-q3).

- `install --repository ...,build=...` and `build_cpus=` are refused with `build_rule_central`, and so is `agent-ci registry set`; neither reads anything.
- A configuration an earlier install wrote with build rules or `registries` keeps running: the controller ignores them and logs `ci.build_rules_ignored` at its start.
- A second install with `--repository` writes the entry anew without them.

**Strip check** (ADR-865 §5; `doctor`'s `hardware_only` cannot see the file): with the strip of the device ([runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device) step 3) delete `/var/agent-ci/registry/*.json` and the `registries` entry, check that `sudo ls -A /var/agent-ci/registry` prints nothing, and revoke the token at Docker Hub (delete it there).
The central executor uses a token of its own ([central-executor.md section 9](central-executor.md#9-image-builds-p4-q3)).
`agent-ci uninstall --purge` removes the token files the configuration names; a plain `uninstall` keeps them and names `/var/agent-ci/registry` as kept.

## 3. Create the app (controller account)

```sh
sudo -u agentci <program> --config /var/agent-ci/config.json setup manifest --form /var/agent-ci/log/manifest.html
```

The command prints the manifest, the URL of GitHub's form and the state, and writes the form page.
Copy the page to a
computer whose browser is signed in as an owner of the organisation, open it there and confirm "Create GitHub App".
GitHub then shows `https://github.com/organizations/<owner>/settings/apps?code=...&state=...`; copy that address
(within an hour) and remove the form page.

- **Confirm access:** when GitHub first asks the owner to "Confirm access" (password, passkey or two-factor; GitHub's
  sudo mode), the posted manifest is lost and GitHub does not show the creation form afterwards.
  After confirming,
  open (or submit) the form page again; the state stays valid within the hour, so the page needs no new
  `setup manifest`.
- **App name:** the app is called "DFX Agent" by default, the name of DFX's App 6080269 (slug `dfx-agent`, "DFX agent
  CI" until 2026-12-10).
  App names are unique on GitHub: when GitHub says the name is taken (always, next to that
  App), run the command again with `--name '<app name>'` (for example `--name 'Example agent CI'`; up to 34 letters,
  digits, spaces, `.`, `_` or `-`) and use the new form page.
  Step 4 prints the app's slug as GitHub chose it; the
  installation addresses and the configuration take that slug, not the name.

## 4. Convert (controller account)

```sh
sudo -u agentci <program> --config /var/agent-ci/config.json setup convert
```

Paste the address, then press Ctrl-D.
The output is `ci.setup app_created app_id=<id> slug=<slug>` and one line
`install <owner> https://github.com/apps/<slug>/installations/new/permissions?target_id=<organisation id>` per
organisation.
The private key is in `/var/agent-ci/app.pem` (0600) and is printed nowhere.
A refusal names its code:
`state_missing` (run step 3 again), `state_expired` (older than an hour), `state_mismatch` (another state),
`github_404` (the code was used or expired).

## 5. Install the app and finish (owner, then controller account)

The owner opens each printed installation address, chooses the repositories and confirms "Install".
Then:

```sh
sudo -u agentci <program> --config /var/agent-ci/config.json setup finish
```

It ends with `ci.setup installed organisations=<n>` and `ci.setup done`; an organisation without the app is named
(`ci.setup not_installed org=<owner>`) and the command may run again after its installation.

## 6. Start (root)

```sh
sudo <program> --config /var/agent-ci/config.json install --start
```

Without `--repository` the repositories of the configuration stay, and without `--source` and `--program` the program
the plist starts stays (checked again as the controller's account); `--start` loads
`/Library/LaunchDaemons/swiss.dfx.agent-ci.plist`.
It unloads a loaded service first and waits until launchd has
removed it (at most 30 s; `launchctl bootout` returns earlier), then loads it; while launchd answers `5: Input/output
error` it waits again and tries anew (3 attempts).
If that still fails, install ends with exit status 1 and `service_not_loaded swiss.dfx.agent-ci
is NOT running (...); load it with: sudo /bin/launchctl bootstrap system
/Library/LaunchDaemons/swiss.dfx.agent-ci.plist`: the service is down.
Run that command (or `install --start` again)
a few seconds later; the plist and the record are written, so uninstall stays correct as well.
Every refusal and
failure of `install` and `uninstall` ends with exit status 1 (2 for an option the parser refuses), so a script can
rely on the status.
If step 2 used other accounts than the defaults, add the same
`--account <controller account>` and `--runner-account <runner account>` here (and use that controller account instead
of `agentci` in steps 3 to 5), and the same `--base`, `--runner-home` and `--program-dir` if step 2 named them; a
different one is refused as `account_changed`, `base_changed`, `runner_home_changed` or `program_dir_changed`, and
changing one means uninstall (step 8) first, then install.

### Update to the next release (root)

```sh
sudo <program> --config /var/agent-ci/config.json install --source <next release commit> --dry-run
sudo <program> --config /var/agent-ci/config.json install --source <next release commit> --start
```

Install builds a new environment `<new env>` from that commit, checks it as the controller's account, points the plist
at it and reloads the service; `<program>` is `<new env>/bin/python -m agent_runner.ci.controller` from then on.
After the service was loaded, the same run removes every environment except `<new env>` and the one made before it
(the fallback; `+ remove the program environment ...`).
Environments are removed only by a run with `--start`: an
install without `--start` builds and points the plist at the new environment but removes none, because launchd runs
whatever the plist names at the next reboot (`RunAtLoad`) while the old service may still run until then.
A failed build or check removes `<new env>` again and leaves the plist and the running service as they were.
Running install again with the same commit keeps the environment.
The hub goes first, as in the prerequisites, with
one exception: the release that makes the audit target of `ci.job` opaque (spec 16 §18.1,
`contracts/changes/CI-01.md`) updates `agent-ci` on every device before the hub, because a hub of that release
refuses the `ci.job` rows of an older controller and they are lost; the runners still follow the hub.
An install from before the program was recorded (`service_program` in `/var/db/agent-ci/install.json`) records it
with its first run of this version; until then a run without `--source` and `--program` keeps the recorded program
environment, as before.

#### Check the running commit

The controller is updated by hand on each device, and the runner's update (`scripts/release/runner_update.py`) does not
touch it, so check after every update - and on every pool device whenever a release changes the controller's rules -
that the controller runs `<release commit>`:

```sh
sudo grep agent_ci_build_info /var/agent-ci/metrics/agent_ci.prom
sudo grep 'ci.started' /var/agent-ci/log/agent-ci.log | tail -1
```

The first prints `agent_ci_build_info{commit="<sha>"} 1`, the second the first line of the newest start,
`ci.started commit=<sha>`.
Both must name `<release commit>`; another commit means the device still runs an older
controller: run the update above.
`commit="unknown"` (and `commit=unknown`) means pip did not build the program
environment from a git commit: a checkout, an editable install, or a `--program` whose environment was built another
way: update with `--source <release commit>`.
A controller older than this check writes neither line; its missing
`agent_ci_build_info` is itself the sign that it is stale.

A program environment that was made by hand before install provisioned its own (for example a virtual environment
below `/var/agent-ci`) is not in the record: once `sudo launchctl print system/swiss.dfx.agent-ci` shows the service
running from `<env>`, remove it by hand.
Root never runs an interpreter below `/var/agent-ci`, which the controller's
account owns.

### The page of a head's checks (ADR-691)

Every check of a head the controller accepts is reported on agent.dfx.swiss: the task's tab **CI** lists the heads
(runs) of its pull requests, and `<task_url>?tab=ci&run=<run>` shows one head alone - per check of `.agent/ci.json`
its name, state ("Waiting for Review 1", queued, running, passed, failed, timed out, cancelled, error, superseded),
start, duration, exit code, test counts and the size of the output once it ended.
The hub stores no full log (ADR-080, addendum of 2026-12-12):
the page says "Full log not kept by the hub" for a check since then;
the complete output goes with the check's VM.
A red check keeps the last 8 KiB of its output, secrets masked, in its sealed event (ADR-080, clarification of
2026-12-16), and the page shows it under the check.
A log stored before still opens with "Open log"; there is no live log.
Who may read the task reads the page; nobody else.

- **Deploy order: the hub before the runners**, as for every contract change.
  A runner of this version against an older
  hub has each report refused (`runner.sync item_rejected ... item_kind=event error=kind_not_allowed` and the alert
  `outbox_item_rejected`); the checks and the commit statuses go on unchanged.
  An older runner next to a newer
  controller answers `report` with `unknown_op`: the controller logs `ci.report_unsupported` once and reports nothing
  until it restarts, everything else goes on.
- **Verify:** for an accepted head the runner's log shows `runner.ci reported run=<run> state=held` (or `queued`), then
  `state=running` and the final state per check, each followed by an outbox push; the task's tab **CI** shows the head
  within a few seconds.
  An ended check with output shows the size of its output and "Full log not kept by the hub".
  A red check also shows its failure tail.
- **No full log on the page:** expected since the ADR-080 addendum of 2026-12-12 - the hub keeps no full output of a check.
  A red check (`failed`, `timed_out`, `error`) keeps the last 8 KiB of its output, secrets masked, in its sealed
  `ci.check` event (ADR-080 clarification of 2026-12-16): the page shows it under the check ("Why it failed"),
  `agent-platform task ci --task <task> --log` prints it, `--job <check_id|job_id>` prints one check, and a session of
  the task reads it with `get_task` and `ci` (or `ci_check`).
  The `ended` row of `ci.job` in the audit names the check (`check_id`) and its job (`job_id`).
  To see more than the tail of a check that is no whole suite, a session runs its command again as a `test.run` on the same commit, with the output in a file that `files` names ([ADR-2488](../adr/2488-a-test-run-hands-over-result-files.md)).
  The command is the one `.agent/ci.json` of the base branch names, with the `AGENT_CI_*` variables of the head set as the platform sets them (`images/harness/topics/ci.md`).
  The platform keeps the file for a day on the device of that session, and a later `test.run` of the session reads it with `files_from`, part by part.
  A whole suite is not run again for its output (`images/harness/topics/tests.md`).
  No log of the check itself is kept anywhere: not at the hub (ADR-080) and not on a runner device ([KONZEPT E-96](../KONZEPT.md#e-96)).
- **Every check in the audit:** each check that ended has an `ended` row of `ci.job` (`result` its state, `check_id`,
  `job_id`, duration, cores), also one a person's `/agent-ci run` ordered again or the hub's retry schedule repeated;
  each accepted head an `accepted` row and each refused one a `refused` row.
  Before the runner of CI-LOGS the `accepted` and `refused` rows named their cores as null and the hub refused them
  (`runner.sync item_rejected`); a runner of this version leaves the key out.
  After a restart of the controller its `ci:` targets change (below), so read the rows of a task by `task` and
  `action`, not by target.
- **`/agent-ci run` of an agent:** the command counts only from an account of type `User` with write access to the
  repository (`AppGitHub.orders`); the controller ignores the platform's App and every other bot, and a task's GitHub
  identity without write access (a fork account) as well.
  This stays: the controller cannot tell an agent's `User` account from a person's, and a red check's tail is enough to diagnose it; a light check runs again with the
  next head.
  A member runs ended checks of a head again with `agent-platform task ci-rerun` ([ADR-889](../adr/889-one-ci-start-rule.md), amendment of 2026-12-29).
- **Refused by the hub** (`author_not_writer` for `item_kind=event`): the device writes checks only for a session
  that runs on it or that registered its pull request's link at the hub (the same binding as the check's log, CI-02),
  and only into a run it wrote first.
  A pull request of a release rule is attributed to the repository's fixed task:
  its main session must run on this device or have registered a link, or its page stays empty.
  A session the hub moved off this device since still counts as running here ([ADR-691](../adr/691-ci-check-page.md), amendment of 2026-12-29).
- **After a restart of the controller** a head it follows again is a new run; the tab lists the newest run of each
  head by this device, and the address of an older run says it was replaced and links to the newest.
  The restart also
  draws a new key of the audit targets: the `ci.job` rows the controller writes for a head after the restart carry
  other `ci:` targets than its rows before it; only the `ci.audit` and `ci.audit_failed` lines of `agent-ci.log` tie
  the targets of before and after the restart to the same pull request number.
- **An outdated head keeps no CI capacity, also across a restart** (owner rule of 2026-12-10): the controller writes
  its ledger `<spool>/open-heads.json` (mode 0600, the controller's account) after every poll and tick when it changed:
  every head with an open check (repository, number, head SHA, digest of the definition, each open check's name with
  the runner's check ID once it started, the link of its statuses, and in `unsure` the queued checks whose start got no
  answer) and every cancel the runner has not taken yet.
  `left` keeps for two hours the last run of each check of a head or definition the controller left (key, attempt, end
  and when), so a check of a head that is pushed back goes on under the right key; `served` of an entry of `starts`
  names the checks that began afresh while the hub had not confirmed the start's end, so it starts them no second time.
  A
  restarted controller logs `ci.ledger_loaded heads=<n> cancels=<n> dropped=<n>`, sends the cancels again and decides on
  each head of the ledger with the next complete list of its repository's open pull requests: a newer head cancels its
  checks in the runner and posts `error` "superseded by a newer head" on the statuses of its open checks (a check that
  ended keeps its result), a head refused now cancels them and posts `error` "stopped: the head is no longer checked",
  a closed pull request only cancels them, and the same head takes its running checks back
  (`ci.orphan_resumed number=<n>`), so they keep their VMs and do not run twice; the others log `ci.orphan_ended number=<n> reason=<reason>`.
  A cancel the
  runner did not take (it was away or restarting) is sent again every tick until it is taken.
  Every poll first reads
  the open pull requests of all repositories and releases the outdated heads, and only then accepts new heads (a
  tarball each, so the first poll after a restart takes minutes); while it does, the 10 s ticks go on between its heads,
  also in the first poll of a start, so checks start, end and are cancelled during a long poll.
  Do not delete the ledger
  while the controller is stopped: without it a restart forgets the heads of the earlier start, whose checks then keep
  their VMs until they end and whose statuses stay `pending`.
- **Heads an older controller forgot** (a version before the ledger, restarted while a head was queued or running): their
  statuses stay `pending` ("queued") although a newer head exists.
  Stop the controller, write each such head into the
  ledger as the controller's account, then start it; its first poll supersedes them and cancels their started checks:
  ```sh
  sudo launchctl bootout system/swiss.dfx.agent-ci
  sudo -u agentci tee /var/agent-ci/spool/open-heads.json >/dev/null <<'EOF'
  {"cancels": {}, "heads": [{"repo": "<owner>/<name>", "number": <n>, "sha": "<head sha>", "version": "<digest>",
    "checks": {"<name>": null, "<started name>": "<check id>"}, "link": null}]}
  EOF
  sudo launchctl bootstrap system /Library/LaunchDaemons/swiss.dfx.agent-ci.plist
  ```
  `<digest>` is the 12 hexadecimal characters in brackets in front of the head's status descriptions (`[<digest>]
  queued`), the names those of the head's `agent/<name>` statuses that are still `pending`; the spool is `spool` of the
  configuration.
  A check that had started (its status said "running") takes its check ID `ck-<12 hex>` from the line
  `ci.check_started number=<n> check=<name> check_id=<id>` of `/var/agent-ci/log/agent-ci.log`, written by the start
  that followed that head - with `null` its check would keep its VM until it ends.
  `null` stays only for a check that
  never started ("queued").
  Never write a check ID of the pull request's current head: after the restart the same head
  joins that check again, so the cancel would stop the current head's check.
  Verify: `ci.orphan_ended number=<n>
  reason=superseded` in the log, no `ci.cancel_refused` line, for each listed ID that had its VM the runner's log line
  `runner.ci check_ended check_id=<id> ... state=cancelled`, and `error` "superseded by a newer head" on the head.
- **The link of the commit statuses:** every status of a check - the aggregate `agent/ci` (§9) and each `agent/<name>`,
  in every setting of `statuses` - links to the head's page; the controller computes the address with `CiConfig.page`
  (`page_of`, `target`).
  Two exceptions link to the task (`<task_url>` alone): the `error` of a definition that does
  not fit (the head has no checks, so no page), and every status after the runner answered `report` with
  `unknown_op` (an older runner; its page would stay empty) until the controller restarts.
  Without `task_url` in the
  configuration there is no link.

## 7. Verify

- `sudo launchctl print system/swiss.dfx.agent-ci` shows `state = running`.
- `/var/agent-ci/metrics/agent_ci.prom` is rewritten every 10 s; `agent_ci_poll_age_seconds` stays below the poll
  interval and `agent_ci_github_errors_total` does not grow; `agent_ci_build_info{commit="<release commit>"} 1` names
  the commit the controller runs ("Check the running commit", step 6).
- For a pull request a platform session opened on another pool device, the first polls may show
  `ci.head_unattributed number=<n> wait_s=1800` until that device registered the pull request at the hub.
- A draft without the label `ci` shows nothing in the log and gets no status (§11), except where the review records decide and its head has a clean Review 1 record.
  For a pull request a platform
  session opened (on any pool device) that is no draft or carries the label `ci`, `/var/agent-ci/log/agent-ci.log`
  shows, in this order: `ci.head_accepted number=<n> checks=<k> task_id=<task of the pull request>` (`k` its light
  checks) and the line of its audit row (`ci.audit number=<n> target=<target> stage=accepted`, or `ci.audit_failed`
  when the call failed), then - while its Review 1 comment is missing - nothing more (ADR-902, §11), then
  `ci.review_found number=<n> source=runner|github`, `ci.check_started number=<n> check=<name> check_id=<id>` and
  `ci.check_ended number=<n> check=<name> state=passed` with the line of its audit row
  (`ci.audit number=<n> target=<target> stage=ended`).
  A head whose checks are all heavy shows
  `ci.head_without_started_checks number=<n> heavy=<k> light=1` instead.
  After a manual command (§11):
  `ci.order number=<n> checks=<k>`, `ci.checks_added number=<n> checks=<k>`, then - while Review 1 is
  missing - nothing more for these checks (their statuses read "waiting for the defect-free Review 1 comment of
  this head"; a release rule's pull request, `rule=release_rule`, is not held), then
  `ci.review_found number=<n> source=runner` (posted on this device) or `source=github` (posted on another device) and
  their start and end lines.
  A command without a name shows `ci.order_dropped number=<n> reason=no_heavy_checks`.
- The runner's log shows `runner.ci pull_found source=hub task_id=<task> session_id=<session>` for a pull request of
  another device, `runner.ci check_started`, `runner.ci vm_ready` and `runner.ci check_ended`.
- The audit of the workgroup on agent.dfx.swiss shows `ci.job` rows under the pull request's task with the opaque
  target `ci:<24 hex>`: `accepted`, then one `ended` per check (`ci:<24 hex>:<8 hex>`); the controller's log line
  `ci.audit number=<n> target=<target> stage=<stage>` ties a target to its pull request number, and so does `ci.audit_failed number=<n> target=<target> stage=<stage> error=<error>` of a call that failed
  (the runner may still have taken that row when the connection broke after it; both lines name no repository; next
  to them stand the lines `ci.head_accepted`, `ci.head_refused`, `ci.check_ended` and, for checks cancelled with their
  head, `ci.head_ended` of the same number); a pull request no session created gives a `refused` row under the fixed
  task (`pull_request_not_from_agent`), unless a release rule serves it (an `accepted` row under the fixed task with
  reason `release_rule`).
  Within one start of the controller a head and its checks keep their targets, so rows the
  controller writes again for the same head carry the same targets; after a restart they carry new ones ("After a
  restart of the controller" above).
  Rows stored before the opaque form keep their former targets.
  A lookup of another device's pull
  request leaves a read row `read.device.pr_link` of this device.
- On GitHub the head commit carries, by the repository's setting `statuses` (§9), the aggregate `agent/ci` of all its
  checks and/or one status `agent/<name>` per check (`agent/ci` also carries the `error` of a definition that does not
  fit), each linked to the head's page `<task_url>?tab=ci&run=<run>` (the definition error to the task, §6 "The link of
  the commit statuses").
- For a repository with a release rule whose head branch is ahead: an open pull request `Release: <head> -> <base>`
  exists (opened by a person or by the app's bot), the log shows `ci.release_opened ...` once when the app opened it,
  and `agent_ci_release_pulls_total{outcome="opened"}` counts the pull requests the app opened since the start.

### A check stays queued

A check whose Review 1 comment is there but that does not start says why in its status and in the aggregate `agent/ci`, with the time since when it waits (UTC); nothing waits silently as a plain "queued".
`agent_ci_checks_waiting_by_reason{reason}` counts the waiting checks by the same closed codes.

- `queued: no room for a <n>-core CI VM on this device (<reason>) since HH:MM UTC` (`room`): the device's admission keeps the VM; `<reason>` is `cpu`, `memory`, `disk`, `macos` or `turn` of the admission, `slot` (every slot taken) or `image` (no ready image and boundary); without `(<reason>)` the runner is older and answers only whether it fits.
  The check starts on the first tick (10 s) on which the device has room; a check is never moved to another device (ADR-631), so free room elsewhere does not help.
  Look at the device's VMs and its admission in the runner's log.
- `queued: runner did not answer capacity in time`, `queued: runner not reachable` or `queued: runner refused capacity (<code>)` (`runner`): the CI area of `agent-runner` does not answer within its bound (5 s, 30 s for `capacity`, `check` and `pull`), its socket is missing or it refuses.
  After room was found, the start itself can wait the same way: `queued: runner did not answer check in time` or `queued: runner not reachable` (the `check` call); the next tick starts it again under the same key, which joins a check the runner took meanwhile.
  `/var/agent-ci/log/agent-ci.log` shows `ci.link_timeout op=<op> wait_s=<s>` for each call without an answer in time, and `agent_ci_link_failures_total{op}` counts them.
  A pull request without any check whose number stands in `ci.review_unknown` or `ci.attribution_failed` is asked for again on every tick; lines that go on for minutes mean that the hub or the runner's main loop is slow, which the runner's log names with `runner.alert loop_stalled`.
  Check that `agent-runner` runs and answers; the controller goes on by itself once it does, and every other head keeps being served meanwhile.
  When the first head's `capacity` gets no answer, the checks of the later heads wait in that tick as well (the strict order of ADR-817) and name the same runner reason under `runner`, not `behind`.
- `queued: waiting for GitHub (quota)` or `queued: waiting for GitHub (<kind>)` (`github`): the head's archive could not be fetched (GitHub's rate limit, or another failure of GitHub by its kind); the next poll fetches it again by itself.
  `queued: waiting for the device's disk to take the code` under the same reason means that the disk of the device did not take the archive (`ci.github_failed call=archive error=spool_unwritable` in the log): free room in the spool; every other head goes on meanwhile.
- `queued: an earlier pull request waits for room first` (`behind`): the strict order of ADR-817 holds the checks of later heads while a check of an earlier head waits for room.
- `queued: owner of the pull request not known yet` (`owner`): the head has no owner the controller could start it for.
- `queued: the CI controller cannot write its ledger` (`ledger`): an admin's start past the review rule is written into the ledger before its check starts, and that write failed, so nothing started.
  Look at the space and the rights of the controller's spool; the next tick tries again by itself.
- `queued: it was started for another workgroup than the one that bears the run now` (`owner`): the pull request was attributed anew since the check was ordered.
  A new start of that check in the workgroup that bears the run releases it.
- Audit rows the runner did not take are sent again on every tick until it takes them (`ci.audit ... again=1`), so a head whose `accepted` row failed (`ci.audit_failed`) gets it once the runner answers.

## 8. Uninstall (root)

```sh
sudo <installer python> -m agent_runner.ci.controller --config /var/agent-ci/config.json uninstall --dry-run
sudo <installer python> -m agent_runner.ci.controller --config /var/agent-ci/config.json uninstall
sudo launchctl kickstart -k system/swiss.dfx.agent-runner
```

Run uninstall with the installer's interpreter, not with `<program>`: it removes the program environments.
It removes exactly what install recorded in `/var/db/agent-ci/install.json` (also after an install that failed
half-way: run `install` again or `uninstall` directly), the program environments and `/usr/local/agent-ci` included,
and names every directory it kept because it still holds files (the app key and the registry tokens of the build
rules stay unless `--purge` is given).
The GitHub App itself is uninstalled or deleted by an owner in the organisation's
settings.

### 8.1 Hand the controller over to the hub and switch the device off

Since #4534 the hub runs the controller itself ([16 §18.1c](../spec/16-ci-runners.md), [ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P11a and P11b).
It leads once no device's controller has asked it for starts for 5 minutes, so nobody switches anything on; time in which the hub was down itself does not count.
A controller cut off from the hub for longer than that, but not from GitHub, runs its open heads beside the hub until it reaches the hub again; the hub then brings the heads it took to their end, so the check runs of both end.
The hub reports check runs without a setting ([ADR-4550](../adr/4550-the-ci-controllers-checks-show-as-running.md)); a commit status goes out only for a name of which one stands on the head already.
Keep this order; the checks pause for the 5 minutes of step 4 and for nothing else.

1. **Release**: the hub, the central executor and the runner of every device run a release with #4534.
   `agent-platform platform fleet` shows no `feature_difference` for `ci.central_build`, `ci.placed_check`, `ci.measuring` and `ci.hub_check`.
2. **Permissions** (owner of the organization, at GitHub: Settings → GitHub Apps → DFX Agent → Configure): the installation grants "Checks", "Commit statuses" and "Actions" as read and write, and no request for a permission is pending.
   A permission that is missing shows after step 4 as `permission_missing` in the hub's log (`cicontrol.statuses`, `cicontrol.releases`); then go back as below and grant it first.
3. **GitHub sign-ins**: the device that is switched off may be the one that serves them.
   Set `AGENT_RUNNER_GITHUB_CLIENT_ID` and `AGENT_RUNNER_GITHUB_OAUTH_CLIENT_ID` on the central executor, as [runner-installation.md](runner-installation.md) names them, and install its service again.
   `platform fleet` then shows `github.device_flow` and `github.oauth_app` on the central executor.
   Only after that strip the devices of these settings and of `AGENT_RUNNER_OPERATOR_GITHUB_*` ([runner-installation.md §7](runner-installation.md#7-strip-an-existing-runner-device)); `github.operator` ends with them.
4. **Stop the controller** on its device, as root, and keep the key for the way back:

   ```sh
   sudo <installer python> -m agent_runner.ci.controller --config /var/agent-ci/config.json uninstall --dry-run
   sudo cp -p /var/agent-ci/config.json /var/agent-ci/config.json.kept
   sudo <installer python> -m agent_runner.ci.controller --config /var/agent-ci/config.json uninstall
   sudo launchctl kickstart -k system/swiss.dfx.agent-runner
   ```

   No controller follows the checks that still ran there: their VMs go at the end of their time at the latest, and the hub runs the open heads again.
   A head whose checks had ended is checked once more by the hub.
   Check runs the controller left unfinished are ended by the hub as `cancelled` once it leads: on a head it checks after its own `agent/ci` stands there, on an open head it does not check after an hour.
   It does so for the repositories it checks itself; for any other one do the last point of section 9 before this step.
5. **Prove it**, from 5 minutes later on, before anything else goes:
   - an open pull request of a repository the platform checks has `agent/ci` with a time after step 4, and its page shows the checks on any device;
   - `sudo launchctl print system/swiss.dfx.agent-ci` on the device answers that there is no such service;
   - the hub's log shows `cicontrol.` lines and no `permission_missing`.
6. **Retire the key**: delete the private key this device used in the App's settings at GitHub (its fingerprint: `sudo openssl rsa -in /var/agent-ci/app.pem -pubout -outform DER | openssl sha256 -binary | openssl base64`), then remove the file and the kept configuration from the device.
   Delete what is left in `/var/agent-ci/registry` and revoke those tokens at Docker Hub (the strip check of "Build rule" above).
   The key is never copied or moved to the hub, which has one of its own ([ADR-1759](../adr/1759-one-github-app-for-dfx-agent.md) section 5).
7. **Alerts**: remove the directory of the metrics uninstall kept, `/var/agent-ci/metrics`, or its file `agent_ci.prom` in the exporter's directory; else the rule `ci-controller-stale` reports the controller that is gone.
8. **Switch the device off**: `agent-platform device retire --device <id> --reason <text>` ([device-certification.md](device-certification.md)), also while it is online and carries sessions: each task moves to another device.
   To let the running work end there first, `agent-platform device pause --device <id>` and wait until it carries no session.

**The way back**, until step 6: put the kept configuration back and run `install` with the values of section 2.
The hub falls silent with the first question of the controller.

## 9. One status per head instead of one per check

The controller reports the checks of a head to GitHub as one aggregated status `agent/ci` (spec 16 §18.1 step 6):
`pending` while a check waits for Review 1, is queued or runs, and "N light not started" while a light check of the
definition has no run on the head (`Head.unstarted`: a draft without the label `ci` on which a command ran only some of
them), `failure`/`error` as soon as one check ended other than `passed` (the description names it), `success` only
once every check that ran passed and every light check of the definition has a run that passed, `error` "superseded by
a newer head" when the head is superseded while a check was open or while its checks had ended but a light check never
ran.
The checks keep running separately and in parallel; their detail stays on the platform.
Per repository of the configuration, `statuses` decides what GitHub gets:

| `statuses` | GitHub gets |
|---|---|
| `checks` | one status per check, `agent/<name>` (the behaviour before the aggregate) |
| `both` (default) | `agent/ci` and one status per check |
| `aggregate` | `agent/ci` alone |

`both` is the default so that nothing that requires an `agent/<name>` context breaks when this version is deployed: it
adds one status (`agent/ci`) and removes none.

Preconditions before any repository is switched to `aggregate`:

- The per-check detail page is live (ADR-691, "The page of a head's checks" above).
  Its code is on `develop`; the
  precondition is met once it is deployed: the hub first (it must accept the event `ci.check`; an older hub refuses
  each report with `kind_not_allowed`), then the runner and the controller of every pool device that serves the
  repository (a runner must answer `report`; an older one answers `unknown_op`, and the statuses then link to the
  task, not to the page; this is the order of that release - the release of the opaque audit target updates the
  controller before the hub, "Update to the next release" above).
  Verify on one head: the link of `agent/ci` opens `?tab=ci&run=<run>` and the page shows its
  checks and, after the end, their counts and the size of their output (no full log, ADR-080 addendum of
  2026-12-12).
  Until then a failed check shows only its name in the description of `agent/ci`.
- The merge gate accepts `agent/ci`: for every light check of `.agent/ci.json` on the base branch (a heavy one counts
  nowhere, ADR-4552) it needs the app's newest `agent/<name>` `success` under the digest of that file, or
  the app's `agent/ci` `success` under that digest, which stands for every required check (spec 16 §18.1 step 7).
  A
  repository switched to `aggregate` therefore passes the gate.
- On a device whose merge gate (`merge_gate` in the runner's `ci/area.json`) names a repository, deploy the controller
  together with or before the runner.
  The gate counts only statuses of the app's own account, which the controller
  names to the runner on every tick (op `app`); a runner of this version next to an older controller refuses every
  merge of a gated repository (`GATE_NO_APP`), and statuses an older controller posted without a digest never count.
  A newer controller next to an older runner is harmless: the runner answers `app` with `unknown_op`, which the
  controller ignores.

Then switch a repository to `aggregate` in this order:

1. In the repository's GitHub settings (branch protection and rulesets of every protected branch), replace each
   required status check `agent/<name>` by `agent/ci`.
   Where none is required, nothing changes there.
2. Where this device's merge gate (`merge_gate` in the runner's `ci/area.json`) names the repository, the gate needs
   no change: the app's `agent/ci` `success` under the digest of the base's `.agent/ci.json` stands for every
   required check (preconditions above).
3. Set `"statuses": "aggregate"` on the repository's entry in `/var/agent-ci/config.json` - or run install again with
   `--repository ...,statuses=aggregate` (install writes the whole entry from its options) - and restart the
   controller (`sudo launchctl kickstart -k system/swiss.dfx.agent-ci`).
   New heads get `agent/ci` alone; statuses already on a commit stay there.

### Check runs instead of statuses

A commit status has no state for "running", so GitHub draws a running check as the yellow dot of a waiting one.
With `"reports": "check_runs"` the controller reports check runs of the App instead: queued, running with the turning symbol, and ended with its result ([ADR-4550](../adr/4550-the-ci-controllers-checks-show-as-running.md)).
Without the key the controller reports statuses, so an update of the controller alone changes nothing.
The target is `check_runs` for each repository the controller serves, that is for each entry of `repositories` in its configuration.
`both` keeps the yellow dot beside the check run and is no target.
The key is for the controller of a device only: where the hub runs the checks itself (section 8.1) it always reports check runs.

The configuration `/var/agent-ci/config.json` exists on the controller's host only and is versioned nowhere, so nothing in a repository shows or changes this setting.

Carry the steps out in this order:

1. **The hub first.**
   Production runs a release with ADR-4550, whose hub reads the App's check runs beside its statuses.
   An older hub reads the start of the light checks from the status `agent/ci` alone and would order them again and again.
2. **Then the controller.**
   Install a commit with ADR-4550 (section 6, "Update to the next release") and check it ("Check the running commit").
   An older controller leaves unfinished check runs behind at each restart.
3. **No branch rule requires a status.**
   A required check `agent/<name>` or `agent/ci` that is bound to the App is met by its check run as well; one that names another source is changed first.
4. **Set the key** in each entry of `repositories` of the configuration, as the controller's account, and keep a copy of the file beside it:

   ```json
   "reports": "check_runs"
   ```

   With `install` instead, the option is part of the repository's whole entry, so repeat its `statuses=` and `release=`:

   ```sh
   sudo <program> --config /var/agent-ci/config.json install \
     --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>,statuses=<as before>,reports=check_runs' \
     --start
   ```
5. **Restart** (`install --start` did it already): `sudo launchctl kickstart -k system/swiss.dfx.agent-ci`.
   Here and in step 2 the controller has to run again within 5 minutes; after a longer silence the hub leads until the controller asks again (section 8.1).
6. **Verify** on a pull request of DFXswiss/backend whose head was pushed after the restart, while a check runs:

   ```sh
   gh pr view <n> --repo DFXswiss/backend --json statusCheckRollup \
     --jq '.statusCheckRollup[] | select((.name // .context) | startswith("agent/")) | [.__typename, .name // .context, .status // .state, .conclusion] | @tsv'
   ```

   - The running check and `agent/ci` are each a `CheckRun` with `IN_PROGRESS`, a waiting one a `CheckRun` with `QUEUED`.
   - No `StatusContext` `agent/<name>` or `agent/ci` is `PENDING`.
   - Each name is listed once, and not as `CANCELLED` while its check runs.
   - The page of the pull request in a browser shows the turning symbol at the running check.
   - After the end, each is `COMPLETED` with its result, and the head's light checks were ordered once only.
   - The result of each name is that of its newest check run, the one with the highest ID, also where an older one ended later:

     ```sh
     gh api 'repos/DFXswiss/backend/commits/<sha>/check-runs?filter=all&per_page=100' \
       --jq '[.check_runs[] | select(.name | startswith("agent/"))] | group_by(.name)[] | max_by(.id) | [.name, .id, .status, .conclusion] | @tsv'
     ```

     A name whose newest run here is `success` but that the page shows as `CANCELLED` had the end of its replaced run taken late.
     The hub counts the newest run then (ADR-4550, "What the hub reads"); only GitHub's page is wrong, until the next push.

What to expect and to look for:

- **A head from before the change** keeps its statuses, which nobody can delete.
  The controller keeps them up to date beside the check runs, so the yellow dot stays there until the check ends or the next push.
- **`ci.check_run_forbidden context=<name> state=<state>`** in `agent-ci.log`: GitHub refuses the App's check runs on that repository.
  The controller asks the hub, and the result goes out as a status on its word (`ci.check_run_as_status`).
  The installation needs Checks: Read and write (section 5, and ADR-871 section 10); the check runs come back by themselves after that.
- **`ci.github_failed call=check_run`** and `agent_ci_github_errors_total{call="check_run"}`: a call for a check run failed; a later tick or poll repeats it.
- **`ci.check_runs_unreadable`** or **`ci.check_runs_unwritable`**: the file `check-runs.json` in the spool, which names the controller's own runs, could not be read or written.
  Look at the space and the rights of the spool.
  While it cannot be written no new check run is created (`ci.github_failed … error=hub_awaited`), and each goes out with the first write that succeeds; a run that stands still gets its result.
  Do not delete the file: the runs of closed pull requests it names would stay unfinished for up to 14 days.
- **`ci.check_runs_full places=<count>`**, once until there is room again: every name in `check-runs.json` waits for the hub or for GitHub, so a new name gets no check run (`error=hub_awaited`).
  Its report is made again and goes out once a name is settled or its pull request closes.
  Look at why the hub does not answer (`runner.ci reports_failed`), and do not delete the file.
- **`ci.github_failed … error=hub_awaited`**: the answer to the creation of a check run never came, and the controller waits for the hub's decision.
  The hub names the run once GitHub delivered it, or lets the controller send the creation again once its record proves the run missing; that takes about two minutes, and the check itself goes on.
  - **`ci.check_run_given_up`**: after ten minutes without a proof the hub granted one more creation, once and for good for this state of the check.
    The first run is ended if it turns up within a day.
  - The message goes on for longer than ten minutes: the answer to that creation got lost as well, and the hub grants no other one without a proof.
    The next state of the check may get one more by the hub's grant, again after ten minutes.
    What the hub granted is in `hub.ci_creation`: `attempts`, `granted`, `reason` (`absent` or `unproven`) and `unproven`, the states granted without a proof.
    Look at why the mirror proves nothing: the projector's backlog, a delivery known as lost, or the comparison of the ledger.
- **`cicontrol.statuses head=<id> not_written=unclear:no_delivery`** in the hub's log, every minute: a creation of the hub's own controller got no answer, and the mirror neither names its check run nor proves that there is none.
  The hub makes no second one; the causes to look at are the same as in the point before.
  It holds back that check and `agent/ci`; the other checks of the head are reported.
  When GitHub cannot deliver the lost delivery again, a new commit gets check runs of its own.
- **`ci.check_run_as_status context=<name> state=<state>`** in `agent-ci.log`: the hub answered `status`, so the result went out as a commit status in place of a check run.
  A check run of the name that was unfinished gets the same report and ends with it.
  - After `ci.check_run_forbidden`: the point above.
  - Without it: the device is assigned to no workgroup of the organization that lists the repository, or the hub does not coordinate the repository.
    Assign the device or list the repository.
  - Or the spool names a creation the hub knows from another organization or commit, as after a spool was copied.
  - The check runs come back by themselves once the hub decides again.
- **`ci.github_failed … error=hub_awaited`** after `ci.check_run_forbidden`: the hub did not answer what becomes of the report, so GitHub shows nothing new, and the controller asks again.
  It writes no check run of that name on the commit before the hub answers, also once the App has the right again and after a restart.
  Look at the two points below.
- **`runner.ci reports_off`** in the runner's log: the hub does not know the question yet (an older release).
  It is asked again after 5 minutes, and until then a check run whose creation got no answer is not created again.
  Release the hub first.
- **`runner.ci reports_failed`**: the hub did not answer it, or refused it (`code=<code>`); the controller asks again and creates nothing meanwhile.
- **A check run that ended as `neutral`**, "no check of this head any more": the definition on the base branch no longer names the check, or the hub closed a migration check a stopped controller left.
  It holds no merge.
- **Back to statuses:** set `"reports": "statuses"` and restart.
  The controller posts statuses again.
  On a commit that has a check run already it keeps that run up to date beside the status, so nothing cancelled is left behind; the next push has statuses alone.
- **Before a repository is taken out of the configuration, or the controller is uninstalled**, set it back to `statuses`, restart and wait for one poll.
  Otherwise its unfinished check runs stay until the hub leads and ends them (section 8.1), and in a repository the hub does not check until GitHub ends them after 14 days.

## 10. A public repository whose suites run on the platform CI (ADR-817, ADR-863)

`DFXswiss/agent` can let the platform CI check the heads of its pull requests: its `.agent/ci.json` runs
`scripts/agent_ci_check.py`.
Its GitHub workflows no longer hand anything over: none of them runs a heavy suite, neither by itself nor on an order
([ADR-4554](../adr/4554-no-workflow-runs-a-heavy-suite.md)), so there is no gate that holds or delegates a head and no
release workflow (`platform-review-hold.yml` is gone; `CONFIG.platform_ci` of `scripts/review_hold.py` no longer
exists).
No release needs them on its head ([ADR-2559](../adr/2559-releases-need-fresh-results-of-the-heavy-tests.md)).
No push, no gate and no pull request event starts them.
The platform CI of the repository is built switched off; switching it on would run its light check on every pull request head (never a suite, ADR-4552) and narrows KONZEPT E-54 for the repository: both are the owner's decision (ADR-817
section 6).
After that decision:

1. Install the app on the repository (section 5) and give the repository an entry with `statuses=aggregate` (or
   `checks`) and the release rules of the repository:
   `--repository repo=DFXswiss/agent,org=…,wg=…,task=…,session=…,statuses=aggregate,release=develop>staging`.
   No entry of any repository starts a heavy check ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md)).
   The release gate reads the light workflows of GitHub and needs no platform check of that pull request.
2. Verify on one pull request a session opened and labelled `ci`: `agent/ci` appears within a poll and the light check
   `static` runs after the head's Review 1, and the page of the head shows its log.
   A commit status that is not `success` keeps the pull
   request from becoming ready.

To switch off, remove the repository's entry (no new `agent/ci`; a head that already shows `pending` needs a new push).

## 11. The CI start rule and the start of a check by hand (ADR-889, ADR-902, ADR-4552)

The controller follows the CI start rule of the owner (2026-12-10, CONTRIBUTING.md "CI start rule"):

- Every check of a repository's `.agent/ci.json` names its kind: `"kind": "light"` (format, lint, types, build, unit
  tests without a service, database, browser or Docker build, in a run of at most 3 minutes, ADR-3816) or `"kind": "heavy"`
  (everything else; a check without `kind` is heavy).
  A controller older than this rule refuses `kind` (the status
  `agent/ci` reads "invalid at /checks/0"): deploy the controller before a repository's file names kinds.
- A task in the working mode `coordinator` is no exception to the next point ([ADR-1478](../adr/1478-coordinator-light-checks-on-push.md) as amended on 2026-12-24).
- **No CI before Review 1** (ADR-902): no check of a pull request head
  starts before the defect-free Review 1 comment of exactly that head exists (the runner's record of this device, `ci.review_found source=runner`, else the A38 guard's count at GitHub,
  `source=github`).
  Until then its status reads "waiting for the defect-free Review 1 comment of this head" - where the review records
  decide (docs/platform/pull-request-records.md) "waiting for a clean Review 1 record of this head", and only that
  record starts it - and the head's page shows `held`; no VM is asked for.
  The label `ci` does not lift that hold, and a new head needs its own Review 1
  comment, or a Review 1 record of its own or carried over by the hub (`docs/a38.md`, section "Review records").
  An admin of the organization passes over it for the checks they order of one head with `agent-platform pr ci-start <pull request> --head <sha> --past-review` ([ADR-4463](../adr/4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md)): the log says `ci.review_passed_over`, and the hub's audit `pr.ci_start` names `passed_over`.
  Each release starts its check once; a check that then ends with a fault of the platform needs the Review 1 or a new start of an admin to run again.
  `ci.release_lost` says that the runner's answer to such a start was lost and it knows no check of it (a restart, or over an hour); nothing starts again by itself.
  `ci.release_dropped` says that an admin's release ended while its check waited; the check's status says so too, and an admin starts it again.
  Its `reason` is `new_key` when a member's later start or rerun gave the check a new key, and `restart` when the controller restarted.
  `ci.start_revoked` says that an admin's start past the review rule releases nothing any more, because the pull request left the head, the start is older than what this controller saw of the head, or the hub refused it; the controller ends it `pull_request_left` at the hub.
  When it does so with every such start, the hub or the runner is one from before the age of a start (`age_ms`): deploy the hub first, then the runner with or before the controller.
  `ci.start_dropped reason=workgroup_unknown` and `ci.order_unproven` appear once after an upgrade from a controller that kept an admin's start without its workgroup: the start or its waiting order starts nothing, and the admin gives the start again.
  A check that was queued for such an order waits with "its start named no workgroup: start the check again" until then.
  A single one may also be a start given right before the hub started again, or before the hub's wall clock was set back behind it: the hub then says no age, and the admin gives it again.
  `ci.start_waits` names what a start waits for: `head_not_synced` (the poll does not follow the head: a draft without the label `ci` and without a clean Review 1 record).
  `ci.start_unserved` in the log says that a start names a repository this controller's configuration does not serve.
  Only a release rule's pull request is not held (`rule=release_rule`).
- A draft without the label `ci` starts nothing: no attribution, no audit row, no status, no VM.
  The exception (2026-12-26): where the review records decide, a clean Review 1 record of the current head starts its light checks on the next poll, on a draft without the label as well, and nobody sets `ci` there.
  A release rule's pull request keeps the label as its condition.
- A pull request that is no draft, or a draft with the label `ci` (any case), queues the light checks of the current
  head on the next poll; they start once the head's Review 1 comment exists (a release rule's pull request: at once).
  They run once per head: leaving draft never restarts a light check the head already ran.
  The controller polls, so
  the label `ci` and the Review 1 comment may come in either order here; on GitHub the order is binding (label first,
  then the comment; ADR-902).
  On GitHub, leaving draft
  starts no workflow run.
- The gate of GitHub Actions (ADR-1145): for a pull request whose light checks may start and whose current head has the Review 1 comment the A38 guard counts, the controller starts `ci-after-review-1.yml` once per pull request and head (`ci.gate number=<n> sha=<head> outcome=dispatched`), also when a person set `ci` on GitHub after the comment.
  It starts nothing when each light workflow the repository has has a run on the head already (`outcome=ran`: the gate started them; a heavy suite does not count; ADR-1921), and a repository without the gate logs `outcome=absent`.
  It starts the gate only when the comment's own gate cannot have started the light checks: the label `ci` came after the Review 1 comment, or the gate's own run of that comment (named `gate pr <n> comment <id>`) has ended.
  Only a comment of the first review run counts as the Review 1 comment; a defect-free Review 2 never does.
  While that run is not listed within `GATE_RUN_CREATED_S` (600 s) of the comment, or still runs, nothing is started.
  A run not listed once that window has passed never comes, and the gate is dispatched once for the head.
  The started heads are kept in the ledger (`gated`); a refused start logs `ci.github_failed call=gate` and is asked again on a later poll (the App's installation needs Actions).
- **No heavy check runs in the CI** ([ADR-4552](../adr/4552-no-heavy-check-runs-in-the-ci.md), the owner's decision of 2026-12-30): not by itself, not on a release head, not on a command, a start or a rerun, in no repository.
  It has no run and posts no status, `agent/ci` does not count it, and the merge gate neither requires nor counts its `agent/<name>`.
  A heavy check a controller from before this rule left running, queued or waiting for a retry ends with the first poll: its status reads "stopped: heavy checks never run in the CI".
  A release rule (section 2) serves the light checks of its head only.
  **Mixed versions:** a controller from before ADR-4552 still starts heavy checks: those of a release head, those a comment names, and a start or rerun of the hub that names one.
  Stop or upgrade every such controller; only then does the rule hold.
  The hub refuses a start that names a heavy check (`unknown_check`) only where its kept facts of the head name the check heavy; without them it hands the start on.
  That the hub sends no retry schedule for heavy checks (`ci_retry.heavy`) ends only their automatic retries.
- A running check normally outlives a restart of the runner: the next runner goes on with it in its VM.
  One the restart still cut (`runner_restarted`) runs again on the same head by itself, each time (`uncounted` of `ci_retry`).
- A newer head ends every check of the older head in the same poll (`superseded`).

**Start a light check by hand.**
A person with write access to the repository - or a session on that person's
explicit order - comments on the pull request, on a line of its own:

```text
/agent-ci run <40-hex head sha> format lint
```

It starts the named light checks of the base's `.agent/ci.json` on that head; a heavy check it names starts nothing,
and a command without a name is dropped (ADR-4552).
The SHA should be the pull request's current head (`gh pr view <n> --json headRefOid`); a command for
another head starts nothing while that head is not the current one (`ci.order_dropped number=<n> reason=not_the_head`,
logged once), but it is read again every poll and applies once that head is the head again (a push back, or a head
pushed after the poll listed the pull requests); there is no bound other than the newest 100 comments.
The account must be a person's
(`user.type` `User`, never a bot or an app) with the collaborator permission `admin`, `maintain` or `write`; other
comments are ignored.
The controller reads the newest 100 comments of each repository once per poll,
so the checks start within `poll_seconds` once the defect-free Review 1 comment of the head exists
(ADR-902), at once when the pull request is a release rule's. A check that already ran on the head is not started again
by this command (a member's rerun does that on the same head, `agent-platform task ci-rerun`) - except one whose run ended `error`, a fault of the platform (no CI VM, a lost VM,
a runner restart): a new command that names it runs it again under a new key (`ci.check_ordered_again
number=<n> check=<name>`).
A check whose status reads `error` "cancelled (...)", such as after used-up credit, runs again the same way.
A check that ended `failure` or `success` is never run again by a command, also after
a restart of the controller.
Nothing runs again by itself except by the hub's retry schedule.

**Automatic runs after an infrastructure fault** (contracts/changes/CI-RETRY.md): the hub sends the schedule in the
device state (`ci_retry`: 3 runs, 60 s and then 300 s, the closed reasons such as `workvm_unavailable`, `vm_lost`,
`upstream_error`); the controller carries it out.
An end a restart of the runner caused (`runner_restarted`) counts as no run (`ci_retry.uncounted`), so such a check runs again each time.
Such a check's status reads `pending` "retry 2/3 after vm_lost"
(log `ci.check_again number=<n> check=<name> run=<k> reason=<reason> wait_s=<s>`), and after the last run `error`
"... after 3 attempts"; a restart of the controller keeps the count, the rest of the wait (at most 3600 s) and the
status.
Without the hub's field (an older hub or runner) nothing runs again by itself.

**`ci.check_unjudged number=<n> check=<name>`**: a check ended `error` while the runner had no device state yet
(right after its start, `retry` answered `not_ready`), so whether the hub runs it again is not known.
The end is audited and counted at once; only the retry decision waits: the status reads `pending` "ended (vm_lost),
waiting for the retry schedule" (the reason of the end in the brackets), and `agent/ci` stays `pending`.
Once the runner has its device state the decision follows the hub's schedule; after 300 s without one
(`UNJUDGED_KEEP_S`, log `ci.check_unjudged_ended number=<n> check=<name>`) it is judged as without a schedule and stays
`error` - a runner that has no device state that long is not reaching the hub (check its log and the hub), and a new
command runs the check again.
A new command that names the check meanwhile does not wait: the check runs again under its next key
(`ci.check_ordered_again`).
A newer head or a closed pull request drops the waiting decision and cancels nothing (the check had ended); a newer
head posts `error` "superseded by a newer head" on the old head's statuses.
A draft without `ci` leaves it to the schedule: a retry it queues waits paused, and the label alone starts nothing.
Where the controller started again and only starts of ADR-4463 had ordered the check, such a draft is not followed: once the schedule is known, or after the 300 s, the check ends with its own error under the same log line and does not run again; a new start runs it.
Where another pull request reported the same name on that commit, or the ledger of an older controller cannot tell, the decision ends without a report and the status stays as it is, at worst `pending`; a new start, the label `ci` or a new head ends it.
After an upgrade from such a controller that holds for every head that was open then.
When that draft got a newer head, the `error` "superseded by a newer head" below is left out on the same names.
Every other decision below gets its `error` also where another pull request had reported on the commit, unless that one is followed and reports the name itself.
A pull request that comes to the commit of such a draft posts nothing while the controller cannot write its ledger (`ci.ledger_unwritable`), also no last word for a head it left; the reports go out with the first write that succeeds.
A restart of the controller keeps the waiting decision in the ledger (`ended` with `pending`) and judges it for the
rest of its 300 s - it never starts the check afresh.
It follows the pull request for that also when it is a draft without `ci` now, but only for a decision of the base's
current definition, the only one it can restore; when the pull request has a newer head now, the old head gets `error`
"superseded by a newer head", and a closed one gets no further status.
A decision of the current head that can never be restored ends as an orphan of the ledger ends: under an earlier
definition of the base with `error` "superseded by a changed .agent/ci.json on the base", for a head refused now with
`error` "stopped: the head is no longer checked", each on the check's status and the aggregate.
Where the pull request is followed again and already reports one of these statuses under the new definition, for example
because the check runs again, that status stays and gets no such `error`.
Where another pull request has the same commit, the statuses it reports get no such `error` either: it posts its own
again, but no `success` older than a `failure` GitHub took on that check.
A light check the command names runs also on a draft without the label `ci`, also
one that waits there already (queued, or stopped when the pull request became such a draft).

When a pull request becomes a draft without the label `ci`, a light check of it that runs and that no command ordered
is stopped in the runner (`ci.check_paused number=<n> check=<name> check_id=<id>`, a `cancel` with reason `stopped`,
audited `ended` `cancelled`/`stopped`); its status says "waiting for the label ci or ready for review".
The label `ci`
or ready for review starts it again under the key `<repo>#<n>@<sha>/<digest>/<name>#<k>` (`k`: how often it was
stopped), so the runner never joins the stopped check.

**After a restart of the controller** (an update, `launchctl kickstart`): a replay never starts a check again; only a
new comment does.
The ledger (`open-heads.json` in the spool) keeps every handled command (`orders`: comment ID, head
and names) as long as the read of the newest 100 comments returns it - also while the pull request is closed or its
head is pushed over, since a reopen or a push back makes that head current again - and every command not applied yet
(`pending`); the restarted controller skips the comments it names (no `ci.order` line for them) and applies the
pending ones once.
A check a command ordered that was queued
or running at the restart comes back from the ledger's heads (the heads with open checks), also on a draft without the
label `ci`: the restarted controller follows it again and it ends with its result (`ci.orphan_resumed`).
A heavy check in the ledger of a controller from before ADR-4552 does not come back: it is cancelled and ends (above).
A check that ended under a later key than its first (a run again after an infrastructure fault) - a
`success`, a `failure` or a final `error` - or ended `cancelled` under any key, is restored from the ledger's `ended` as ended with its status and starts
nothing, also when the runner no longer keeps its key: a success after a retry stays a success.
A new command runs such a check again only after an `error` or a `cancelled`, as within one run of the controller,
under its next key (the ledger's `ended` keeps the key and end of every run of an ordered check), so the runner never
joins the old end.
Without a new command nothing runs again: a check that ended for good (a success after a retry, a final `error`, a `cancelled`) is
restored as ended with its status.
A command for another head applies once
that head is the head again, as above.
A ledger that was lost or unreadable (`ci.ledger_invalid`) knows no handled
command: then the commands among the newest 100 comments apply once more.
A command posted while the controller was
stopped takes effect at its next poll if it is still among the newest 100 comments; otherwise post it again.
`ci.order_unjudged comment=<id>` (once per comment and start; `unknown` for a comment without an ID) names a comment
among the newest 100 whose fields do not have GitHub's shape (for example `user: null`): the controller cannot tell
whether it is a command, so while it is read, the other commands still apply, but no handled command is forgotten and
a repository still seeding stays seeding and applies nothing; it clears by itself once 100 newer comments push it out.

**The first start after the deploy of #900** finds a ledger without `orders` (written before #895): the first
successful and complete read of the comments of each repository marks every command it returns handled without
applying it (`ci.orders_seeded commands=<n>`), so the deploy starts no check again; until then the repository stays
seeding, also across restarts, and applies no command.
A command posted shortly before that start, whose checks had not
started yet, is not applied either: post it again.
On GitHub Actions no heavy suite starts, neither by itself nor on an order
([ADR-4554](../adr/4554-no-workflow-runs-a-heavy-suite.md); CONTRIBUTING.md, "Heavy test suites").

**The merge gate** (spec 16 §18.1 step 7) requires every light check; a status of a heavy check, from a run before
ADR-4552, is neither required nor counted, whatever it says.
