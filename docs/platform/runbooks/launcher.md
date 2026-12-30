# Runbook: the launcher of a runner device (ADR-2020)

Scope: the one program of the platform on the macOS of a runner device ([ADR-2020](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md), rule E-96), built by package ML-04.
Its code is `launcher/` (Go, no module beyond the standard library), its device files are `images/launcher/`.
Package ML-04 builds and signs it and installs it nowhere; package ML-08 installs it beside the runner, reporting only.
Nothing calls the hub's launcher routes while the switch `vm_launcher` is off (its value per environment is in `src/agent_hub/features.json`).

## 1. What it does and what it never does

- It carries out the hub's signed orders `start`, `stop` and `delete` and refuses every other order (`order_unknown`, `signature`, `schema`, `order_expired`).
- It reports every 15 seconds and after every order (`POST /v1/device/launcher/report`), fetches the orders when the hub has some (`GET /v1/device/launcher/orders`) and posts each result (`POST /v1/device/launcher/orders/{id}/result`).
- The period is 15 seconds, the period of E-71 and the only `report_s` the orders contract allows (`const` 15); an answer that names another value or none changes nothing.
- The launcher takes no decision from a value of the hub outside its contract and writes each such answer to the log (`answer_invalid` with the route, the field and the value).
- Outside the contract are a missing `open_orders`, `orders`, `report_s` or result `state`, an `open_orders` below 0 or above 32, more than 32 orders, a `report_s` other than 15 and a result `state` other than `done`, `failed` or `expired`.
- Without a valid `open_orders` the launcher fetches the orders anyway; an orders answer with more than 32 orders is not taken at all; a result whose answer names no valid `state` stays waiting and is sent again in the next round.
- A `429` or `503` of the hub ends no result: the result waits, and with the answer's `Retry-After` (1 to 3600 seconds, as the runner's client keeps it) no round starts before that pause ends (`hub_paced` in the log).
- Only an order that ended asks for the next round at once; an order the hub hands out again is answered with its recorded result in the next round, and results wait in the order they ended, at most 5 a round.
- Two rounds never start less than one second apart.
- A start order's image has exactly `sha256` and `size_bytes`, or these and an `address` (`$defs/start_image`, ML-05 from #2231); an image with any other field, or an address that is not `https://` with the contract's characters and at most 2,048 bytes, is refused `schema`.
- The launcher fetches an image it does not hold from the order's address; a start without an address of an image it does not hold fails `image_fetch`.
- The fetch goes https only, to the host of the address, with no redirect followed, within its deadline and bounded by `size_bytes`, signed with the device key like a request to the hub.
- The hub serves no image bytes and the launcher has no lookup route for an address.
- One fetch per digest runs at a time, into a temporary file of its own that is synced and hashed again from the disk before it takes the image's name; every image is checked by its size and SHA-256 before use, also one the launcher holds already.
- A fetch is admitted only when the volume keeps the start order's `reserve_gib` free beyond it and the fetches in flight; the hub names that reserve in every start order (`RESERVE_GIB` of `src/agent_hub/launcher/orders.py`), and the launcher has none of its own.
- The boot data of a start reach the VM unchanged in the order's own encoding (b64u) as the root-owned file `/var/lib/agent/boot.b64u` of Lima's provisioning, which the guest decodes (ML-06); the launcher neither decodes nor reads nor keeps them.
- This follows the [amendment of ADR-2020 of 2026-12-23](../adr/2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md#amendment-of-2026-12-23), which corrects section 3 point 1 and D-2020-9 for the way the boot data reach the VM.
- Its reason: the pinned Lima writes the VM's cloud-init user data itself from its own template and takes no user data of its own, and its template is YAML, whose strings cannot carry arbitrary bytes unchanged.
- It decides nothing: no retry, no queue, no clean-up by its own rule, and no stop of a VM because the hub is unreachable.
- It opens no listening socket, keeps no database, starts only `limactl` (at most 4 at once and 60 a minute) and resolves no account.
- The calls of the minute before a restart are not logged one by one, so a new launcher starts no call during its first minute (`Hold` of `launcher/internal/spawn/budget.go`); every call of a new launcher thus comes at least one minute after every call of the launcher before it, and no 60 seconds hold more than 60 calls across any number of restarts.
- That hold delays a call and fails none: a call it holds back waits for its end within the order's deadline of 840 seconds, so no order fails for arriving in the first minute after a restart.
- The hub ends a queued order with its first result for good (`record_result` of `src/agent_hub/launcher/orders.py`), so an order whose first `limactl` call the budget refuses (4 calls at once or 60 in a minute) gets no result.
- Such an order leaves the running orders with its delete marker removed (`order_not_begun` in the log), stays queued at the hub, and a later round takes it while its `expires_at` has not passed.
- Only a call the budget refuses after the order began, the `limactl start` after a start's create, fails the order `budget`.

## 2. The limits and where each is enforced

- L1 and L6: the first act of `main` is `identity.Drop`: `setgroups` with an empty list, `setgid` and `setuid` to UID 470 and GID 470, compiled into `launcher/internal/config/config.go`.
- L2 and L3: `limits.Apply` lowers `RLIMIT_NPROC` (3 per VM of the class table plus 4 plus 16), `RLIMIT_NOFILE` (4096) and `RLIMIT_CORE` (0), soft and hard alike; the runtime has a memory limit of 48 MiB with an exit above 96 MiB and an exit above 48 threads.
- L4: every `limactl` call runs in its own process group and is killed with it at its deadline; each order has at most 840 seconds, below the hub's grace of 900 seconds for a result.
- A call's deadline begins before its start and covers the start, its record, its run and the end of its group; a call whose order's deadline ended already starts nothing and fails `deadline`.
- While a call runs, its record `<home>/run/call-<group>.group` holds its group's ID and the start time of its leader; it goes once the group is gone.
- When a call's leader ends, whatever it left in its group is killed; a group whose kill fails keeps its record for the next start.
- That a VM survives this rests on an assumption read from Lima's source (`executil.BackgroundSysProcAttr`), not yet observed on a device: that Lima's host agent and its driver lead a process group of their own before `limactl start` returns.
- The stall rehearsal checks it (section 7), and no device is activated before it passed (section 5).
- A killed call whose leader does not end within 5 seconds fails `deadline` all the same; its record stays and its place of the 4 calls at once stays taken until the leader ends.
- A call whose record cannot be written is ended at once with its group, and its order fails `disk`.
- Not yet closed: between the start of `limactl` and the write of its record (the leader's start time is read first) no record names the call, so a launcher that ends in that interval leaves the call running to its own end, and the next launcher cannot find or end it.
- That gap is an open point of pull request #2230, to be closed before any device is activated.
- At its start, before its first round, a launcher sends `SIGKILL` to every recorded group whose leader still has the recorded start time, or whose leader ended while its group lives on (the kernel gives no new process that ID while the group lives), and removes the record once the kernel accepted the signal, without waiting until the group is gone.
- A record whose leader has another start time (a reused ID, a Lima host agent included) or whose group is gone is removed without a kill; a record whose inspection or kill failed for another reason stays for the next start.
- Not yet closed: the new launcher learns nothing of a record it could not settle or of a group it signalled, and a record names no VM, so it holds neither that call's place of the 4 calls at once nor its VM, and after its first minute a new call may act on that VM while the old group still lives.
- That is an open point of pull request #2230, to be closed before any device is activated.
- At its start it also removes every template of a create (`<home>/run/<vm>.yaml`, with the boot data) and every start or delete marker older than 30 minutes.
- L5: the state is Lima's instance directories (`<home>/lima/vm-*`) and the image files (`<home>/images/<sha256>`); a restart reads both again.
- A start writes its order's ID before `limactl create` (`<home>/run/<vm>.order`) and moves it into the instance directory (`agent-order`) after it, so a re-delivered start after a restart at any point is finished instead of failing `exists`.
- A re-delivered stop finds the stopped VM, and the results of the newest orders are read back from the log (`order_ended`), so a re-delivered delete answers its result as well.
- A delete writes its order's ID before the removal (`<home>/run/<vm>.delete`, `<home>/run/image-<sha256>.delete`) and removes it once `order_ended` is in the log; after a restart between the removal and that record, the re-delivered delete finds its target gone and its marker and answers `done`, while a delete of another order answers `not_found`.
- A result that ended but was not sent before a restart (an `order_ended` without a later `result_sent`) is sent by the next launcher while the log still holds its record, also when the hub no longer hands the order out; `order_ended` holds the whole result with its tail, so the hub gets the same result after a restart.
- Not yet closed: the log is a ring of 8 MiB and the only copy of a waiting result, and a failed report or a result that cannot be posted writes no new copy of it, so during a long outage of the hub other records can overwrite it, and a restart after that loses the result.
- That is an open point of pull request #2230, to be closed before any device is activated.
- A result leaves the outbox only on an answer of its contract (`done`, `failed`, `expired`) or on the one refusal that shows the hub will never hold it, `404 not_found` (the only final refusal of `record_result`).
- Every other refusal below 500 except `429` - a replayed nonce, a key or right the hub refuses - and a signed answer that is no JSON keep it waiting behind the others, also across a restart while the log holds its record.
- A `503 unavailable` while another transaction holds the order ends no result either, but the result keeps its place at the front, that round posts no further result, and no round starts before the answer's `Retry-After` ends (`result_unsent` and `hub_paced` in the log), as for every `429` and `5xx`.
- An evidence snapshot is acknowledged only on a report answer of its contract (an `open_orders` from 0 to 32).
- An order that ends keeps its result and leaves the running orders under one lock, so an order the hub hands out again at that moment is either still running or answered with its result, never carried out twice.
- An image a start uses, from its check until `limactl create` read it, is never removed: a delete of it waits within its deadline and then fails `deadline`.
- Starts of one image wait for each other only while the image is checked or fetched, and then hold it side by side until their `limactl create` has read it.
- A check of a held image that its deadline cut short removes nothing; a fetch is admitted only when the volume has room for it, for every fetch in flight and for the reserve its start order names.
- An evidence snapshot stays pending until a report the hub accepted carried it (`evidence_sent` in the log); the snapshot the watchdog writes before it ends the process is sent by the next launcher while the log still holds it.
- Snapshots taken while the hub does not accept a report wait side by side in the order they were taken, and each report carries the first of them; at most 8 wait (`MaxPending` of `launcher/internal/watchdog/evidence.go`), so a ninth drops the first, which then stays in the log only, and a restart replays the log and finds the same unsent ones in the same order.
- The order is that of taking, not of the clock: when the system time went back between two snapshots, the later one with the earlier time still waits behind the other.
- Each round sends the report first and then at most five results (the deadlines of its calls, 30 seconds each, stay below its limit of four minutes); a call that fails for the connection ends the round, and the rest waits for the next one.
- The report counts the account's processes with `sysctl` `KERN_PROC_RUID`; the whole process table (`KERN_PROC_ALL`) is read only for an evidence snapshot.
- L7: the main loop beats every second; the watchdog ends the process after 30 seconds without a beat, measured on Go's monotonic clock so a step of the system time changes neither, with one evidence snapshot first (D-2020-17).
- L8: the VM is created from a template in Lima's plain mode: no mount, no port forward, no SSH key of the host, the network of the configuration (`user` or `vznat`, O-2020-2).
- L9: one log of 8 MiB at `<home>/launcher.log`, overwritten in a ring; each record is one JSON line (`event` and its fields).

## 3. Checks

- The check of the launcher: `make launcher-check`.
  No automatic job runs it (ADR-1998, amendment on runners of their own): not the light check of a pull request, not the merge queue, not a push, so a broken launcher is no longer seen on a pull request.
  The heavy test run `web/static checks of the end-to-end tests` runs it, in the hub's nightly measuring run or with `python3 scripts/due_tests.py run`, never in a workflow ([ADR-4554](../adr/4554-no-workflow-runs-a-heavy-suite.md)).
  After the check, that run starts the guard of `tests/platform/launcher` that reads the build (`python3 -I scripts/light_consistency.py launcher`).
  The row of the run `web/static checks of the end-to-end tests` in `docs/platform/test-results.csv` documents the last result; whoever changes the launcher can run `make launcher-check` in a clone before the merge.
  It runs `gofmt`, `go vet` for Linux and darwin, the Go tests, `TestDropAsRoot` as root where sudo needs no password, and the darwin/arm64 build at `launcher/build/agent-launcher-darwin-arm64`.
- The guards of `tests/platform/launcher/` read the source, the plist, the installation and the build (L1 to L8) and the order vectors the hub's own code signs (`test_order_vectors.py`).
- After a change of the hub's signing or of `contracts/launcher/objects.json`: `python3 -I tests/platform/launcher/test_order_vectors.py` writes `launcher/internal/orders/testdata/vectors.json` anew; the Go tests then show whether the launcher still reads every order.
- The Go tests run on Linux; everything the darwin system calls answer is read by untagged code (`launcher/internal/host/parse.go`) that they test on synthetic buffers.
- The darwin raw calls - `syscall.Sysctl` by name, `sysctl(2)` by number (`KERN_PROC_RUID`, `KERN_PROC_PID`), `mach_host_self`, `host_statistics`, `host_statistics64` and `proc_pid_rusage` - have their own tests (`launcher/internal/host/host_darwin_test.go`), which run only on a Mac.
- The pull request's CI runs on Linux only (ADR-902: every light job runs on `ubuntu-latest`), so those tests have run nowhere yet; until a person allows a macOS job they run only by hand on a Mac (`go test ./internal/host/` there).
- `main` is the drop and the call of `launch`; `launch` (the configuration, the limits and the runtime's bounds) and `run` are tested on Linux, and the drop itself runs as root in `TestDropAsRoot` where the job has sudo without a password and is skipped elsewhere.
- Not reached anywhere are the error returns of `setgid` and `setuid` after a successful `setgroups` and of `setuid(0)` succeeding, which only a broken kernel gives.
- The scripts of `images/launcher/` run on Linux against stand-ins of the macOS programs (`tests/platform/launcher/test_script_scenarios.py`), and `tests/platform/launcher/test_portable_shell.py` keeps every launcher script free of constructs the bash 3.2 of macOS lacks.
- Nothing of the launcher has run on a Mac or a device yet: not the binary, not `main`, not the installation and its way back, not the stall rehearsal.
- That is the work of package ML-08, which is to install the launcher beside the runner and compare its report with the runner's, and to run `images/launcher/stall-rehearsal.sh` through a frozen directory service.

## 4. Build and signature (the release operator)

```sh
.venv/bin/python scripts/release/launcher_build.py --checkout . --commit <commit> --release-key-file release.key \
  --work <scratch> --out <out> [--sign-identity "Developer ID Application: <team>"]
```

- The release key is the runner package's key of [own-device-release.md](own-device-release.md) section 1; it must be listed in the commit's `src/agent_runner/install/release_keys.py`.
- The version is the commit time in UTC as `<year>.<month and day>.<hour and minute>` without leading zeros, for example `2026.1223.1130`.
- Outputs: `agent-launcher`, `swiss.dfx.agent-launcher.plist`, `hub-roots.pem`, `launcher-release.json` (version, commit, UID, GID, the SHA-256 and size of the three files) and `launcher-release.json.sig`.
- Reproducibility: build twice without `--sign-identity` into two scratch directories and compare the two `launcher-release.json` with `cmp`; publish only when they are equal.
- With a Developer ID the binary is signed with the hardened runtime and a time stamp before the manifest is written.

## 5. Installation (package ML-08) and the way back

- Check first: the signature of `launcher-release.json` with a listed release key, then the SHA-256 of the three files against it.
- Install as root: `images/launcher/install.sh <release dir> https://<hub origin> <limactl path> <max VMs of the class table> user`.
- Before it changes anything it stops (exit 2) on a count of arguments other than five and on a hub origin whose port is no number from 1 to 65535 without a leading zero.
- Before it changes anything it also stops (exit 2) on an argument the launcher's configuration would refuse - a hub origin other than `https://host[:port]`, a `limactl` that is no clean absolute path of an executable file, a count of VMs outside 1 to 64, another network, a character the configuration's JSON would have to escape - and on a release without one of its three files.
- Before it changes anything it stops (exit 3) when `/Library/LaunchDaemons` is missing, because that directory belongs to macOS and the script never creates it or changes its owner or mode.
- Before it changes anything it reads every account and group with its numeric IDs and stops (exit 3) when the directory cannot be read or answers no listing that names ID 0, when UID or GID 470 is held by anything else, or when an account or group `_agentlauncher` exists with other IDs.
  Every holder is examined, and an account whose primary group ID is 470 holds the GID also without a group record.
- It creates the one account `_agentlauncher` (UID and GID 470), the program at `/opt/dfx-agent-launcher/bin/agent-launcher`, the home `/var/db/dfx-agent-launcher` (0700, the account's), the configuration, the pinned roots `hub-roots.pem` beside it as the configuration's `ca_file`, and the LaunchDaemon `swiss.dfx.agent-launcher`.
- The pinned roots: with `ca_file` (required by the launcher's configuration) Go verifies the certificates of the hub and of the image addresses itself, so no system service (Security.framework, `trustd`) takes part in a request.
- The binary still links `SecTrustEvaluateWithError` of Security.framework, because Go's `crypto/x509` keeps the system verifier for a configuration without roots; by Go's source it is not called while `RootCAs` is set, and no run on a Mac has observed that yet.
- `images/launcher/hub-roots.pem` holds ISRG Root X1 and ISRG Root X2, the roots the hub's chain ended in on 2026-12-23; it must also hold the root of the central executor's archive channel once that has another one.
- Renewal: a pull request replaces the roots in `images/launcher/hub-roots.pem` before the hub's chain moves to a root not listed (or before a listed root expires, X1 in 2035); the next release signs the file with the binary, and the release's device step installs it with the binary and restarts the launcher.
- The device's identity goes to `<home>/identity/device.json` and `<home>/identity/keys/device.key` in the runner's format, 0600, owned by UID 470; ML-08 decides whether it is the runner's identity.
- The launcher checks owner and mode on the opened file before it reads it: an identity file not owned by its account or readable or writable by group or others, or a `keys` that is no directory, ends it with exit 76; a configuration or pinned roots writable by group or others, or owned by an account other than root or its own, ends it with exit 70.
- Check: `launchctl print system/swiss.dfx.agent-launcher` shows the job running; the log shows `start` and then `reported` every 15 seconds.
- Before any device is activated, the first VM the launcher started must keep a living host agent and driver after its start returned, each outside the call's process group: the stall rehearsal checks this first (section 7).
- If it does not, do not activate any device: the launcher's end of what a finished call left in its group must first be limited to the processes the launcher started itself, in a new pull request.
- Way back: `images/launcher/uninstall.sh` ends the job and removes the program, the job, the configuration and the pinned roots; running VMs keep running, and the account with its home stays, because the VMs, their host agents and the images belong to it.
- It takes no argument or `--vms` alone; any other invocation ends with exit 2 before anything is ended or removed.
- It removes nothing before launchd shows the job gone: `launchctl print system/swiss.dfx.agent-launcher` must end with 113 (launchd knows no such service), asked once before the bootout and then once a second up to ten times after it.
- A job still shown after the ten questions and a `launchctl print` that ends with another status end it with exit 1, and nothing is removed; the message of a job still shown names the status of its bootout.
- A bootout that fails does not stop the way back by itself: when `launchctl print` then shows the job gone (113), its absence decides, and the program and its files are removed as after a bootout that succeeded.
- Confirm on the first device before activation, since no device has shown it yet: `launchctl print system/swiss.dfx.agent-launcher` of a job that is not loaded ends with 113, and after `launchctl bootout` the job is gone within the ten seconds of the way back.
- `uninstall.sh --vms` first checks, before it ends the job or removes anything, that UID 470 is the account `_agentlauncher` alone, that its primary group is GID 470, that GID 470 is no other account's primary group and held by no other group, and that a group `_agentlauncher`, where there is one, has GID 470.
  Otherwise, or when the directory cannot be read or a listing names no ID 0, it ends and removes nothing.
- Then it ends the job, removes the program and the configuration, ends every process of UID 470 (the host agents, with their VMs), removes the home with the instance directories, the images and the log, and only then removes the account and its group.
- It refuses and keeps the account when the processes cannot be ended or listed or one is left, and when the search for files of UID 470 fails (its errors stay visible) or finds one, so nothing is left to an orphaned UID; a deletion the directory refuses ends it with the error of `dscl`.

## 6. Exit codes

- 70: configuration unreadable or invalid; 71: the drop of identity failed; 72: a limit could not be set; 73: the watchdog ended a stalled loop; 74: a bound of L3 was crossed; 75: the log could not be opened; 76: the identity files are unreadable.
- launchd's `KeepAlive` starts the launcher again after every exit; exit 78 would be `xpcproxy`'s and must never appear.

## 7. The stall rehearsal (L10)

- Run once per macOS release and Lima version, before a release that changes either, on a test device only.
- From a root shell opened before (`sudo -i`): `images/launcher/stall-rehearsal.sh <running VM> <scratch order ID> 10`.
- Before it, create a scratch VM through the hub besides the rehearsal's VM; right after the freeze starts, queue one stop or delete of that scratch VM on the hub and pass that order's ID as the second argument.
- Before the freeze it checks that the rehearsal's VM, started through the launcher, has a host agent (`ha.pid`) that leads its own process group and a living driver (`vz.pid`, the host agent itself under vz, or `qemu.pid`) in that group or its own.
- It reports both, and either one outside such a group, or a driver that does not live, fails the rehearsal.
- The driver files must agree: `vz.pid` names the host agent's own process, `qemu.pid` another process, and never both; a `vz.pid` that names another process, both files, or a `qemu.pid` that names the host agent fail the rehearsal.
- The host agent and the driver must live under the same process IDs after each restart, during the freeze and at its end.
- During the freeze the script names no account to any program: the launcher's process ID comes from `launchctl print`, and `launchctl`, `pgrep`, `pkill`, `ps` and `limactl` run under a bound of at most 20 seconds.
- It passes only on records written during the rehearsal: a host agent with a positive process ID that lives to the end, a restarted launcher after `launchctl kickstart -k` and after `kill -9`, no 30 seconds without a report over the whole freeze (the measurement and both restarts included), the scratch order's result, and launchd's last end of the launcher (below).
- That last end is an exit code other than 78 or the signal of the rehearsal's own `kill -9`.
- After that kill launchd may name the last end as `last terminating signal = Killed: 9` instead of an exit code; the rehearsal accepts that wording alone, and the operator confirms it on the first rehearsal on a device, since no device has shown it yet.
- Another signal, or a state that names neither an exit code nor a signal, fails the rehearsal.
- The scratch order must be a stop or delete of a scratch VM that existed when the freeze began (a stop: one whose host agent ran), begun by the launcher during the freeze; when `limactl` answers it must end `done` with that VM stopped or gone, so its result shows that a `limactl` call ran.
- Every inspection must succeed: a `launchctl print`, `pgrep` or `ps` counts only when it ends with 0 (a `pgrep` that finds none with 1 and an empty listing), whatever it printed, and only with positive numbers where it names a process or group; an inspection that fails or answers nothing fails the rehearsal.
- A restart counts only with a `start` record of a launcher with a new process ID and a report after it, both within 30 seconds of the restart by the clock; the whole observation ends at that deadline, however long a bounded call took.
- It refuses to start (exit 2) when the configuration names no executable `limactl`, or when the third argument is no whole number of minutes above 0.
- A `limactl --version` that ends with an error during the freeze, also with 124 or by a signal of its own, fails the rehearsal as no measurement; only one the rehearsal's own bound ended after 20 seconds counts as a lookup.
- At the end of the observation `opendirectoryd` must still be stopped; otherwise no step ran during a freeze and the rehearsal fails.
- When the pinned `limactl` looks up its user (the rehearsal records whether `limactl --version` answers during the freeze; section 8 reads it from the binary and the source), the scratch order must have failed with `deadline` and an evidence snapshot of a deadline (trigger `deadline`) must be in the log since the freeze; a missing record fails the rehearsal.
- A `pkill -STOP` that ends with an error other than "none found" (its bound included) may have stopped `opendirectoryd`, so the resume stays armed and runs before the rehearsal ends with exit 2.
- It resumes `opendirectoryd` at its end and when interrupted (INT or TERM end it with exit 130), then checks that no `opendirectoryd` stays stopped and that a lookup answers; if not, it says so and names `killall -CONT opendirectoryd` to run by hand.
- The resume ignores INT and TERM until it is verified, and a resume that failed stays armed: the rehearsal tries it again at its exit.

## 8. Does the pinned limactl look up its user?

Read without a Mac and without running anything of it, from Lima 2.3.0 (`scripts/macos-package/lock.json`, `lima-2.3.0-Darwin-arm64.tar.gz`, SHA-256 checked) on 2026-12-23:

- The binary is built with cgo (`CGO_ENABLED=1`, Go 1.27.3) and imports `getpwuid_r`, `getpwnam_r` and `getgrgid_r` from the system library.
- Its source resolves the current user when the program starts, before any subcommand runs: `pkg/osutil/user.go` and `pkg/limayaml/defaults.go` both hold `currentUser = Must(user.Current())` as package variables, and `Must` ends the program when the lookup fails.
- It follows from that reading, not yet from a run on a device, that every `limactl` call, the host agent (`limactl hostagent`) included, asks the directory service once at its start; with a stalled directory service that call waits until its deadline (L4) and fails that one order, while running host agents, which resolved their user when they started, are not affected.
- Lima's host agent also runs the system's `ssh` for its requirement checks and SSH multiplexing; whether that program looks up its user can only be measured on a device.
- What stays for the device rehearsal: whether a host agent started before the freeze keeps its VM running through it, how long `limactl --version` waits during the freeze (section 7), and the behaviour of `ssh` started by a host agent during the freeze.
