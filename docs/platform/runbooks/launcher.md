# Runbook: the launcher of a runner device (ADR-2020)

Scope: the one program of the platform on the macOS of a runner device ([ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), rule E-96), built by package ML-04.
Its code is `launcher/` (Go, no module beyond the standard library), its device files are `images/launcher/`.
Package ML-04 builds and signs it and installs it nowhere; package ML-08 installs it beside the runner, reporting only.
Nothing calls the hub's launcher routes while the switch `vm_launcher` is off (staging and production).

## 1. What it does and what it never does

- It carries out the hub's signed orders `start`, `stop` and `delete` and refuses every other order (`order_unknown`, `signature`, `schema`, `order_expired`).
- It reports every 15 seconds and after every order (`POST /v1/device/launcher/report`), fetches the orders when the hub has some (`GET /v1/device/launcher/orders`) and posts each result (`POST /v1/device/launcher/orders/{id}/result`).
- At a start it fetches the image by its SHA-256 from the hub (`GET /v1/device/launcher/images/{sha256}`, the route of package ML-05) when it does not hold it, and checks every image by its SHA-256 before use.
- It decides nothing: no retry, no queue, no clean-up by its own rule, and no stop of a VM because the hub is unreachable.
- It opens no listening socket, keeps no database, starts only `limactl` (at most 4 at once and 60 a minute) and resolves no account.

## 2. The limits and where each is enforced

- L1 and L6: the first act of `main` is `identity.Drop`: `setgroups` with an empty list, `setgid` and `setuid` to UID 470 and GID 470, compiled into `launcher/internal/config/config.go`.
- L2 and L3: `limits.Apply` lowers `RLIMIT_NPROC` (3 per VM of the class table plus 4 plus 16), `RLIMIT_NOFILE` (4096) and `RLIMIT_CORE` (0), soft and hard alike; the runtime has a memory limit of 48 MiB with an exit above 96 MiB and an exit above 48 threads.
- L4: every `limactl` call runs in its own process group and is killed with it at its deadline; each order has at most 840 seconds, below the hub's grace of 900 seconds for a result.
- L5: the state is Lima's instance directories (`<home>/lima/vm-*`) and the image files (`<home>/images/<sha256>`); a restart reads both again.
- L7: the main loop beats every second; the watchdog ends the process after 30 seconds without a beat, with one evidence snapshot first (D-2020-17).
- L8: the VM is created from a template in Lima's plain mode: no mount, no port forward, no SSH key of the host, the network of the configuration (`user` or `vznat`, O-2020-2).
- L9: one log of 8 MiB at `<home>/launcher.log`, overwritten in a ring; each record is one JSON line (`event` and its fields).

## 3. Checks

- Light check of every pull request: `make launcher-check` (job `check` of `platform-pr-check.yml`): `gofmt`, `go vet` for Linux and darwin, the Go tests, `TestDropAsRoot` as root where sudo needs no password, and the darwin/arm64 build at `launcher/build/agent-launcher-darwin-arm64`.
- The guards of `tests/platform/launcher/` read the source, the plist, the installation and the build (L1 to L8) and the order vectors the hub's own code signs (`test_order_vectors.py`).
- After a change of the hub's signing or of `contracts/launcher/objects.json`: `python3 -I tests/platform/launcher/test_order_vectors.py` writes `launcher/internal/orders/testdata/vectors.json` anew; the Go tests then show whether the launcher still reads every order.

## 4. Build and signature (the release operator)

```sh
.venv/bin/python scripts/release/launcher_build.py --checkout . --commit <commit> --release-key-file release.key \
  --work <scratch> --out <out> [--sign-identity "Developer ID Application: <team>"]
```

- The release key is the runner package's key of [own-device-release.md](own-device-release.md) section 1; it must be listed in the commit's `src/agent_runner/install/release_keys.py`.
- The version is the commit time in UTC as `<year>.<month and day>.<hour and minute>` without leading zeros, for example `2026.1223.1130`.
- Outputs: `agent-launcher`, `swiss.dfx.agent-launcher.plist`, `launcher-release.json` (version, commit, UID, GID, the SHA-256 and size of both files) and `launcher-release.json.sig`.
- Reproducibility: build twice without `--sign-identity` into two scratch directories and compare the two `launcher-release.json` with `cmp`; publish only when they are equal.
- With a Developer ID the binary is signed with the hardened runtime and a time stamp before the manifest is written.

## 5. Installation (package ML-08) and the way back

- Check first: the signature of `launcher-release.json` with a listed release key, then the SHA-256 of both files against it.
- Install as root: `images/launcher/install.sh <release dir> https://<hub origin> <limactl path> <max VMs of the class table> user`.
- It creates the one account `_agentlauncher` (UID and GID 470; it stops when either is taken), the program at `/opt/dfx-agent-launcher/bin/agent-launcher`, the home `/var/db/dfx-agent-launcher` (0700, the account's), the configuration and the LaunchDaemon `swiss.dfx.agent-launcher`.
- The device's identity goes to `<home>/identity/device.json` and `<home>/identity/keys/device.key` in the runner's format, 0600, owned by UID 470; ML-08 decides whether it is the runner's identity.
- Check: `launchctl print system/swiss.dfx.agent-launcher` shows the job running; the log shows `start` and then `reported` every 15 seconds.
- Way back: `images/launcher/uninstall.sh` ends the job and removes the program, the configuration, the job and the account; running VMs keep running; `uninstall.sh --vms` also removes the home with the VMs and images.

## 6. Exit codes

- 70: configuration unreadable or invalid; 71: the drop of identity failed; 72: a limit could not be set; 73: the watchdog ended a stalled loop; 74: a bound of L3 was crossed; 75: the log could not be opened; 76: the identity files are unreadable.
- launchd's `KeepAlive` starts the launcher again after every exit; exit 78 would be `xpcproxy`'s and must never appear.

## 7. The stall rehearsal (L10)

- Run once per macOS release and Lima version, before a release that changes either, on a test device only.
- From a root shell opened before (`sudo -i`): `images/launcher/stall-rehearsal.sh <running VM> 10`.
- The script freezes `opendirectoryd` for ten minutes and checks that the launcher keeps reporting, that the VM's host agent lives, that a `launchctl kickstart -k` and a `kill -9` are both followed by a running launcher within 30 seconds and that the last exit code is not 78; it resumes `opendirectoryd` at its end, also when interrupted.
- During the freeze queue one stop or delete of a scratch VM on the hub: its result must be `failed` with the fault `deadline`.
- It also measures whether the pinned `limactl` looks up its user (section 8).

## 8. Does the pinned limactl look up its user?

Measured without a Mac on Lima 2.3.0 (`scripts/macos-package/lock.json`, `lima-2.3.0-Darwin-arm64.tar.gz`, SHA-256 checked) on 2026-12-23:

- The binary is built with cgo (`CGO_ENABLED=1`, Go 1.27.3) and imports `getpwuid_r`, `getpwnam_r` and `getgrgid_r` from the system library.
- Its source resolves the current user when the program starts, before any subcommand runs: `pkg/osutil/user.go` and `pkg/limayaml/defaults.go` both hold `currentUser = Must(user.Current())` as package variables, and `Must` ends the program when the lookup fails.
- So every `limactl` call, the host agent (`limactl hostagent`) included, asks the directory service once at its start; with a stalled directory service that call waits until its deadline (L4) and fails that one order, while running host agents, which resolved their user when they started, are not affected.
- Lima's host agent also runs the system's `ssh` for its requirement checks and SSH multiplexing; whether that program looks up its user can only be measured on a device.
- What stays for the device rehearsal: whether a host agent started before the freeze keeps its VM running through it, how long `limactl --version` waits during the freeze (section 7), and the behaviour of `ssh` started by a host agent during the freeze.
