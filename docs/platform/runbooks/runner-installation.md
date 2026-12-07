# Runbook: runner installation and operation (LaunchDaemon, doctor)

Scope: installing `agent-runner` on a runner device (macOS arm64, Apple virtualization), running it as a system
LaunchDaemon, checking it with `doctor`, and the faults that need an operator
([05 §1](../spec/05-runner.md#1-host-daemon-agent-runner), [§2.3](../spec/05-runner.md#23-outbox-pull-websocket),
[00 §7](../spec/00-overview.md#7-coexistence-with-the-legacy-code), ADR-022, ADR-039). The legacy runner
(`swiss.dfx.agent`, `~/.local/share/agent`) is independent and stays untouched.

## 1. Prerequisites

- macOS on Apple silicon, Lima ≥ 2.3 with the `vz` VM type, PostgreSQL binaries (the runner manages its own loopback
  cluster under its home), Python 3.12, Node.js with `npm` (for Claude Code on the host, below).
- A dedicated unprivileged account (the **runner account**) that owns the Lima instances; the daemon never runs as
  root (`service install` refuses root as `UserName`). The runner account needs no `sudo`; the steps that need root
  run from an administrator account (§3).
- The agent repository checked out for that account, installed with `pip install -e ".[platform]"` in a virtual
  environment **that has pip** (`python3.12 -m venv <venv>`; `uv venv` only with `--seed`), owned by the runner
  account: the platform profile below installs the `login` extra with `<venv>/bin/python -m pip` as the runner
  account and stops with `login_extra_install_failed` when the environment has no pip. The golden build
  reads `images/`, `src/agent_guest/` and `contracts/` from this checkout; an install without a checkout (wheel)
  needs `AGENT_RUNNER_GOLDEN_TEMPLATE` pointing to a checkout's `images/golden.yaml`, else the build stops with
  `golden_source_missing` (KOR-03).
- **Claude Code on the host, at the version the golden pins.** "Connect Claude subscription"
  ([05 §11.2](../spec/05-runner.md#112-claudelogin--setup-token-relay-default)) runs `AGENT_RUNNER_LOGIN_ARGV`
  (default `claude setup-token`) **on the host**, not in a VM; the runner looks the program up in its own `PATH` (the
  `PATH` written into the plist at `service install`). Without it every subscription login ends with
  `login_cli_failed`, and a device without a platform OpenRouter key then has no model access at all. The pin is
  `claude_code` in `images/versions.json` of the release checkout, the same value `agent-runner image build` uses
  (`agent-runner image list` shows it per golden). Install it from an administrator account into a directory of the
  service `PATH` (Homebrew's Node: `/opt/homebrew/bin`), so the runner account can run but not change it. `node`
  must be in the same directory as the `claude` link: the login passes on only that directory and the system
  directories in `PATH`.

  ```sh
  V=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["claude_code"])' <checkout>/images/versions.json)
  npm install -g "@anthropic-ai/claude-code@$V"
  claude --version        # "<V> (Claude Code)"
  ```

  Check: `agent-runner doctor` prints `runner.doctor.check name=login_cli result=ok detail=version value=<V>` (§4). The runner starts this program only with an
  empty temporary home (no account profile on the host is read or written); never log in with it by hand. Update it
  only together with the golden: after a pin change passed the
  [Claude Code upgrade gate](claude-code-upgrade-gate.md), install the new version on the host when the new golden is
  released ([golden-image-release.md](golden-image-release.md)); doctor warns `version_mismatch` while they differ.
  On a platform device the release command does it after the golden
  ([platform-release.md §2](platform-release.md#2-a-runner-devices-side)), as the administrator it signs in as.

## 2. Configuration

All settings are environment variables `AGENT_RUNNER_*` ([05 §1.3](../spec/05-runner.md#13-configuration-agent_runner_-fail-closed));
an unknown name or an invalid value stops the process with `config_invalid <NAME>` (the value is never echoed).
Required for the daemon: `AGENT_RUNNER_HUB_URL` (`https://`), `AGENT_RUNNER_PLATFORM_ROOT_KEY`; connecting GitHub with the device flow
needs `AGENT_RUNNER_GITHUB_CLIENT_ID` (the GitHub App of ADR-015 with the repository permissions Contents, Pull
requests and Issues "Read and write" and Metadata "Read-only"; Actions "Read and write" for `github.get_job_logs` and
`github.rerun`, ADR-552) and, so that one sign-in reaches every repository of
the account (rule E-29, ADR-077), `AGENT_RUNNER_GITHUB_OAUTH_CLIENT_ID`: the public client ID of an OAuth App the
operator registers once at GitHub (Settings → Developer settings → OAuth Apps → New OAuth App; any homepage and
callback URL, the callback is not used; tick "Enable Device Flow"; no client secret is created or stored). With it
"Connect GitHub" uses the OAuth App (scopes `repo workflow`), without it the GitHub App. `AGENT_RUNNER_GITHUB_APP_SLUG`
(the URL name of the GitHub App, `https://github.com/apps/<slug>`) lets a held operation link the App's installation
for an owner. Connecting with an existing GitHub token and every GitHub operation work without any of them
([05 §11.4](../spec/05-runner.md#114-github-connect-adr-015)). After a change, restart the daemon: the web offers the
sign-in only for devices that announce it. Platform devices may set `AGENT_RUNNER_OPENROUTER_KEY_FILE` (file 0600; refused on
org devices) and the operator's subscriptions, `AGENT_RUNNER_OPERATOR_SUBSCRIPTION_DIR` together with
`AGENT_RUNNER_OPERATOR_SUBSCRIPTION_ORGS` ([operator-subscriptions.md](operator-subscriptions.md); refused on org
devices). `AGENT_RUNNER_TEST_MODE` MUST be `0` in production. Home: `~/.local/share/agent-runner` (0700).

## 3. Install

1. As the runner account, export the configuration and enroll the device
   ([device-certification.md](device-certification.md)).
2. Build the golden image ([golden-image-release.md](golden-image-release.md)).
3. Install the service from an **administrator account** (the runner account has no `sudo`), with the runner's
   settings and nothing else of the administrator's environment, naming the runner account:

   ```sh
   sudo env -i PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin \
     AGENT_RUNNER_HUB_URL=… AGENT_RUNNER_PLATFORM_ROOT_KEY=… <further AGENT_RUNNER_* settings> \
     <venv>/bin/agent-runner service install --profile platform --user <runner account>
   ```

   (`--profile org` on an org device). The command writes `/Library/LaunchDaemons/swiss.dfx.agent-runner.plist` with
   `UserName=<runner account>` (from `--user`, else `SUDO_USER`), `RunAtLoad`, `KeepAlive`, `EnvironmentVariables`
   (`AGENT_RUNNER_HOME` – without the setting the default below the runner account's home; it must be the home used
   for `enroll`, else the daemon runs unenrolled –, `PATH` and every runner
   setting that differs from its default – launchd has no other configuration source; no secret is among them) and
   runs `launchctl bootout`/`bootstrap system`. The `PATH` given here is the daemon's `PATH`: it must contain Lima,
   the PostgreSQL binaries and Claude Code (§1). The platform profile also installs the `login` extra and Chromium for
   the runner account and sets `LOGIN_AUTOMATION=on` and `GUEST_OPERATOR_ROOT=on`; the org profile sets both `off`
   (§3a). Logs: `$AGENT_RUNNER_HOME/log/runner.{out,err}.log`.

   As root, the platform profile also installs what an operator's runner profile needs (ADR-465,
   [profiling.md](profiling.md)): it downloads the pinned py-spy wheel (macOS arm64, checked by sha256) from PyPI and
   writes its binary and the root-owned wrapper to `/usr/local/libexec/agent-runner-profile/` (that folder and every
   one above it must be root's alone) and the sudoers rule `/etc/sudoers.d/agent-runner-profile` (checked with
   `visudo -c` before it is written), which lets the runner account run only that wrapper as root. It stops with
   `profile_install_failed` and one of `digest` (the download is not the pinned wheel), `archive` (no py-spy in it),
   `sudoers` (`visudo` refused the rule), `unsafe_directory` (a folder of the path is a link, not root's, or writable
   by others: fix its owner or mode) or, for a download that failed, `download_failed`. `service uninstall` (root)
   removes the rule, the wrapper and the binary.

   The daemon **starts at once** (`RunAtLoad`), so install the service only after step 1: a daemon that is not
   enrolled keeps running with any formally valid root key, ends only its hub tasks (`not_enrolled`) and fills the
   VM pool. To prepare a device before its enrollment, stop and disable the daemon right after the install
   (`sudo launchctl bootout system/swiss.dfx.agent-runner`, `sudo launchctl disable system/swiss.dfx.agent-runner`;
   the disable survives a restart); after the enrollment `sudo launchctl enable system/swiss.dfx.agent-runner` and
   run the install command again.
4. Check as the runner account, with the runner's settings and the `PATH` of step 3 (Lima and PostgreSQL are
   looked up there; the `login_cli` check reads the `PATH` from the installed plist itself):
   `PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin <venv>/bin/agent-runner status` (identity,
   hub connection, outbox backlog, VMs, sessions, pool, capacity) and the same with `doctor`.
5. Platform device only - the release command's access, once, as part of the installation
   ([platform-release.md §2.1](platform-release.md#21-switch-over-by-itself-on-the-first-release)): the
   administrator account it signs in as has the operator's release key in `~/.ssh/authorized_keys` and may run
   `sudo` without a password (a rule in `/etc/sudoers.d/`, checked with `visudo -c`); every release step runs as
   root through `sudo -n`, and Claude Code on the host is installed as that account. Then add the device as one line
   to the release command's device list; from there on no release needs a step on the device.

Changing a setting means installing the service again with the new environment (the plist is rewritten). The plist
starts the interpreter the install command ran with. On a platform device the release command switched over to its
release layout ([platform-release.md §2.1](platform-release.md#21-switch-over-by-itself-on-the-first-release)), run it
with that layout's interpreter instead of `<venv>/bin/agent-runner`:
`sudo env -i … <base>/current/.venv/bin/python -m agent_runner service install --profile platform --user <runner
account>` (`<base>`: the directory the plist's `ProgramArguments` start `current/.venv/bin/python` from). An install
from the venv of step 2 points the daemon back to that older checkout, and the next release would switch `current` to
it (`adopt`).
`sudo <venv>/bin/agent-runner service uninstall` (administrator account) unloads and removes the daemon only.

## 3a. Root of the runner account in the guest VMs (`GUEST_OPERATOR_ROOT`)

The Lima default user of every guest VM is the runner account. Whether it has root in the guest VMs is a setting of
the device, not of the golden (ADR-465 section 6 and its addendum; [05 §3.1](../spec/05-runner.md#31-golden-image)):

| Device | Default | Lima default user in a guest VM |
|---|---|---|
| Platform device (`--profile platform`, or enrolled as a platform device without a profile) | `on` | root (`limactl shell <vm> sudo …`): the platform operator's root |
| Organisation device (`--profile org`, or enrolled as an org device without a profile) | `off` | only `systemctl restart agent-guest-control`/`agent-guest-api` and Lima's two reads |

An organisation's device admin who wants root in the guest VMs of their own device switches it on explicitly, from
an administrator account, by installing the service again with the setting:

```sh
sudo env -i PATH=… AGENT_RUNNER_HUB_URL=… AGENT_RUNNER_PLATFORM_ROOT_KEY=… <further settings> \
  AGENT_RUNNER_GUEST_OPERATOR_ROOT=on \
  <venv>/bin/agent-runner service install --profile org --user <runner account>
```

This is the path for a device installed with `agent-runner service install` as in §3. An own Mac installed with the
package (05 §16) keeps the default `off`: the package has no settings, and its next update writes the plist again.

The explicit value wins over the profile (also `off` on a platform device). Only `on` and `off` are valid; anything
else stops the daemon with `config_invalid GUEST_OPERATOR_ROOT`. Know what it means before switching it on: whoever
controls the runner account then has live root in every session VM of the device, including the sessions of other
members of the organisations the device serves and their credentials while in use (ADR-465 section 6). Session users
never get sudo, either way.

The value reaches each VM at its next boot: a new VM at once, the warm pool VM before it is handed out (it is
replaced), a running workgroup VM after it was stopped and started again (idle stop, `VM_IDLE_SECONDS`). Only VMs of a
golden built with the addendum read it (its `images/golden.yaml` declares the parameter `AGENT_GUEST_OPERATOR_ROOT`); a
VM of an older golden keeps the rule it was built with until the device switches it to a new golden
([golden-image-release.md](golden-image-release.md), 05 §3.6). Check in a VM: `limactl shell <vm> sudo -n -l` lists
`(root) NOPASSWD: ALL` with the setting on, and with it off the four `systemctl restart` commands (each guest service
with and without `.service`) and the two reads. `agent-platform device profile` works either way ([profiling.md](profiling.md)).

## 4. `agent-runner doctor`

One line per check, in fixed order, result `ok`, `warn` or `fail` with a closed code and never a secret:

| Check | ok | Typical fail / warn and remedy |
|---|---|---|
| `os` | macOS | `unsupported` – other OS |
| `lima` | `limactl` ≥ 2.3.0 | `lima_missing` / `lima_version` – install or update Lima |
| `vz` | `vz` VM type available | `vz_unavailable` |
| `postgresql` | store answers and asks for the password at a login of the role `agent` without it (value `auth=scram-sha-256`) | warn `store_missing` before the first `run`/`enroll`; `store_unavailable` – see the daemon log; `store_auth` – asked right after `doctor`'s own start of the store, which already set the store's rule again: `auth=none` – the running server still lets the role in without a password, so its rule changed after that start: run `doctor` again, and if it stays, compare `pg/data/pg_hba.conf` under the runner home with the rule of 05-runner.md §1.4 and read `pg/pg.log`; `auth=unknown` – the server gave neither answer within 5 s (not reachable, still starting, no free connection): read `pg/pg.log` and run `doctor` again |
| `golden` | a `ready` golden | `no_golden` – build one |
| `landlock` | ABI ≥ 4 in the build record | warn `record_missing`; fail – rebuild the golden |
| `login_cli` | the login command (`LOGIN_ARGV`, default `claude setup-token`) is found in the daemon's `PATH` (from the installed plist; before the install the caller's) and runs; for the default command `claude --version` equals the golden's pin (value: the version) | `login_cli_missing` – not found, not executable or `--version` fails: install Claude Code (§1) or fix the service `PATH`; warn `version_mismatch` (value: the host's version) – install the pinned version; warn `version_unknown` – no answer within 10 s or no version in the output, check `claude --version` by hand; warn `pin_missing` – `images/versions.json` of the checkout is unreadable. A different `LOGIN_ARGV` (test double) is only checked for being executable: ok `executable` |
| `hub` | signed device state verifies with the pinned hub key | `hub_unreachable`, `response_unsigned`, `key_revoked`, `platform_root_mismatch`; warn `not_enrolled` |
| `clock` | skew to the hub < 5 s | `skew_seconds` – fix NTP |
| `textfile` | textfile directory writable or sink off | `textfile_unwritable` |
| `operator_subscriptions` | off, or every token file of the operator's subscriptions readable (value: the count; `doctor` runs apart from the daemon and does not see a file the daemon marked used up, blocked or deferred, nor the shared subscriptions `sub-…` – those are in the runner log, `operator_pool_empty … skipped=…`) | warn `files_ignored`, `none_usable`, `dir_unusable` – [operator-subscriptions.md](operator-subscriptions.md) §3 |
| `test_mode` | `TEST_MODE=0` | warn `test_mode_on` – never in production |
| `operator_github` | ok `off` (not set) or `usable`: the operator's GitHub token file passes the checks of every connect ([operator-github.md](operator-github.md)) | `missing`, `not_regular`, `owner`, `mode`, `unreadable`, `format` – fix the file as in the runbook |
| `sync` | no operator marker | `device_revoked`, `sync_fatal`, `platform_stopped`, `org_stopped` (below) |

## 5. Faults that need an operator

| Marker / symptom | Meaning | Action |
|---|---|---|
| `sync_fatal` (e.g. `origin_seq_conflict`) | the hub refused the outbox in a way the runner cannot repair. A conflict left by a power cut repairs itself (below) and never sets the marker, so this is a real one: the daemon log names it, `runner.sync conflict_fatal reason=…` – `after_answer` (pushes of this daemon run were answered first, or it came again after a repair: two devices with one identity), `hub_behind` (the hub is behind the disputed item), `too_far` (the hub is more than 500 items ahead: a store restored from an old backup), `not_contiguous` (the store has a hole after its position) | find the cause (store restored from an old backup? two devices with one identity?); then `agent-runner doctor --clear sync_fatal` and restart the daemon |
| log `runner.alert outbox_conflict_recovered pushed=P hub=L lost=N`, audit `runner.alert` `outbox_conflict_recovered` | self-repair after a power cut: the store had lost its last `N` commits (the hub has them), the first push after the start met `origin_seq_conflict`, the hub's position confirmed a short lost tail; the runner moved its unsent items behind the hub's position and pushes on | nothing to clear. Note the time; what the lost commits recorded locally (for example a session state) is corrected by the next reconcile with the hub. Repeated occurrences mean the store is not durable: check `doctor` and the `wal_sync_method` (below) |
| `org_stopped` | the membership log of one org failed verification (`log_rollback`/`log_fork`); the runner stopped acting for that org, others continue | treat as hub incident (compare log heads with a browser of that org); `doctor --clear org_stopped_<org id as 32 hex digits without dashes>` after resolution |
| `platform_stopped` | the platform log failed verification | as above, `doctor --clear platform_stopped` |
| `device_revoked` | decertified or key revoked; sessions, VMs and keys are gone | not clearable; `agent-runner uninstall` |
| log line `runner.inbox consumer_failed scope=<id> seq=<n> error=<code>`, repeated | **a permanently failing inbox consumer blocks its scope** (ADR-039): the event is retried at every pull, nothing later in that scope (prompts, settings, profiles of that workgroup or org) is applied; other scopes continue | 1. note scope, seq and error from the daemon log; 2. check whether the error is local (store full, disk, PostgreSQL) and fix it – the scope continues by itself; 3. if the event itself makes the consumer fail, it is a product defect: report it with the log lines (never the event content), keep the daemon running (the scope stays held, nothing is lost); a fix of the consumer releases the scope at the next pull. Do not delete cursor rows or events by hand: the order per scope and the at-least-once rule depend on them. |
| `agent-runner status` shows a growing outbox backlog | hub unreachable or refusing | check `doctor hub`; the outbox resumes without loss when the hub is back |

The `--clear` of a marker takes effect at the next daemon start (`sudo launchctl kickstart -k system/swiss.dfx.agent-runner`).

### After a power cut (check list)

1. `agent-runner doctor`: every check `ok` (or the known `warn`). `postgresql` fails: the store did not start – read
   `pg/pg.log` under the runner home – or, with `store_auth`, its answer to a login without the password was not the
   password question (§4); `store_not_durable` in the daemon log means the cluster did not take
   `wal_sync_method = fsync_writethrough` (each start sets it; check `pg/data/postgresql.auto.conf`).
2. `sync`: `clear`. A `runner.alert outbox_conflict_recovered` in the log is the self-repair and needs nothing; a
   `sync_fatal` is a real conflict (table above).
3. `workvm_volume`: `mounted`. `not_mounted` or `fstab_missing`: run `workvm install` again as root
   ([work-vms.md](work-vms.md) §3); it mounts the volume back and writes the `/etc/fstab` entry.
4. Sessions that worked when the power went are `suspended` (reason `device_restart`, daemon log
   `runner.session vm_stopped session_id=… state=suspended reason=device_restart`); their next prompt, or one that
   already waits, resumes them. Nothing to do by hand.
5. `agent-runner status`: the outbox backlog falls to 0 within a minute of the hub connection.

## 6. Uninstall

`agent-runner uninstall [--keep-identity]` stops the service, deletes every VM the runner created (prefix
`AGENT_RUNNER_VM_PREFIX`, pool `arp-…`, goldens `golden-…`), the store and – without the flag – the identity
(`device.json`, `keys/device.key`). With `--keep-identity` a later start continues under the same device ID
(store wipe: the outbox continues at `last_origin_seq + 1`, delivered prompts are not delivered again).
