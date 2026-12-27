# Runner logic inventory: additions for device code develop added up to bfd6583

The guard of ADR-820 (`tests/platform/test_runner_decisions.py`) reached `develop` with #820 while five pull requests
that add device code were merged next to it, before (#883, #886) or after it (#819, #384, #882), so the merges left 13
device modules without a line in the module table and 17 names of the guard's scan in no allow-list.
Each of these
modules was read completely at bfd6583, and each flagged name in its context. #883 (ADR-776 section 4) encrypts the guest
session folders, the guest journal and the per-task volumes of work VMs under keys derived from the task key
(`agent_guest/fscrypt.py`, `agent_guest/journalseal.py`, `sessions/sealed.py`, `taskwipe/folders.py`,
`taskwipe/session_request.py`, and `workvm/manager.py` `CRYPT_TIMEOUT`): crypto and the time an external program needs,
no decision. #819 (ADR-819) measures the device's CPU and RAM use for the hub's load score (`vm/hostload.py`): the
device only measures, the hub computes and orders. #384 measures the CPU of every VM and the memory timeline of every
job (`metrics/cpu.py`, `workvm/jobmemory.py`): measurement and the parser of an untrusted answer. #882 (ADR-865)
builds and publishes the image of a branch head (`ci/build.py`, `ci/publish.py`, and `ci/area.py`
`IMAGE_COPY_TIMEOUT`, `ci/repos.py` `BUILD_TIMEOUT_*`): the fixed build command and the registry protocol are format and
transport, the time limit of a build is a decision (ED-02). #886 wakes a waiting main session when its subagent's turn
ends or its operation finishes (`pings/wake.py`, `prompts/wake.py`, `pings/note.py`): when and for how long the device
wakes a session is a decision (ED-01).
Line numbers refer to bfd6583, except those of `src/agent_runner/prompts/wake.py` in ED-01 (`instruction_waits`, `wake_vm`), which refer to 4dbe432 of #1495 (ADR-1495 section 7 moved them by five lines); the other lines of ED-01 are the same there.

## Modules

`src/agent_guest/fscrypt.py` | none - fscrypt v2 policies and keys of the session folders, carried out as the runner sends them (crypto)
`src/agent_guest/journalseal.py` | none - seals the guest journal's content under the session's journal key (crypto, format)
`src/agent_runner/ci/build.py` | none - the one fixed build command of ADR-865 section 3 (format)
`src/agent_runner/ci/measuring.py` | none - starts and reports the VMs of the measuring runs the hub placed on this device (ADR-2852); the hub decides them
`src/agent_runner/ci/measuring_program.py` | none - the program inside such a VM: runs the repository's own commands and passes their lines on
`src/agent_runner/ci/publish.py` | none - checks the format of an image archive and pushes it by the registry protocol (format, transport)
`src/agent_runner/metrics/cpu.py` | none - measures the CPU of every VM and reports it (physics, format)
`src/agent_runner/pings/note.py` | ED-01
`src/agent_runner/pings/wake.py` | ED-01
`src/agent_runner/prompts/wake.py` | ED-01
`src/agent_runner/sessions/sealed.py` | none - opens sealed guest journal records with the key the task key derives (crypto)
`src/agent_runner/taskwipe/folders.py` | none - derives the folder and volume keys from the task key (crypto)
`src/agent_runner/taskwipe/session_request.py` | none - carries the folder key with every start and resume (crypto, format)
`src/agent_runner/vm/hostload.py` | none - measures the device's CPU and RAM use; the hub computes the score (physics)
`src/agent_runner/workvm/jobmemory.py` | none - reads the memory timeline of an ended job and checks its format (physics, format)
`src/agent_runner/ci/repos.py` | ED-02, MQ-01, MQ-02 (`BUILD_TIMEOUT_*` joins the existing line)

## Items

### ED-01  The device decides when and for how long it wakes an idle main session for a finished turn or operation
- where: `src/agent_runner/pings/wake.py` `FREE` (58), `WINDOW_S` (59), `_CANDIDATES` (84), `expect` (123), `_due` (136), `hand_over` (156), `run_once` (187); `src/agent_runner/prompts/wake.py` `instruction_waits` (28), `wake_vm` (41); `src/agent_runner/pings/note.py` `noted` (41)
- names: `agent_runner.pings.wake:WINDOW_S`
- kind: schedule, threshold, admit, local-state
- decides: that a stored `subagent.finished` or `operation.finished` ping wakes its session only while the ping is younger than 3600 s, only for a main session (depth 0) that is `idle` or `suspended`, never for an operation of the class `ask` or one a working mode's driver wakes for itself;
  that an `idle` session is woken at once by the notifier and a `suspended` one is resumed by the next reconcile run; that a waiting instruction of a person, a credit or model pause, or a VM that cannot take the wake defers it; that one reconcile run wakes a session once; and that the answers of `get_operation` and `get_subagent_result` carry the wake note only where such a wake follows.
- inputs: the device's `runner.ping` rows and their age on the device's clock, the session's state and depth on this device, the operation's type, the driver rows, the delivery state of the session's prompts, the guest's features.
- hub knows today: the pings it sends and the platform prompt once the device reports the wake as a turn; not which pings the device decided to wake for, deferred or let expire.
- two devices differ: the window runs on each device's clock from the time it stored the ping, so a session moved to another device after its ping loses the wake; a device of an older release never wakes, and its sessions keep asking.
- verdict: moves
- why: when a session is woken, and for how long a finished turn or operation may still wake it, is a schedule of the platform, like the wake of a working mode's driver (MI-27): the hub sends the wake as a platform prompt in the one prompt queue (WP-07), so a move of the session or a restart of the device loses nothing.
- adr538: none
- risk: medium

### ED-02  The device sets how long an image build may run
- where: `src/agent_runner/ci/repos.py` `BUILD_SIZE_DEFAULT` (112), `BUILD_TIMEOUT_DEFAULT`, `BUILD_TIMEOUT_MIN`, `BUILD_TIMEOUT_MAX` (115), `_repository` (301-303); `src/agent_runner/ci/controller.py`, the body of the op `build` (2157)
- names: `agent_runner.ci.repos:BUILD_TIMEOUT_DEFAULT`, `agent_runner.ci.repos:BUILD_TIMEOUT_MIN`, `agent_runner.ci.repos:BUILD_TIMEOUT_MAX`
- kind: threshold
- decides: that an image build of a build rule (ADR-865) runs for at most 3600 s unless the controller's configuration names `build_timeout_seconds`, which is refused outside 60 to 21 600 s, and that it runs at the size `large` unless the configuration names another.
- inputs: the controller's configuration file on its pool device.
- hub knows today: nothing; the build rules and their limits live in the controller's file only.
- two devices differ: two controllers with other files or releases give the same head another time limit, so a build that one finishes the other ends with a timeout.
- verdict: moves
- why: the build rules of a repository are central settings like its CI checks (MQ-02, WP-20): the central side sends a build job with its `size` and `timeout_s`, and the device refuses one without them with `decision_missing ci_jobs.<field>`.
- adr538: P4
- risk: low

## Names that decide nothing

- `agent_guest.fscrypt:set_policy`, `agent_guest.fscrypt:policy_identifier` (`crypto`): the names carry the word "policy" of the kernel's fscrypt API; they set and read the encryption policy of a folder, a step of the construction of ADR-776 section 4.
- `agent_runner.ci.area:IMAGE_COPY_TIMEOUT` (`transport`): the time for copying an image archive out of its VM, a mechanic of reaching the VM; the build's own limit is ED-02.
- `agent_runner.ci.publish:TIMEOUT_S`, `TOKEN_KEEP_S`, `TOKEN_MARGIN_S` (`transport`): the request timeout at the registry and how long a bearer token of the registry protocol is used before it is asked for again.
- `agent_runner.metrics.cpu:PERCENT_DECIMALS` (`format`): the precision of a figure sent to the hub.
- `agent_runner.workvm.jobmemory:FETCH_TIMEOUT` (`transport`): how long the runner waits for an ended job's timeline from its VM.
- `agent_runner.workvm.jobmemory:MAX_INTERVAL_MS`, `MAX_STEP_MS`, `MAX_TIME_MS`, `CLOCK_SLACK` (`format`): bounds of the parser of an answer the VM's root controls - the values the hub's types hold, and whether the VM's own start and end fit the runner's window of the job; a timeline outside them is no timeline, reported as missing.
- `agent_runner.workvm.manager:CRYPT_TIMEOUT` (`physics`): the time the first opening of a task volume needs to make its file system and copy the image's content.
