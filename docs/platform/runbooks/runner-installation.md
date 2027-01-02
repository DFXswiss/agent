# Runbook: runner installation and operation (LaunchDaemon, doctor)

Scope: installing `agent-runner` on a runner device (macOS arm64, Apple virtualization), running it as a system
LaunchDaemon, checking it with `doctor`, and the faults that need an operator
([05 §1](../spec/05-runner.md#1-host-daemon-agent-runner), [§2.3](../spec/05-runner.md#23-outbox-pull-websocket),
[00 §7](../spec/00-overview.md#7-coexistence-with-the-legacy-code), ADR-022, ADR-039).
The legacy runner
(`swiss.dfx.agent`, `~/.local/share/agent`) is independent; a runner device of the platform carries none
(E-78), and one that is left over there is removed.

**Runner devices are plain, interchangeable VM hosts, without exception** ([KONZEPT E-78](../KONZEPT.md#e-78)).
Every
runner device gets exactly the same installation.
Put nothing further on one: no service, token, key or configuration
of its own.
A device must be replaceable at any time by an empty one with the same installation.

**A runner device is only hardware** ([KONZEPT E-62](../KONZEPT.md#e-62),
[ADR-538](../adr/538-a-runner-is-only-hardware.md)).
It provides Lima VMs to the platform and nothing else; every
credential function belongs to the central executor of the platform ([central-executor.md](central-executor.md): its
installation and what it takes since step P2).
Until that central path is live (ADR-538 P2–P4),
the runner devices still carry the functions: the steps of this runbook that install Claude Code, the `login` extra or
credential settings are marked as **legacy path**.
They keep the devices
already in service running.
**No further device gets them** (rule E-78), also not one that replaces another, except a new runner device of the platform under the owner's exception below (a device of an organization: only what KONZEPT A25 point 3 names).
The platform profile still installs them today.
Exception of the owner of 2026-12-16 to rule E-78, approved with the words "do it! jetzt umsetzen!": new runner devices of the platform are added now, before step P6.
Such a device has no operator secret file or setting (for example no `AGENT_RUNNER_OPENROUTER_KEY_FILE`, `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR` or `AGENT_RUNNER_OPERATOR_GITHUB_TOKEN_FILE`) and runs with `LOGIN_AUTOMATION=off`.
Everything else is as for every runner device of this runbook.
Answered on 2026-12-16 by the orchestrator under the owner's delegation of that day ("beantworte du wenn du kannst"): such a device gets exactly what every runner device gets today, so the platform key of ADR-470 and the scope keys of the scopes `platform` and `cred` only if every existing runner device has them too.
It has no operator secret file or setting and runs with `LOGIN_AUTOMATION=off`; nothing wider.
Step P6 strips it like every other runner device (§7).
The exception covers nothing else.
The legacy-path functions end with the strip (§7),
and a platform device installed from the release of step P6 on gets none of them: no subscription, token, key file,
mailbox or login program, and no `AGENT_RUNNER_*` setting that names a credential file (devices of an organization:
the recorded exception of ADR-538 §6 until D-538-1).
`agent-runner doctor` reports in `hardware_only` (§4) what of
them is left on a device.

**On macOS only a minimal VM launcher** ([KONZEPT E-96](../KONZEPT.md#e-96), [ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), 2026-12-22).
What this runbook installs on macOS - the runner daemon, its PostgreSQL, Python, Node.js, the maintenance daemon, the profiler and their sudo rules - is today's state that ADR-2020 removes, never the target.
The target installation is the launcher alone, which starts, stops and deletes Lima VMs on the hub's order; the work packages of [runner-host-inventory.md](../runner-host-inventory.md) move everything else, and ML-12 rewrites this runbook for the launcher.
Install nothing beyond what this runbook already installs.
A runner device has one job, to host Lima VMs, and looks the same after every VM (amendment of 2026-12-26): only the packages this job needs are installed, and everything else is uninstalled.
Until the work packages end, these stay installed: Lima, what this runbook installs for today's runner, and the runner's update service.
The Command Line Tools of macOS stay as well, with the `git` and `python3` the runner and its release use, and so does the CI controller on the device that carries it, until P11a and P11b.
So does what [runner-host-inventory.md](../runner-host-inventory.md#outside-this-repository) lists with a condition that is not met yet (the metrics exporter, the log and metrics agent, the egress client, remote access).
The update service is the owner's exception of 2026-12-25 ([platform-release.md](platform-release.md) §2.4); its own Python is part of it.
What has a work package or a condition goes when that is met, never before; every other package, application and service is left over and is removed.
[device-state.md](device-state.md) shows how to prove that a VM left nothing on a device.

## 1. Prerequisites

- macOS on Apple silicon, Lima ≥ 2.3 with the `vz` VM type, PostgreSQL binaries (the runner manages its own loopback
  cluster under its home), Python 3.12, Node.js with `npm` (for Claude Code on the host, below; legacy path until the strip, §7).
- A dedicated unprivileged account (the **runner account**) that owns the Lima instances; the daemon never runs as
  root (`service install` refuses root as `UserName`).
  The runner account needs no `sudo`; the steps that need root
  run from an administrator account (§3).
- The agent repository checked out for that account, installed with `pip install -e ".[platform]"` in a virtual
  environment **that has pip** (`python3.12 -m venv <venv>`; `uv venv` only with `--seed`), owned by the runner
  account: the platform profile below installs the `login` extra with `<venv>/bin/python -m pip` as the runner
  account and stops with `login_extra_install_failed` when the environment has no pip.
  The Python it is made from may be Homebrew's or one uv keeps in the runner account's home.
  The update service of the device never uses it: root starts no program the runner account can write, so the release command installs a Python of the service's own, and there is nothing to install for it by hand ([platform-release.md §2.4](platform-release.md#24-the-update-service-one-step-per-mac-once)).
  The golden build
  reads `images/`, `src/agent_guest/` and `contracts/` from this checkout; an install without a checkout (wheel)
  needs `AGENT_RUNNER_GOLDEN_TEMPLATE` pointing to a checkout's `images/golden.yaml`, else the build stops with
  `golden_source_missing` (KOR-03).
- **Legacy path – Claude Code on the host, at the version the golden pins** (until the strip of ADR-538, §7; a device
  stripped or installed after it has no Claude Code on the host).
  "Connect Claude subscription"
  ([05 §11.2](../spec/05-runner.md#112-claudelogin--setup-token-relay-default)) runs `AGENT_RUNNER_LOGIN_ARGV`
  (default `claude setup-token`) **on the host**, not in a VM; the runner looks the program up in its own `PATH` (the
  `PATH` written into the plist at `service install`).
  Without it the device takes no subscription login (it
  announces `login.cli_missing`, below), so the logins go to another device or are refused with `login_cli_missing`;
  `login_cli_failed` remains only for a program that goes missing between the announcement and the login.
  A device
  without a platform OpenRouter key then has no model access of its own at all.
  The pin is
  `claude_code` in `images/versions.json` of the release checkout, the same value `agent-runner image build` uses
  (`agent-runner image list` shows it per golden).
  Install it from an administrator account into a directory of the
  service `PATH` (Homebrew's Node: `/opt/homebrew/bin`), so the runner account can run but not change it.
  `node`
  must be in the same directory as the `claude` link: the login passes on only that directory and the system
  directories in `PATH`.

  ```sh
  V=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["claude_code"])' <checkout>/images/versions.json)
  npm install -g "@anthropic-ai/claude-code@$V"
  claude --version        # "<V> (Claude Code)"
  ```

  Check: `agent-runner doctor` prints `runner.doctor.check name=login_cli result=ok detail=version value=<V>` (§4);
  `hardware_only` lists the program as left over until the strip.
  The runner starts this program only
  with an empty temporary home (no account profile on the host is read or written); never log in with it by hand.
  Update it
  only together with the golden: after a pin change passed the
  [Claude Code upgrade gate](claude-code-upgrade-gate.md), install the new version on the host when the new golden is
  released ([golden-image-release.md](golden-image-release.md)); doctor warns `version_mismatch` while they differ.
  On a platform device the release command does it after the golden
  ([platform-release.md §2](platform-release.md#2-a-runner-devices-side)), as the administrator it signs in as, and
  it also installs the pin where Claude Code is missing on a device of the legacy path already in service (its login browser
  `<runner home>/ms-playwright` exists; a stripped device gets none, §7): the release log names it
  (`release.host … claude=installed_<V>`), so no device of the legacy path stays without it and no install by hand is
  needed after the first release.
  Until it is there the runner announces `login.cli_missing` instead of
  `subscriptions` to the hub, which then sends subscription logins to another device; with no other device the agent
  tool answers `no_device` with `login_cli_missing`.
  While Codex alone is missing the runner leaves out `login.program`, and the web client and the agent tool name the same cause for a ChatGPT login.
  Once the program is found the runner reconnects within one
  heartbeat (15 s) and announces the logins again.

## 2. Configuration

All settings are environment variables `AGENT_RUNNER_*` ([05 §1.3](../spec/05-runner.md#13-configuration-agent_runner_-fail-closed));
an unknown name or an invalid value stops the process with `config_invalid <NAME>` (the value is never echoed).
Required for the daemon: `AGENT_RUNNER_HUB_URL` (`https://`), `AGENT_RUNNER_PLATFORM_ROOT_KEY`; connecting GitHub with the device flow
needs `AGENT_RUNNER_GITHUB_CLIENT_ID` (the GitHub App of ADR-015 with the repository permissions Contents, Pull
requests and Issues "Read and write" and Metadata "Read-only"; Actions "Read and write" for `github.get_job_logs`,
`github.rerun` and `github.workflow_dispatch`, ADR-552, ADR-1259) and, so that one sign-in reaches every repository of
the account (rule E-29, ADR-077), `AGENT_RUNNER_GITHUB_OAUTH_CLIENT_ID`: the public client ID of an OAuth App the
operator registers once at GitHub (Settings → Developer settings → OAuth Apps → New OAuth App; any homepage and
callback URL, the callback is not used; tick "Enable Device Flow"; no client secret is created or stored).
With it
"Connect GitHub" uses the OAuth App (scopes `repo workflow`), without it the GitHub App.
`AGENT_RUNNER_GITHUB_APP_SLUG`
(the URL name of the GitHub App, `https://github.com/apps/<slug>`) lets a held operation link the App's installation
for an owner.
Connecting with an existing GitHub token and every GitHub operation work without any of them
([05 §11.4](../spec/05-runner.md#114-github-connect-adr-015)).
After a change, restart the daemon: the web offers the
sign-in only for devices that announce it.
Legacy path: platform devices may set `AGENT_RUNNER_OPENROUTER_KEY_FILE` (file 0600; refused on org devices).
The settings `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR` and `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS` have no effect on any device since 2026-12-27: a token file is no subscription.
Remove them with [operator-subscriptions.md](operator-subscriptions.md#4-move-a-device-away-from-its-token-files): `doctor` names them in `operator_subscriptions`, not in `hardware_only`, and no release refuses them.
Every other setting of this paragraph and of the GitHub sign-in above is a credential setting of ADR-538 §6: it
moves to the central executor, is named by `doctor` `hardware_only` while it is set, and is removed in the strip (§7).
A platform device installed from the release of step P6 on refuses them (devices of an organization: ADR-538 §6,
D-538-1).
`AGENT_RUNNER_TEST_MODE` MUST be `0` in production.
Home: `~/.local/share/agent-runner` (0700).

## 3. Install

1. As the runner account, export the configuration and enroll the device
   ([device-certification.md](device-certification.md)).
2. Install the service from an **administrator account** (the runner account has no `sudo`), with the runner's
   settings and nothing else of the administrator's environment, naming the runner account:

   ```sh
   sudo env -i PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin \
     AGENT_RUNNER_HUB_URL=… AGENT_RUNNER_PLATFORM_ROOT_KEY=… <further AGENT_RUNNER_* settings> \
     <venv>/bin/agent-runner service install --profile platform --user <runner account>
   ```

   Only for a platform device already in service (rule E-78, above).
   A new runner device under the owner's exception of 2026-12-16 (above) is installed the same way, with `AGENT_RUNNER_LOGIN_AUTOMATION=off` among the settings (an explicit value wins over the profile) and no operator secret file or setting.

   (`--profile org` on an org device).
   The command writes `/Library/LaunchDaemons/swiss.dfx.agent-runner.plist` with
   `UserName=<runner account>` (from `--user`, else `SUDO_USER`), `RunAtLoad`, `KeepAlive`, `EnvironmentVariables`
   (`AGENT_RUNNER_HOME` – without the setting the default below the runner account's home; it must be the home used
   for `enroll`, else the daemon runs unenrolled –, `PATH`, `HOME` (the runner account's home, so `limactl` run with
   exactly this environment finds `~/.lima`) and every runner
   setting that differs from its default – launchd has no other configuration source; no secret is among them) and
   runs `launchctl bootout`/`bootstrap system`.
   The plist names no resource limit: launchd.plist(5) documents that `NumberOfFiles` and `NumberOfProcesses` of a
   system-wide daemon also set the machine's `kern.maxfiles`, `kern.maxfilesperproc`, `kern.maxproc` and
   `kern.maxprocperuid`.
   The daemon sets its own limits at its start with setrlimit(2), which changes no machine-wide value
   (`agent_runner.rlimits`, ADR-2020 L2 and L3; log line `runner.limits processes=<n> files=<n> core=0`); so do the
   CI controller (`ci.limits ...`), the maintenance daemon and the watcher of the packet filter.
   These limits come with the release itself, on every device it reaches; the watcher's script with the release's
   `workvm install` on every device with work VMs; the way back is the previous release.
   A plist written before ADR-2020 ML-02 still carries `SoftResourceLimits.NumberOfFiles` (HOT-61): run this command
   once more on each such device to remove it, then compare `sysctl kern.maxfiles kern.maxfilesperproc kern.maxproc
   kern.maxprocperuid` with a device of the same macOS without the key (or with the values after a reboot): a lowered
   `kern.maxfiles` from the old key returns to the system's value only with a reboot.
   `launchctl procinfo <pid of the daemon>` shows the limits the daemon runs with.
   The `PATH` given here is the daemon's `PATH`: it must contain Lima,
   the PostgreSQL binaries (and, on the legacy path, Claude Code, §1).
   The platform profile also installs the `login`
   extra and Chromium for the runner account and sets `LOGIN_AUTOMATION=on` (legacy path, removed with the strip of
   ADR-538); the org profile sets it `off`.
   Operator root in the guest VMs is the hub's decision per device (§3a).
   Logs: `$AGENT_RUNNER_HOME/log/runner.{out,err}.log`.

   As root, the platform profile also installs what an operator's runner profile needs (ADR-465,
   [profiling.md](profiling.md)): it downloads the pinned py-spy wheel (macOS arm64, checked by sha256) from PyPI and
   writes its binary and the root-owned wrapper to `/usr/local/libexec/agent-runner-profile/` (that folder and every
   one above it must be root's alone) and the sudoers rule `/etc/sudoers.d/agent-runner-profile` (checked with
   `visudo -c` before it is written), which lets the runner account run only that wrapper as root.
   It stops with
   `profile_install_failed` and one of `digest` (the download is not the pinned wheel), `archive` (no py-spy in it),
   `sudoers` (`visudo` refused the rule), `unsafe_directory` (a folder of the path is a link, not root's, or writable
   by others: fix its owner or mode) or, for a download that failed, `download_failed`.
   `service uninstall` (root)
   removes the rule, the wrapper and the binary.

   The daemon **starts at once** (`RunAtLoad`), so install the service only after step 1: a daemon that is not
   enrolled keeps running with any formally valid root key, ends only its hub tasks (`not_enrolled`) and fills the
   VM pool.
   To prepare a device before its enrollment, stop and disable the daemon right after the install
   (`sudo launchctl bootout system/swiss.dfx.agent-runner`, `sudo launchctl disable system/swiss.dfx.agent-runner`;
   the disable survives a restart); after the enrollment `sudo launchctl enable system/swiss.dfx.agent-runner` and
   run the install command again.
3. Build the golden image ([golden-image-release.md](golden-image-release.md)) once the daemon received its first
   device state: the golden has the hub's `decisions.vm_size` (ADR-820), which the daemon keeps in its home
   (`decisions.json`) after its first device state of the active device; before it `agent-runner image build` refuses
   with `decision_missing decisions` and builds nothing, and `agent-runner pool status` names the missing decision.
   Until the golden is ready the hub places no VM on the device (`doctor`: `golden`).
4. Check as the runner account, with the runner's settings and the `PATH` of step 2 (Lima and PostgreSQL are
   looked up there; the `login_cli` and `hardware_only` checks read the `PATH`, `hardware_only` also the settings,
   from the installed plist itself):
   `PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin <venv>/bin/agent-runner status` (identity,
   hub connection, outbox backlog, VMs, sessions, pool, capacity) and the same with `doctor`.
5. Platform device only - the release command's access, once, as part of the installation
   ([platform-release.md §2.1](platform-release.md#21-switch-over-by-itself-on-the-first-release)): the
   administrator account it signs in as has the operator's release key in `~/.ssh/authorized_keys` and may run
   `sudo` without a password (a rule in `/etc/sudoers.d/`, checked with `visudo -c`); every release step runs as
   root through `sudo -n`, and Claude Code on the host is installed as that account.
   Then add the device as one line
   to the release command's device list; from there on no release needs a step on the device.

Changing a setting means installing the service again with the new environment (the plist is rewritten).
The plist
starts the interpreter the install command ran with.
On a platform device the release command switched over to its
release layout ([platform-release.md §2.1](platform-release.md#21-switch-over-by-itself-on-the-first-release)), run it
with that layout's interpreter instead of `<venv>/bin/agent-runner`:
`sudo env -i … <base>/current/.venv/bin/python -m agent_runner service install --profile platform --user <runner
account>` (`<base>`: the directory the plist's `ProgramArguments` start `current/.venv/bin/python` from).
An install
from the venv of step 2 points the daemon back to that older checkout, and the next release would switch `current` to
it (`adopt`).
`sudo <venv>/bin/agent-runner service uninstall` (administrator account) unloads and removes the daemon only.

## 3a. Root of the runner account in the guest VMs (`guest_operator_root`)

The Lima default user of every guest VM is the runner account.
Whether it has root in the guest VMs is a decision of the hub per device (ADR-465 section 6 and its addendum, ADR-820;
[05 §3.1](../spec/05-runner.md#31-golden-image)), sent in the device state as `decisions.guest_operator_root`; the
device has no setting for it any more:

| Device | Default at the hub | Lima default user in a guest VM |
|---|---|---|
| Platform device | `true` (the default of the kind `platform`) | root (`limactl shell <vm> sudo …`): the platform operator's root |
| Organisation device | `false` (the default of the kind `org`) | only `systemctl restart agent-guest-control`/`agent-guest-api` and Lima's two reads |

An organisation's device admin who wants root in the guest VMs of their own device switches it on at the hub with the
Agent API (a request signed by the admin's browser session; the web app has no form for it yet):

```http
PUT /v1/orgs/<org>/devices/<device>/operator-root
{"guest_operator_root": true}
```

`null` withdraws the override, and the default of the kind applies again.
A platform operator sets the same for any
device, or a default per kind, with `PUT /v1/platform/decisions` (`{"field": "guest_operator_root", "value": false,
"scope": "device", "device_id": "<device>"}`).
Every change is an audit row `device.decision`, and the device takes it
with its next device state (a `reconcile` hint is sent at once).

A device updated from an older release whose environment still sets `AGENT_RUNNER_GUEST_OPERATOR_ROOT` keeps
starting: the value is not read, the daemon names it once at its start (`runner.config_moved
name=GUEST_OPERATOR_ROOT`) and reports `runner.alert config_moved` with the names to the hub.
An explicit former value
is kept where it differs from the device kind's default: the runner also reports `runner.alert guest_operator_root_on`
(`on`) or `guest_operator_root_off` (`off`) once per start, and the hub writes the device's override once, while the
device has no override of its own yet - `true` for an organisation's device that had `on`, `false` for a platform
device that had `off` (so such a platform device does not get root in its guests from the kind default `true` after
the update, ADR-465 section 6) - with an audit row `device.decision` with the device as actor (in the organisation's
audit for an organisation's device).
The hub's job `device.decision_carry` writes it within about 30 s of the
runner's first start on version 19, and the device takes it at once; until then the kind default applies, so a platform
device that must stay without root should have no session VM started in those seconds (drain it before the update,
platform-release.md section 2.2).
A value equal to the kind default (`off` on an organisation's device, `on` on a
platform device) writes nothing.
The hub takes a decision of one device only from a
runner of version 19 or later: for an older runner, which keeps its own former settings, both routes answer
`409 decision_ignored` until the device is updated.
Until every device runs 19 (the hub's minimum runner version
then rises to 19), an operator sets a platform or kind default only to the former runner default; any other value is
`409 decision_ignored`, since the older runners would keep their former one.
From then on only the hub decides:
the admin switches it off with the route above, and a later report changes nothing.
Remove the variable from the
device's service environment at the next `service install`; the installation no longer writes it.

Know what it means before switching it on: whoever controls the runner account then has live root in every session VM
of the device, including the sessions of other members of the organisations the device serves and their credentials
while in use (ADR-465 section 6).
Session users never get sudo, either way.

The value reaches each VM at its next boot: a new VM at once, the warm pool VM before it is handed out (it is
replaced), a running workgroup VM after it was stopped and started again (idle stop, the hub's `idle.vm_s`).
Only VMs of a
golden built with the addendum read it (its `images/golden.yaml` declares the parameter `AGENT_GUEST_OPERATOR_ROOT`); a
VM of an older golden keeps the rule it was built with until the device switches it to a new golden
([golden-image-release.md](golden-image-release.md), 05 §3.6).
Check in a VM: `limactl shell <vm> sudo -n -l` lists
`(root) NOPASSWD: ALL` with the setting on, and with it off the four `systemctl restart` commands (each guest service
with and without `.service`) and the two reads.
`agent-platform device profile` works either way ([profiling.md](profiling.md)).

## 4. `agent-runner doctor`

One line per check, in fixed order, result `ok`, `warn` or `fail` with a closed code and never a secret:

- Check: `os`
  - ok: macOS
  - Typical fail / warn and remedy: `unsupported` – other OS
- Check: `lima`
  - ok: `limactl` ≥ 2.3.0
  - Typical fail / warn and remedy: `lima_missing` / `lima_version` – install or update Lima
- Check: `vz`
  - ok: `vz` VM type available
  - Typical fail / warn and remedy: `vz_unavailable`
- Check: `postgresql`
  - ok: store answers and asks for the password at a login of the role `agent` without it (value `auth=scram-sha-256`)
  - Typical fail / warn and remedy: warn `store_missing` before the first `run`/`enroll`; `store_unavailable` – see the daemon log; `store_auth` – asked right after `doctor`'s own start of the store, which already set the store's rule again: `auth=none` – the running server still lets the role in without a password, so its rule changed after that start:
    run `doctor` again, and if it stays, compare `pg/data/pg_hba.conf` under the runner home with the rule of 05-runner.md §1.4 and read `pg/pg.log`; `auth=unknown` – the server gave neither answer within 5 s (not reachable, still starting, no free connection): read `pg/pg.log` and run `doctor` again
- Check: `golden`
  - ok: a `ready` golden
  - Typical fail / warn and remedy: `no_golden` – build one
- Check: `stopped_vms`
  - ok: `none`, or `held` while no cause holds a stopped outdated VM for longer than the hub's bound (`after_s`)
  - Typical fail / warn and remedy: warn `held_too_long` - the value names the VMs, their bytes, each cause with its oldest `since`, and the goldens only they keep:
    `subagent` - end the child session in its task, `workspace_incomplete` - commit and push the work, or end the session, which discards it; never delete such a VM by hand;
    warn `after_unknown` - the hub sent no bound yet: update the hub first
- Check: `disk_room`
  - ok: the free disk takes one more VM start and the build of a golden beside its reserve
  - Typical fail / warn and remedy: warn `low` - `room_mib` is below `needed_mib` (no new VM starts here and no VM moves to a new golden) or below `build_mib` (no golden can be built here): release what `stopped_vms` and `golden_disk` name; warn `unreadable` - the volume cannot be measured
- Check: `landlock`
  - ok: ABI ≥ 4 in the build record
  - Typical fail / warn and remedy: warn `record_missing`; fail – rebuild the golden
- Check: `login_cli` (legacy path, until the strip of ADR-538)
  - ok: the login command (`LOGIN_ARGV`, default `claude setup-token`) is found in the daemon's `PATH` (from the installed plist; before the install the caller's) and runs; for the default command `claude --version` equals the golden's pin (value: the version)
  - Typical fail / warn and remedy: `login_cli_missing` – not found, not executable or `--version` fails: install Claude Code (§1) or fix the service `PATH`; while it is not found or not executable the device announces `login.cli_missing` and receives no subscription login and no mailbox check of a subscription (one that is there but fails `--version` is still announced);
    warn `version_mismatch` (value: the host's version) – install the pinned version; warn `version_unknown` – no answer within 10 s or no version in the output, check `claude --version` by hand; warn `pin_missing` – `images/versions.json` of the checkout is unreadable.
    A different `LOGIN_ARGV` (test double) is only checked for being executable: ok `executable`.
    The release of step P6 removes this check on platform devices; on a device of an organization it stays until D-538-1 (ADR-538 §6)
- Check: `program_login_cli` (the second agent program's subscription login, which runs where the first program's login runs: decision A of the ADR-1027 amendment)
  - ok: the login command (the pinned build the installation put at `<payload>/host/bin/codex`, an absolute path fixed in the runner's code, no setting) runs and its `--version` equals the golden's `codex` pin (value: the version);
    ok `stripped` when it is absent on a device without the login browser `<home>/ms-playwright` (stripped, rule E-62: no release brings it back, and the device announces no `login.program`)
  - Typical fail / warn and remedy: `program_login_cli_missing` – missing, not executable or `--version` fails:
    on an own Mac the installation (root helper or maintenance run) downloads the pinned build for the Mac's architecture from the signed manifest and verifies its SHA-256 (`host_tools` in `state.json` names a failure such as `host_tools_invalid`);
    run the installation again or wait for the next maintenance run, never install the program by hand;
    on a platform device the release's host step installs it, and its log shows `release.host ... program=...`;
    there an exit 4 (`program_download`, `program_digest`, `program_architecture`, `program_not_pinned`, `program_install`) means running the same release again; nothing is installed by hand;
    warn `version_mismatch`, `version_unknown` or `pin_missing` as for `login_cli`
- Check: `hardware_only`
  - ok: `clean`: nothing of a credential function is on the device (rule E-62, ADR-538 §6)
  - Typical fail / warn and remedy: warn `credential_functions`, the value names each item left, never its value: `setting:<NAME>` (a credential setting in the caller's environment or in the installed plist), `program:claude`, `program:codex` (a login program in the daemon's `PATH` or in the directory of the second program's fixed login command;
    `program:codex` also while a build folder `<payload>/host/codex-*` is left, which holds the binary after only the link was deleted – remove both as root, §7 step 4),
    `extra:login` (Playwright importable), `browser:chromium` (`<home>/ms-playwright`),
    `store:<table>` (a credential table of the store with a row; `store:scope_key` – a credential or platform key; `store:unknown` – the store exists but could not be read, so the tables were not looked at; a plist that cannot be read counts as no settings and is checked by hand).
    Expected on the legacy path; after the strip it must read `clean` (§7)
- Check: `hub`
  - ok: signed device state verifies with the pinned hub key
  - Typical fail / warn and remedy: `hub_unreachable`, `response_unsigned`, `key_revoked`, `platform_root_mismatch`; warn `not_enrolled`
- Check: `clock`
  - ok: skew to the hub < 5 s: how far the hub's `hub_time` lies outside the round trip of the signed state request, so a slow answer (the hub stamps the time before it builds the state) is no skew; a clock that is off counts with its skew less at most the round trip (ahead: less the request's way to the hub; behind: less the hub's build and the answer's way back)
  - Typical fail / warn and remedy: `skew_seconds` – fix NTP
- Check: `textfile`
  - ok: textfile directory writable or sink off
  - Typical fail / warn and remedy: `textfile_unwritable`
- Check: `operator_subscriptions`
  - ok: `off`: neither setting of the former token files is set.
    A check of the daemon that refused an ordered access is in the runner log, `order_refused session_id=… seq=… reason=…`
  - Typical fail / warn and remedy: warn `token_files_ignored` (value `replaced_by_further_subscription_use_pool`): `OPERATOR_SUBSCRIPTION_DIR` or `OPERATOR_SUBSCRIPTION_ORGS` is still set and has no effect – [operator-subscriptions.md](operator-subscriptions.md) §4
- Check: `test_mode`
  - ok: `TEST_MODE=0`
  - Typical fail / warn and remedy: warn `test_mode_on` – never in production
- Check: `operator_github`
  - ok: ok `off` (not set) or `usable`: the operator's GitHub token file passes the checks of every connect ([operator-github.md](operator-github.md))
  - Typical fail / warn and remedy: `missing`, `not_regular`, `owner`, `mode`, `unreadable`, `format` – fix the file as in the runbook
- Check: `sync`
  - ok: no operator marker
  - Typical fail / warn and remedy: `device_revoked`, `sync_fatal`, `platform_stopped`, `org_stopped` (below)

## 5. Faults that need an operator

- Marker / symptom: `sync_fatal` (e.g. `origin_seq_conflict`)
  - Meaning: the hub refused the outbox in a way the runner cannot repair.
    A conflict left by a power cut repairs itself (below) and sets the marker only as `unproven`; the daemon log names the reason, `runner.sync conflict_fatal reason=…` – `after_answer` (pushes of this daemon run were answered first, or it came again after a repair:
    two devices with one identity), `hub_behind` (the hub is behind the disputed item), `too_far` (the hub is more than 500 items ahead: a store restored from an old backup), `not_contiguous` (the store has a hole after its position), `unproven` (the hub deleted its receipt of a `runtime` item before the runner knew whose it was, so nothing tells whether the hub charged the item or a part of it)
    With `unproven`, the line `runner.sync conflict_range from=… to=… hub=… items=…` names the item that stopped the outbox and every one behind it, of any kind, nothing is proven about.
    Items of the same conflict in front of it count as acknowledged already; a line `runner.sync item_unproven origin_seq=… item_kind=…` after the last `conflict_probe` names each one without a proof.
    Each one of the range whose receipt is gone counts as acknowledged at the stop, and the same line names it: compare the time spans of all of them with what the hub has, because the hub charges nothing of them any more.
    A second `conflict_range` before the stop means that the store lost commits after an earlier stop: compare every item of that line as well.
    Do not go back to the release before `outbox_unproven` existed (`02-data-model.md`) between the first `conflict_range` and the stop as `unproven`, which is while the store has `outbox_unproven`.
    That release gives a new item a number inside the range: when the hub deleted the receipt of that number, it answers `replayed`, and the item, also running time, stays uncharged without a line that names it.
    It also cannot push across the free numbers behind the range: then the outbox of the device stands still until the runner is updated again.
    Items behind the range, and each one a line `runner.sync item_moved origin_seq=… to=…` names (with `others=…` also that many later items, which moved with it to keep their order), are sent and charged as usual once the marker is cleared.
    A line `runner.sync range_again from=… filled=…` means that the hub was restored meanwhile: the items go again from that number, numbers without an item carry an audit `outbox_items_lost`, and with `others=…` that many items moved behind the range to keep their order; a long range is filled in parts, each with its own line.
  - Action: find the cause (store restored from an old backup? two devices with one identity?); then `agent-runner doctor --clear sync_fatal` and restart the daemon
- Marker / symptom: the outbox of a device does not move (alert `agent-runner-outbox-backlog`), the log repeats `runner.sync runtime_asked …` or `position_late …`
  - Meaning: an item met a conflict, and the hub's answers, or its position, come too slowly to prove whose item it has: for a combined `runtime` item three in a row must come in time, at most 10 s from the start of one request to the answer to the next, for any other its position within 10 s.
    The runner goes on asking, gives no item another number and sets no marker.
  - Action: repair the connection to the hub or its slow answers; the runner then decides by itself
- Marker / symptom: log `runner.alert outbox_conflict_recovered pushed=P hub=L lost=N`, audit `runner.alert` `outbox_conflict_recovered`
  - Meaning: self-repair after a power cut: the store had lost its last `N` commits (the hub has them), the first push after the start met `origin_seq_conflict`, the hub's position confirmed a short lost tail; the runner moved its unsent items behind the hub's position and pushes on
  - Action: nothing to clear.
    Note the time; what the lost commits recorded locally (for example a session state) is corrected by the next reconcile with the hub.
    Repeated occurrences mean the store is not durable: check `doctor` and the `wal_sync_method` (below)
- Marker / symptom: `org_stopped`
  - Meaning: the membership log of one org failed verification (`log_rollback`/`log_fork`); the runner stopped acting for that org, others continue
  - Action: treat as hub incident (compare log heads with a browser of that org); `doctor --clear org_stopped_<org id as 32 hex digits without dashes>` after resolution
- Marker / symptom: `platform_stopped`
  - Meaning: the platform log failed verification
  - Action: as above, `doctor --clear platform_stopped`
- Marker / symptom: `device_revoked`
  - Meaning: decertified or key revoked; sessions, VMs and keys are gone
  - Action: not clearable; `agent-runner uninstall`
- Marker / symptom: log line `runner.inbox consumer_failed scope=<id> seq=<n> error=<code>`, repeated
  - Meaning: **a permanently failing inbox consumer blocks its scope** (ADR-039): the event is retried at every pull, nothing later in that scope (prompts, settings, profiles of that workgroup or org) is applied; other scopes continue
  - Action: 1. note scope, seq and error from the daemon log; 2. check whether the error is local (store full, disk, PostgreSQL) and fix it – the scope continues by itself; 3. if the event itself makes the consumer fail, it is a product defect: report it with the log lines (never the event content), keep the daemon running (the scope stays held, nothing is lost);
    a fix of the consumer releases the scope at the next pull.
    Do not delete cursor rows or events by hand: the order per scope and the at-least-once rule depend on them.
- Marker / symptom: `agent-runner status` shows a growing outbox backlog
  - Meaning: hub unreachable or refusing
  - Action: check `doctor hub`; the outbox resumes without loss when the hub is back

The `--clear` of a marker takes effect at the next daemon start (`sudo launchctl kickstart -k system/swiss.dfx.agent-runner`).

### After a power cut (check list)

1. `agent-runner doctor`: every check `ok` (or the known `warn`).
   `postgresql` fails: the store did not start – read
   `pg/pg.log` under the runner home – or, with `store_auth`, its answer to a login without the password was not the
   password question (§4); `store_not_durable` in the daemon log means the cluster did not take
   `wal_sync_method = fsync_writethrough` (each start sets it; check `pg/data/postgresql.auto.conf`).
2. `sync`: `clear`.
   A `runner.alert outbox_conflict_recovered` in the log is the self-repair and needs nothing; a
   `sync_fatal` is a real conflict (table above).
3. `workvm_volume`: `mounted`.
   `not_mounted` or `fstab_missing`: run `workvm install` again as root
   ([work-vms.md](work-vms.md) §3); it mounts the volume back and writes the `/etc/fstab` entry.
4. Sessions that worked when the power went are `suspended` (reason `device_restart`, daemon log
   `runner.session vm_stopped session_id=… state=suspended reason=device_restart`).
   Once their VM runs again the guest reports them `failed` with `agent_exited`; the hub starts a turn the stop cut off again by itself, and the next prompt of a task whose turn had ended, or a conflict notice of its pull request, starts a new main session restored from the task's newest checkpoint, while the task waits like an idle task.
   A due run of the task's monitor starts one as well (ADR-940 section 3), unless a person stopped the session or the monitor itself had started it.
   No other wake-up starts such a session yet (ADR-076, addendum of 2026-12-14, lists the open kinds).
   Nothing to do by hand.
5. `agent-runner status`: the outbox backlog falls to 0 within a minute of the hub connection.

## 6. Uninstall

`agent-runner uninstall [--keep-identity]` stops the service, deletes every VM the runner created (prefix
`AGENT_RUNNER_VM_PREFIX`, pool `arp-…`, goldens `golden-…`), the store and – without the flag – the identity
(`device.json`, `keys/device.key`).
With `--keep-identity` a later start continues under the same device ID
(store wipe: the outbox continues at `last_origin_seq + 1`, delivered prompts are not delivered again).

## 7. Strip an existing runner device

Rule E-62 holds on devices that run today ([ADR-538](../adr/538-a-runner-is-only-hardware.md) §7, step P6).
This
section strips **platform devices only** (installed with the platform profile, §3a).
Every device of an organization -
installed with the org profile or from the own-device package - is the recorded exception of ADR-538 §6 until open
decision D-538-1: do not strip it.
Strip one device, watch it for a day, then the next.
Never strip a device before every precondition holds: its sessions would
lose model access.

**Preconditions** (all of them, checked by the operator):

1. The central executor is live and answers subscription logins, renewal and quota measurement (P2); new sessions and
   renewed provisionings use the central model relay (P3); `github.*`, `mail.find`, `dfx.debug`, GitHub connect, the MDM
   calls of the Mac controllers and the GitHub calls of the CI controller run centrally (P4); P5 is done: the central platform key (ADR-538 §5) is certified and wrapped for the central
   executors only - its list of wraps names no runner device -, the persons' `CK` are sealed for it, the operator
   secrets are re-sealed for it, and nobody seals a `CK` for an epoch of the platform key of ADR-470 any more (the
   desired state tells the runner devices; the central executor and the clients run the release of P5).
   No runner
   device is decertified for this.
2. The operator's GitHub token, the OpenRouter key and the management key exist as
   central records (ADR-538 §5), and the operator's subscriptions as further subscriptions with the use `pool`; the operator's renewal and copy tool that wrote token files to the devices is stopped
   and removed on the operator's computer, so nothing writes them again.
3. A release that contains P6 is published (it refuses the credential settings and its first start deletes the
   credential rows of the store).
   Do not update the device's checkout to it yet: step 2 does that with the daemon
   stopped and starts it again with the kept settings only, so the daemon never runs that release with the old
   settings.
4. Every VM of every runner device of the platform - not only of this device - runs a guest of P3 or later
   (on every runner device of the platform `agent-runner doctor` reports `guest_stand` as `supported` with the minimum
   stand of P3 and `agent-runner status` lists no VM of an older stand, as in precondition 5).
   Only then are the rules
   below put in force, because they end the old path of older guests on every runner device at once (ADR-538 §5).
   The hub and the central executors run the release of P6 with the recipient rule of ADR-538 §5 ("Nothing
   credential-related stays addressed to a runner device's key"): no `cred` wrap and no platform-key wrap is addressed
   to a platform device without a central certificate; the hub has deleted the sealed `CK` rows of every epoch of the
   platform key of ADR-470 whose `CK` the central family holds, and refuses that device's credential reads and change
   notices.
   `agent-hub platform key` lists no wrap for a runner device.
5. Every VM of the device runs a guest of P3 or later, which has the boot key of ADR-538 §3: `agent-runner doctor`
   reports `guest_stand` as `supported` with the minimum stand of P3, and `agent-runner status` lists no VM of an
   older stand (replace such a VM with `agent-runner vm replace` once it is idle).
   A session on an older guest would
   lose its model access and its operations after the strip.
6. `runner.orchestrator_state` of the device is empty: from the release of P4 the runner writes no new row there and
   re-seals every row left to the central executor at each of its starts (ADR-538 §2).
   A row left there would be
   deleted by the first start of the P6 release, and that orchestrator could no longer move to another VM.
   If
   `agent-runner doctor` (`hardware_only`) still names `store:orchestrator_state`, restart the runner once
   (`sudo launchctl kickstart -k system/swiss.dfx.agent-runner`) and check again before the strip.
7. `runner.subscription_renewal` of the device is empty: a row there holds a provider's new refresh token that the
   hub has not confirmed yet (ADR-092 §2), and the provider no longer accepts the old one.
   From the release of P2 the
   runner hands such a row sealed to the central executor, which writes it to the hub, and deletes it once the
   central executor confirms ([central-executor.md §5](central-executor.md#5-verify)); it hands its rows over every
   30 s while the hub says the measurement runs centrally, so if `hardware_only` still names
   `store:subscription_renewal`, read the lines `runner.central` of its log (a hand-over that waits) and check again.
   Never delete the row by hand: that would force a new login
   of that subscription.
8. The release of P4 has handed the device's `github_minted` hashes to the central executor (ADR-538 §6), so a
   `github disconnect` after the strip still revokes the tokens this device minted.
   The central executor's list
   names this device's hashes; without that hand-over do not strip the device.

**Steps** (administrator account unless noted; `<runner account>`, `<runner home>` and `<venv>` as in §1–§3):

1. Write down the current settings: `sudo plutil -p /Library/LaunchDaemons/swiss.dfx.agent-runner.plist`.
   Keep every
   `AGENT_RUNNER_*` setting except the credential settings of ADR-538 §6: `OPENROUTER_KEY_FILE`,
   `OPENROUTER_MANAGEMENT_KEY_FILE`, `DFX_KEY_MAX_HEADROOM_USD`, `DFX_KEY_MAX_PER_ORG`, `DFX_KEY_MAX_KEYS`,
   `DFX_KEY_MAX_USD_PER_DAY`, `OPERATOR_SUBSCRIPTION_DIR`,
   `OPERATOR_SUBSCRIPTION_ORGS`, `OPERATOR_GITHUB_TOKEN_FILE`, `OPERATOR_GITHUB_USERS`, `OPERATOR_GITHUB_ORG`,
   `LOGIN_ARGV`, `SUBSCRIPTION_LOGIN_ARGV`, `LOGIN_AUTOMATION`, `LOGIN_SANDBOX`, `CLAUDE_TOKEN_URL`,
   `CLAUDE_OAUTH_CLIENT_ID`, `ANTHROPIC_USAGE_URL`, `GITHUB_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_APP_SLUG`,
   `MODEL_UPSTREAM_ANTHROPIC`, `MODEL_UPSTREAM_OPENROUTER`, `GITHUB_API_URL`, `GITHUB_WEB_URL`, `MAC_MDM_COMMAND`
   (a Mac controller only).
   Write down the paths the file settings name (`OPENROUTER_KEY_FILE`,
   `OPENROUTER_MANAGEMENT_KEY_FILE`, `OPERATOR_SUBSCRIPTION_DIR`, `OPERATOR_GITHUB_TOKEN_FILE`, `MAC_MDM_COMMAND` with
   the MDM credential its connector reads): `doctor` cannot see these files once their settings are gone.
2. Stop the daemon (`sudo launchctl bootout system/swiss.dfx.agent-runner`; running sessions are suspended with
   `device_restart`).
   Then, as the runner account, update the checkout to the release of precondition 3 and install it
   again in `<venv>` (`pip install -e ".[platform]"`, §1).
   Then install the service again with the kept settings only
   (§3 step 2; the plist is rewritten and the daemon is bootstrapped again).
   The suspended sessions continue on the central relay with their next prompt or a conflict notice of their pull request, as step 4 of "After a power cut" in section 5 says: a new main session restored from the task's newest checkpoint where the guest reported the old one `agent_exited`.
   A due run of the task's monitor starts one as well while the mode `monitor` is on (ADR-940 section 3), unless a person stopped the session or the monitor itself had started it.
   Their guests have a boot key by precondition 5.
3. Delete the files at the paths of step 1, as the runner account: the directory of the operator's subscription token
   files with every file in it, the operator's GitHub token file, the OpenRouter key file, the management key file,
   on a Mac controller the MDM connector with the credential it reads, and on a pool device with the CI controller the
   App key file `<base>/app.pem` of `agent-ci` together with its `app.key_file` entry in the controller's
   configuration and every registry token `<base>/registry/<host>.json` of its build rules together with the
   `registries` entry that names it ([ci-controller.md](ci-controller.md), "Build rule"; revoke the token at the
   registry afterwards, at Docker Hub by deleting it there, ADR-865 §5) (`rm -f <file>`, `rm -rf <directory>`), and check that `ls -d <each path of step 1>` answers "No such file or
   directory" for every one.
4. Remove the login tools: as the runner account `<venv>/bin/python -m pip uninstall -y playwright` and
   `rm -rf <runner home>/ms-playwright`; as the administrator `sudo npm uninstall -g @anthropic-ai/claude-code` (from
   the directory of the service `PATH` where §1 installed it); and, as root, the second agent program's login program
   that the release installed (its link `<payload>/host/bin/codex` and every build folder `<payload>/host/codex-*`
   that holds the binary, `<payload>` = `/Library/Application Support/DFXAgentRunner`; deleting only the link leaves
   the binary on the device):

   ```sh
   sudo rm -f "/Library/Application Support/DFXAgentRunner/host/bin/codex"
   sudo find "/Library/Application Support/DFXAgentRunner/host" -maxdepth 1 -name 'codex-*' -exec rm -rf {} +
   ```

   (`find`, not a shell pattern: the administrator's shell `zsh` refuses a pattern that matches nothing.)
5. Check as the runner account with the service `PATH`:
   - `<venv>/bin/agent-runner doctor` prints `runner.doctor.check name=hardware_only result=ok detail=clean`; any other
     value names what is left – remove it and run `doctor` again;
   - `command -v claude` prints nothing, and as the administrator `mdfind -name claude | grep -E '/claude$'` and
     `ls -d /opt/homebrew/bin/claude /usr/local/bin/claude` find no Claude Code anywhere on the host;
   - as the administrator
     `sudo find "/Library/Application Support/DFXAgentRunner/host" -maxdepth 2 \( -name codex -o -name 'codex-*' \)`
     prints nothing (neither the link `host/bin/codex` nor a build folder `host/codex-*` is left), and
     `mdfind -name codex | grep -E '/codex$'` finds the second agent program nowhere else on the host;
   - the plist names none of the settings of step 1 (exact names; operator root in the VMs is the hub's decision, §3a):

     ```sh
     sudo plutil -p /Library/LaunchDaemons/swiss.dfx.agent-runner.plist | grep -E \
       'AGENT_RUNNER_(OPENROUTER_KEY_FILE|OPENROUTER_MANAGEMENT_KEY_FILE|DFX_KEY_MAX_HEADROOM_USD|DFX_KEY_MAX_PER_ORG|DFX_KEY_MAX_KEYS|DFX_KEY_MAX_USD_PER_DAY|OPERATOR_SUBSCRIPTION_DIR|OPERATOR_SUBSCRIPTION_ORGS|OPERATOR_GITHUB_TOKEN_FILE|OPERATOR_GITHUB_USERS|OPERATOR_GITHUB_ORG|LOGIN_ARGV|SUBSCRIPTION_LOGIN_ARGV|LOGIN_AUTOMATION|LOGIN_SANDBOX|CLAUDE_TOKEN_URL|CLAUDE_OAUTH_CLIENT_ID|ANTHROPIC_USAGE_URL|GITHUB_CLIENT_ID|GITHUB_OAUTH_CLIENT_ID|GITHUB_APP_SLUG|MODEL_UPSTREAM_ANTHROPIC|MODEL_UPSTREAM_OPENROUTER|GITHUB_API_URL|GITHUB_WEB_URL|MAC_MDM_COMMAND)\b'
     ```

     prints nothing;
   - `find <runner home> -maxdepth 3 \( -name '*.token' -o -name ms-playwright \)` and, as the runner account,
     `ls -d ~/Library/Caches/ms-playwright` (Playwright's default browser cache) find nothing;
   - `agent-runner status` shows the hub connection, the pool and the sessions as before.
6. Watch the device for a day (sessions start and answer, no `credential_missing` in the daemon log), then strip the
   next one.
7. After the last device, re-issue every operator secret the runner devices held at its provider and revoke the old
   one (ADR-538 §5): a new OpenRouter key and management key, a new operator GitHub token, a new password of every operator
   subscription's mailbox and then a new login of the subscription (old token revoked), a new MDM credential and a new private key of the GitHub App "DFX Agent"
   (old key deleted at GitHub); store the new values only as records of the central family with the operator CLI.
8. Then follow the open rotations (ADR-538 §5): every person's `CK` (the P6 release of the browser
   and of the agent tool rotates it once, at the next unlock or start, without any list of the hub) and the `cred`
   scope of every organization with platform access with its company records (rotated once by the browser or agent
   tool of an admin of that organization).
   The hub's list of open rotations is a view for the operator only.
   The strip
   is complete when none is open; until then a stripped device that copied such a key earlier could still open records
   sealed under it.

**An own Mac installed from the package** ([05 §16](../spec/05-runner.md#16-own-device-installation-without-a-terminal),
ADR-074) is a device of an organization: it is the recorded exception of ADR-538 §6 and is not stripped in P6.
Once
the owner has decided D-538-1 (ADR-538 §9), the package release of that decision no longer carries the `claude-code`
entry in its signed manifest and its update removes Claude Code from the package (`<payload>/host/claude-code-*`,
linked from `<payload>/host/bin/claude`, which is on the daemon's `PATH`); it has no settings to remove.
Until that
update, a Claude Code that is no longer needed there can be deleted as the administrator (`sudo rm -rf
<payload>/host/claude-code-* <payload>/host/bin/claude`); check `doctor` as in step 5, where `hardware_only` keeps
warning on a device of an organization.

Way back: none for the credentials – they are central now.
Do not install a release before P6 again: it would hold
and ask for credentials.
If the device misbehaves, install the service of the current release again (§3) and compare
`doctor` and the daemon log with a device that works.
