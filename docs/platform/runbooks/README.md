# Operator runbooks

Procedures for operating the platform packages (09-milestones.md WP-M3-07).
Devices are named by role only: hub
device, runner device, second device.
The cutover to production is a separate plan: [CUTOVER.md](../CUTOVER.md).

- Runbook: [platform-root-key.md](platform-root-key.md)
  - Covers: Platform root key: creation offline, safekeeping, operator commands, bootstrap invitations, compromise, loss and re-keying
- Runbook: [device-certification.md](device-certification.md)
  - Covers: Platform device enrollment and certification, org device enrollment, decertification and removal
- Runbook: [golden-image-release.md](golden-image-release.md)
  - Covers: Building, rolling out and retiring the golden image
- Runbook: [claude-code-upgrade-gate.md](claude-code-upgrade-gate.md)
  - Covers: Changing the pinned Claude Code version: Linux guest suite, model-double E2E, PERF-01
- Runbook: [central-executor.md](central-executor.md)
  - Covers: The central executor of the platform (rule E-62, ADR-538 step P2): installation, enrollment and certification, the central certificate that gives the host its role, verification by log lines and audit rows, a second executor, the way back; the host decision D-538-2 and the open decisions D-538-1 and D-538-4
- Runbook: [runner-installation.md](runner-installation.md)
  - Covers: Runner installation as LaunchDaemon, configuration, `doctor`, operator markers, failing inbox consumers, uninstall, stripping an existing runner device (rule E-62, ADR-538)
- Runbook: [operator-subscriptions.md](operator-subscriptions.md)
  - Covers: The operator's subscriptions for approved organizations: logged in centrally as further subscriptions with the use `pool`, approval, check, and moving a device away from its token files (ADR-538)
- Runbook: [subscription-relogin.md](subscription-relogin.md)
  - Covers: Logging a subscription of either provider in again after "Check needed", "Login needed" or "no data": automatic only with an own mailbox, the manual browser path step by step, keeping a measure-only subscription measure-only, pitfalls
- Runbook: [model-access.md](model-access.md)
  - Covers: Model access with fallback and visible quotas, DFX access on own hardware: release order, placing the provider's management key, checks (ADR-081)
- Runbook: [model-removal.md](model-removal.md)
  - Covers: Removing a model from the catalog: what stored values, new tasks and running sessions that still name it do then, the read-only query of the places that name it, the reset of a workgroup default, and the first case #2154 (the two 5.6 models) with its interval and what a person must check
- Runbook: [platform-release.md](platform-release.md)
  - Covers: How a commit reaches the hub and the runner devices of an environment: DEV and STG follow their branch and the merge is the release today (a two-key gate for all environments is planned), production only after one valid approval from an allowlisted key (the hub's release step by step and what a failure of each step means), the release command that brings the devices along,
    the device's side (`runner_update.py`, the switch-over the first release does by itself, drain, way back), the hub's restore point, faults (ADR-758, ADR-618)
- Runbook: [production-release-without-ssh.md](production-release-without-ssh.md)
  - Covers: The production release of the hub without SSH (ADR-849): from the merged release pull request through the device's proposal, the approval page and one allowlisted key to the running commit; what an approver needs in order, reading what the device did, known limits, the device side
- Runbook: [one-step-release.md](one-step-release.md)
  - Covers: The one approval on the release pull request `staging` -> `main` of DFXswiss/agent (ADR-1821): what nobody has to do, the regular way before it (light checks, fresh results, the two reviews with their record comments, the re-run of the gate), the administrator's exception, and who removes each reason the page names
- Runbook: [release-gate-trust.md](release-gate-trust.md)
  - Covers: The trusted configuration of the release gate of DFXswiss/agent (ADR-1821): the setting, the files of the device's allowlist, device key and target, their owner and mode, what counts and how an operator changes it
- Runbook: [hub-operation.md](hub-operation.md)
  - Covers: Hub process (one per database), configuration and what is registered per environment, migrations, rate limits behind NAT, audit verification
- Runbook: [monitoring-patch-handover.md](monitoring-patch-handover.md)
  - Covers: Rendering and handing over the monitoring patch for the infrastructure repository
- Runbook: [export-restore.md](export-restore.md)
  - Covers: Org export and restore, projection rebuild, runner store wipe (DR-01)
- Runbook: [hub-storage.md](hub-storage.md)
  - Covers: Storage bounds of the hub's checkpoints, the one-time cleanup of the backlog, giving space back (ADR-111)
- Runbook: [local-development-and-tests.md](local-development-and-tests.md)
  - Covers: Setup, `make platform-ci`, `make platform-ci-linux`, `e2e/platform/run.sh`
- Runbook: [operator-github.md](operator-github.md)
  - Covers: The operator's GitHub account: the central procedure (ADR-538), and the token on a platform device - setup, atomic replacement, approving and withdrawing users - as legacy path until the strip
- Runbook: [agent-account-takeover.md](agent-account-takeover.md)
  - Covers: Account taken over through a stolen agent key: disconnect all, security activity, operator-assisted recovery (ADR-056)
- Runbook: [credit.md](credit.md)
  - Covers: Billing: rollout without stopping anyone, setting credit (command and database), the daily USD/CHF rate, the export for the books, operations check (ADR-062)
- Runbook: [own-device-release.md](own-device-release.md)
  - Covers: Release key, build, signing and notarisation, publishing the runner package of own devices, update behaviour on the devices (ADR-074)
- Runbook: [launcher.md](launcher.md)
  - Covers: The launcher of a runner device: build and signature by the release, its checks, the installation of package ML-08 with the way back, and the stall rehearsal of L10 (ADR-2020)
- Runbook: [dedicated-mac.md](dedicated-mac.md)
  - Covers: Dedicated Macs: cabling to the controller, the runner's key, the bootstrap package, adding a box, the erase commands (MDM or DFU restore), set-up after a restore, retiring (ADR-325)
- Runbook: [guest-services-restart.md](guest-services-restart.md)
  - Covers: Restarting the guest services of a session VM without ending its sessions: when it is safe, the order, the checks (HOT-55)
- Runbook: [vm-disk-full.md](vm-disk-full.md)
  - Covers: A workgroup VM short of disk: what the runner and the guest do by themselves, what to look at, the one manual step for VMs of a guest from before ADR-539
- Runbook: [profiling.md](profiling.md)
  - Covers: A py-spy profile of a guest VM's control or API process or of the runner, for platform operators: prerequisites, the command, reading the flame graph and the hottest frames, faults (ADR-465)
- Runbook: [device-state.md](device-state.md)
  - Covers: The proof that a runner device looks the same after a VM as before it: record, run a VM, record again, compare (E-96)
- Runbook: [work-vms.md](work-vms.md)
  - Covers: Work VMs on a runner device: rehearsal on a test device, installation (`install --plan`), operation, faults (hook, order, egress), removal (ADR-059)
- Runbook: [auto-merge.md](auto-merge.md)
  - Covers: Setting up auto-merge for a workgroup (on by default since the owner decision of 2026-12-14): the separate merge account, its registration, the rulesets, `.github/pr-guard.json`, the workgroup switch as the emergency stop, the opt-out `off` of a pull request, what a person still merges, faults (ADR-695)
- Runbook: [hub-only-merge-github-enforcement.md](hub-only-merge-github-enforcement.md)
  - Covers: Hub-only merges on GitHub: no role, ruleset or setting changes (owner decision of 2026-12-18), the read-only inventory tool, why the hub merges without a change, the release requirements that stay, and the one GitHub App "DFX Agent" for every Agent function (ADR-1316 D-1, owner decision of 2026-12-19)
- Runbook: [ci-controller.md](ci-controller.md)
  - Covers: The CI controller `agent-ci` on a pool device: `install` with its own program environment (`--source`) and the update to the next release, the GitHub App by the operator (`setup manifest`, `convert`, `finish`), start, verification by log lines, metrics and audit rows, uninstall (spec 16 §18.6, §18.7)
- Runbook: [coordinator-trial.md](coordinator-trial.md)
  - Covers: A trial of the working mode `coordinator` in production with real tasks: preconditions to check on the running version, stages with a comparison group, pass criteria, the commands and queries that judge them, stopping and the way back (ADR-1417)
