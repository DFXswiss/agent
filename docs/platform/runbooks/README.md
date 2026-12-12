# Operator runbooks

Procedures for operating the platform packages (09-milestones.md WP-M3-07). Devices are named by role only: hub
device, runner device, second device. The cutover to production is a separate plan: [CUTOVER.md](../CUTOVER.md).

| Runbook | Covers |
|---|---|
| [platform-root-key.md](platform-root-key.md) | Platform root key: creation offline, safekeeping, operator commands, bootstrap invitations, compromise, loss and re-keying |
| [device-certification.md](device-certification.md) | Platform device enrollment and certification, org device enrollment, decertification and removal |
| [golden-image-release.md](golden-image-release.md) | Building, rolling out and retiring the golden image |
| [claude-code-upgrade-gate.md](claude-code-upgrade-gate.md) | Changing the pinned Claude Code version: attack suite, model-double E2E, PERF-01 |
| [central-executor.md](central-executor.md) | The central executor of the platform (rule E-62, ADR-538 step P2): installation with its role (`CENTRAL_EXECUTOR=on`), enrollment and certification, the central certificate, verification by log lines and audit rows, a second executor, the way back; the host decision D-538-2 and the open decisions D-538-1 and D-538-4 |
| [runner-installation.md](runner-installation.md) | Runner installation as LaunchDaemon, configuration, `doctor`, operator markers, failing inbox consumers, uninstall, stripping an existing runner device (rule E-62, ADR-538) |
| [operator-subscriptions.md](operator-subscriptions.md) | The operator's Claude subscriptions for approved organizations: the central procedure (ADR-538), and on a platform device token files, approval, `doctor`, log and metrics as legacy path until the strip (ADR-052) |
| [subscription-relogin.md](subscription-relogin.md) | Logging a Claude subscription in again after "Check needed", "Login needed" or "no data": automatic only with an own mailbox, the manual browser path step by step, keeping a measure-only subscription measure-only, pitfalls |
| [model-access.md](model-access.md) | Model access with fallback and visible quotas, DFX access on own hardware: release order, placing the provider's management key, checks (ADR-081) |
| [platform-release.md](platform-release.md) | How a commit reaches the hub and the runner devices of an environment: DEV and STG follow their branch and the merge is the release today (a two-key gate for all environments is planned), production only after two SSH device approvals (the hub's release step by step and what a failure of each step means), the release command that brings the devices along, the device's side (`runner_update.py`, the switch-over the first release does by itself, drain, way back), the hub's restore point, faults (ADR-758, ADR-618) |
| [hub-operation.md](hub-operation.md) | Hub process (one per database), configuration and what is registered per environment, migrations, rate limits behind NAT, audit verification |
| [monitoring-patch-handover.md](monitoring-patch-handover.md) | Rendering and handing over the monitoring patch for the infrastructure repository |
| [export-restore.md](export-restore.md) | Org export and restore, projection rebuild, runner store wipe (DR-01) |
| [hub-storage.md](hub-storage.md) | Storage bounds of the hub's checkpoints, the one-time cleanup of the backlog, giving space back (ADR-111) |
| [local-development-and-tests.md](local-development-and-tests.md) | Setup, `make platform-ci`, `make platform-ci-linux`, `e2e/platform/run.sh` |
| [operator-github.md](operator-github.md) | The operator's GitHub account: the central procedure (ADR-538), and the token on a platform device - setup, atomic replacement, approving and withdrawing users - as legacy path until the strip |
| [agent-account-takeover.md](agent-account-takeover.md) | Account taken over through a stolen agent key: disconnect all, security activity, operator-assisted recovery (ADR-056) |
| [credit.md](credit.md) | Billing: rollout without stopping anyone, setting credit (command and database), the daily USD/CHF rate, the export for the books, operations check (ADR-062) |
| [own-device-release.md](own-device-release.md) | Release key, build, signing and notarisation, publishing the runner package of own devices, update behaviour on the devices (ADR-074) |
| [dedicated-mac.md](dedicated-mac.md) | Dedicated Macs: cabling to the controller, the runner's key, the bootstrap package, adding a box, the erase commands (MDM or DFU restore), set-up after a restore, retiring (ADR-325) |
| [guest-services-restart.md](guest-services-restart.md) | Restarting the guest services of a session VM without ending its sessions: when it is safe, the order, the checks (HOT-55) |
| [vm-disk-full.md](vm-disk-full.md) | A workgroup VM short of disk: what the runner and the guest do by themselves, what to look at, the one manual step for VMs of a guest from before ADR-539 |
| [profiling.md](profiling.md) | A py-spy profile of a guest VM's control or API process or of the runner, for platform operators: prerequisites, the command, reading the flame graph and the hottest frames, faults (ADR-465) |
| [work-vms.md](work-vms.md) | Work VMs on a runner device: rehearsal on a test device, installation (`install --plan`), operation, faults (hook, order, egress), removal (ADR-059) |
| [auto-merge.md](auto-merge.md) | Switching auto-merge on for a workgroup: the separate merge account, its registration, the rulesets, `.github/pr-guard.json`, the workgroup switch, per task and per pull request, what a person still merges, faults (ADR-695) |
| [ci-controller.md](ci-controller.md) | The CI controller `agent-ci` on a pool device: `install` with its own program environment (`--source`) and the update to the next release, the GitHub App by the operator (`setup manifest`, `convert`, `finish`), start, verification by log lines, metrics and audit rows, uninstall (spec 16 §18.6, §18.7) |
