# Runbook: the CI controller `agent-ci` on a pool device

Scope: installing the CI controller next to `agent-runner` on one macOS pool device, creating the GitHub App "agent
CI" without the platform browser, starting it and checking that the pull requests of a configured repository get their
`agent/<name>` statuses, whichever pool device created them ([16 §18](../spec/16-ci-runners.md) with §17.9, §18.6 and
§18.7). Placeholders in angle brackets; nothing here names a device.

## 1. Prerequisites

- **Hard requirement: the hub runs this version before any runner does** (deploy the hub first, then the runners of
  all pool devices). A runner ahead of the hub gets `404` from the hub's device link route, so pull requests of other
  devices are refused after 30 minutes; the hub refuses the CI VMs' metric samples and logs that name another
  device's session (one such sample refuses the device's whole metrics item); and the re-registrations of adopted
  pull requests stay pending (`pr_link_retry ... adopted_unconfirmed` in the runner's log) until the hub is updated.
- `agent-runner` installed and running on the device under its runner account (default `agentrunner`,
  [runner-installation.md](runner-installation.md)), with work VMs switched on, and the device assigned to the
  workgroup of the repository's tasks.
- The virtual environment of the runner (`<venv>`) holds this version; `<venv>/bin/agent-ci` must be readable and
  executable by every account (the controller runs under its own account).
- An operator account with passwordless `sudo`.
- The repository's **fixed task** on agent.dfx.swiss (decision D-12, for example a task titled "CI <owner>/<name>"):
  its organization, workgroup, task and main session IDs.
- A person who is an owner of the GitHub organisation, with a browser signed in to GitHub, for the app's creation and
  installation (steps 3 and 5).

## 2. Install (root)

Check every step first, then install:

```sh
sudo <venv>/bin/agent-ci --config /var/agent-ci/config.json install \
  --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>,size=standard' \
  --task-url 'https://agent.dfx.swiss/o/<org id>/t/{task_id}' --poll-seconds 60 --dry-run
sudo <venv>/bin/agent-ci --config /var/agent-ci/config.json install \
  --repository 'repo=<owner>/<name>,org=<org id>,wg=<workgroup id>,task=<fixed task id>,session=<its main session id>,size=standard' \
  --task-url 'https://agent.dfx.swiss/o/<org id>/t/{task_id}' --poll-seconds 60
sudo launchctl kickstart -k system/swiss.dfx.agent-runner
```

The last line restarts the runner, which reads `<runner home>/ci/area.json` only at its start. Its log
`<runner home>/log/runner.out.log` then shows `runner.ci listening`. `--repository` may be given several times; a
second install changes only what differs and keeps what `agent-ci setup` wrote. The commands above use the default
accounts (`--account agentci`, `--runner-account agentrunner`); if you give others, every later `install` (also
step 6) repeats the same `--account` and `--runner-account`. A different account is refused as `account_changed`
before anything changes; to change an account, uninstall first (step 8), then install again. The same holds for
`--base` and `--runner-home`: a later `install` with another base is refused as `base_changed`, with another runner
home as `runner_home_changed`; to move either, uninstall first, then install.

## 3. Create the app (controller account)

```sh
sudo -u agentci <venv>/bin/agent-ci --config /var/agent-ci/config.json setup manifest --form /var/agent-ci/log/manifest.html
```

The command prints the manifest, the URL of GitHub's form and the state, and writes the form page. Copy the page to a
computer whose browser is signed in as an owner of the organisation, open it there and confirm "Create GitHub App".
GitHub then shows `https://github.com/organizations/<owner>/settings/apps?code=...&state=...`; copy that address
(within an hour) and remove the form page.

## 4. Convert (controller account)

```sh
sudo -u agentci <venv>/bin/agent-ci --config /var/agent-ci/config.json setup convert
```

Paste the address, then press Ctrl-D. The output is `ci.setup app_created app_id=<id> slug=<slug>` and one line
`install <owner> https://github.com/apps/<slug>/installations/new/permissions?target_id=<organisation id>` per
organisation. The private key is in `/var/agent-ci/app.pem` (0600) and is printed nowhere. A refusal names its code:
`state_missing` (run step 3 again), `state_expired` (older than an hour), `state_mismatch` (another state),
`github_404` (the code was used or expired).

## 5. Install the app and finish (owner, then controller account)

The owner opens each printed installation address, chooses the repositories and confirms "Install". Then:

```sh
sudo -u agentci <venv>/bin/agent-ci --config /var/agent-ci/config.json setup finish
```

It ends with `ci.setup installed organisations=<n>` and `ci.setup done`; an organisation without the app is named
(`ci.setup not_installed org=<owner>`) and the command may run again after its installation.

## 6. Start (root)

```sh
sudo <venv>/bin/agent-ci --config /var/agent-ci/config.json install --start
```

Without `--repository` the repositories of the configuration stay; `--start` loads
`/Library/LaunchDaemons/swiss.dfx.agent-ci.plist`. If step 2 used other accounts than the defaults, add the same
`--account <controller account>` and `--runner-account <runner account>` here (and use that controller account instead
of `agentci` in steps 3 to 5), and the same `--base` and `--runner-home` if step 2 named them; a different one is
refused as `account_changed`, `base_changed` or `runner_home_changed`, and changing one means uninstall (step 8)
first, then install.

## 7. Verify

- `sudo launchctl print system/swiss.dfx.agent-ci` shows `state = running`.
- `/var/agent-ci/metrics/agent_ci.prom` is rewritten every 10 s; `agent_ci_poll_age_seconds` stays below the poll
  interval and `agent_ci_github_errors_total` does not grow.
- For a pull request a platform session opened on another pool device, the first polls may show
  `ci.head_unattributed number=<n> wait_s=1800` until that device registered the pull request at the hub.
- For a pull request a platform session opened (on any pool device), `/var/agent-ci/log/agent-ci.log` shows, in this
  order: `ci.head_accepted number=<n> checks=<k> task_id=<task of the pull request>`, then - while Review 1 is
  missing - nothing more for it (the statuses read "waiting for the defect-free Review 1 comment of this head"), then
  `ci.review_found number=<n> source=runner` (posted on this device) or `source=github` (posted on another device),
  `ci.check_started number=<n> check=<name> check_id=<id>` and `ci.check_ended number=<n> check=<name> state=passed`.
- The runner's log shows `runner.ci pull_found source=hub task_id=<task> session_id=<session>` for a pull request of
  another device, `runner.ci check_started`, `runner.ci vm_ready` and `runner.ci check_ended`.
- The audit of the workgroup on agent.dfx.swiss shows `ci.job` rows under the pull request's task with the target
  `pull:<n>:<head 12>`: `accepted`, then one `ended` per check (`pull:<n>:<head 12>:<name>`); a pull request no session
  created gives one `refused` row under the fixed task (`pull_request_not_from_agent`). A lookup of another device's
  pull request leaves a read row `read.device.pr_link` of this device.
- On GitHub the head commit carries the statuses `agent/<name>` (and `agent/ci` for a definition that does not fit),
  each linked to the task.

## 8. Uninstall (root)

```sh
sudo <venv>/bin/agent-ci --config /var/agent-ci/config.json uninstall --dry-run
sudo <venv>/bin/agent-ci --config /var/agent-ci/config.json uninstall
sudo launchctl kickstart -k system/swiss.dfx.agent-runner
```

It removes exactly what install recorded in `/var/db/agent-ci/install.json` (also after an install that failed
half-way: run `install` again or `uninstall` directly) and names every directory it kept because it still holds files (the app key
stays unless `--purge` is given). The GitHub App itself is uninstalled or deleted by an owner in the organisation's
settings.
