# Runner logic inventory: additions for device code develop changed up to bfd6583

The guard of ADR-820 (`tests/platform/test_runner_decisions.py`) came to `develop` with #820 while four pull requests
that change device code were merged around it without its run: #883 (encrypted guest session folders, the sealed guest
journal and the encrypted work VM volume under the task key, ADR-776 section 4), #886 (the wake of a main session that
waits for a subagent's turn or an operation), #384 (CPU health inside every VM and the memory timeline of every job) and
#819 (the load measurement of the device, rule [E-71](../KONZEPT.md#e-71)). Their new modules and the names the guard
flags were read; one decision no item covered is ED-01, the rest decides nothing. #882 (the CI controller builds
and publishes the container image of each new branch head, ADR-865), merged later, added the time limit of an image
build: ED-02. Line numbers refer to e5d951d, those of ED-02 to bfd6583.

## Modules

`src/agent_guest/fscrypt.py` | none - sets the fscrypt policies and keys of the session folders (crypto)
`src/agent_runner/ci/build.py` | none - the one build command of the platform (format)
`src/agent_runner/ci/publish.py` | none - checks the image archive and pushes it to the configured registry (format, transport)
`src/agent_runner/ci/repos.py` | ED-02 (added to MQ-01, MQ-02)
`src/agent_guest/journalseal.py` | none - seals the guest journal under the task's key (crypto)
`src/agent_runner/metrics/cpu.py` | none - measures the CPU inside own VMs and reports it
`src/agent_runner/pings/note.py` | ED-01
`src/agent_runner/pings/wake.py` | ED-01
`src/agent_runner/prompts/wake.py` | ED-01
`src/agent_runner/sessions/sealed.py` | none - opens sealed guest journal records (crypto)
`src/agent_runner/taskwipe/folders.py` | none - derives the folder and volume keys from the task key (crypto)
`src/agent_runner/taskwipe/session_request.py` | none - carries the folder key with every start and resume
`src/agent_runner/vm/hostload.py` | none - measures own host and reports it; the hub scores (E-71)
`src/agent_runner/workvm/jobmemory.py` | none - reads and checks the memory timeline of an ended job (format, transport)

## Items

### ED-01  The device decides which finished ping wakes a waiting main session, and for how long it tries
- where: `src/agent_runner/pings/wake.py` `WINDOW_S` (59), `_CANDIDATES` (84), `hand_over` (156), `run_once` (187);
  `src/agent_runner/pings/note.py` `ASK` (37), `noted` (41); `src/agent_runner/prompts/wake.py` `instruction_waits`
  (23), `wake_vm` (36)
- names: `agent_runner.pings.wake:WINDOW_S`
- kind: schedule, threshold, policy-check
- decides: that a stored `subagent.finished` or `operation.finished` ping that was not delivered wakes its idle or
  suspended main session with a prompt of the platform, never a subagent and never for an operation of the class `ask`
  or one a working mode's driver wakes for itself; that the wake gives way to an instruction of a person that waits for
  the session and to a credit or model pause; that each reconcile run tries it again only while the ping is younger than
  3600 s, after which the ping stays the fallback; and that the waiting answers of `get_operation` and
  `get_subagent_result` carry the wake note only where a wake follows.
- inputs: the `runner.ping` rows and their `wake` flag, the session's state and depth, the operation's type, the
  deliveries of the session, the billing pause, the device's clock.
- hub knows today: the pings it relays and the prompt of the platform once the device stored it; not the wakes the
  device skipped, deferred or gave up.
- two devices differ: the window counts on the clock of the device that holds the ping, so after a move or with clock
  skew the same ping wakes on one device and is left to the fallback on another; a release with another window or
  another class `ask` wakes differently.
- verdict: moves
- why: WP-12 already moves the pings and the wakes of the working-mode drivers to the hub, which sends a wake as a
  prompt of the platform in the one `prompt_queue` (WP-07); the wake of a waiting main session is the same kind of
  order, and the device delivers what the hub queues.
- adr538: none
- risk: low


### ED-02  The device sets the time limit of an image build and its bounds
- where: `src/agent_runner/ci/repos.py` `BUILD_TIMEOUT_DEFAULT`, `BUILD_TIMEOUT_MIN`, `BUILD_TIMEOUT_MAX` (115),
  `build_timeout_seconds` (185, 302) (#882, ADR-865)
- names: `agent_runner.ci.repos:BUILD_TIMEOUT_DEFAULT`, `agent_runner.ci.repos:BUILD_TIMEOUT_MIN`,
  `agent_runner.ci.repos:BUILD_TIMEOUT_MAX`
- kind: threshold, policy-check
- decides: that an image build may take 3600 s unless the repository's entry of the CI controller's configuration on
  the device names 60 to 21600 s, and that a value outside these bounds refuses the configuration.
- inputs: the configuration file of the CI controller on the device.
- hub knows today: nothing of the build rules or their limits.
- two devices differ: two CI controllers with different configurations or releases give the same build different
  limits.
- verdict: moves
- why: the same as the time limit of a check (MQ-06): in WP-20 the central side holds the build rules and hands a
  device single jobs with their limit.
- adr538: none
- risk: low

## Names the guard flags that decide nothing

- `agent_guest.fscrypt` `policy_identifier`, `set_policy`: the fscrypt v2 policy of a directory and its key identifier,
  a step of the encryption (`crypto`).
- `agent_runner.metrics.cpu` `PERCENT_DECIMALS`: the rounding of a reported share (`format`).
- `agent_runner.workvm.jobmemory` `FETCH_TIMEOUT`: how long the runner waits for the timeline of an ended job from its
  VM (`transport`); `MAX_INTERVAL_MS`, `MAX_STEP_MS`, `MAX_TIME_MS`: the bounds of a valid timeline from an untrusted
  VM and of what the hub stores (`format`); `CLOCK_SLACK`: how far a work VM's clock may lie from its host's for the
  VM's own times to be read, a property of the host and its VM (`physics`).
- `agent_runner.workvm.manager` `CRYPT_TIMEOUT`: how long the first opening of the encrypted volume of a work VM may
  take (`transport`).
- `agent_runner.ci.area` `IMAGE_COPY_TIMEOUT`: how long copying an image archive out of its VM may take (`transport`).
- `agent_runner.ci.publish` `TIMEOUT_S`, `TOKEN_KEEP_S`, `TOKEN_MARGIN_S`: the time limit of a registry request and how long a bearer token of the registry is reused before its expiry (`transport`).
